"""Comprehensive Unit Tests for EduRAG Storage, Security & Persistence (Subsystem 1).

Verifies:
1. Complete 15 relational table creation and schema integrity.
2. Atomic O(1) daily student quota check and increment.
3. Dedicated read-only SQLite security connection and allowlist enforcement.
4. Composite embedding disk cache with model and dimension collision defense.
"""

import math
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

# Ensure project root is in sys.path
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.storage.cache import EmbeddingCache
from src.storage.db import ALL_RELATIONAL_TABLES, DatabaseManager
from src.storage.security import (
    ALLOWED_STUDENT_TABLES,
    SecurityViolationError,
    execute_raw_readonly_sandbox,
    execute_readonly_query,
    get_readonly_connection,
    validate_and_build_query,
)


class TestDatabaseManager(unittest.TestCase):
    """Tests for DatabaseManager (table creation, atomic quotas, helper operations)."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.temp_dir.name, "edurag_test.db")
        self.db = DatabaseManager(db_path=self.db_path)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_all_15_tables_created(self) -> None:
        """Verifies that all 15 relational tables defined in the specification are created."""
        existing_tables = set(self.db.get_all_tables())
        self.assertEqual(len(ALL_RELATIONAL_TABLES), 15, "Specification requires exactly 15 relational tables.")

        for expected_table in ALL_RELATIONAL_TABLES:
            self.assertIn(
                expected_table,
                existing_tables,
                f"Required table '{expected_table}' was not created in edurag.db.",
            )

    def test_atomic_daily_quota_increment(self) -> None:
        """Verifies atomic O(1) quota check and increment up to and past the 10 query limit."""
        student_id = "23CS045"

        # Initially, student has 0 queries for today
        self.assertEqual(self.db.get_daily_quota(student_id), 0)

        # Increment queries 1 through 10 atomically
        for expected_count in range(1, 11):
            count = self.db.increment_and_get_daily_quota(student_id)
            self.assertEqual(count, expected_count, f"Expected count {expected_count}, got {count}")

        # 11th query exceeds the daily limit
        count_11 = self.db.increment_and_get_daily_quota(student_id)
        self.assertEqual(count_11, 11)
        self.assertGreater(count_11, 10, "11th query must exceed daily threshold of 10")

        # Verify persistence directly from DB
        current_persisted = self.db.get_daily_quota(student_id)
        self.assertEqual(current_persisted, 11)

        # Verify quota reset helper
        self.db.reset_daily_quota(student_id)
        self.assertEqual(self.db.get_daily_quota(student_id), 0)

    def test_atomic_quota_with_custom_date(self) -> None:
        """Verifies quota isolation across different calendar dates."""
        student_id = "23CS045"
        date_a = "2026-11-05"
        date_b = "2026-11-06"

        c1 = self.db.increment_and_get_daily_quota(student_id, quota_date=date_a)
        self.assertEqual(c1, 1)
        c2 = self.db.increment_and_get_daily_quota(student_id, quota_date=date_a)
        self.assertEqual(c2, 2)

        # Date B should start at 1
        c_b1 = self.db.increment_and_get_daily_quota(student_id, quota_date=date_b)
        self.assertEqual(c_b1, 1)

        # Date A should remain 2
        self.assertEqual(self.db.get_daily_quota(student_id, quota_date=date_a), 2)
        self.assertEqual(self.db.get_daily_quota(student_id, quota_date=date_b), 1)

    def test_atomic_quota_hard_ceiling_prevents_counter_drift(self) -> None:
        """Verifies hard SQL-level ceiling prevents counter drift beyond max_limit under spam/abuse."""
        student_id = "23CS099"

        # Increment to default ceiling (11)
        for expected in range(1, 12):
            count = self.db.increment_and_get_daily_quota(student_id)
            self.assertEqual(count, expected)
        self.assertEqual(self.db.get_daily_quota(student_id), 11)

        # Inquiries 12 through 25 must be clamped at 11 and NOT drift higher
        for _ in range(12, 26):
            count = self.db.increment_and_get_daily_quota(student_id)
            self.assertEqual(count, 11, "Counter must remain clamped at 11")

        self.assertEqual(self.db.get_daily_quota(student_id), 11)

        # Custom ceiling test (e.g. max_limit=5)
        student_custom = "23CS100"
        for _ in range(10):
            count = self.db.increment_and_get_daily_quota(student_custom, max_limit=5)
        self.assertEqual(count, 5, "Counter must cap at custom max_limit=5")

    def test_student_and_faculty_helpers(self) -> None:
        """Verifies helper methods for student profiles and faculty directory."""
        # Student insert & get
        self.db.insert_student(
            student_id="23CS099",
            full_name="Rohit Verma",
            email="rohit.verma@college.edu",
            department="CSE",
            current_semester=5,
        )
        student = self.db.get_student("23CS099")
        self.assertIsNotNone(student)
        self.assertEqual(student["full_name"], "Rohit Verma")
        self.assertEqual(student["department"], "CSE")

        # Faculty insert & search
        self.db.insert_faculty(
            faculty_id="FAC901",
            full_name="Dr. Meera Nambiar",
            department="ECE",
            designation="Professor",
            cabin_number="Block C, Room 402",
            official_email="meera.nambiar@college.edu",
            consultation_hours="Mon & Thu 2-4 PM",
        )
        faculty = self.db.get_faculty("FAC901")
        self.assertIsNotNone(faculty)
        self.assertEqual(faculty["cabin_number"], "Block C, Room 402")

        ece_faculty = self.db.search_faculty(department="ECE")
        self.assertTrue(any(f["faculty_id"] == "FAC901" for f in ece_faculty))

    def test_seating_and_schedules_helpers(self) -> None:
        """Verifies seating arrangement and schedule helper insertions and queries."""
        # Student requirement for FK
        self.db.insert_student("23ME010", "Aakash Gupta", "aakash@college.edu", "MECH", 3)

        alloc_id = self.db.insert_seating(
            exam_name="Mid-Term Oct 2026",
            course_code="ME301",
            exam_date="2026-10-25",
            student_id="23ME010",
            block_name="Block B",
            hall_room_number="Hall 201",
            desk_id="D-14",
            reporting_time="09:00 AM",
        )
        self.assertGreater(alloc_id, 0)
        seats = self.db.get_seating_by_student("23ME010")
        self.assertEqual(len(seats), 1)
        self.assertEqual(seats[0]["desk_id"], "D-14")

        # Schedule
        sched_id = self.db.insert_exam_schedule(
            academic_cycle="Fall 2026",
            department="MECH",
            semester=3,
            course_code="ME301",
            course_title="Thermodynamics I",
            exam_date="2026-10-25",
            session_timing="09:30 AM - 12:30 PM",
        )
        self.assertGreater(sched_id, 0)
        schedules = self.db.get_exam_schedules(department="MECH", semester=3)
        self.assertEqual(len(schedules), 1)
        self.assertEqual(schedules[0]["course_code"], "ME301")

    def test_class_routines_helpers(self) -> None:
        """Verifies class routine insertion and query filters."""
        # Insert routine slot
        r_id = self.db.insert_class_routine(
            department="CSE",
            semester=5,
            section="A",
            day_of_week="Monday",
            period_slot="09:00 AM - 10:00 AM",
            course_code="CS501",
            room_number="LH-301",
        )
        self.assertGreater(r_id, 0)

        # Query routine by dept and semester
        routines = self.db.get_class_routines(department="CSE", semester=5)
        self.assertEqual(len(routines), 1)
        self.assertEqual(routines[0]["course_code"], "CS501")
        self.assertEqual(routines[0]["room_number"], "LH-301")

        # Query routine for non-matching semester
        routines_empty = self.db.get_class_routines(department="CSE", semester=7)
        self.assertEqual(len(routines_empty), 0)

    def test_student_id_case_normalization(self) -> None:
        """Verifies student_id is case-normalized to prevent quota bypass via lowercase rolls."""
        c1 = self.db.increment_and_get_daily_quota("23cs045")
        self.assertEqual(c1, 1)

        # Querying with uppercase must reflect the same quota entry
        c2 = self.db.increment_and_get_daily_quota("23CS045")
        self.assertEqual(c2, 2)
        self.assertEqual(self.db.get_daily_quota("23cs045"), 2)
        self.assertEqual(self.db.get_daily_quota("23CS045"), 2)

    def test_foreign_key_and_cascade_delete(self) -> None:
        """Verifies foreign key constraints and ON DELETE CASCADE on parent chunks."""
        with self.db.get_connection() as conn:
            # Foreign key constraint violation on seating_arrangements
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO seating_arrangements (exam_name, course_code, exam_date, student_id, block_name, hall_room_number, desk_id, reporting_time) "
                    "VALUES ('Exam', 'CS101', '2026-11-14', 'NONEXISTENT_STUDENT_XYZ', 'Block A', 'Hall 1', 'D-1', '09:00 AM')"
                )

            # Insert parent doc and chunk
            conn.execute(
                "INSERT INTO document_catalog (document_id, filename, category, file_hash, drive_view_url) "
                "VALUES ('DOC_TEST_01', 'test_doc.pdf', 'policies', 'hash_abc', 'https://drive.google.com/test')"
            )
            conn.execute(
                "INSERT INTO document_parent_chunks (parent_id, document_id, full_text) "
                "VALUES ('PARENT_01', 'DOC_TEST_01', 'Section 1 text content.')"
            )

            # Verify chunk exists
            cur = conn.execute("SELECT COUNT(*) FROM document_parent_chunks WHERE parent_id = 'PARENT_01'")
            self.assertEqual(cur.fetchone()[0], 1)

            # Cascade delete when document is deleted
            conn.execute("DELETE FROM document_catalog WHERE document_id = 'DOC_TEST_01'")
            cur = conn.execute("SELECT COUNT(*) FROM document_parent_chunks WHERE parent_id = 'PARENT_01'")
            self.assertEqual(cur.fetchone()[0], 0, "Deleting document must cascade delete its parent chunks")

    def test_sample_data_seeding(self) -> None:
        """Verifies that seed_sample_data successfully populates academic entities idempotently."""
        counts = self.db.seed_sample_data()
        self.assertGreater(counts.get("students", 0), 0)
        self.assertGreater(counts.get("faculty_directory", 0), 0)
        self.assertGreater(counts.get("seating_arrangements", 0), 0)
        self.assertGreater(counts.get("exam_schedules", 0), 0)
        self.assertGreater(counts.get("class_routines", 0), 0)

        # Verify idempotency (re-seeding does not duplicate rows)
        seating_before = self.db.get_table_count("seating_arrangements")
        self.db.seed_sample_data()
        seating_after = self.db.get_table_count("seating_arrangements")
        self.assertEqual(seating_before, seating_after, "Re-seeding must be idempotent and not accumulate duplicate rows")


class TestSecurityLayer(unittest.TestCase):
    """Tests for Security & Parameterized Query Builder (Subsystem 1, Section 3.2)."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.temp_dir.name, "edurag_sec.db")
        self.db = DatabaseManager(db_path=self.db_path)
        # Populate test faculty record
        self.db.insert_faculty(
            faculty_id="FAC001",
            full_name="Dr. Test User",
            department="CSE",
            designation="Professor",
            cabin_number="Block A-101",
            official_email="test@college.edu",
        )

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_readonly_connection_blocks_writes(self) -> None:
        """Verifies that the read-only connection strictly rejects INSERT, UPDATE, DELETE, and DDL."""
        ro_conn = get_readonly_connection(self.db_path)
        try:
            # Read works
            cur = ro_conn.execute("SELECT COUNT(*) FROM faculty_directory")
            self.assertEqual(cur.fetchone()[0], 1)

            # Insert must fail
            with self.assertRaises(sqlite3.OperationalError):
                ro_conn.execute(
                    "INSERT INTO faculty_directory (faculty_id, full_name, department, designation, cabin_number, official_email) "
                    "VALUES ('FAC999', 'Hacker', 'CSE', 'Dean', 'Nowhere', 'h@c.edu')"
                )

            # Update must fail
            with self.assertRaises(sqlite3.OperationalError):
                ro_conn.execute("UPDATE faculty_directory SET full_name = 'Compromised'")

            # Delete must fail
            with self.assertRaises(sqlite3.OperationalError):
                ro_conn.execute("DELETE FROM faculty_directory")

            # Drop must fail
            with self.assertRaises(sqlite3.OperationalError):
                ro_conn.execute("DROP TABLE faculty_directory")
        finally:
            ro_conn.close()

    def test_allowlist_enforcement_allowed_tables(self) -> None:
        """Verifies all 6 ALLOWED_STUDENT_TABLES pass validation."""
        for table in ALLOWED_STUDENT_TABLES:
            sql, params = validate_and_build_query(table=table)
            self.assertTrue(sql.startswith(f"SELECT * FROM {table}"))
            self.assertEqual(params, [20])

    def test_allowlist_enforcement_blocked_tables(self) -> None:
        """Verifies that administrative, telemetry, and arbitrary tables are blocked."""
        blocked_tables = [
            "students",  # Contains student PII - strictly blocked from student arbitrary queries
            "chat_sessions",
            "chat_messages",
            "student_daily_quotas",
            "query_performance_logs",
            "retrieval_diagnostics_log",
            "unanswered_queries_log",
            "system_error_logs",
            "sqlite_master",
            "admin_credentials",
        ]
        for table in blocked_tables:
            with self.assertRaises(SecurityViolationError):
                validate_and_build_query(table=table)

    def test_parameterized_query_limit_capping(self) -> None:
        """Verifies query builder caps LIMIT at 20 even if higher limit is requested."""
        # Requesting limit 100 should be clamped to 20
        sql, params = validate_and_build_query("faculty_directory", limit=100)
        self.assertEqual(params[-1], 20)

        # Requesting limit 5 should remain 5
        sql, params = validate_and_build_query("faculty_directory", limit=5)
        self.assertEqual(params[-1], 5)

        # Requesting negative or zero limit should clamp to 1
        sql, params = validate_and_build_query("faculty_directory", limit=-10)
        self.assertEqual(params[-1], 1)

    def test_sql_injection_defense_on_columns(self) -> None:
        """Verifies column and field identifiers are validated to block SQL injection attempts."""
        # Injection in field name
        with self.assertRaises(SecurityViolationError):
            validate_and_build_query(
                table="faculty_directory",
                fields=["faculty_id", "full_name; DROP TABLE students--"],
            )

        # Injection in filter key
        with self.assertRaises(SecurityViolationError):
            validate_and_build_query(
                table="faculty_directory",
                filters={"department = 'CSE' OR 1=1 --": "malicious"},
            )

    def test_safe_execution_helper(self) -> None:
        """Verifies execute_readonly_query returns rows as dictionaries."""
        ro_conn = get_readonly_connection(self.db_path)
        try:
            rows = execute_readonly_query(
                conn=ro_conn,
                table="faculty_directory",
                filters={"faculty_id": "FAC001"},
                fields=["faculty_id", "full_name", "department"],
                limit=5,
            )
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["faculty_id"], "FAC001")
            self.assertEqual(rows[0]["full_name"], "Dr. Test User")
        finally:
            ro_conn.close()

    def test_raw_readonly_sandbox_allows_select_and_blocks_mutations(self) -> None:
        """Verifies execute_raw_readonly_sandbox returns success for SELECT and failure for mutations."""
        ro_conn = get_readonly_connection(self.db_path)
        try:
            # Valid SELECT succeeds
            ok_select, res_select = execute_raw_readonly_sandbox(ro_conn, "SELECT full_name FROM faculty_directory WHERE faculty_id = 'FAC001'")
            self.assertTrue(ok_select)
            self.assertEqual(len(res_select), 1)
            self.assertEqual(res_select[0]["full_name"], "Dr. Test User")

            # Malicious INSERT fails safely
            ok_insert, err_insert = execute_raw_readonly_sandbox(
                ro_conn,
                "INSERT INTO faculty_directory (faculty_id, full_name, department, designation, cabin_number, official_email) "
                "VALUES ('HACK', 'Hacker', 'CSE', 'Dean', '000', 'h@c.edu')"
            )
            self.assertFalse(ok_insert)
            self.assertIn("OperationalError", err_insert)
        finally:
            ro_conn.close()


class TestEmbeddingCache(unittest.TestCase):
    """Tests for Composite Embedding Disk Cache (Subsystem 1, Section 3.3)."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.cache_db = os.path.join(self.temp_dir.name, "cache_test.db")
        self.cache = EmbeddingCache(db_path=self.cache_db)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_composite_key_differentiation(self) -> None:
        """Verifies composite key changes if model name or dimensions change (collision defense)."""
        text = "Midterm examination guidelines for October 2026."

        key1 = EmbeddingCache.compute_cache_key("models/gemini-embedding-001", 3072, text)
        key2 = EmbeddingCache.compute_cache_key("models/gemini-embedding-001", 1536, text)
        key3 = EmbeddingCache.compute_cache_key("models/text-embedding-004", 3072, text)
        key4 = EmbeddingCache.compute_cache_key("models/gemini-embedding-001", 3072, "Different text.")

        self.assertNotEqual(key1, key2, "Different dimensions must yield different cache keys")
        self.assertNotEqual(key1, key3, "Different model names must yield different cache keys")
        self.assertNotEqual(key1, key4, "Different text must yield different cache keys")

    def test_set_and_get_embedding(self) -> None:
        """Verifies setting and retrieving embedding vectors."""
        model = "models/gemini-embedding-001"
        dims = 3072
        text = "Faculty consultation schedule for Department of Computer Science."
        # Generate dummy 3072-dim float vector
        sample_vector = [math.sin(i * 0.1) for i in range(dims)]

        cache_key = self.cache.set_embedding(model, dims, text, sample_vector)
        self.assertIsInstance(cache_key, str)
        self.assertEqual(len(cache_key), 64)

        # Has embedding
        self.assertTrue(self.cache.has_embedding(model, dims, text))

        # Retrieve embedding
        retrieved_vector = self.cache.get_embedding(model, dims, text)
        self.assertIsNotNone(retrieved_vector)
        self.assertEqual(len(retrieved_vector), dims)

        # Check numerical precision
        for orig, ret in zip(sample_vector[:20], retrieved_vector[:20]):
            self.assertAlmostEqual(orig, ret, places=5)

    def test_cache_miss_returns_none(self) -> None:
        """Verifies that querying uncached text returns None."""
        res = self.cache.get_embedding("models/gemini-embedding-001", 3072, "Uncached text inquiry")
        self.assertIsNone(res)

    def test_count_and_clear(self) -> None:
        """Verifies cache count and clear operations."""
        self.assertEqual(self.cache.count(), 0)
        self.cache.set_embedding("model_a", 4, "text 1", [0.1, 0.2, 0.3, 0.4])
        self.cache.set_embedding("model_a", 4, "text 2", [0.5, 0.6, 0.7, 0.8])
        self.assertEqual(self.cache.count(), 2)

        self.cache.clear()
        self.assertEqual(self.cache.count(), 0)

    def test_expected_dims_validation_on_unpack(self) -> None:
        """Verifies _unpack_embedding validates expected dimensions."""
        blob = EmbeddingCache._pack_embedding([1.0, 2.0, 3.0])
        # Valid dimensions match
        self.assertEqual(EmbeddingCache._unpack_embedding(blob, expected_dims=3), [1.0, 2.0, 3.0])
        # Mismatched dimensions raise ValueError
        with self.assertRaises(ValueError):
            EmbeddingCache._unpack_embedding(blob, expected_dims=4)
        # Corrupt blob byte length raises ValueError
        with self.assertRaises(ValueError):
            EmbeddingCache._unpack_embedding(b"abc", expected_dims=3)

    def test_set_embedding_validates_dimensions(self) -> None:
        """Verifies set_embedding raises ValueError when len(embedding) != dimensions."""
        with self.assertRaises(ValueError) as ctx:
            self.cache.set_embedding("model_a", 4, "sample text", [0.1, 0.2, 0.3])
        self.assertIn("Embedding dimension mismatch", str(ctx.exception))

    def test_default_db_path_resolved_against_project_root(self) -> None:
        """Verifies default and relative DB paths are resolved to absolute paths under PROJECT_ROOT."""
        from src.storage.cache import PROJECT_ROOT
        c_default = EmbeddingCache(enable_wal=False)
        self.assertTrue(os.path.isabs(c_default.db_path))
        self.assertEqual(c_default.db_path, str(PROJECT_ROOT / "data" / "embedding_cache.db"))

        c_relative = EmbeddingCache("custom_data/sub_cache.db", enable_wal=False)
        try:
            self.assertTrue(os.path.isabs(c_relative.db_path))
            self.assertEqual(c_relative.db_path, str(PROJECT_ROOT / "custom_data" / "sub_cache.db"))
        finally:
            c_relative.close()
            rel_path = PROJECT_ROOT / "custom_data" / "sub_cache.db"
            if rel_path.exists():
                rel_path.unlink()
            parent_dir = rel_path.parent
            if parent_dir.exists() and not any(parent_dir.iterdir()):
                parent_dir.rmdir()

    def test_connection_reuse_and_batch_insertion(self) -> None:
        """Verifies explicit connection sharing and batch embedding insertion."""
        items = [
            ("model_batch", 2, "item 1", [1.0, 2.0]),
            ("model_batch", 2, "item 2", [3.0, 4.0]),
            ("model_batch", 2, "item 3", [5.0, 6.0]),
        ]
        keys = self.cache.set_embeddings_batch(items)
        self.assertEqual(len(keys), 3)
        self.assertEqual(self.cache.count(), 3)

        # Reusing a single connection across operations
        with self.cache.connection() as conn:
            vec1 = self.cache.get_embedding("model_batch", 2, "item 1", conn=conn)
            self.assertEqual(vec1, [1.0, 2.0])
            self.assertTrue(self.cache.has_embedding("model_batch", 2, "item 2", conn=conn))

    def test_clear_with_model_filter(self) -> None:
        """Verifies clear() can selectively purge entries by model_name or purge all."""
        self.cache.set_embedding("model_x", 2, "t1", [0.1, 0.2])
        self.cache.set_embedding("model_x", 2, "t2", [0.3, 0.4])
        self.cache.set_embedding("model_y", 2, "t3", [0.5, 0.6])
        self.assertEqual(self.cache.count(), 3)

        # Clear only model_x
        deleted = self.cache.clear(model_name="model_x")
        self.assertEqual(deleted, 2)
        self.assertEqual(self.cache.count(), 1)
        self.assertFalse(self.cache.has_embedding("model_x", 2, "t1"))
        self.assertTrue(self.cache.has_embedding("model_y", 2, "t3"))

        # Clear all
        deleted_all = self.cache.clear()
        self.assertEqual(deleted_all, 1)
        self.assertEqual(self.cache.count(), 0)

    def test_db_manager_root_anchoring_and_pragmas(self) -> None:
        """Verifies DatabaseManager resolves relative paths against PROJECT_ROOT and configures WAL/busy timeout."""
        db_mgr = DatabaseManager("data/edurag.db")
        self.assertTrue(os.path.isabs(db_mgr.db_path))
        self.assertEqual(db_mgr.db_path, str(PROJECT_ROOT / "data" / "edurag.db"))

        with db_mgr.get_connection() as conn:
            cur = conn.execute("PRAGMA journal_mode;")
            journal_mode = cur.fetchone()[0]
            self.assertEqual(journal_mode.lower(), "wal")

            cur = conn.execute("PRAGMA busy_timeout;")
            busy_timeout = cur.fetchone()[0]
            self.assertGreaterEqual(busy_timeout, 5000)

    def test_readonly_connection_uri_and_pragmas(self) -> None:
        """Verifies get_readonly_connection uses valid URI and sets busy_timeout & query_only."""
        from src.storage.security import get_readonly_connection
        conn = get_readonly_connection("data/edurag.db")
        try:
            cur = conn.execute("PRAGMA query_only;")
            self.assertEqual(cur.fetchone()[0], 1)

            cur = conn.execute("PRAGMA busy_timeout;")
            self.assertGreaterEqual(cur.fetchone()[0], 5000)
        finally:
            conn.close()

    def test_bm25_indexer_root_anchoring_and_dir_provisioning(self) -> None:
        """Verifies BM25Indexer resolves relative paths to PROJECT_ROOT and provisions parent directory."""
        from src.ingestion.bm25_indexer import BM25Indexer
        indexer = BM25Indexer("data/indices/test_index.joblib")
        self.assertTrue(os.path.isabs(indexer.index_path))
        self.assertEqual(indexer.index_path, str(PROJECT_ROOT / "data" / "indices" / "test_index.joblib"))
        self.assertTrue(os.path.exists(os.path.dirname(indexer.index_path)))


if __name__ == "__main__":
    unittest.main()
