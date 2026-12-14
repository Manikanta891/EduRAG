"""Database Security & Safe Parameterized Execution Layer (Subsystem 1).

Enforces:
1. Dedicated read-only SQLite connection: sqlite3.connect("file:data/edurag.db?mode=ro", uri=True)
2. Strict ALLOWED_STUDENT_TABLES allowlist enforcement (6 tables only).
3. Parameterized query generation using '?' placeholders with a hard cap of LIMIT 20.
"""

from __future__ import annotations

import logging
import re
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

# Base project root for anchoring relative database paths and preventing CWD drift
PROJECT_ROOT = Path(__file__).resolve().parents[2]

# Strict allowlist of tables accessible to student inquiries
ALLOWED_STUDENT_TABLES: set[str] = {
    "faculty_directory",
    "seating_arrangements",
    "exam_schedules",
    "class_routines",
    "document_catalog",
    "document_parent_chunks",
}

# Identifier regex for SQL injection defense on table and column names
IDENTIFIER_REGEX = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")


class SecurityViolationError(ValueError, PermissionError):
    """Raised when a query attempts to access non-allowlisted tables or uses invalid SQL tokens."""
    pass


def get_readonly_connection(db_path: str = "data/edurag.db") -> sqlite3.Connection:
    """Returns a strictly read-only SQLite connection for student tool execution.

    Enforces read-only URI mode and PRAGMA query_only = ON to guarantee
    that no writes or modifications can execute on this connection.
    """
    # Extract underlying file path to verify file existence
    raw_path = db_path
    if raw_path.startswith("file:"):
        raw_path = raw_path[5:]
    if "?" in raw_path:
        raw_path = raw_path.split("?")[0]

    path_obj = Path(raw_path)
    if not path_obj.is_absolute():
        path_obj = PROJECT_ROOT / path_obj

    if not path_obj.exists():
        raise FileNotFoundError(f"Database file does not exist at '{path_obj}'. Initialize DatabaseManager first.")

    # SQLite URI connection formatting with full RFC 8089 POSIX / Windows compliance
    uri = path_obj.resolve().as_uri() + "?mode=ro"

    conn = sqlite3.connect(uri, uri=True, timeout=10.0, check_same_thread=False)
    conn.execute("PRAGMA busy_timeout = 10000;")
    conn.execute("PRAGMA query_only = ON;")
    conn.row_factory = sqlite3.Row
    return conn


def validate_identifier(name: str, identifier_type: str = "column") -> None:
    """Ensures identifier contains only alphanumeric characters and underscores to block injection."""
    if not isinstance(name, str) or not IDENTIFIER_REGEX.match(name.strip()):
        raise SecurityViolationError(
            f"Invalid {identifier_type} identifier '{name}'. Identifiers must be alphanumeric words."
        )


def validate_and_build_query(
    table: str,
    filters: Optional[Dict[str, Any]] = None,
    fields: Optional[List[str]] = None,
    limit: int = 20,
) -> Tuple[str, List[Any]]:
    """Validates allowlisted tables/columns and constructs parameterized SQL with '?' placeholders.

    Rules:
    - Table must be in ALLOWED_STUDENT_TABLES.
    - All field and filter column names are checked against strict identifier rules.
    - Resulting limit is capped at a maximum of 20.
    - All values are parameterized using '?' to eliminate SQL injection.
    """
    if table not in ALLOWED_STUDENT_TABLES:
        raise SecurityViolationError(
            f"Access denied to table '{table}'. Access is strictly restricted to allowlisted student tables."
        )

    # Validate column identifiers for fields
    if fields:
        for field in fields:
            validate_identifier(field, "field")
        selected_fields = ", ".join(fields)
    else:
        selected_fields = "*"

    # Validate and build WHERE clauses
    where_clauses: list[str] = []
    params: list[Any] = []
    if filters:
        for col, val in filters.items():
            validate_identifier(col, "filter column")
            where_clauses.append(f"{col} = ?")
            params.append(val)

    where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""

    # Hard cap of 20
    clamped_limit = min(max(1, limit), 20)
    sql = f"SELECT {selected_fields} FROM {table} {where_sql} LIMIT ?"
    params.append(clamped_limit)

    return sql, params


def execute_readonly_query(
    conn: sqlite3.Connection,
    table: str,
    filters: Optional[Dict[str, Any]] = None,
    fields: Optional[List[str]] = None,
    limit: int = 20,
) -> List[Dict[str, Any]]:
    """Executes a safe parameterized query over the read-only connection and returns dicts."""
    sql, params = validate_and_build_query(table=table, filters=filters, fields=fields, limit=limit)
    cur = conn.execute(sql, params)
    return [dict(r) for r in cur.fetchall()]


def execute_raw_readonly_sandbox(
    conn: sqlite3.Connection,
    sql: str,
    params: tuple | list = (),
) -> Tuple[bool, Any]:
    """Executes a raw SQL statement on a read-only connection for sandbox/security testing.

    Returns (is_success, result_rows_or_error_message).
    """
    try:
        cur = conn.execute(sql, params)
        rows = [dict(r) for r in cur.fetchall()]
        return True, rows
    except Exception as e:
        return False, f"{type(e).__name__}: {str(e)}"
