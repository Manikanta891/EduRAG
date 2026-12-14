"""Dual Indexer for EduRAG (Subsystem 2).

Implements Tabular Dual-Indexing (Architecture Invariant 9):
Every CSV row is simultaneously:
1. Written as a structured record to the target SQLite table.
2. Formatted as a self-describing natural language text chunk.
3. Embedded into dense vector storage (ChromaDB) with Gemini 3,072-dim embeddings.
4. Tokenized and indexed into the in-memory/disk BM25 Okapi index.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

import chromadb
import pandas as pd

from src.ingestion.bm25_indexer import BM25Indexer
from src.ingestion.embedder import GeminiEmbedder
from src.ingestion.parsers import CSVExcelNormalizer
from src.storage.db import DatabaseManager, parse_to_iso_date

logger = logging.getLogger(__name__)

DEFAULT_CHROMA_DIR = "data/chroma_db"
DEFAULT_COLLECTION_NAME = "edurag_college_knowledge"

# Target table schemas and standard expected columns
EXPECTED_TABLE_COLUMNS: Dict[str, List[str]] = {
    "faculty_directory": [
        "faculty_id", "full_name", "faculty_name", "department", "designation",
        "cabin_number", "official_email", "consultation_hours", "subjects_taught",
    ],
    "class_routines": [
        "department", "semester", "section", "day_of_week",
        "period_slot", "course_code", "room_number", "faculty_id",
    ],
    "exam_schedules": [
        "academic_cycle", "department", "semester", "course_code",
        "course_title", "exam_date", "session_timing", "is_corrigendum", "supersedes_schedule_id",
    ],
    "seating_arrangements": [
        "exam_name", "course_code", "exam_date", "student_id",
        "block_name", "hall_room_number", "desk_id", "reporting_time",
    ],
}


@dataclass
class IngestionResult:
    """Summary metrics of a dual-indexing operation."""
    table_name: str
    rows_processed: int
    sqlite_rows_inserted: int
    chroma_vectors_added: int
    bm25_tokens_indexed: int
    sample_chunks: List[str] = field(default_factory=list)
    duration_ms: float = 0.0
    column_mapping: Dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "table_name": self.table_name,
            "rows_processed": self.rows_processed,
            "sqlite_rows_inserted": self.sqlite_rows_inserted,
            "chroma_vectors_added": self.chroma_vectors_added,
            "bm25_tokens_indexed": self.bm25_tokens_indexed,
            "sample_chunks": self.sample_chunks[:3],
            "duration_ms": round(self.duration_ms, 2),
            "column_mapping": self.column_mapping,
        }


def _parse_semester(val: Any) -> int:
    """Extracts integer semester (1-8) from numbers or strings like 'Semester 5'."""
    if val is None:
        return 1
    if isinstance(val, (int, float)):
        return max(1, min(8, int(val)))
    m = re.search(r"\d+", str(val))
    if m:
        return max(1, min(8, int(m.group(0))))
    return 1


class DualIndexer:
    """Coordinates dual indexing of tabular data into SQLite, ChromaDB, and BM25."""

    def __init__(
        self,
        db_manager: Optional[DatabaseManager] = None,
        embedder: Optional[GeminiEmbedder] = None,
        bm25_indexer: Optional[BM25Indexer] = None,
        chroma_path: str = DEFAULT_CHROMA_DIR,
        collection_name: str = DEFAULT_COLLECTION_NAME,
    ) -> None:
        self.db = db_manager or DatabaseManager()
        self.embedder = embedder or GeminiEmbedder()
        self.bm25 = bm25_indexer or BM25Indexer()

        # Initialize or load existing BM25 index if available
        if Path(self.bm25.index_path).exists():
            self.bm25.load()

        # Initialize ChromaDB persistent collection
        self.chroma_client = chromadb.PersistentClient(path=str(Path(chroma_path)))
        self.collection = self.chroma_client.get_or_create_collection(name=collection_name)

    # =========================================================================
    # Natural Language Serializers
    # =========================================================================
    @staticmethod
    def serialize_faculty_row(row: Dict[str, Any]) -> str:
        f_id = row.get("faculty_id", "")
        f_name = row.get("full_name") or row.get("faculty_name", "Faculty Member")
        dept = row.get("department", "Department")
        desig = row.get("designation", "Faculty")
        cabin = row.get("cabin_number", "")
        email = row.get("official_email", "")
        hours = row.get("consultation_hours", "")
        subjects = row.get("subjects_taught", "")

        parts = [f"Faculty Profile: {f_name} ({f_id}) serves as {desig} in {dept}."]
        if cabin:
            parts.append(f"Official cabin location: {cabin}.")
        if email:
            parts.append(f"Official contact email: {email}.")
        if hours:
            parts.append(f"Consultation hours: {hours}.")
        if subjects:
            parts.append(f"Subjects and courses taught: {subjects}.")
        return " ".join(parts)

    @staticmethod
    def serialize_routine_row(row: Dict[str, Any]) -> str:
        dept = row.get("department", "Department")
        sem = row.get("semester", 1)
        sec = row.get("section", "A")
        day = row.get("day_of_week", "Monday")
        slot = row.get("period_slot", "TBA")
        code = row.get("course_code", "TBA")
        room = row.get("room_number", "TBA")
        fac = row.get("faculty_id", "")
        title = row.get("course_title", "")

        title_str = f" ({title})" if title else ""
        fac_str = f" Instructor: {fac}." if fac else ""
        return (
            f"Class Routine Schedule: {dept} Semester {sem} Section {sec} meets on {day} "
            f"during period slot {slot} for course {code}{title_str} in classroom {room}.{fac_str}"
        ).strip()

    @staticmethod
    def serialize_exam_row(row: Dict[str, Any]) -> str:
        cycle = row.get("academic_cycle") or "Academic Schedule"
        dept = row.get("department", "Department")
        sem = row.get("semester", 1)
        code = row.get("course_code", "TBA")
        title = row.get("course_title", "")
        date = row.get("exam_date", "TBA")
        timing = row.get("session_timing", "TBA")
        is_corr = bool(row.get("is_corrigendum", 0))

        corr_prefix = "[CORRIGENDUM / RESCHEDULED NOTICE] " if is_corr else ""
        return (
            f"Official Exam Schedule ({cycle}): Department {dept}, Semester {sem}. "
            f"{corr_prefix}Course {code} ({title}) examination is scheduled on {date} during {timing}."
        )

    @staticmethod
    def serialize_seating_row(row: Dict[str, Any]) -> str:
        exam = row.get("exam_name", "Examination")
        code = row.get("course_code", "TBA")
        date = row.get("exam_date", "TBA")
        stu_id = row.get("student_id", "")
        block = row.get("block_name", "TBA")
        hall = row.get("hall_room_number", "TBA")
        desk = row.get("desk_id", "TBA")
        time_val = row.get("reporting_time", "TBA")

        return (
            f"Exam Seating Arrangement: Student {stu_id} for examination '{exam}' (Course {code}) "
            f"scheduled on {date}. Assigned to Block {block}, Room/Hall {hall}, Desk {desk}. "
            f"Reporting time: {time_val}."
        )

    @staticmethod
    def serialize_generic_row(table_name: str, row: Dict[str, Any]) -> str:
        items = []
        for k, v in row.items():
            if pd.notna(v) and str(v).strip():
                readable_k = k.replace("_", " ").title()
                items.append(f"{readable_k}: {v}")
        return f"Record from {table_name}: " + ", ".join(items)

    # =========================================================================
    # Dual-Indexing Implementation
    # =========================================================================
    def dual_index_csv(
        self,
        file_input: Union[str, Path, pd.DataFrame],
        target_table: str,
        column_mapping: Optional[Dict[str, str]] = None,
        auto_add_missing_columns: bool = True,
    ) -> IngestionResult:
        """Dual-indexes a CSV/Excel dataset into SQLite, ChromaDB, and BM25."""
        t0 = time.perf_counter()

        # Step 1: Load and normalize columns to lowercase snake_case
        if isinstance(file_input, pd.DataFrame):
            df, auto_map = CSVExcelNormalizer.normalize_dataframe(file_input)
            combined_mapping = auto_map
        else:
            df, auto_map, _ = CSVExcelNormalizer.parse_file(file_input)
            combined_mapping = auto_map

        # Apply any explicit user column mappings from the UI
        if column_mapping:
            df = df.rename(columns=column_mapping)
            combined_mapping.update(column_mapping)

        # Step 2: Ensure SQLite table has any extra columns if configured
        if auto_add_missing_columns:
            self._ensure_table_columns(target_table, df.columns.tolist())

        # Step 3: Insert rows into SQLite
        sqlite_inserted = self._insert_to_sqlite(target_table, df)

        # Step 4: Serialize rows into natural language chunks
        chunks, chunk_metas, chunk_ids = self._serialize_rows_to_chunks(target_table, df)

        # Step 5: Dense Vector Embedding & ChromaDB Indexing
        if chunks:
            embeddings = self.embedder.embed_documents(chunks, task_type="retrieval_document")
            # Upsert into ChromaDB
            self.collection.upsert(
                ids=chunk_ids,
                documents=chunks,
                embeddings=embeddings,
                metadatas=chunk_metas,
            )

        # Step 6: Sparse Lexical Indexing with BM25
        bm25_docs = [
            {"chunk_id": cid, "text": ctext, "metadata": cmeta}
            for cid, ctext, cmeta in zip(chunk_ids, chunks, chunk_metas)
        ]
        bm25_added = self.bm25.add_documents(bm25_docs)
        self.bm25.save()

        duration = (time.perf_counter() - t0) * 1000

        return IngestionResult(
            table_name=target_table,
            rows_processed=len(df),
            sqlite_rows_inserted=sqlite_inserted,
            chroma_vectors_added=len(chunks),
            bm25_tokens_indexed=bm25_added,
            sample_chunks=chunks[:3],
            duration_ms=duration,
            column_mapping=combined_mapping,
        )

    def _ensure_table_columns(self, table_name: str, columns: List[str]) -> None:
        """Dynamically alters SQLite table to add missing columns or creates custom table if missing."""
        with self.db.get_connection() as conn:
            cur = conn.execute(f"PRAGMA table_info({table_name})")
            rows = cur.fetchall()
            existing_cols = {row["name"].lower() for row in rows}

            if not existing_cols:
                # Create custom table if it does not exist
                col_defs = ", ".join([f"{col.strip().lower()} TEXT" for col in columns if col.strip()])
                conn.execute(f"CREATE TABLE IF NOT EXISTS {table_name} (id INTEGER PRIMARY KEY AUTOINCREMENT, {col_defs})")
                logger.info(f"Dynamically created custom table '{table_name}'.")
                return

            for col in columns:
                clean_col = col.strip().lower()
                if clean_col and clean_col not in existing_cols:
                    try:
                        conn.execute(f"ALTER TABLE {table_name} ADD COLUMN {clean_col} TEXT")
                        logger.info(f"Dynamically added column '{clean_col}' to table '{table_name}'.")
                    except Exception as e:
                        logger.warning(f"Could not add column {clean_col} to {table_name}: {e}")

    def _insert_to_sqlite(self, table_name: str, df: pd.DataFrame) -> int:
        """Inserts records into target SQLite table."""
        inserted = 0
        records = df.to_dict(orient="records")

        with self.db.get_connection() as conn:
            cur = conn.execute(f"PRAGMA table_info({table_name})")
            table_columns = {row["name"].lower() for row in cur.fetchall()}

            for row in records:
                clean_row = {k: (None if pd.isna(v) else v) for k, v in row.items()}

                if table_name == "faculty_directory":
                    f_id = str(clean_row.get("faculty_id", "")).strip()
                    if not f_id:
                        continue
                    full_name = str(clean_row.get("full_name") or clean_row.get("faculty_name", "Faculty Member")).strip()
                    
                    # Symmetrically populate both full_name and faculty_name
                    cols_to_insert = ["faculty_id", "full_name", "department", "designation", "cabin_number", "official_email", "consultation_hours"]
                    vals_to_insert = [
                        f_id,
                        full_name,
                        str(clean_row.get("department", "General")),
                        str(clean_row.get("designation", "Faculty")),
                        str(clean_row.get("cabin_number", "TBA")),
                        str(clean_row.get("official_email", "")),
                        str(clean_row.get("consultation_hours", "")),
                    ]

                    if "faculty_name" in table_columns:
                        cols_to_insert.append("faculty_name")
                        vals_to_insert.append(full_name)
                    if "subjects_taught" in table_columns:
                        cols_to_insert.append("subjects_taught")
                        vals_to_insert.append(str(clean_row.get("subjects_taught", "")))

                    col_str = ", ".join(cols_to_insert)
                    q_str = ", ".join(["?"] * len(vals_to_insert))
                    conn.execute(
                        f"INSERT OR REPLACE INTO faculty_directory ({col_str}) VALUES ({q_str})",
                        tuple(vals_to_insert),
                    )
                    inserted += 1

                elif table_name == "class_routines":
                    conn.execute(
                        """
                        INSERT INTO class_routines (
                            department, semester, section, day_of_week, period_slot, course_code, room_number, faculty_id
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            str(clean_row.get("department", "General")),
                            _parse_semester(clean_row.get("semester")),
                            str(clean_row.get("section", "A")),
                            str(clean_row.get("day_of_week", "Monday")),
                            str(clean_row.get("period_slot", "TBA")),
                            str(clean_row.get("course_code", "TBA")),
                            str(clean_row.get("room_number", "TBA")),
                            clean_row.get("faculty_id"),
                        ),
                    )
                    inserted += 1

                elif table_name == "exam_schedules":
                    exam_date_val = str(clean_row.get("exam_date", "")).strip()
                    parsed_exam_date = parse_to_iso_date(exam_date_val) if exam_date_val else ""
                    conn.execute(
                        """
                        INSERT INTO exam_schedules (
                            academic_cycle, department, semester, course_code, course_title,
                            exam_date, session_timing, is_corrigendum, supersedes_schedule_id
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            str(clean_row.get("academic_cycle", "Current Cycle")),
                            str(clean_row.get("department", "General")),
                            _parse_semester(clean_row.get("semester")),
                            str(clean_row.get("course_code", "TBA")),
                            str(clean_row.get("course_title", "Course")),
                            parsed_exam_date,
                            str(clean_row.get("session_timing", "TBA")),
                            1 if clean_row.get("is_corrigendum") in [1, True, "1", "True"] else 0,
                            clean_row.get("supersedes_schedule_id"),
                        ),
                    )
                    inserted += 1

                elif table_name == "seating_arrangements":
                    exam_date_val = str(clean_row.get("exam_date", "")).strip()
                    parsed_exam_date = parse_to_iso_date(exam_date_val) if exam_date_val else ""
                    conn.execute(
                        """
                        INSERT INTO seating_arrangements (
                            exam_name, course_code, exam_date, student_id, block_name, hall_room_number, desk_id, reporting_time
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            str(clean_row.get("exam_name", "Semester Exam")),
                            str(clean_row.get("course_code", "TBA")),
                            parsed_exam_date,
                            str(clean_row.get("student_id", "")),
                            str(clean_row.get("block_name", "TBA")),
                            str(clean_row.get("hall_room_number", "TBA")),
                            str(clean_row.get("desk_id", "TBA")),
                            str(clean_row.get("reporting_time", "TBA")),
                        ),
                    )
                    inserted += 1

                else:
                    # Generic table dynamic insertion
                    valid_cols = [c for c in clean_row.keys() if c.lower() in table_columns]
                    if not valid_cols:
                        valid_cols = list(clean_row.keys())
                    placeholders = ", ".join(["?"] * len(valid_cols))
                    col_names = ", ".join(valid_cols)
                    values = [clean_row[c] for c in valid_cols]
                    conn.execute(
                        f"INSERT INTO {table_name} ({col_names}) VALUES ({placeholders})",
                        values,
                    )
                    inserted += 1

        return inserted

    def _serialize_rows_to_chunks(
        self,
        table_name: str,
        df: pd.DataFrame,
    ) -> Tuple[List[str], List[Dict[str, Any]], List[str]]:
        """Converts dataframe rows into self-describing natural language text and clean metadata."""
        chunks: List[str] = []
        chunk_metas: List[Dict[str, Any]] = []
        chunk_ids: List[str] = []

        records = df.to_dict(orient="records")
        for idx, row in enumerate(records, start=1):
            clean_row = {k: (None if pd.isna(v) else v) for k, v in row.items()}

            if table_name == "faculty_directory":
                text = self.serialize_faculty_row(clean_row)
                f_id = clean_row.get("faculty_id") or f"fac_{idx}"
                cid = f"fac_{f_id}"
                meta = {
                    "category": "faculty",
                    "table": "faculty_directory",
                    "faculty_id": str(f_id),
                    "department": str(clean_row.get("department", "CSE")),
                    "is_corrigendum": False,
                }
            elif table_name == "class_routines":
                text = self.serialize_routine_row(clean_row)
                dept = clean_row.get("department", "CSE")
                sem = clean_row.get("semester", 1)
                day = clean_row.get("day_of_week", "Monday")
                cid = f"routine_{dept}_s{sem}_{day}_{idx}"
                meta = {
                    "category": "schedule",
                    "table": "class_routines",
                    "department": str(dept),
                    "semester": int(sem),
                    "day_of_week": str(day),
                    "course_code": str(clean_row.get("course_code", "")),
                    "is_corrigendum": False,
                }
            elif table_name == "exam_schedules":
                text = self.serialize_exam_row(clean_row)
                code = clean_row.get("course_code", "EXAM")
                cid = f"exam_{code}_{idx}"
                meta = {
                    "category": "exam_schedule",
                    "table": "exam_schedules",
                    "course_code": str(code),
                    "exam_date": str(clean_row.get("exam_date", "")),
                    "is_corrigendum": bool(clean_row.get("is_corrigendum", 0)),
                }
            elif table_name == "seating_arrangements":
                text = self.serialize_seating_row(clean_row)
                stu = clean_row.get("student_id", f"stu_{idx}")
                cid = f"seating_{stu}_{idx}"
                meta = {
                    "category": "seating",
                    "table": "seating_arrangements",
                    "student_id": str(stu),
                    "course_code": str(clean_row.get("course_code", "")),
                    "is_corrigendum": False,
                }
            else:
                text = self.serialize_generic_row(table_name, clean_row)
                cid = f"{table_name}_row_{idx}"
                meta = {
                    "category": "tabular",
                    "table": table_name,
                    "is_corrigendum": False,
                }

            # Sanitize metadata values: must be str, int, float, bool
            sanitized_meta = {
                k: (v if isinstance(v, (str, int, float, bool)) else str(v))
                for k, v in meta.items()
                if v is not None
            }

            chunks.append(text)
            chunk_metas.append(sanitized_meta)
            chunk_ids.append(cid)

        return chunks, chunk_metas, chunk_ids
