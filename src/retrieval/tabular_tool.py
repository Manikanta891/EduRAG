"""Universal Tabular Tool for EduRAG (Subsystem 4).

Implements execute_tabular_query() with 3-tier failure recovery:
- Tier 1: SQLite connection lock retry (50ms backoff, max 2 attempts, zero LLM cost).
- Tier 2: Schema error feedback generator with live column/table hints for LLM self-correction.
- Tier 3: Cascading fallback flag to Document RAG (hybrid ChromaDB + BM25).

Hard invariants enforced:
- Allowlist of 6 student-accessible tables.
- Parameterized SQL execution (no raw Text-to-SQL generation).
- Hard limit of max 20 rows.
- Structured ToolResult contract.
"""

from __future__ import annotations

import difflib
import logging
import sqlite3
import time
from typing import Any, Dict, List, Optional, Sequence, Union

from src.retrieval.contracts import TabularQueryArgs, ToolResult
from src.storage.security import ALLOWED_STUDENT_TABLES, validate_identifier

logger = logging.getLogger(__name__)

FUZZY_SIMILARITY_THRESHOLD = 0.72


def _get_table_columns(cursor: sqlite3.Cursor, table_name: str) -> List[str]:
    """Inspects table schema dynamically using PRAGMA table_info."""
    cursor.execute(f"PRAGMA table_info({table_name})")
    return [row[1] for row in cursor.fetchall()]


def _generate_column_suggestion(invalid_col: str, valid_cols: Sequence[str]) -> Optional[str]:
    """Finds closest matching valid column name for LLM self-correction."""
    matches = difflib.get_close_matches(invalid_col.lower(), [c.lower() for c in valid_cols], n=1, cutoff=0.4)
    if matches:
        # Map back to original casing
        for col in valid_cols:
            if col.lower() == matches[0]:
                return col
    return None


def _fuzzy_match_column_value(
    cursor: sqlite3.Cursor,
    table_name: str,
    col_name: str,
    target_value: str,
) -> Optional[str]:
    """Attempts to resolve typos in entity names (e.g. 'Rajsh' -> 'Dr. Rajesh Sharma') via SequenceMatcher."""
    try:
        cursor.execute(f"SELECT DISTINCT {col_name} FROM {table_name} WHERE {col_name} IS NOT NULL")
        distinct_vals = [str(r[0]) for r in cursor.fetchall()]
        best_match = None
        best_ratio = 0.0

        target_clean = target_value.lower().strip()
        for candidate in distinct_vals:
            cand_clean = candidate.lower().strip()
            # Direct partial containment gives strong bonus
            if target_clean in cand_clean:
                return candidate

            ratio = difflib.SequenceMatcher(None, target_clean, cand_clean).ratio()
            # Also check word-by-word token overlap
            for word in cand_clean.split():
                w_ratio = difflib.SequenceMatcher(None, target_clean, word).ratio()
                if w_ratio > ratio:
                    ratio = w_ratio

            if ratio > best_ratio and ratio >= FUZZY_SIMILARITY_THRESHOLD:
                best_ratio = ratio
                best_match = candidate

        return best_match
    except Exception as e:
        logger.debug(f"Fuzzy lookup error: {e}")
        return None


def execute_tabular_query(
    db_conn: sqlite3.Connection,
    args: Optional[Union[TabularQueryArgs, Dict[str, Any]]] = None,
    *,
    table_name: Optional[str] = None,
    filters: Optional[Dict[str, Any]] = None,
    desired_fields: Optional[List[str]] = None,
    limit: int = 20,
    student_scope: Optional[Dict[str, Any]] = None,
) -> ToolResult:
    """Executes a safe parameterized query against SQLite with 3-tier failure recovery.

    Args:
        db_conn: Active SQLite connection (preferably read-only).
        args: TabularQueryArgs instance or dictionary of arguments.
        table_name: Table name if args is omitted.
        filters: Column-value pairs if args is omitted.
        desired_fields: Specific columns to project if args is omitted.
        limit: Row limit (max 20).

    Returns:
        Structured ToolResult with success, data, row_count, error_type,
        error_message, and fallback_suggested.
    """
    # Normalize input arguments
    if args is not None:
        if isinstance(args, dict):
            args_obj = TabularQueryArgs(**args)
        else:
            args_obj = args
        target_table = args_obj.table_name
        target_filters = dict(args_obj.filters)
        target_fields = list(args_obj.desired_fields)
        target_limit = args_obj.limit
    else:
        target_table = table_name or ""
        target_filters = dict(filters) if filters else {}
        target_fields = list(desired_fields) if desired_fields else []
        target_limit = limit

    cursor = db_conn.cursor()
    required = {}
    section_scope = None
    if student_scope is not None:
        if target_table in {"document_catalog", "document_parent_chunks"}:
            return ToolResult(success=False, error_type="INVALID_SCHEMA",
                              error_message="Use the official notices search for documents.")
        if target_table == "seating_arrangements":
            required = {"student_id": student_scope["student_id"]}
        if target_table in {"exam_schedules", "class_routines"}:
            required = {"department": student_scope["department"]}
            if student_scope.get("current_semester") is not None:
                required["semester"] = student_scope["current_semester"]
        if target_table == "class_routines":
            section = student_scope.get("section") or ""
            target_section = target_filters.pop("section", None)
            if target_section is not None:
                target_section = str(target_section).strip().upper()
                if target_section not in {section.upper(), "ALL"}:
                    return ToolResult(success=True, data=[], error_type="ZERO_ROWS",
                                      error_message="The requested section is outside the student access scope.")
                required["section"] = target_section
            else:
                section_scope = section
        for field, value in required.items():
            requested = target_filters.pop(field, value)
            if str(requested).strip().casefold() != str(value).casefold():
                return ToolResult(success=True, data=[], error_type="ZERO_ROWS",
                                  error_message="The requested record is outside the student access scope.")

    # -------------------------------------------------------------------------
    # Tier 2: Table Existence & Security Allowlist Validation
    # -------------------------------------------------------------------------
    if target_table not in ALLOWED_STUDENT_TABLES:
        # Check if table exists in SQLite catalog at all
        cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")
        all_tables = [r[0] for r in cursor.fetchall()]

        close_matches = difflib.get_close_matches(target_table, list(ALLOWED_STUDENT_TABLES), n=1, cutoff=0.4)
        suggestion_hint = f" Did you mean '{close_matches[0]}'?" if close_matches else ""

        return ToolResult(
            success=False,
            error_type="INVALID_SCHEMA",
            error_message=(
                f"Table '{target_table}' is invalid or not accessible to student queries. "
                f"Valid student tables are: {sorted(list(ALLOWED_STUDENT_TABLES))}.{suggestion_hint}"
            ),
            fallback_suggested="DOCUMENT_RAG",
        )

    # -------------------------------------------------------------------------
    # Tier 2: Column Existence & Self-Correction Feedback Generation
    # -------------------------------------------------------------------------
    valid_columns = _get_table_columns(cursor, target_table)

    # Validate filter keys
    invalid_filters = [col for col in target_filters.keys() if col not in valid_columns]
    if invalid_filters:
        suggestions = []
        for inv in invalid_filters:
            sugg = _generate_column_suggestion(inv, valid_columns)
            if sugg:
                suggestions.append(f"'{inv}' -> did you mean '{sugg}'?")

        sugg_str = f" Suggestions: {', '.join(suggestions)}." if suggestions else ""
        return ToolResult(
            success=False,
            error_type="INVALID_SCHEMA",
            error_message=(
                f"Filter column(s) {invalid_filters} do not exist in table '{target_table}'. "
                f"Valid columns are: {valid_columns}.{sugg_str}"
            ),
            fallback_suggested="DOCUMENT_RAG",
        )

    # Validate desired fields
    invalid_fields = [f for f in target_fields if f not in valid_columns]
    if invalid_fields:
        suggestions = []
        for inv in invalid_fields:
            sugg = _generate_column_suggestion(inv, valid_columns)
            if sugg:
                suggestions.append(f"'{inv}' -> did you mean '{sugg}'?")

        sugg_str = f" Suggestions: {', '.join(suggestions)}." if suggestions else ""
        return ToolResult(
            success=False,
            error_type="INVALID_SCHEMA",
            error_message=(
                f"Desired field(s) {invalid_fields} do not exist in table '{target_table}'. "
                f"Valid columns are: {valid_columns}.{sugg_str}"
            ),
            fallback_suggested="DOCUMENT_RAG",
        )

    # -------------------------------------------------------------------------
    # Tier 1: Parameterized Execution with Lock Retry Backoff
    # -------------------------------------------------------------------------
    clamped_limit = min(max(1, target_limit), 20)
    selected_fields_sql = ", ".join(target_fields) if target_fields else "*"

    enforced_clauses = [f"{field} = ? COLLATE NOCASE" for field in required]
    enforced_values = list(required.values())
    if student_scope is not None and target_table == "seating_arrangements":
        enforced_clauses.append("COALESCE(status, '') != 'ARCHIVED_PAST_CYCLE'")
    if student_scope is not None and target_table == "faculty_directory":
        enforced_clauses.append("is_active = 1")
    if section_scope is not None:
        enforced_clauses.append("(section = ? COLLATE NOCASE OR section = 'ALL' COLLATE NOCASE)")
        enforced_values.append(section_scope)
    max_infra_attempts = 2
    for attempt in range(max_infra_attempts):
        try:
            where_clauses = list(enforced_clauses)
            params = list(enforced_values)

            for col, val in target_filters.items():
                if isinstance(val, (int, float)):
                    where_clauses.append(f"{col} = ?")
                    params.append(val)
                elif isinstance(val, str):
                    clean_val = val.strip()
                    # If wildcards are not included, use LIKE %val% for robust partial matching
                    where_clauses.append(f"{col} LIKE ?")
                    params.append(f"%{clean_val}%")
                else:
                    where_clauses.append(f"{col} = ?")
                    params.append(val)

            where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""
            sql = f"SELECT {selected_fields_sql} FROM {target_table} {where_sql} LIMIT ?"
            params.append(clamped_limit)

            cursor.execute(sql, params)
            desc = [d[0] for d in cursor.description] if cursor.description else []
            rows = [dict(zip(desc, r)) for r in cursor.fetchall()]

            # -----------------------------------------------------------------
            # Fuzzy match recovery if 0 rows returned on string filters
            # -----------------------------------------------------------------
            if not rows and target_filters:
                fuzzy_repaired = False
                repaired_filters = dict(target_filters)

                for col, val in target_filters.items():
                    if isinstance(val, str) and len(val.strip()) >= 3:
                        match = _fuzzy_match_column_value(cursor, target_table, col, val)
                        if match and match != val:
                            repaired_filters[col] = match
                            fuzzy_repaired = True

                if fuzzy_repaired:
                    # Re-run query with repaired entity
                    where_clauses = list(enforced_clauses)
                    params = list(enforced_values)
                    for col, val in repaired_filters.items():
                        where_clauses.append(f"{col} LIKE ?")
                        params.append(f"%{val}%")
                    where_sql = f"WHERE {' AND '.join(where_clauses)}"
                    sql = f"SELECT {selected_fields_sql} FROM {target_table} {where_sql} LIMIT ?"
                    params.append(clamped_limit)
                    cursor.execute(sql, params)
                    desc = [d[0] for d in cursor.description] if cursor.description else []
                    rows = [dict(zip(desc, r)) for r in cursor.fetchall()]

            # -----------------------------------------------------------------
            # Tier 3: Zero Rows Fallback Flag
            # -----------------------------------------------------------------
            if not rows:
                return ToolResult(
                    success=True,
                    data=[],
                    row_count=0,
                    error_type="ZERO_ROWS",
                    error_message=f"No matching rows found in '{target_table}' for filters {target_filters}.",
                    fallback_suggested="DOCUMENT_RAG",
                )

            return ToolResult(
                success=True,
                data=rows,
                row_count=len(rows),
                error_type=None,
                error_message=None,
                fallback_suggested=None,
            )

        except sqlite3.OperationalError as exc:
            err_str = str(exc).lower()
            if ("locked" in err_str or "busy" in err_str) and attempt < max_infra_attempts - 1:
                logger.warning(f"Database locked, retrying in 50ms (attempt {attempt + 1})...")
                time.sleep(0.05)  # 50ms backoff
                continue

            return ToolResult(
                success=False,
                data=None,
                row_count=0,
                error_type="INFRA_ERROR",
                error_message=f"Database operational error: {str(exc)}",
                fallback_suggested="DOCUMENT_RAG",
            )
        except Exception as exc:
            return ToolResult(
                success=False,
                data=None,
                row_count=0,
                error_type="UNHANDLED_EXCEPTION",
                error_message=f"Unexpected query error: {type(exc).__name__}: {str(exc)}",
                fallback_suggested="DOCUMENT_RAG",
            )

    return ToolResult(
        success=False,
        error_type="INFRA_ERROR",
        error_message="Database lock retry attempts exhausted.",
        fallback_suggested="DOCUMENT_RAG",
    )
