"""Comprehensive Unit & Integration Tests for EduRAG Subsystem 4 (Retrieval, Lineage & Knowledge Routing).

Verifies:
1. ToolResult standardized schema and contracts.
2. Universal Tabular Tool (execute_tabular_query):
   - Faculty cabin lookup (faculty_directory).
   - Seating desk query (seating_arrangements).
   - Tier 1: SQLite connection lock retry backoff.
   - Tier 2: Schema error feedback generator for LLM self-correction (invalid table, invalid column).
   - Tier 3: Cascading fallback flag to Document RAG (ZERO_ROWS).
   - Token-level fuzzy match typo resolution.
3. Hybrid Search & Reciprocal Rank Fusion (RRF, k=60):
   - Parallel async execution.
   - RRF merge of dense and sparse candidates.
   - +20% RRF score bump for chunks with is_corrigendum == 1.
   - Top-8 child chunks resolved to unique parent chunks from SQLite document_parent_chunks.
4. Multi-Version Corrigendum Lineage Resolution:
   - Traversal of supersedes_doc_id chains in Python.
   - Multi-corrigendum chain (Oct 10 -> Oct 12 -> Oct 15).
   - Automatic suppression of obsolete circulars (Oct 10, Oct 12).
   - Authoritative tagging of terminal amendment (Oct 15) with official banner.
5. 3-Tier Hybrid Retrieval Grader:
   - Tier 1: >= 68% Auto-Pass (zero LLM calls).
   - Tier 2: 60% - 67.9% Groq check (pass & fail scenarios).
   - Tier 3: < 60% Auto-Fail / Retry.
"""

from __future__ import annotations

import asyncio
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

# Ensure project root is in sys.path
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.ingestion.bm25_indexer import BM25Indexer
from src.retrieval.contracts import (
    GraderResult,
    ParentDocumentPassage,
    SearchCandidate,
    TabularQueryArgs,
    ToolResult,
)
from src.retrieval.corrigendum_lineage import (
    CorrigendumLineageResolver,
    format_override_banner,
)
from src.retrieval.grader import (
    HybridRetrievalGrader,
    normalize_confidence_score,
)
from src.retrieval.hybrid_search import (
    HybridSearchEngine,
    compute_rrf_score,
    fuse_ranks,
)
from src.retrieval.tabular_tool import execute_tabular_query
from src.storage.db import DatabaseManager


class TestContracts(unittest.TestCase):
    """Verifies standardized contracts and schema validations."""

    def test_tool_result_schema(self) -> None:
        """Verifies ToolResult schema with all fields matching spec."""
        res = ToolResult(
            success=True,
            data=[{"cabin_number": "Block A, Cabin 304"}],
            row_count=1,
            error_type=None,
            error_message=None,
            fallback_suggested=None,
        )
        self.assertTrue(res.success)
        self.assertEqual(res.row_count, 1)
        self.assertEqual(res.data[0]["cabin_number"], "Block A, Cabin 304")
        self.assertIsNone(res.error_type)

        # Test failure representation
        fail_res = ToolResult(
            success=False,
            data=None,
            row_count=0,
            error_type="INVALID_SCHEMA",
            error_message="Table 'foo' does not exist.",
            fallback_suggested="DOCUMENT_RAG",
        )
        self.assertFalse(fail_res.success)
        self.assertEqual(fail_res.error_type, "INVALID_SCHEMA")
        self.assertEqual(fail_res.fallback_suggested, "DOCUMENT_RAG")


class TestUniversalTabularTool(unittest.TestCase):
    """Tests for execute_tabular_query() with 3-tier failure recovery."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.temp_dir.name, "tabular_test.db")
        self.db = DatabaseManager(db_path=self.db_path)

        with self.db.get_connection() as conn:
            # Seed student for foreign key constraint
            conn.execute(
                """
                INSERT INTO students (student_id, full_name, email, department, current_semester, academic_year)
                VALUES ('23CS045', 'Aarav Patel', 'aarav.patel@student.college.edu', 'CSE', 5, '2026-2027')
                """
            )
            # Seed faculty
            conn.execute(
                """
                INSERT INTO faculty_directory (
                    faculty_id, full_name, department, designation, cabin_number, official_email, consultation_hours, is_active
                ) VALUES
                ('FAC101', 'Dr. Rajesh Sharma', 'CSE', 'Professor & HOD', 'Block A, Cabin 301', 'rajesh.sharma@college.edu', 'Tue & Thu 2-4 PM', 1),
                ('FAC102', 'Prof. Sunita Rao', 'ECE', 'Associate Professor', 'Block B, Cabin 204', 'sunita.rao@college.edu', 'Mon & Wed 10-12 PM', 1)
                """
            )
            # Seed seating
            conn.execute(
                """
                INSERT INTO seating_arrangements (
                    exam_name, course_code, exam_date, student_id, block_name, hall_room_number, desk_id, reporting_time
                ) VALUES
                ('Mid-Term Oct 2026', 'CS501', '2026-10-22', '23CS045', 'Block B', 'Hall 204', 'B-12', '09:00 AM'),
                ('Mid-Term Oct 2026', 'CS502', '2026-10-24', '23CS045', 'Block C', 'Hall 105', 'C-08', '09:00 AM')
                """
            )

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_faculty_cabin_lookup(self) -> None:
        """Verifies faculty cabin lookup returns cabin number and consultation hours."""
        with self.db.get_connection() as conn:
            args = TabularQueryArgs(
                table_name="faculty_directory",
                filters={"department": "CSE", "full_name": "Sharma"},
                desired_fields=["full_name", "cabin_number", "consultation_hours"],
            )
            result = execute_tabular_query(conn, args)

            self.assertTrue(result.success)
            self.assertEqual(result.row_count, 1)
            self.assertIn("Block A, Cabin 301", result.data[0]["cabin_number"])
            self.assertEqual(result.data[0]["full_name"], "Dr. Rajesh Sharma")
            self.assertIn("Tue & Thu 2-4 PM", result.data[0]["consultation_hours"])

    def test_seating_desk_query(self) -> None:
        """Verifies seating desk query returns block, hall, and desk for a student."""
        with self.db.get_connection() as conn:
            args = TabularQueryArgs(
                table_name="seating_arrangements",
                filters={"student_id": "23CS045", "course_code": "CS501"},
                desired_fields=["student_id", "course_code", "block_name", "hall_room_number", "desk_id"],
            )
            result = execute_tabular_query(conn, args)

            self.assertTrue(result.success)
            self.assertEqual(result.row_count, 1)
            row = result.data[0]
            self.assertEqual(row["student_id"], "23CS045")
            self.assertEqual(row["course_code"], "CS501")
            self.assertEqual(row["block_name"], "Block B")
            self.assertEqual(row["hall_room_number"], "Hall 204")
            self.assertEqual(row["desk_id"], "B-12")

    def test_tier_1_lock_retry(self) -> None:
        """Verifies Tier 1 automatic retry when encountering a locked database."""
        mock_conn = MagicMock()
        mock_cursor = MagicMock()
        mock_conn.cursor.return_value = mock_cursor

        # PRAGMA returns valid columns
        mock_cursor.fetchall.side_effect = [
            [(0, "faculty_id"), (1, "full_name"), (2, "department"), (3, "cabin_number")],
            # Second execute raises locked error on attempt 0, then succeeds on attempt 1
            sqlite3.OperationalError("database is locked"),
            [("Dr. Sharma", "Block A")],
        ]
        mock_cursor.description = [("full_name",), ("cabin_number",)]

        args = TabularQueryArgs(
            table_name="faculty_directory",
            filters={"full_name": "Sharma"},
            desired_fields=["full_name", "cabin_number"],
        )
        res = execute_tabular_query(mock_conn, args)
        self.assertTrue(res.success)
        self.assertEqual(res.row_count, 1)

    def test_tier_2_schema_error_table_feedback(self) -> None:
        """Verifies Tier 2 feedback generator when table name is invalid or unauthorized."""
        with self.db.get_connection() as conn:
            # Test unknown table
            args = TabularQueryArgs(table_name="nonexistent_table", filters={"id": 1})
            res = execute_tabular_query(conn, args)

            self.assertFalse(res.success)
            self.assertEqual(res.error_type, "INVALID_SCHEMA")
            self.assertEqual(res.fallback_suggested, "DOCUMENT_RAG")
            self.assertIn("Valid student tables are", res.error_message)

            # Test unauthorized table (e.g. system_error_logs is administrative)
            args2 = TabularQueryArgs(table_name="system_error_logs", filters={"id": 1})
            res2 = execute_tabular_query(conn, args2)
            self.assertFalse(res2.success)
            self.assertEqual(res2.error_type, "INVALID_SCHEMA")

    def test_tier_2_schema_error_column_feedback(self) -> None:
        """Verifies Tier 2 feedback generator suggests correct column name on typo."""
        with self.db.get_connection() as conn:
            # LLM mistakenly used 'faculty_name' instead of 'full_name'
            args = TabularQueryArgs(
                table_name="faculty_directory",
                filters={"faculty_name": "Sharma"},
            )
            res = execute_tabular_query(conn, args)

            self.assertFalse(res.success)
            self.assertEqual(res.error_type, "INVALID_SCHEMA")
            self.assertEqual(res.fallback_suggested, "DOCUMENT_RAG")
            self.assertIn("faculty_name", res.error_message)
            self.assertIn("full_name", res.error_message)
            self.assertIn("did you mean 'full_name'", res.error_message.lower())

    def test_tier_3_zero_rows_cascading_fallback(self) -> None:
        """Verifies Tier 3 returns ZERO_ROWS with fallback_suggested='DOCUMENT_RAG'."""
        with self.db.get_connection() as conn:
            args = TabularQueryArgs(
                table_name="seating_arrangements",
                filters={"student_id": "NON_EXISTENT_ROLL"},
            )
            res = execute_tabular_query(conn, args)

            self.assertTrue(res.success)
            self.assertEqual(res.row_count, 0)
            self.assertEqual(res.error_type, "ZERO_ROWS")
            self.assertEqual(res.fallback_suggested, "DOCUMENT_RAG")

    def test_fuzzy_name_lookup_recovery(self) -> None:
        """Verifies token-level fuzzy string matching resolves misspelled faculty names."""
        with self.db.get_connection() as conn:
            # Searching for 'Rajsh' should resolve to 'Dr. Rajesh Sharma'
            args = TabularQueryArgs(
                table_name="faculty_directory",
                filters={"full_name": "Rajsh"},
                desired_fields=["full_name", "cabin_number"],
            )
            res = execute_tabular_query(conn, args)

            self.assertTrue(res.success)
            self.assertEqual(res.row_count, 1)
            self.assertEqual(res.data[0]["full_name"], "Dr. Rajesh Sharma")


class TestRRFAndHybridSearch(unittest.TestCase):
    """Tests for Reciprocal Rank Fusion (RRF, k=60) and +20% Corrigendum Boost."""

    def test_rrf_mathematical_formula(self) -> None:
        """Verifies exact RRF formula: 1 / (60 + rank)."""
        score_rank_1 = compute_rrf_score(1, k=60)
        self.assertAlmostEqual(score_rank_1, 1.0 / 61.0, places=6)

        score_rank_2 = compute_rrf_score(2, k=60)
        self.assertAlmostEqual(score_rank_2, 1.0 / 62.0, places=6)

    def test_corrigendum_twenty_percent_boost(self) -> None:
        """Verifies that +20% score bump allows a lower-ranked corrigendum to overtake standard candidates."""
        dense_candidates = [
            {"chunk_id": "doc_syllabus_chunk_1", "text": "CS501 Syllabus unit 1", "distance": 0.20, "dense_score": 0.80},
            {"chunk_id": "doc_corr_chunk_1", "text": "Notice of Rescheduling CS501 exam", "distance": 0.22, "dense_score": 0.78, "metadata": {"is_corrigendum": True}},
        ]
        # In dense alone, doc_syllabus is rank 1 (1/61 = 0.01639), doc_corr is rank 2 (1/62 = 0.016129)
        # With +20% boost, doc_corr becomes 0.016129 * 1.20 = 0.019355, which is GREATER than 0.01639!
        fused = fuse_ranks(dense_candidates=dense_candidates, sparse_candidates=[])

        self.assertEqual(len(fused), 2)
        top_winner = fused[0]
        self.assertEqual(top_winner.chunk_id, "doc_corr_chunk_1")
        self.assertTrue(top_winner.is_corrigendum)
        self.assertGreater(top_winner.boosted_rrf_score, fused[1].boosted_rrf_score)

    def test_dual_dense_sparse_fusion(self) -> None:
        """Verifies fusion when a document appears in both dense and sparse candidate lists."""
        dense_candidates = [
            {"chunk_id": "doc_A", "text": "Text A", "distance": 0.1},
            {"chunk_id": "doc_B", "text": "Text B", "distance": 0.2},
        ]
        sparse_candidates = [
            {"chunk_id": "doc_B", "text": "Text B", "score": 8.5},
            {"chunk_id": "doc_C", "text": "Text C", "score": 5.2},
        ]

        # doc_B is dense rank 2 (1/62) + sparse rank 1 (1/61) = 0.016129 + 0.016393 = 0.032522
        # doc_A is dense rank 1 (1/61) = 0.016393
        # doc_C is sparse rank 2 (1/62) = 0.016129
        fused = fuse_ranks(dense_candidates, sparse_candidates)

        self.assertEqual(fused[0].chunk_id, "doc_B")
        self.assertEqual(fused[0].dense_rank, 2)
        self.assertEqual(fused[0].sparse_rank, 1)
        expected_b_score = (1.0 / 62.0) + (1.0 / 61.0)
        self.assertAlmostEqual(fused[0].boosted_rrf_score, expected_b_score, places=5)

    def test_resolve_parent_chunks_from_sqlite(self) -> None:
        """Verifies child chunks resolve to unique parent chunks from document_parent_chunks."""
        temp_dir = tempfile.TemporaryDirectory()
        db_path = os.path.join(temp_dir.name, "parent_test.db")
        db = DatabaseManager(db_path=db_path)

        with db.get_connection() as conn:
            conn.execute(
                """
                INSERT INTO document_catalog (document_id, filename, category, file_hash, drive_view_url, is_corrigendum)
                VALUES ('DOC-101', 'exam_schedule.pdf', 'circulars', 'hash123', 'https://drive/101', 0)
                """
            )
            conn.execute(
                """
                INSERT INTO document_parent_chunks (parent_id, document_id, page_number, section_title, full_text)
                VALUES
                ('parent_chunk_001', 'DOC-101', 1, 'Timetable Schedule', 'Full section text of parent chunk 1...'),
                ('parent_chunk_002', 'DOC-101', 2, 'Instructions', 'Full section text of parent chunk 2...')
                """
            )

        engine = HybridSearchEngine(db_manager=db)
        candidates = [
            SearchCandidate(chunk_id="c1", text="child text 1", parent_id="parent_chunk_001", document_id="DOC-101"),
            SearchCandidate(chunk_id="c2", text="child text 2", parent_id="parent_chunk_001", document_id="DOC-101"),
            SearchCandidate(chunk_id="c3", text="child text 3", parent_id="parent_chunk_002", document_id="DOC-101"),
        ]

        parents = engine.resolve_parent_chunks(candidates)
        # Should deduplicate to exactly 2 parents
        self.assertEqual(len(parents), 2)
        self.assertEqual(parents[0].parent_id, "parent_chunk_001")
        self.assertEqual(parents[0].full_text, "Full section text of parent chunk 1...")
        self.assertEqual(parents[0].child_chunk_ids, ["c1", "c2"])
        self.assertEqual(parents[1].parent_id, "parent_chunk_002")

        temp_dir.cleanup()


class TestCorrigendumLineageResolution(unittest.TestCase):
    """Verifies multi-version corrigendum lineage traversal, suppression, and authoritative tagging."""

    def test_multi_corrigendum_chain_suppression(self) -> None:
        """Verifies chain: Oct 10 (DOC-100) -> Oct 12 (DOC-102) -> Oct 15 (DOC-105).

        Oct 10 and Oct 12 MUST be suppressed, and Oct 15 MUST be tagged AUTHORITATIVE with banner.
        """
        passages = [
            ParentDocumentPassage(
                parent_id="p100",
                document_id="DOC-100",
                filename="original_timetable_oct10.pdf",
                effective_date="2026-10-10",
                full_text="CS501 exam will be held on Oct 14, 2026.",
                is_corrigendum=False,
            ),
            ParentDocumentPassage(
                parent_id="p102",
                document_id="DOC-102",
                filename="corrigendum_1_oct12.pdf",
                effective_date="2026-10-12",
                supersedes_doc_id="DOC-100",
                full_text="CS501 exam is postponed to Oct 18, 2026.",
                is_corrigendum=True,
            ),
            ParentDocumentPassage(
                parent_id="p105",
                document_id="DOC-105",
                filename="corrigendum_2_oct15.pdf",
                effective_date="2026-10-15",
                supersedes_doc_id="DOC-102",
                full_text="CS501 exam is rescheduled to Oct 22, 2026.",
                is_corrigendum=True,
                is_latest_corrigendum=True,
            ),
        ]

        resolver = CorrigendumLineageResolver()
        result = resolver.resolve_lineage(passages)

        # 1. Authoritative list must contain ONLY the terminal amendment (DOC-105)
        self.assertEqual(len(result.authoritative_passages), 1)
        authoritative = result.authoritative_passages[0]
        self.assertEqual(authoritative.document_id, "DOC-105")
        self.assertTrue(authoritative.is_authoritative)
        self.assertIn("AUTHORITATIVE ACTIVE CORRIGENDUM - DATED OCT 15, 2026", authoritative.override_banner)
        self.assertIn("Oct 22, 2026", authoritative.full_text)

        # 2. Suppressed list must contain DOC-100 and DOC-102
        suppressed_doc_ids = {s["document_id"] for s in result.suppressed_passages}
        self.assertEqual(suppressed_doc_ids, {"DOC-100", "DOC-102"})

        # 3. Chains discovered
        self.assertTrue(any("DOC-100 -> DOC-102 -> DOC-105" in c for c in result.chains))

    def test_oct15_corrigendum_overrides_oct10_timetable(self) -> None:
        """Explicitly tests that an Oct 15 corrigendum circular overrides an Oct 10 original exam timetable."""
        original_timetable = ParentDocumentPassage(
            parent_id="parent_timetable_oct10",
            document_id="DOC-TIMETABLE-OCT10",
            filename="Midterm_Timetable_Oct10.pdf",
            effective_date="2026-10-10",
            full_text="Official Exam Timetable: CS501 Database Management Systems is scheduled on 14-November-2026 (Morning).",
            is_corrigendum=False,
        )
        corrigendum_timetable = ParentDocumentPassage(
            parent_id="parent_corr_oct15",
            document_id="DOC-CORR-OCT15",
            filename="Corrigendum_CS501_Oct15.pdf",
            effective_date="2026-10-15",
            supersedes_doc_id="DOC-TIMETABLE-OCT10",
            full_text="CORRIGENDUM: In partial modification of the timetable dated 10-Oct-2026, CS501 is rescheduled to 22-November-2026.",
            is_corrigendum=True,
            is_latest_corrigendum=True,
        )

        resolver = CorrigendumLineageResolver()
        result = resolver.resolve_lineage([original_timetable, corrigendum_timetable])

        # Verify suppression of Oct 10 timetable
        self.assertEqual(len(result.authoritative_passages), 1)
        active_doc = result.authoritative_passages[0]
        self.assertEqual(active_doc.document_id, "DOC-CORR-OCT15")
        self.assertTrue(active_doc.is_authoritative)
        self.assertIn("22-November-2026", active_doc.full_text)
        self.assertIn("OCT 15, 2026", active_doc.override_banner)

        # Verify Oct 10 is marked suppressed
        self.assertEqual(len(result.suppressed_passages), 1)
        self.assertEqual(result.suppressed_passages[0]["document_id"], "DOC-TIMETABLE-OCT10")
        self.assertEqual(result.suppressed_passages[0]["superseded_by"], "DOC-CORR-OCT15")

    def test_lineage_resolution_with_sqlite_catalog(self) -> None:
        """Verifies lineage resolution using document_catalog supersedes_doc_id links in SQLite."""
        temp_dir = tempfile.TemporaryDirectory()
        db_path = os.path.join(temp_dir.name, "lineage_db.db")
        db = DatabaseManager(db_path=db_path)

        with db.get_connection() as conn:
            # Register Oct 10 notice
            db.register_document(
                document_id="DOC-FEES-01",
                filename="fee_notice_oct10.pdf",
                category="circulars",
                file_hash="hash_fee_01",
                effective_date="2026-10-10",
                is_corrigendum=False,
            )
            # Register Oct 28 extension superseding Oct 10
            db.register_document(
                document_id="DOC-FEES-02",
                filename="fee_extension_oct28.pdf",
                category="circulars",
                file_hash="hash_fee_02",
                effective_date="2026-10-28",
                is_corrigendum=True,
                supersedes_doc_id="DOC-FEES-01",
                is_latest_corrigendum=True,
            )

        with db.get_connection() as conn:
            resolver = CorrigendumLineageResolver(db_conn=conn)
            # Candidate passages contain both notices
            passages = [
                {"document_id": "DOC-FEES-01", "text": "Fee deadline: Oct 20"},
                {"document_id": "DOC-FEES-02", "text": "Fee deadline extended to Nov 20"},
            ]
            res = resolver.resolve_lineage(passages, db_conn=conn)

            self.assertEqual(len(res.authoritative_passages), 1)
            self.assertEqual(res.authoritative_passages[0]["document_id"], "DOC-FEES-02")
            self.assertTrue(res.authoritative_passages[0]["is_authoritative"])
            self.assertEqual(len(res.suppressed_passages), 1)
            self.assertEqual(res.suppressed_passages[0]["document_id"], "DOC-FEES-01")

        temp_dir.cleanup()


class TestHybridRetievalGrader(unittest.TestCase):
    """Tests for 3-Tier Hybrid Retrieval Grader."""

    def test_tier_1_auto_pass(self) -> None:
        """Verifies score >= 68% automatically passes without LLM invocation."""
        grader = HybridRetrievalGrader()
        # Test 72%
        res = grader.grade(query="Where is cabin 301?", confidence_score=0.72)
        self.assertEqual(res.tier, "TIER_1_PASS")
        self.assertTrue(res.pass_grade)
        self.assertEqual(res.action, "PROCEED")
        self.assertFalse(res.llm_called)

        # Test boundary at 68%
        res_boundary = grader.grade(confidence_score=68.0)
        self.assertEqual(res_boundary.tier, "TIER_1_PASS")
        self.assertTrue(res_boundary.pass_grade)

    def test_tier_2_groq_llm_check(self) -> None:
        """Verifies score in 60% - 67.9% invokes Groq sufficiency check."""
        grader = HybridRetrievalGrader()

        # Mock Groq client responding YES
        mock_groq = MagicMock()
        mock_response_yes = MagicMock()
        mock_response_yes.choices = [
            MagicMock(message=MagicMock(content="DECISION: YES | REASON: Contains faculty cabin details."))
        ]
        mock_groq.chat.completions.create.return_value = mock_response_yes
        grader.groq_client = mock_groq

        res_pass = grader.grade(
            query="Where is Dr. Sharma's cabin?",
            confidence_score=0.64,
            passages=[{"filename": "faculty.txt", "full_text": "Dr. Rajesh Sharma, Cabin 301"}],
        )
        self.assertEqual(res_pass.tier, "TIER_2_LLM_PASS")
        self.assertTrue(res_pass.pass_grade)
        self.assertEqual(res_pass.action, "PROCEED")
        self.assertTrue(res_pass.llm_called)

        # Mock Groq client responding NO
        mock_response_no = MagicMock()
        mock_response_no.choices = [
            MagicMock(message=MagicMock(content="DECISION: NO | REASON: Missing cabin number."))
        ]
        mock_groq.chat.completions.create.return_value = mock_response_no

        res_fail = grader.grade(
            query="Where is Dr. Sharma's cabin?",
            confidence_score=0.62,
            passages=[{"filename": "rules.txt", "full_text": "General faculty policy guidelines"}],
        )
        self.assertEqual(res_fail.tier, "TIER_2_LLM_FAIL")
        self.assertFalse(res_fail.pass_grade)
        self.assertEqual(res_fail.action, "RETRY")
        self.assertTrue(res_fail.llm_called)

    def test_tier_3_auto_fail(self) -> None:
        """Verifies score < 60% automatically fails and recommends RETRY."""
        grader = HybridRetrievalGrader()
        res = grader.grade(query="Random query", confidence_score=0.48)
        self.assertEqual(res.tier, "TIER_3_FAIL")
        self.assertFalse(res.pass_grade)
        self.assertEqual(res.action, "RETRY")
        self.assertFalse(res.llm_called)


if __name__ == "__main__":
    unittest.main()
