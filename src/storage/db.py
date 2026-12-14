"""SQLite Database Manager for EduRAG (Subsystem 1).

Manages data/edurag.db, all 15 relational tables, atomic daily quota updates,
and helper accessors.
"""

from __future__ import annotations

import csv
import json
import logging
import os
import re
import sqlite3
from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Generator, List, Optional

logger = logging.getLogger(__name__)

# Base project root for anchoring relative database paths and preventing CWD drift
PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SQLITE_DB_PATH = PROJECT_ROOT / "data" / "edurag.db"

# IST timezone for India academic calendar date tracking (UTC+5:30)
IST = timezone(timedelta(hours=5, minutes=30))


def get_current_ist_date() -> str:
    """Returns today's date formatted as YYYY-MM-DD in India Standard Time."""
    return datetime.now(IST).strftime("%Y-%m-%d")


def parse_to_iso_date(date_str: str) -> str:
    """Parses various date formats (e.g. '14-Nov-2026', '2026-11-14') into ISO 'YYYY-MM-DD'."""
    if not date_str:
        return get_current_ist_date()
    date_str = date_str.strip()
    # If already in YYYY-MM-DD format
    if re.match(r"^\d{4}-\d{2}-\d{2}$", date_str):
        return date_str
    # Try DD-Mon-YYYY (e.g. '14-Nov-2026')
    for fmt in ("%d-%b-%Y", "%d-%B-%Y", "%d/%m/%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(date_str, fmt).strftime("%Y-%m-%d")
        except ValueError:
            pass
    return date_str

ALL_RELATIONAL_TABLES: list[str] = [
    # 5 Business Entities
    "students",
    "faculty_directory",
    "seating_arrangements",
    "exam_schedules",
    "class_routines",
    # 5 Memory & Cache Entities
    "chat_sessions",
    "chat_messages",
    "document_catalog",
    "document_parent_chunks",
    "qa_semantic_cache",
    # 1 Daily Quota Table
    "student_daily_quotas",
    # 4 Operational Telemetry Logs
    "query_performance_logs",
    "retrieval_diagnostics_log",
    "unanswered_queries_log",
    "system_error_logs",
]

SCHEMA_DDL = """
-- 1. Student Profiles & Academic State
CREATE TABLE IF NOT EXISTS students (
    student_id VARCHAR(50) PRIMARY KEY,     -- e.g. "23CS045"
    full_name VARCHAR(150) NOT NULL,
    email VARCHAR(150) UNIQUE NOT NULL,
    department VARCHAR(50) NOT NULL,        -- "CSE", "ECE", "MECH"
    current_semester INTEGER NOT NULL,      -- 1 to 8
    academic_year VARCHAR(20) NOT NULL,     -- "2026-2027"
    college_id VARCHAR(50) DEFAULT 'MAIN_CAMPUS',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- 2. Faculty Directory
CREATE TABLE IF NOT EXISTS faculty_directory (
    faculty_id VARCHAR(50) PRIMARY KEY,
    full_name VARCHAR(150) NOT NULL,
    department VARCHAR(50) NOT NULL,
    designation VARCHAR(100) NOT NULL,
    cabin_number VARCHAR(50) NOT NULL,      -- "Block A, Cabin 304"
    official_email VARCHAR(150) NOT NULL,
    consultation_hours TEXT,                -- "Tue & Thu: 2:00 PM - 4:00 PM"
    is_active BOOLEAN DEFAULT 1
);

-- 3. Seating Arrangements
CREATE TABLE IF NOT EXISTS seating_arrangements (
    allocation_id INTEGER PRIMARY KEY AUTOINCREMENT,
    exam_name VARCHAR(150) NOT NULL,        -- "Mid-Semester Examinations Oct 2026"
    course_code VARCHAR(20) NOT NULL,       -- "CS501"
    exam_date DATE NOT NULL,
    student_id VARCHAR(50) NOT NULL REFERENCES students(student_id),
    block_name VARCHAR(50) NOT NULL,        -- "Block B"
    hall_room_number VARCHAR(50) NOT NULL,  -- "Hall 204"
    desk_id VARCHAR(20) NOT NULL,           -- "B-12"
    reporting_time TIME NOT NULL
);

-- 4. Exam Schedules
CREATE TABLE IF NOT EXISTS exam_schedules (
    schedule_id INTEGER PRIMARY KEY AUTOINCREMENT,
    academic_cycle VARCHAR(50) NOT NULL,
    department VARCHAR(50) NOT NULL,
    semester INTEGER NOT NULL,
    course_code VARCHAR(20) NOT NULL,
    course_title VARCHAR(150) NOT NULL,
    exam_date DATE NOT NULL,
    session_timing VARCHAR(50) NOT NULL,    -- "09:30 AM - 12:30 PM"
    is_corrigendum BOOLEAN DEFAULT 0,
    supersedes_schedule_id INTEGER
);

-- 5. Class Routines & Timetables
CREATE TABLE IF NOT EXISTS class_routines (
    routine_id INTEGER PRIMARY KEY AUTOINCREMENT,
    department VARCHAR(50) NOT NULL,
    semester INTEGER NOT NULL,
    section VARCHAR(10) NOT NULL,
    day_of_week VARCHAR(15) NOT NULL,       -- "Monday", "Tuesday"
    period_slot VARCHAR(50) NOT NULL,       -- "09:00 AM - 10:00 AM"
    course_code VARCHAR(20) NOT NULL,
    faculty_id VARCHAR(50) REFERENCES faculty_directory(faculty_id),
    room_number VARCHAR(50) NOT NULL
);

-- 6. Conversational Sessions
CREATE TABLE IF NOT EXISTS chat_sessions (
    session_id VARCHAR(100) PRIMARY KEY,
    student_id VARCHAR(50) NOT NULL REFERENCES students(student_id),
    session_title VARCHAR(200),
    rolling_summary TEXT,
    active_entities_json TEXT,              -- Pinned entities {"course": "CS501"}
    turn_count INTEGER DEFAULT 0,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- 7. Conversational Messages & Full Traces
CREATE TABLE IF NOT EXISTS chat_messages (
    message_id VARCHAR(100) PRIMARY KEY,
    session_id VARCHAR(100) NOT NULL REFERENCES chat_sessions(session_id),
    sender VARCHAR(20) NOT NULL,            -- "user" or "assistant"
    message_text TEXT NOT NULL,
    citations_json TEXT,                    -- Array of cited Drive URLs
    agent_trace_json TEXT,                  -- Complete serialized decisions/scores
    feedback_rating INTEGER,                -- 1 (Thumbs Up), -1 (Thumbs Down)
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- 8. Document Catalog
CREATE TABLE IF NOT EXISTS document_catalog (
    document_id VARCHAR(100) PRIMARY KEY,
    filename VARCHAR(255) NOT NULL,
    category VARCHAR(50) NOT NULL,          -- "policies", "circulars", "syllabi"
    department VARCHAR(50) DEFAULT 'ALL',
    file_hash VARCHAR(64) NOT NULL,         -- SHA-256 for deduplication
    drive_view_url TEXT NOT NULL,           -- Clickable Google Drive preview
    doc_version INTEGER DEFAULT 1,
    academic_scheme VARCHAR(50) DEFAULT '2026_SCHEME',
    is_corrigendum BOOLEAN DEFAULT 0,
    supersedes_doc_id VARCHAR(100),
    is_latest_corrigendum BOOLEAN DEFAULT 1,
    effective_date DATE,
    valid_until DATE,                       -- Content-aware TTL
    is_active BOOLEAN DEFAULT 1,
    uploaded_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- 9. Parent Document Chunks
CREATE TABLE IF NOT EXISTS document_parent_chunks (
    parent_id VARCHAR(100) PRIMARY KEY,
    document_id VARCHAR(100) NOT NULL REFERENCES document_catalog(document_id) ON DELETE CASCADE,
    page_number INTEGER,
    section_title VARCHAR(255),
    full_text TEXT NOT NULL,                -- 1,200 to 1,500 characters
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- 10. Semantic Q&A Cache
CREATE TABLE IF NOT EXISTS qa_semantic_cache (
    cache_id VARCHAR(100) PRIMARY KEY,
    canonical_question TEXT NOT NULL,
    answer_markdown TEXT NOT NULL,          -- Templated with {student_name}
    sources_json TEXT,                      -- JSON array of {"doc_id": "...", "title": "..."}
    hit_count INTEGER DEFAULT 0,
    expires_at TIMESTAMP,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- 11. Dedicated Daily Student Quota Persistence
CREATE TABLE IF NOT EXISTS student_daily_quotas (
    student_id VARCHAR(50) NOT NULL REFERENCES students(student_id),
    quota_date DATE NOT NULL,               -- 'YYYY-MM-DD' (IST)
    query_count INTEGER DEFAULT 1,
    last_query_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (student_id, quota_date)
);

-- 12. Query Performance Logs
CREATE TABLE IF NOT EXISTS query_performance_logs (
    log_id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id VARCHAR(100) NOT NULL,
    call1_gateway_ms INTEGER,
    retrieval_ms INTEGER,
    call2_generation_ms INTEGER,
    total_latency_ms INTEGER,
    tokens_input INTEGER,
    tokens_output INTEGER,
    cache_hit BOOLEAN DEFAULT 0,
    timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- 13. Retrieval Diagnostics Log
CREATE TABLE IF NOT EXISTS retrieval_diagnostics_log (
    diag_id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id VARCHAR(100) NOT NULL,
    search_query TEXT NOT NULL,
    candidate_chunks_json TEXT,             -- Chunk IDs, dense sim, BM25 scores
    fused_rrf_ranks_json TEXT,
    top_chosen_parents TEXT,
    grader_tier VARCHAR(20),                -- "TIER_1_PASS", "TIER_2_LLM", "TIER_3_FAIL"
    crag_retry_count INTEGER DEFAULT 0,
    timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- 14. Unanswered Knowledge-Gap Log
CREATE TABLE IF NOT EXISTS unanswered_queries_log (
    gap_id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id VARCHAR(100) NOT NULL,
    student_id VARCHAR(50),
    department VARCHAR(50),
    raw_query TEXT NOT NULL,
    failure_reason VARCHAR(100),            -- "LOW_SIMILARITY", "EMPTY_TABLE"
    timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- 15. System Error Logs
CREATE TABLE IF NOT EXISTS system_error_logs (
    error_id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id VARCHAR(100),
    tool_name VARCHAR(100),
    input_args_json TEXT,
    error_type VARCHAR(100),                -- "INVALID_SCHEMA", "TIMEOUT", "LOCK"
    exception_trace TEXT,
    recovery_action_taken VARCHAR(100),
    timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- Reviewed schedule publications and restorable prior versions
CREATE TABLE IF NOT EXISTS schedule_versions (
    version_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    department TEXT NOT NULL,
    semester INTEGER NOT NULL,
    audience TEXT NOT NULL,
    filename TEXT NOT NULL,
    rows_json TEXT NOT NULL,
    created_by TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('draft', 'published', 'superseded')),
    parent_version TEXT REFERENCES schedule_versions(version_id),
    document_id TEXT,
    published_by TEXT,
    published_at TIMESTAMP
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_active_schedule
ON schedule_versions(kind, department, semester, audience COLLATE NOCASE) WHERE state = 'published';

CREATE TABLE IF NOT EXISTS pilot_accounts (
    username TEXT PRIMARY KEY COLLATE NOCASE,
    role TEXT NOT NULL CHECK (role IN ('student', 'admin')),
    name TEXT NOT NULL,
    password_hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS pilot_sessions (
    token_hash TEXT PRIMARY KEY,
    username TEXT NOT NULL REFERENCES pilot_accounts(username) ON DELETE CASCADE,
    expires_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_pilot_session_username ON pilot_sessions(username);
CREATE TABLE IF NOT EXISTS pilot_login_limits (
    subject TEXT PRIMARY KEY,
    expires_at INTEGER NOT NULL,
    attempts INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS pilot_audit (
    event_id INTEGER PRIMARY KEY,
    action TEXT NOT NULL,
    actor_id TEXT,
    target_id TEXT,
    outcome TEXT NOT NULL,
    details_json TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);
CREATE TABLE IF NOT EXISTS pilot_exchanges (
    exchange_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES chat_sessions(session_id),
    user_message TEXT NOT NULL,
    answer_markdown TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'incomplete' CHECK (status IN ('complete', 'incomplete')),
    sources_json TEXT NOT NULL DEFAULT '[]',
    verified_results_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);
CREATE INDEX IF NOT EXISTS idx_pilot_exchange_session ON pilot_exchanges(session_id);
CREATE TABLE IF NOT EXISTS pilot_seed_steps (step TEXT PRIMARY KEY);

-- Performance Indexes
CREATE INDEX IF NOT EXISTS idx_seating_student ON seating_arrangements(student_id);
CREATE INDEX IF NOT EXISTS idx_seating_date ON seating_arrangements(exam_date);
CREATE INDEX IF NOT EXISTS idx_routines_dept_sem ON class_routines(department, semester, day_of_week);
CREATE INDEX IF NOT EXISTS idx_schedules_dept_sem ON exam_schedules(department, semester, exam_date);
CREATE INDEX IF NOT EXISTS idx_chat_messages_session ON chat_messages(session_id);
CREATE INDEX IF NOT EXISTS idx_parent_chunks_doc ON document_parent_chunks(document_id);
CREATE INDEX IF NOT EXISTS idx_student_quotas_lookup ON student_daily_quotas(student_id, quota_date);
"""


class DatabaseManager:
    """Manages SQLite database lifecycle, schema initialization, and transactional operations."""

    def __init__(self, db_path: Optional[str | Path] = None, enable_foreign_keys: bool = True) -> None:
        if db_path is None:
            self.db_path = str(DEFAULT_SQLITE_DB_PATH)
        elif str(db_path) == ":memory:":
            self.db_path = ":memory:"
        else:
            p = Path(db_path)
            self.db_path = str(p if p.is_absolute() else (PROJECT_ROOT / p))
        self.enable_foreign_keys = enable_foreign_keys

        # Ensure directory exists
        if self.db_path != ":memory:":
            db_dir = os.path.dirname(self.db_path)
            if db_dir:
                os.makedirs(db_dir, exist_ok=True)

        self.init_db()

    @contextmanager
    def get_connection(self) -> Generator[sqlite3.Connection, None, None]:
        """Context manager that provides a read-write SQLite connection, auto-commits, and ensures closing."""
        conn = sqlite3.connect(self.db_path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 10000;")
        if self.db_path != ":memory:":
            conn.execute("PRAGMA journal_mode = WAL;")
            conn.execute("PRAGMA synchronous = NORMAL;")
        if self.enable_foreign_keys:
            conn.execute("PRAGMA foreign_keys = ON;")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def init_db(self) -> None:
        """Initializes all 15 relational tables and indexes, enabling WAL mode for concurrency."""
        with self.get_connection() as conn:
            conn.execute("PRAGMA journal_mode = WAL;")
            conn.execute("PRAGMA synchronous = NORMAL;")
            conn.executescript(SCHEMA_DDL)
            conn.execute("BEGIN IMMEDIATE")
            for table, column, definition in (
                ("students", "section", "TEXT"),
                ("faculty_directory", "subjects_taught", "TEXT"),
                ("class_routines", "course_title", "TEXT"),
                ("class_routines", "faculty_name", "TEXT"),
                ("exam_schedules", "max_marks", "INTEGER"),
                ("exam_schedules", "status", "TEXT"),
                ("seating_arrangements", "course_title", "TEXT"),
                ("seating_arrangements", "status", "TEXT"),
                ("chat_sessions", "summarized_through", "INTEGER NOT NULL DEFAULT 0"),
                ("chat_sessions", "removed_at", "TEXT"),
                ("document_catalog", "section", "TEXT"),
                ("document_catalog", "semester", "INTEGER"),
                ("document_catalog", "reference_number", "TEXT"),
                ("qa_semantic_cache", "scope", "TEXT"),
                ("student_daily_quotas", "limit_override", "INTEGER"),
            ):
                columns = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
                if column not in columns:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
            conn.execute(
                "UPDATE document_catalog SET semester = (SELECT semester FROM schedule_versions "
                "WHERE schedule_versions.document_id = document_catalog.document_id) WHERE semester IS NULL "
                "AND document_id IN (SELECT document_id FROM schedule_versions WHERE document_id IS NOT NULL)"
            )

    # -------------------------------------------------------------------------
    # Atomic Quota Operations
    # -------------------------------------------------------------------------
    def increment_and_get_daily_quota(
        self,
        student_id: str,
        quota_date: Optional[str] = None,
        max_limit: Optional[int] = 11,
    ) -> int:
        """Atomically increments and returns today's query count for the given student (O(1)).

        Uses SQLite UPSERT with RETURNING query_count.
        If quota_date is None, defaults to current IST date (YYYY-MM-DD).
        If max_limit is provided, enforces a hard SQL-level ceiling via CASE WHEN query_count < max_limit
        to prevent counter drift beyond the threshold under abuse.
        Normalizes student_id to uppercase to prevent case-sensitivity bypasses.
        """
        student_id = student_id.strip().upper()
        target_date = quota_date.strip() if quota_date else get_current_ist_date()

        with self.get_connection() as conn:
            # Ensure student exists in students table to satisfy foreign key constraint
            conn.execute(
                """
                INSERT OR IGNORE INTO students (student_id, full_name, email, department, current_semester, academic_year)
                VALUES (?, ?, ?, 'CSE', 1, '2026-2027')
                """,
                (student_id, f"Student {student_id}", f"{student_id.lower()}@college.edu"),
            )

            if max_limit is not None:
                cur = conn.execute(
                    """
                    INSERT INTO student_daily_quotas (student_id, quota_date, query_count, last_query_at)
                    VALUES (?, ?, 1, CURRENT_TIMESTAMP)
                    ON CONFLICT(student_id, quota_date)
                    DO UPDATE SET
                        query_count = CASE
                            WHEN query_count < ? THEN query_count + 1
                            ELSE query_count
                        END,
                        last_query_at = CURRENT_TIMESTAMP
                    RETURNING query_count;
                    """,
                    (student_id, target_date, max_limit),
                )
            else:
                cur = conn.execute(
                    """
                    INSERT INTO student_daily_quotas (student_id, quota_date, query_count, last_query_at)
                    VALUES (?, ?, 1, CURRENT_TIMESTAMP)
                    ON CONFLICT(student_id, quota_date)
                    DO UPDATE SET query_count = query_count + 1, last_query_at = CURRENT_TIMESTAMP
                    RETURNING query_count;
                    """,
                    (student_id, target_date),
                )
            row = cur.fetchone()
            return int(row[0]) if row else 1

    def get_quota_limit(self, student_id, quota_date, default):
        with self.get_connection() as conn:
            row = conn.execute(
                "SELECT limit_override FROM student_daily_quotas WHERE student_id = ? AND quota_date = ?",
                (student_id.strip().upper(), quota_date),
            ).fetchone()
        return row["limit_override"] if row and row["limit_override"] is not None else default

    def claim_daily_query(self, student_id, quota_date, default):
        """Reserve a query using the day's override and usage in one transaction."""
        student_id = student_id.strip().upper()
        with self.get_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "INSERT OR IGNORE INTO students (student_id, full_name, email, department, current_semester, academic_year) "
                "VALUES (?, ?, ?, 'CSE', 1, '2026-2027')",
                (student_id, f"Student {student_id}", f"{student_id.lower()}@college.edu"),
            )
            row = conn.execute(
                "SELECT query_count, limit_override FROM student_daily_quotas WHERE student_id=? AND quota_date=?",
                (student_id, quota_date),
            ).fetchone()
            maximum = row["limit_override"] if row and row["limit_override"] is not None else default
            previous = row["query_count"] if row else 0
            count = previous + 1 if previous <= maximum else previous
            conn.execute(
                "INSERT INTO student_daily_quotas (student_id, quota_date, query_count) VALUES (?, ?, ?) "
                "ON CONFLICT(student_id, quota_date) DO UPDATE SET query_count=excluded.query_count, last_query_at=CURRENT_TIMESTAMP",
                (student_id, quota_date, count),
            )
        return count, maximum

    def get_daily_quota(self, student_id: str, quota_date: Optional[str] = None) -> int:
        """Returns the current query count for the student on the specified date (default: today IST)."""
        student_id = student_id.strip().upper()
        target_date = quota_date.strip() if quota_date else get_current_ist_date()

        with self.get_connection() as conn:
            cur = conn.execute(
                "SELECT query_count FROM student_daily_quotas WHERE student_id = ? AND quota_date = ?",
                (student_id, target_date),
            )
            row = cur.fetchone()
            return int(row[0]) if row else 0

    def reset_daily_quota(self, student_id: str, quota_date: Optional[str] = None) -> None:
        """Resets or clears daily quota for a student (primarily for testing and simulation)."""
        student_id = student_id.strip().upper()
        target_date = quota_date.strip() if quota_date else get_current_ist_date()

        with self.get_connection() as conn:
            conn.execute(
                "DELETE FROM student_daily_quotas WHERE student_id = ? AND quota_date = ?",
                (student_id, target_date),
            )

    # -------------------------------------------------------------------------
    # Student Record Helpers
    # -------------------------------------------------------------------------
    def insert_student(
        self,
        student_id: str,
        full_name: str,
        email: str,
        department: str,
        current_semester: int,
        academic_year: str = "2026-2027",
        college_id: str = "MAIN_CAMPUS",
        section: Optional[str] = None,
    ) -> None:
        """Inserts or updates a student profile."""
        student_id = student_id.strip().upper()
        with self.get_connection() as conn:
            conn.execute(
                """
                INSERT INTO students (student_id, full_name, email, department, current_semester, academic_year, college_id, section)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(student_id) DO UPDATE SET
                    full_name=excluded.full_name,
                    email=excluded.email,
                    department=excluded.department,
                    current_semester=excluded.current_semester,
                    academic_year=excluded.academic_year,
                    college_id=excluded.college_id,
                    section=COALESCE(excluded.section, students.section)
                """,
                (student_id, full_name, email, department, current_semester, academic_year, college_id, section),
            )

    def get_student(self, student_id: str) -> Optional[Dict[str, Any]]:
        """Retrieves a single student profile by ID."""
        student_id = student_id.strip().upper()
        with self.get_connection() as conn:
            cur = conn.execute("SELECT * FROM students WHERE student_id = ?", (student_id,))
            row = cur.fetchone()
            return dict(row) if row else None

    def get_all_students(self, limit: int = 100) -> List[Dict[str, Any]]:
        """Retrieves student records up to limit."""
        with self.get_connection() as conn:
            cur = conn.execute("SELECT * FROM students ORDER BY student_id ASC LIMIT ?", (limit,))
            return [dict(r) for r in cur.fetchall()]

    # -------------------------------------------------------------------------
    # Faculty Directory Helpers
    # -------------------------------------------------------------------------
    def insert_faculty(
        self,
        faculty_id: str,
        full_name: str,
        department: str,
        designation: str,
        cabin_number: str,
        official_email: str,
        consultation_hours: str = "",
        is_active: bool = True,
    ) -> None:
        """Inserts or updates a faculty directory entry."""
        with self.get_connection() as conn:
            conn.execute(
                """
                INSERT INTO faculty_directory (
                    faculty_id, full_name, department, designation, cabin_number, official_email, consultation_hours, is_active
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(faculty_id) DO UPDATE SET
                    full_name=excluded.full_name,
                    department=excluded.department,
                    designation=excluded.designation,
                    cabin_number=excluded.cabin_number,
                    official_email=excluded.official_email,
                    consultation_hours=excluded.consultation_hours,
                    is_active=excluded.is_active
                """,
                (faculty_id, full_name, department, designation, cabin_number, official_email, consultation_hours, 1 if is_active else 0),
            )

    def get_faculty(self, faculty_id: str) -> Optional[Dict[str, Any]]:
        """Retrieves a single faculty record by ID."""
        with self.get_connection() as conn:
            cur = conn.execute("SELECT * FROM faculty_directory WHERE faculty_id = ?", (faculty_id,))
            row = cur.fetchone()
            return dict(row) if row else None

    def search_faculty(
        self,
        department: Optional[str] = None,
        name_query: Optional[str] = None,
        limit: int = 20,
    ) -> List[Dict[str, Any]]:
        """Searches faculty directory by department or partial name."""
        with self.get_connection() as conn:
            clauses = ["is_active = 1"]
            params: list[Any] = []
            if department:
                clauses.append("department = ?")
                params.append(department)
            if name_query:
                clauses.append("full_name LIKE ?")
                params.append(f"%{name_query}%")

            where_sql = f"WHERE {' AND '.join(clauses)}"
            params.append(limit)
            cur = conn.execute(f"SELECT * FROM faculty_directory {where_sql} LIMIT ?", params)
            return [dict(r) for r in cur.fetchall()]

    # -------------------------------------------------------------------------
    # Seating Arrangement Helpers
    # -------------------------------------------------------------------------
    def insert_seating(
        self,
        exam_name: str,
        course_code: str,
        exam_date: str,
        student_id: str,
        block_name: str,
        hall_room_number: str,
        desk_id: str,
        reporting_time: str = "09:00 AM",
    ) -> int:
        """Inserts a seating arrangement record and returns the allocated ID."""
        student_id = student_id.strip().upper()
        iso_date = parse_to_iso_date(exam_date)
        with self.get_connection() as conn:
            cur = conn.execute(
                """
                INSERT INTO seating_arrangements (
                    exam_name, course_code, exam_date, student_id, block_name, hall_room_number, desk_id, reporting_time
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (exam_name, course_code, iso_date, student_id, block_name, hall_room_number, desk_id, reporting_time),
            )
            return cur.lastrowid

    def get_seating_by_student(self, student_id: str, exam_date: Optional[str] = None) -> List[Dict[str, Any]]:
        """Retrieves seating arrangements for a given student."""
        student_id = student_id.strip().upper()
        with self.get_connection() as conn:
            if exam_date:
                iso_date = parse_to_iso_date(exam_date)
                cur = conn.execute(
                    "SELECT * FROM seating_arrangements WHERE student_id = ? AND exam_date = ? ORDER BY exam_date ASC",
                    (student_id, iso_date),
                )
            else:
                cur = conn.execute(
                    "SELECT * FROM seating_arrangements WHERE student_id = ? ORDER BY exam_date ASC",
                    (student_id,),
                )
            return [dict(r) for r in cur.fetchall()]

    # -------------------------------------------------------------------------
    # Schedules & Routine Helpers
    # -------------------------------------------------------------------------
    def insert_exam_schedule(
        self,
        academic_cycle: str,
        department: str,
        semester: int,
        course_code: str,
        course_title: str,
        exam_date: str,
        session_timing: str,
        is_corrigendum: bool = False,
        supersedes_schedule_id: Optional[int] = None,
    ) -> int:
        """Inserts an exam schedule record."""
        iso_date = parse_to_iso_date(exam_date)
        with self.get_connection() as conn:
            cur = conn.execute(
                """
                INSERT INTO exam_schedules (
                    academic_cycle, department, semester, course_code, course_title, exam_date, session_timing, is_corrigendum, supersedes_schedule_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    academic_cycle,
                    department,
                    semester,
                    course_code,
                    course_title,
                    iso_date,
                    session_timing,
                    1 if is_corrigendum else 0,
                    supersedes_schedule_id,
                ),
            )
            return cur.lastrowid

    def get_exam_schedules(
        self,
        department: Optional[str] = None,
        semester: Optional[int] = None,
        course_code: Optional[str] = None,
        limit: int = 20,
        *,
        from_date: Optional[str] = None,
        through_date: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Retrieves exam schedules with optional filtering."""
        with self.get_connection() as conn:
            clauses = []
            params: list[Any] = []
            if department:
                clauses.append("department = ?")
                params.append(department)
            if semester is not None:
                clauses.append("semester = ?")
                params.append(semester)
            if course_code:
                clauses.append("course_code = ?")
                params.append(course_code)

            if from_date is not None:
                clauses.append("exam_date >= ?")
                params.append(from_date)
            if through_date is not None:
                clauses.append("exam_date <= ?")
                params.append(through_date)
            where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            params.append(limit)
            cur = conn.execute(f"SELECT * FROM exam_schedules {where_sql} ORDER BY exam_date ASC LIMIT ?", params)
            return [dict(r) for r in cur.fetchall()]

    def insert_class_routine(
        self,
        department: str,
        semester: int,
        section: str,
        day_of_week: str,
        period_slot: str,
        course_code: str,
        room_number: str,
        faculty_id: Optional[str] = None,
    ) -> int:
        """Inserts a class routine slot."""
        with self.get_connection() as conn:
            cur = conn.execute(
                """
                INSERT INTO class_routines (
                    department, semester, section, day_of_week, period_slot, course_code, faculty_id, room_number
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (department, semester, section, day_of_week, period_slot, course_code, faculty_id, room_number),
            )
            return cur.lastrowid

    def get_class_routines(
        self,
        department: Optional[str] = None,
        semester: Optional[int] = None,
        day_of_week: Optional[str] = None,
        limit: int = 20,
        section: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Retrieves class routines with optional filtering."""
        with self.get_connection() as conn:
            clauses = []
            params: list[Any] = []
            if department:
                clauses.append("department = ?")
                params.append(department)
            if semester is not None:
                clauses.append("semester = ?")
                params.append(semester)
            if section is not None:
                clauses.append("(section = ? COLLATE NOCASE OR section = 'ALL' COLLATE NOCASE)")
                params.append(section)
            if day_of_week:
                clauses.append("day_of_week = ?")
                params.append(day_of_week)

            where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            params.append(limit)
            cur = conn.execute(f"SELECT * FROM class_routines {where_sql} ORDER BY period_slot ASC LIMIT ?", params)
            return [dict(r) for r in cur.fetchall()]

    # -------------------------------------------------------------------------
    # Document Catalog & Lineage Tracking (Table 8 & Table 9)
    # -------------------------------------------------------------------------
    def register_document(
        self,
        document_id: str,
        filename: str,
        category: str,
        file_hash: str,
        drive_view_url: str = "",
        department: str = "ALL",
        doc_version: int = 1,
        academic_scheme: str = "2026_SCHEME",
        is_corrigendum: bool = False,
        supersedes_doc_id: Optional[str] = None,
        is_latest_corrigendum: bool = True,
        effective_date: Optional[str] = None,
        valid_until: Optional[str] = None,
        section: Optional[str] = None,
        is_active: bool = True,
    ) -> str:
        """Registers a document in document_catalog, maintaining multi-version and corrigendum lineage."""
        with self.get_connection() as conn:
            # If this is a corrigendum or revision superseding an earlier document,
            # flip earlier documents in the lineage chain to is_latest_corrigendum = 0
            if supersedes_doc_id and is_active:
                conn.execute(
                    """
                    UPDATE document_catalog
                    SET is_latest_corrigendum = 0
                    WHERE document_id = ? OR supersedes_doc_id = ?
                    """,
                    (supersedes_doc_id, supersedes_doc_id),
                )

            conn.execute(
                """
                INSERT INTO document_catalog (
                    document_id, filename, category, department, file_hash, drive_view_url,
                    doc_version, academic_scheme, is_corrigendum, supersedes_doc_id,
                    is_latest_corrigendum, effective_date, valid_until, is_active, section
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(document_id) DO UPDATE SET
                    filename = excluded.filename,
                    category = excluded.category,
                    department = excluded.department,
                    file_hash = excluded.file_hash,
                    drive_view_url = excluded.drive_view_url,
                    doc_version = excluded.doc_version,
                    academic_scheme = excluded.academic_scheme,
                    is_corrigendum = excluded.is_corrigendum,
                    supersedes_doc_id = excluded.supersedes_doc_id,
                    is_latest_corrigendum = excluded.is_latest_corrigendum,
                    effective_date = excluded.effective_date,
                    valid_until = excluded.valid_until,
                    is_active = excluded.is_active,
                    section = excluded.section
                """,
                (
                    document_id,
                    filename,
                    category,
                    department,
                    file_hash,
                    drive_view_url or f"https://drive.google.com/file/d/{document_id}/view",
                    doc_version,
                    academic_scheme,
                    1 if is_corrigendum else 0,
                    supersedes_doc_id,
                    1 if is_latest_corrigendum else 0,
                    parse_to_iso_date(effective_date) if effective_date else None,
                    parse_to_iso_date(valid_until) if valid_until else None,
                    int(is_active),
                    section,
                ),
            )
            return document_id

    def get_document(self, document_id: str) -> Optional[Dict[str, Any]]:
        """Retrieves document metadata by document_id."""
        with self.get_connection() as conn:
            cur = conn.execute("SELECT * FROM document_catalog WHERE document_id = ?", (document_id,))
            row = cur.fetchone()
            return dict(row) if row else None

    def get_document_by_hash(self, file_hash: str) -> Optional[Dict[str, Any]]:
        """Finds active document matching SHA-256 hash for deduplication."""
        with self.get_connection() as conn:
            cur = conn.execute("SELECT * FROM document_catalog WHERE file_hash = ? AND is_active = 1", (file_hash,))
            row = cur.fetchone()
            return dict(row) if row else None

    def get_all_documents(self, category: Optional[str] = None, limit: int = 100) -> List[Dict[str, Any]]:
        """Lists registered documents with optional category filtering."""
        with self.get_connection() as conn:
            if category:
                cur = conn.execute(
                    "SELECT * FROM document_catalog WHERE category = ? ORDER BY uploaded_at DESC LIMIT ?",
                    (category, limit),
                )
            else:
                cur = conn.execute(
                    "SELECT * FROM document_catalog ORDER BY uploaded_at DESC LIMIT ?",
                    (limit,),
                )
            return [dict(r) for r in cur.fetchall()]

    def delete_document(self, document_id: str) -> bool:
        """Deletes a document from catalog. Cascades automatically to document_parent_chunks."""
        with self.get_connection() as conn:
            # Cascading cache invalidation for qa_semantic_cache
            conn.execute(
                "DELETE FROM qa_semantic_cache WHERE sources_json LIKE ?",
                (f'%"{document_id}"%',),
            )
            cur = conn.execute("DELETE FROM document_catalog WHERE document_id = ?", (document_id,))
            return cur.rowcount > 0

    # -------------------------------------------------------------------------
    # Semantic Q&A Cache (Table 10)
    # -------------------------------------------------------------------------
    def get_qa_cache(self, canonical_question: str, scope: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """Retrieves cached answer if not expired, incrementing hit_count."""
        with self.get_connection() as conn:
            cur = conn.execute(
                """
                SELECT cache_id, canonical_question, answer_markdown, sources_json, hit_count, expires_at
                FROM qa_semantic_cache
                WHERE canonical_question = ? AND scope IS ? AND (expires_at IS NULL OR expires_at > CURRENT_TIMESTAMP)
                """,
                (canonical_question, scope),
            )
            row = cur.fetchone()
            if row:
                conn.execute(
                    "UPDATE qa_semantic_cache SET hit_count = hit_count + 1 WHERE cache_id = ?",
                    (row["cache_id"],),
                )
                return dict(row)
            return None

    def set_qa_cache(
        self,
        cache_id: str,
        canonical_question: str,
        answer_markdown: str,
        sources_json: str = "[]",
        expires_at: Optional[str] = None,
        scope: Optional[str] = None,
    ) -> str:
        """Atomically update one question/scope entry, retaining its ID and reuse count."""
        with self.get_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if scope is not None:
                doc_ids = {source["doc_id"] for source in json.loads(sources_json)}
                if not doc_ids or any(not conn.execute(
                    "SELECT 1 FROM document_catalog WHERE document_id = ? AND is_active = 1", (doc_id,),
                ).fetchone() for doc_id in doc_ids):
                    return cache_id
            existing = conn.execute(
                "SELECT cache_id FROM qa_semantic_cache WHERE canonical_question=? AND scope IS ? ORDER BY rowid DESC LIMIT 1",
                (canonical_question, scope),
            ).fetchone()
            if existing:
                cache_id = existing["cache_id"]
            conn.execute(
                """
                INSERT INTO qa_semantic_cache (
                    cache_id, canonical_question, answer_markdown, sources_json, hit_count, expires_at, scope
                ) VALUES (?, ?, ?, ?, 0, ?, ?)
                ON CONFLICT(cache_id) DO UPDATE SET canonical_question=excluded.canonical_question,
                    answer_markdown=excluded.answer_markdown, sources_json=excluded.sources_json,
                    expires_at=excluded.expires_at, scope=excluded.scope
                """,
                (cache_id, canonical_question, answer_markdown, sources_json, expires_at, scope),
            )
            return cache_id

    def invalidate_qa_cache_by_source(self, document_id: str) -> int:
        """Purges cached entries referencing a specific document ID (Architecture Invariant 8)."""
        with self.get_connection() as conn:
            cur = conn.execute(
                "DELETE FROM qa_semantic_cache WHERE sources_json LIKE ?",
                (f'%"{document_id}"%',),
            )
            return cur.rowcount

    # -------------------------------------------------------------------------
    # Generic Table Metadata & Inspection
    # -------------------------------------------------------------------------
    def get_all_tables(self) -> List[str]:
        """Returns the list of user tables existing in the database."""
        with self.get_connection() as conn:
            cur = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name ASC")
            return [r[0] for r in cur.fetchall()]

    def get_table_count(self, table_name: str) -> int:
        """Returns the total number of rows in the table."""
        if table_name not in ALL_RELATIONAL_TABLES:
            raise ValueError(f"Unknown or unauthorized table: {table_name}")
        with self.get_connection() as conn:
            cur = conn.execute(f"SELECT COUNT(*) FROM {table_name}")
            return int(cur.fetchone()[0])

    def get_table_rows(self, table_name: str, limit: int = 50, offset: int = 0) -> List[Dict[str, Any]]:
        """Returns rows from a specific table for inspection."""
        if table_name not in ALL_RELATIONAL_TABLES:
            raise ValueError(f"Unknown or unauthorized table: {table_name}")
        with self.get_connection() as conn:
            cur = conn.execute(f"SELECT * FROM {table_name} LIMIT ? OFFSET ?", (limit, offset))
            return [dict(r) for r in cur.fetchall()]

    def get_table_columns(self, table_name: str) -> List[str]:
        """Returns column names for a specific table."""
        if table_name not in ALL_RELATIONAL_TABLES:
            raise ValueError(f"Unknown or unauthorized table: {table_name}")
        with self.get_connection() as conn:
            cur = conn.execute(f"PRAGMA table_info({table_name})")
            return [r["name"] for r in cur.fetchall()]

    # -------------------------------------------------------------------------
    # Test Data Seeder
    # -------------------------------------------------------------------------
    def seed_sample_data(self, sample_docs_dir: str = "data/SRKR_complete_dataset", *, pilot=False, transaction=None) -> Dict[str, int]:
        """Seeds test data into the database idempotently and efficiently.

        Attempts to load from CSVs in data/SRKR_complete_dataset/ first;
        falls back to programmatic dummy records if files are missing.
        Ensures tables with AUTOINCREMENT keys (seating, schedules, routines)
        are reset cleanly before re-seeding to prevent duplicate accumulation.
        Returns a dictionary of row counts inserted per table.
        """
        counts: dict[str, int] = {}
        sample_path = Path(sample_docs_dir)

        with (self.get_connection() if transaction is None else nullcontext(transaction)) as conn:
            # 1. Students
            students_csv = sample_path / "01_directories" / "students.csv"
            inserted_students = 0
            if students_csv.exists():
                with open(students_csv, mode="r", encoding="utf-8-sig") as f:
                    reader = csv.DictReader(f)
                    for row in reader:
                        conn.execute(
                            """
                            INSERT INTO students (student_id, full_name, email, department, current_semester, academic_year, college_id)
                            VALUES (?, ?, ?, ?, ?, ?, ?)
                            ON CONFLICT(student_id) DO UPDATE SET
                                full_name=excluded.full_name,
                                email=excluded.email,
                                department=excluded.department,
                                current_semester=excluded.current_semester,
                                academic_year=excluded.academic_year,
                                college_id=excluded.college_id
                            """,
                            (
                                row["Roll_Number"].strip().upper(),
                                row["Full_Name"].strip(),
                                row["Email"].strip(),
                                row.get("Department", "CSE").strip(),
                                int(row.get("Semester", 5)),
                                row.get("Academic_Year", "2026-2027").strip(),
                                "B9",
                            ),
                        )
                        if pilot:
                            conn.execute("UPDATE students SET section = ? WHERE student_id = ?",
                                         (row["Section"].strip().upper(), row["Roll_Number"].strip().upper()))
                        inserted_students += 1
            else:
                for i in range(1, 11):
                    roll = f"26CS{i:03d}"
                    conn.execute(
                        """
                        INSERT INTO students (student_id, full_name, email, department, current_semester, academic_year, college_id)
                        VALUES (?, ?, ?, 'CSE', 5, '2026-2027', 'MAIN_CAMPUS')
                        ON CONFLICT(student_id) DO UPDATE SET full_name=excluded.full_name
                        """,
                        (roll, f"Sample Student {i}", f"{roll.lower()}@student.college.edu"),
                    )
                    inserted_students += 1
            counts["students"] = inserted_students

            # 2. Faculty Directory
            faculty_csv = sample_path / "01_directories" / "faculty.csv"
            inserted_faculty = 0
            if faculty_csv.exists():
                with open(faculty_csv, mode="r", encoding="utf-8-sig") as f:
                    reader = csv.DictReader(f)
                    for row in reader:
                        conn.execute(
                            """
                            INSERT INTO faculty_directory (
                                faculty_id, full_name, department, designation, cabin_number, official_email, consultation_hours, is_active
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                            ON CONFLICT(faculty_id) DO UPDATE SET
                                full_name=excluded.full_name,
                                department=excluded.department,
                                designation=excluded.designation,
                                cabin_number=excluded.cabin_number,
                                official_email=excluded.official_email,
                                consultation_hours=excluded.consultation_hours,
                                is_active=excluded.is_active
                            """,
                            (
                                row["Faculty_ID"].strip(),
                                row["Faculty_Name"].strip(),
                                row["Department"].strip(),
                                row["Designation"].strip(),
                                row["Cabin_Number"].strip(),
                                row["Official_Email"].strip(),
                                row.get("Consultation_Hours", "").strip(),
                                1,
                            ),
                        )
                        inserted_faculty += 1
            else:
                dummy_faculty = [
                    ("FAC101", "Dr. Rajesh Sharma", "CSE", "Professor & HOD", "Block A, Room 301", "rajesh.sharma@college.edu", "Tue & Thu 2-4 PM"),
                    ("FAC102", "Prof. Sunita Rao", "ECE", "Associate Professor", "Block B, Room 204", "sunita.rao@college.edu", "Mon & Wed 10-12 PM"),
                    ("FAC103", "Dr. Amit Verma", "ME", "Assistant Professor", "Block C, Room 105", "amit.verma@college.edu", "Friday 3-5 PM"),
                ]
                for f_row in dummy_faculty:
                    conn.execute(
                        """
                        INSERT INTO faculty_directory (
                            faculty_id, full_name, department, designation, cabin_number, official_email, consultation_hours, is_active
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, 1)
                        ON CONFLICT(faculty_id) DO UPDATE SET full_name=excluded.full_name
                        """,
                        f_row,
                    )
                    inserted_faculty += 1
            counts["faculty_directory"] = inserted_faculty

            # Clear auto-increment entities to maintain clean idempotency
            conn.execute("DELETE FROM seating_arrangements")
            conn.execute("DELETE FROM exam_schedules")
            conn.execute("DELETE FROM class_routines")

            # 3. Seating Arrangements
            seating_dir = sample_path / "02_baseline" / "v1" / "seating_arrangements"
            seating_files = sorted(seating_dir.glob("*.csv")) if seating_dir.is_dir() else []
            inserted_seating = 0
            if seating_files:
                for seating_csv in seating_files:
                    with open(seating_csv, mode="r", encoding="utf-8-sig") as f:
                        reader = csv.DictReader(f)
                        for row in reader:
                            student_roll = row["Roll_Number"].strip().upper()
                            # Ensure student profile exists for FK
                            conn.execute(
                                """
                                INSERT OR IGNORE INTO students (student_id, full_name, email, department, current_semester, academic_year)
                                VALUES (?, ?, ?, ?, ?, '2026-2027')
                                """,
                                (
                                    student_roll,
                                    row.get("Student_Name", "Student").strip(),
                                    f"{student_roll.lower()}@srkrec.edu.in",
                                    row.get("Department", "CSE").strip(),
                                    int(row.get("Semester", 5)),
                                ),
                            )
                            exam_date_raw = row.get("Exam_Date", "").strip()
                            conn.execute(
                                """
                                INSERT INTO seating_arrangements (
                                    exam_name, course_code, exam_date, student_id, block_name, hall_room_number, desk_id, reporting_time
                                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                                """,
                                (
                                    row.get("Exam_Cycle", "Examination").strip(),
                                    row.get("Course_Code", "TBA").strip(),
                                    parse_to_iso_date(exam_date_raw) if exam_date_raw else "",
                                    student_roll,
                                    row.get("Exam_Block", "TBA").strip(),
                                    row.get("Room_Number", "TBA").strip(),
                                    row.get("Seat_Number", "TBA").strip(),
                                    (row.get("Reporting_Time") or row.get("Time_Slot") or "TBA").strip(),
                                ),
                            )
                            inserted_seating += 1
            else:
                for i in range(1, 6):
                    roll = f"26CS{i:03d}"
                    conn.execute(
                        """
                        INSERT INTO seating_arrangements (
                            exam_name, course_code, exam_date, student_id, block_name, hall_room_number, desk_id, reporting_time
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        ("Semester Examinations", "TBA", "", roll, "TBA", "TBA", f"Desk-{i}", "TBA"),
                    )
                    inserted_seating += 1
            counts["seating_arrangements"] = inserted_seating

            # 4. Exam Schedules
            exam_dir = sample_path / "02_baseline" / "v1" / "exam_schedules"
            exam_files = sorted(exam_dir.glob("*.csv")) if exam_dir.is_dir() else []
            inserted_schedules = 0
            for exam_csv in exam_files:
                with open(exam_csv, mode="r", encoding="utf-8-sig") as f:
                    reader = csv.DictReader(f)
                    for row in reader:
                        sched_date_raw = row.get("Scheduled_Date", "").strip()
                        conn.execute(
                            """
                            INSERT INTO exam_schedules (
                                academic_cycle, department, semester, course_code, course_title, exam_date, session_timing, is_corrigendum, supersedes_schedule_id
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                row.get("Academic_Cycle", "Current Cycle").strip(),
                                row.get("Department", "General").strip(),
                                int(row.get("Semester", 5)),
                                row.get("Course_Code", "TBA").strip(),
                                row.get("Course_Title", "Course").strip(),
                                parse_to_iso_date(sched_date_raw) if sched_date_raw else "",
                                row.get("Time_Slot", "TBA").strip(),
                                0,
                                None,
                            ),
                        )
                        inserted_schedules += 1
            counts["exam_schedules"] = inserted_schedules

            # 5. Class Routines
            routines_dir = sample_path / "02_baseline" / "v1" / "class_routines"
            routine_files = sorted(routines_dir.glob("*.csv")) if routines_dir.is_dir() else []
            inserted_routines = 0
            for routines_csv in routine_files:
                with open(routines_csv, mode="r", encoding="utf-8-sig") as f:
                    reader = csv.DictReader(f)
                    for row in reader:
                        cohort = row.get("Class_Cohort", "")
                        sem_match = re.search(r"Sem_(\d+)", cohort)
                        if sem_match:
                            semester = int(sem_match.group(1))
                        else:
                            year_val = int(row.get("Year", 3))
                            semester = (year_val * 2) - 1
                        sec_match = re.search(r"Sec_([A-E]|ALL)", cohort, re.IGNORECASE)
                        section = (row.get("Section") or (sec_match.group(1) if sec_match else ("ALL" if pilot else "A"))).strip().upper()
                        faculty_id = row.get("Faculty_Incharge", "").strip() or None

                        conn.execute(
                            """
                            INSERT INTO class_routines (
                                department, semester, section, day_of_week, period_slot, course_code, faculty_id, room_number
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                row.get("Department", "General").strip(),
                                semester,
                                section,
                                row.get("Day", "Monday").strip(),
                                row.get("Time_Slot", "TBA").strip(),
                                row.get("Course_Code", "TBA").strip(),
                                faculty_id,
                                row.get("Classroom", "TBA").strip(),
                            ),
                        )
                        inserted_routines += 1
            counts["class_routines"] = inserted_routines

        return counts

    # -------------------------------------------------------------------------
    # Telemetry, Proactive Card & Message Logging (Subsystem 6)
    # -------------------------------------------------------------------------
    def fetch_student_daily_card(
        self,
        student_id: str,
        dept: Optional[str] = None,
        sem: Optional[int] = None,
        section: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Pattern 1B: Zero-LLM direct SQLite lookup for student dashboard cards."""
        clean_id = student_id.strip().upper()
        today_iso = get_current_ist_date()

        # 1. Check today's seating arrangement
        seating = self.get_seating_by_student(clean_id, exam_date=today_iso)
        if seating:
            seat = seating[0]
            return {
                "card_type": "EXAM_SEATING",
                "title": "Today's Exam Seating Allocation",
                "details": {
                    "student_id": clean_id,
                    "exam_name": seat.get("exam_name", "Examination"),
                    "course_code": seat.get("course_code", "TBA"),
                    "hall_room_number": seat.get("hall_room_number", "TBD"),
                    "desk_id": seat.get("desk_id", "TBD"),
                    "block_name": seat.get("block_name", "TBD"),
                    "reporting_time": seat.get("reporting_time", "TBD"),
                    "exam_date": today_iso,
                },
            }

        # 2. Check classes for department & semester
        if not dept or sem is None:
            stud = self.get_student(clean_id)
            if stud:
                dept = dept or stud.get("department")
                sem = sem if sem is not None else stud.get("current_semester")

        day_name = datetime.now(IST).strftime("%A")
        classes = self.get_class_routines(department=dept, semester=sem, day_of_week=day_name, section=section)
        if classes:
            return {
                "card_type": "CLASS_SCHEDULE",
                "title": f"Today's Class Schedule ({day_name})",
                "details": {
                    "student_id": clean_id,
                    "department": dept,
                    "semester": sem,
                    "day_of_week": day_name,
                    "classes": [
                        {
                            "period_slot": c.get("period_slot"),
                            "course_code": c.get("course_code"),
                            "room_number": c.get("room_number"),
                            "faculty_id": c.get("faculty_id"),
                        }
                        for c in classes
                    ],
                    "total_classes": len(classes),
                },
            }

        # 3. Check upcoming exams
        all_seating = self.get_seating_by_student(clean_id)
        upcoming = [s for s in all_seating if s.get("exam_date") and s.get("exam_date") >= today_iso]
        if upcoming:
            up = upcoming[0]
            return {
                "card_type": "UPCOMING_EXAM",
                "title": f"Upcoming Exam ({up.get('exam_date')})",
                "details": {
                    "student_id": clean_id,
                    "exam_name": up.get("exam_name"),
                    "course_code": up.get("course_code"),
                    "hall_room_number": up.get("hall_room_number"),
                    "desk_id": up.get("desk_id"),
                    "reporting_time": up.get("reporting_time"),
                    "exam_date": up.get("exam_date"),
                },
            }

        # 4. Fallback no-schedule card
        return {
            "card_type": "NO_SCHEDULE",
            "title": "No Academic Activities Scheduled Today",
            "details": {
                "student_id": clean_id,
                "status": "No exams or classes scheduled for today.",
            },
        }

    def log_query_performance(
        self,
        session_id: str,
        call1_gateway_ms: int,
        retrieval_ms: int,
        call2_generation_ms: int,
        total_latency_ms: int,
        tokens_input: int = 0,
        tokens_output: int = 0,
        cache_hit: bool = False,
    ) -> int:
        """Records granular latency milestones to query_performance_logs."""
        with self.get_connection() as conn:
            cur = conn.execute(
                """
                INSERT INTO query_performance_logs (
                    session_id, call1_gateway_ms, retrieval_ms, call2_generation_ms,
                    total_latency_ms, tokens_input, tokens_output, cache_hit
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    session_id,
                    int(call1_gateway_ms),
                    int(retrieval_ms),
                    int(call2_generation_ms),
                    int(total_latency_ms),
                    int(tokens_input),
                    int(tokens_output),
                    1 if cache_hit else 0,
                ),
            )
            return cur.lastrowid

    def claim_chat_session(self, session_id: str, student_id: str, *, create: bool = True) -> bool:
        with self.get_connection() as conn:
            if create:
                conn.execute(
                    "INSERT OR IGNORE INTO chat_sessions (session_id, student_id) VALUES (?, ?)",
                    (session_id, student_id),
                )
            owner = conn.execute(
                "SELECT student_id FROM chat_sessions WHERE session_id = ? AND removed_at IS NULL", (session_id,),
            ).fetchone()
            return bool(owner and owner["student_id"] == student_id)

    def load_conversation(self, session_id: str, student_id: str):
        with self.get_connection() as conn:
            conn.execute("BEGIN")
            session = conn.execute(
                "SELECT rolling_summary, summarized_through, turn_count FROM chat_sessions "
                "WHERE session_id = ? AND student_id = ? AND removed_at IS NULL", (session_id, student_id),
            ).fetchone()
            if session is None:
                raise PermissionError("Chat session access denied.")
            messages = conn.execute(
                "SELECT rowid, sender, message_text FROM chat_messages "
                "WHERE session_id = ? AND rowid > ? ORDER BY rowid",
                (session_id, session["summarized_through"]),
            ).fetchall()
        exchanges = []
        question = None
        for row in messages:
            if row["sender"] == "user":
                question = row["message_text"]
            elif row["sender"] == "assistant" and question is not None:
                exchanges.append((row["rowid"], question, row["message_text"]))
                question = None
        return session["rolling_summary"] or "", session["summarized_through"], exchanges

    def update_rolling_summary(self, session_id, student_id, previous, through, summary) -> bool:
        with self.get_connection() as conn:
            result = conn.execute(
                "UPDATE chat_sessions SET rolling_summary = ?, summarized_through = ? "
                "WHERE session_id = ? AND student_id = ? AND summarized_through = ? AND removed_at IS NULL",
                (summary, through, session_id, student_id, previous),
            )
            return result.rowcount == 1

    def save_chat_exchange(self, session_id, student_id, question, answer, citations, trace, *, conn=None) -> None:
        if conn is None:
            with self.get_connection() as transaction:
                self.save_chat_exchange(session_id, student_id, question, answer, citations, trace, conn=transaction)
            return
        updated = conn.execute(
            "UPDATE chat_sessions SET turn_count = turn_count + 1, updated_at = CURRENT_TIMESTAMP "
            "WHERE session_id = ? AND student_id = ? AND removed_at IS NULL", (session_id, student_id),
        )
        if updated.rowcount != 1:
            raise PermissionError("Chat session access denied.")
        conn.executemany(
            "INSERT INTO chat_messages "
            "(message_id, session_id, sender, message_text, citations_json, agent_trace_json) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            [
                (trace["exchange_id"] + "-user", session_id, "user", question, None, None),
                (trace["exchange_id"] + "-assistant", session_id, "assistant", answer,
                 json.dumps(citations), json.dumps(trace)),
            ],
        )

    def save_chat_message(
        self,
        message_id: str,
        session_id: str,
        student_id: str,
        sender: str,
        message_text: str,
        citations_json: str = "[]",
        agent_trace_json: str = "{}",
    ) -> str:
        """Inserts chat message and upserts parent session."""
        with self.get_connection() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO chat_sessions (session_id, student_id, session_title)
                VALUES (?, ?, ?)
                """,
                (session_id, student_id, f"Session {session_id[:8]}"),
            )
            conn.execute(
                """
                INSERT OR REPLACE INTO chat_messages (
                    message_id, session_id, sender, message_text, citations_json, agent_trace_json
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (message_id, session_id, sender, message_text, citations_json, agent_trace_json),
            )
            conn.execute(
                "UPDATE chat_sessions SET turn_count = turn_count + 1, updated_at = CURRENT_TIMESTAMP WHERE session_id = ?",
                (session_id,),
            )
            return message_id

    def log_unanswered_query(
        self,
        session_id: str,
        student_id: str,
        department: str,
        raw_query: str,
        failure_reason: str,
    ) -> int:
        """Logs information gaps or empty results to unanswered_queries_log."""
        with self.get_connection() as conn:
            cur = conn.execute(
                """
                INSERT INTO unanswered_queries_log (
                    session_id, student_id, department, raw_query, failure_reason
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (session_id, student_id, department, raw_query, failure_reason),
            )
            return cur.lastrowid
