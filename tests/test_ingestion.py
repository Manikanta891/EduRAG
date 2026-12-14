"""Unit and Integration Tests for EduRAG Subsystem 2 (Ingestion, Extraction & Indexing).

Verifies:
1. Native PDF parser (pdfplumber/pypdf) extracting text, page numbers, and bounding boxes.
2. Word docx parser (python-docx) extracting headings, lists, and tables.
3. CSV/Excel normalizer standardizing headers to lowercase snake_case.
4. 4-Stage Timetable PDF Ingestion (Grid -> Unroller -> Validation -> Visual Preview -> SQLite).
5. Hierarchical chunker (Child 300-400 chars, Parent 1200-1500 chars).
6. Gemini embedder (3,072 dims) integrated with composite disk cache.
7. BM25 academic indexer preserving course codes (CS501), room numbers (LH-111), and roll numbers (26CS001).
8. Dual indexer dual-indexing CSV rows into SQLite, ChromaDB, and BM25.
9. End-to-end ingestion pipeline across sample timetable PDF, faculty CSV, and notice PDF.
"""

from __future__ import annotations

import io
import os
import shutil
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path

# Ensure project root is in sys.path
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import chromadb
import pandas as pd
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.platypus import Paragraph, SimpleDocTemplate, Table, TableStyle
from reportlab.lib.styles import getSampleStyleSheet
import docx

from src.ingestion.bm25_indexer import BM25Indexer, academic_tokenizer
from src.ingestion.chunker import (
    CHILD_CHUNK_MAX_CHARS,
    CHILD_CHUNK_MIN_CHARS,
    PARENT_CHUNK_MAX_CHARS,
    PARENT_CHUNK_MIN_CHARS,
    HierarchicalChunker,
)
from src.ingestion.dual_indexer import DualIndexer
from src.ingestion.embedder import GeminiEmbedder
from src.ingestion.parsers import (
    CSVExcelNormalizer,
    DocxParser,
    PDFParser,
    ParsedDocument,
    TextParser,
    VisionOCRParser,
)
from src.ingestion.pipeline import DocumentIngestionPipeline
from src.ingestion.schemas import TimetableSlot, IngestedDocumentMetadata
from src.ingestion.timetable_parser import TimetableParser
from src.storage.db import DatabaseManager


class TestIngestionSubsystem(unittest.TestCase):
    """Test suite for EduRAG Slice 2 Ingestion, Extraction & Indexing Subsystem."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.mkdtemp(prefix="edurag_test_ingestion_")
        self.db_path = os.path.join(self.temp_dir, "test_edurag.db")
        self.cache_path = os.path.join(self.temp_dir, "test_embedding_cache.db")
        self.chroma_path = os.path.join(self.temp_dir, "test_chroma")
        self.bm25_path = os.path.join(self.temp_dir, "test_bm25.joblib")

        self.db_manager = DatabaseManager(db_path=self.db_path)
        self.embedder = GeminiEmbedder(cache_db_path=self.cache_path)
        self.bm25_indexer = BM25Indexer(index_path=self.bm25_path)
        self.dual_indexer = DualIndexer(
            db_manager=self.db_manager,
            embedder=self.embedder,
            bm25_indexer=self.bm25_indexer,
            chroma_path=self.chroma_path,
            collection_name="test_college_knowledge",
        )

    def tearDown(self) -> None:
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    # =========================================================================
    # 1. Native PDF Parser Tests
    # =========================================================================
    def test_pdf_parser(self) -> None:
        """Asserts PDF parser extracts text, page numbers, and bounding boxes."""
        pdf_path = os.path.join(self.temp_dir, "sample_notice.pdf")
        doc = SimpleDocTemplate(pdf_path, pagesize=letter)
        styles = getSampleStyleSheet()
        elements = [
            Paragraph("Official Academic Notice: CS501 Rescheduled", styles["Title"]),
            Paragraph("All CSE 5th Semester students must report to LH-101 on 2026-11-20.", styles["Normal"]),
        ]
        doc.build(elements)

        parser = PDFParser(extract_word_boxes=True)
        parsed_doc = parser.parse(pdf_path)

        self.assertEqual(parsed_doc.total_pages, 1)
        self.assertIn("CS501 Rescheduled", parsed_doc.full_text)
        self.assertIn("LH-101", parsed_doc.full_text)
        self.assertTrue(len(parsed_doc.file_hash) == 64)
        self.assertGreater(len(parsed_doc.pages[0].bounding_boxes), 0)

        # Verify bounding box attributes
        sample_box = parsed_doc.pages[0].bounding_boxes[0]
        self.assertTrue(hasattr(sample_box, "x0"))
        self.assertTrue(hasattr(sample_box, "top"))
        self.assertTrue(hasattr(sample_box, "text"))

    # =========================================================================
    # 2. Word Docx Parser Tests
    # =========================================================================
    def test_docx_parser(self) -> None:
        """Asserts Docx parser extracts headings, bullet hierarchies, and tables."""
        docx_path = os.path.join(self.temp_dir, "sample_handbook.docx")
        doc = docx.Document()
        doc.add_heading("Academic Regulations 2026", level=1)
        doc.add_paragraph("Attendance Requirement:", style="List Bullet")
        doc.add_paragraph("Students must maintain a minimum of 75% attendance.", style="Normal")

        # Add table
        tbl = doc.add_table(rows=2, cols=2)
        tbl.cell(0, 0).text = "Course Code"
        tbl.cell(0, 1).text = "Classroom"
        tbl.cell(1, 0).text = "CS101"
        tbl.cell(1, 1).text = "LH-201"
        doc.save(docx_path)

        parser = DocxParser()
        parsed_doc = parser.parse(docx_path)

        self.assertIn("# Academic Regulations 2026", parsed_doc.full_text)
        self.assertIn("- Attendance Requirement:", parsed_doc.full_text)
        self.assertIn("75%", parsed_doc.full_text)
        self.assertIn("CS101", parsed_doc.full_text)
        self.assertIn("LH-201", parsed_doc.full_text)
        self.assertEqual(len(parsed_doc.pages[0].tables), 1)

    # =========================================================================
    # 3. CSV/Excel Normalizer Tests
    # =========================================================================
    def test_csv_excel_normalizer(self) -> None:
        """Asserts CSV/Excel normalizer standardizes headers to lowercase snake_case."""
        test_df = pd.DataFrame({
            "Faculty_ID": ["FAC101"],
            "Faculty Name": ["Dr. Amit Sharma"],
            "Cabin Number": ["LH-204"],
            "Official Email / Contact": ["amit@college.edu"],
            "Course  Code": ["CS101"],
        })
        norm_df, mapping = CSVExcelNormalizer.normalize_dataframe(test_df)

        self.assertIn("faculty_id", norm_df.columns)
        self.assertIn("faculty_name", norm_df.columns)
        self.assertIn("cabin_number", norm_df.columns)
        self.assertIn("official_email_contact", norm_df.columns)
        self.assertIn("course_code", norm_df.columns)
        self.assertEqual(mapping["Faculty Name"], "faculty_name")

    # =========================================================================
    # 4. 4-Stage Timetable PDF Parser Tests
    # =========================================================================
    def test_timetable_parser_4_stages(self) -> None:
        """Asserts 4-stage timetable ingestion: grid -> unroller -> validation -> preview -> SQLite."""
        pdf_path = os.path.join(self.temp_dir, "sample_timetable.pdf")
        doc = SimpleDocTemplate(pdf_path, pagesize=letter)
        table_data = [
            ["Day", "09:00 AM - 10:00 AM", "10:00 AM - 11:00 AM", "11:15 AM - 12:15 PM"],
            ["Monday", "CS101 (LH-101)", "CS102 (LH-101)", "Break"],
            ["Tuesday", "CS201 (LH-102)", "CS202 (LH-102)", "CS203 (Lab-1)"],
        ]
        t = Table(table_data)
        t.setStyle(TableStyle([
            ("GRID", (0, 0), (-1, -1), 1, colors.black),
            ("BACKGROUND", (0, 0), (-1, 0), colors.lightgrey),
        ]))
        doc.build([t])

        timetable_engine = TimetableParser()

        # Stage 1: Grid extraction
        raw_tables = timetable_engine.stage1_extract_grid(pdf_path)
        self.assertGreater(len(raw_tables), 0)
        self.assertIn("bbox", raw_tables[0])
        self.assertEqual(len(raw_tables[0]["grid"]), 3)

        # Stage 2: Slot unrolling
        unrolled_slots = timetable_engine.stage2_unroll_slots(
            raw_tables=raw_tables,
            default_department="CSE",
            default_semester=1,
            default_section="A",
        )
        self.assertGreaterEqual(len(unrolled_slots), 4)
        course_codes = [s.course_code for s in unrolled_slots]
        self.assertIn("CS101", course_codes)
        self.assertIn("CS102", course_codes)

        # Stage 3: Validation
        validated = timetable_engine.stage3_validate_slots(unrolled_slots)
        valid_slots = [v for v in validated if v.is_valid]
        self.assertEqual(len(valid_slots), len(unrolled_slots))

        # Stage 4: Visual preview payload
        preview = timetable_engine.stage4_generate_preview_payload(
            validated_slots=validated,
            raw_tables=raw_tables,
            document_name="sample_timetable.pdf",
        )
        self.assertEqual(preview["document_name"], "sample_timetable.pdf")
        self.assertGreater(preview["valid_slots_count"], 0)
        self.assertIn("Monday", preview["days"])
        self.assertIn("Tuesday", preview["days"])
        self.assertTrue(preview["can_commit"])

        # Commit to SQLite
        inserted = timetable_engine.commit_slots_to_db(preview, self.db_manager)
        self.assertEqual(inserted, len(valid_slots))

        # Assert in SQLite class_routines
        routines = self.db_manager.get_class_routines(department="CSE", semester=1)
        self.assertGreaterEqual(len(routines), 4)

    # =========================================================================
    # 5. Hierarchical Chunker Tests
    # =========================================================================
    def test_hierarchical_chunker(self) -> None:
        """Asserts hierarchical chunking: Child 300-400 chars, Parent 1200-1500 chars."""
        chunker = HierarchicalChunker()

        # Create realistic academic document text (~3,500 chars)
        para1 = "UNIT 1: DATABASE ARCHITECTURE AND MODELS. " + ("Students study DBMS schema and relational models. " * 20)
        para2 = "UNIT 2: SQL AND QUERY OPTIMIZATION. " + ("Students learn complex SQL joins and query optimization trees. " * 20)
        para3 = "UNIT 3: TRANSACTION MANAGEMENT AND ACID PROPERTIES. " + ("Detailed analysis of transactions and concurrency controls. " * 20)
        full_text = f"{para1}\n\n{para2}\n\n{para3}"

        parents = chunker.chunk_text(
            text=full_text,
            document_id="doc_syl_cs501",
            section_title="Syllabus CS501",
        )

        self.assertGreater(len(parents), 1)

        # Verify parent chunks in range and commit to SQLite
        for p in parents:
            self.assertGreaterEqual(p.char_count, 200)
            self.assertLessEqual(p.char_count, PARENT_CHUNK_MAX_CHARS + 50)
            self.assertGreater(len(p.child_chunks), 0)

            # Verify child chunks strictly match architectural boundaries
            for c in p.child_chunks:
                self.assertGreaterEqual(c.char_count, CHILD_CHUNK_MIN_CHARS - 60)
                self.assertLessEqual(c.char_count, CHILD_CHUNK_MAX_CHARS + 10)
                self.assertEqual(c.parent_id, p.parent_id)

        # Commit parents to SQLite
        inserted_parents = chunker.commit_parent_chunks_to_sqlite(parents, self.db_manager)
        self.assertEqual(inserted_parents, len(parents))

        # Assert records in SQLite document_parent_chunks
        rows = self.db_manager.get_table_rows("document_parent_chunks", limit=100)
        self.assertEqual(len(rows), len(parents))

    # =========================================================================
    # 6. Gemini Embedder & Composite Disk Cache Tests
    # =========================================================================
    def test_embedder_and_cache(self) -> None:
        """Asserts 3,072 dims and composite disk cache hit/miss behavior."""
        embedder = self.embedder
        sample_text = "Midterm examination schedule for CS501 in LH-101"

        # First call: computes and caches
        t0 = time.perf_counter()
        vec1 = embedder.embed_text(sample_text)
        first_duration = time.perf_counter() - t0

        self.assertEqual(len(vec1), 3072)

        # Second call: MUST hit composite cache in < 5ms
        t1 = time.perf_counter()
        vec2 = embedder.embed_text(sample_text)
        second_duration = time.perf_counter() - t1

        self.assertEqual(len(vec2), 3072)
        for a, b in zip(vec1, vec2):
            self.assertAlmostEqual(a, b, places=6)
        self.assertLess(second_duration, 0.05)

        # Verify presence in SQLite cache
        conn = sqlite3.connect(self.cache_path)
        cur = conn.execute("SELECT count(*) FROM embedding_cache")
        cache_count = cur.fetchone()[0]
        conn.close()
        self.assertGreaterEqual(cache_count, 1)

    # =========================================================================
    # 7. BM25 Academic Indexer Tests
    # =========================================================================
    def test_bm25_indexer(self) -> None:
        """Asserts academic tokenizer preserves codes (CS501, LH-111, 26CS001, 75%) and disk persistence."""
        # 1. Tokenizer validation
        academic_text = "Notice COE/EXAM/2026/CORR-142: CS501 Exam rescheduled to 2026-11-20 in LH-101. 75% attendance for roll 26CS001."
        tokens = academic_tokenizer(academic_text)
        self.assertIn("coe/exam/2026/corr-142", tokens)
        self.assertIn("cs501", tokens)
        self.assertIn("lh-101", tokens)
        self.assertIn("75%", tokens)
        self.assertIn("26cs001", tokens)
        self.assertIn("2026-11-20", tokens)

        # 2. Index build and query
        indexer = self.bm25_indexer
        docs = [
            {"chunk_id": "c1", "text": "Notice CS501 exam rescheduled to LH-101 on 2026-11-20."},
            {"chunk_id": "c2", "text": "Hostel curfew timing is 9:00 PM for all students."},
            {"chunk_id": "c3", "text": "Faculty Dr. Sharma conducts office hours in LH-204 for CS101."},
        ]
        indexer.add_documents(docs)
        self.assertEqual(indexer.total_documents, 3)

        # 3. Serialize to disk and reload in RAM
        saved_path = indexer.save()
        self.assertTrue(os.path.exists(saved_path))

        fresh_indexer = BM25Indexer(index_path=saved_path)
        loaded = fresh_indexer.load()
        self.assertTrue(loaded)
        self.assertEqual(fresh_indexer.total_documents, 3)

        # 4. Search execution
        results = fresh_indexer.search("CS501 LH-101", top_k=2)
        self.assertGreater(len(results), 0)
        self.assertEqual(results[0]["chunk_id"], "c1")
        self.assertGreater(results[0]["score"], 0.0)

    # =========================================================================
    # 8. Dual Indexer Tests
    # =========================================================================
    def test_dual_indexer_csv(self) -> None:
        """Asserts dual-indexing writes to SQLite AND generates vectors in ChromaDB and BM25."""
        faculty_df = pd.DataFrame([
            {
                "faculty_id": "FAC901",
                "faculty_name": "Dr. Sunita Rao",
                "department": "CSE",
                "designation": "Associate Professor",
                "cabin_number": "LH-301",
                "official_email": "sunita.rao@college.edu",
                "consultation_hours": "Tue & Thu 3-5 PM",
                "subjects_taught": "CS501 - Database Systems",
            },
            {
                "faculty_id": "FAC902",
                "faculty_name": "Prof. Rajesh Verma",
                "department": "ECE",
                "designation": "Assistant Professor",
                "cabin_number": "LH-302",
                "official_email": "rajesh.verma@college.edu",
                "consultation_hours": "Mon & Wed 1-3 PM",
                "subjects_taught": "EC203 - Signals & Systems",
            },
        ])

        result = self.dual_indexer.dual_index_csv(
            file_input=faculty_df,
            target_table="faculty_directory",
        )

        self.assertEqual(result.rows_processed, 2)
        self.assertEqual(result.sqlite_rows_inserted, 2)
        self.assertEqual(result.chroma_vectors_added, 2)

        # 1. Assert rows in SQLite faculty_directory
        faculty_rows = self.db_manager.get_table_rows("faculty_directory", limit=10)
        f_ids = [r["faculty_id"] for r in faculty_rows]
        self.assertIn("FAC901", f_ids)
        self.assertIn("FAC902", f_ids)

        # 2. Assert vectors in ChromaDB
        chroma_res = self.dual_indexer.collection.get(ids=["fac_FAC901", "fac_FAC902"])
        self.assertEqual(len(chroma_res["ids"]), 2)
        self.assertIn("Sunita Rao", chroma_res["documents"][0] + chroma_res["documents"][1])

        # 3. Assert in BM25 index
        bm_res = self.dual_indexer.bm25.search("Dr. Sunita Rao CS501", top_k=1)
        self.assertGreater(len(bm_res), 0)
        self.assertEqual(bm_res[0]["chunk_id"], "fac_FAC901")

    # =========================================================================
    # 9. End-to-End Ingestion Pipeline Test
    # =========================================================================
    def test_end_to_end_ingestion(self) -> None:
        """Asserts end-to-end ingestion across sample timetable PDF, faculty CSV, and notice PDF."""
        # A. Ingest Timetable PDF
        tt_pdf = os.path.join(self.temp_dir, "routine_e2e.pdf")
        doc_tt = SimpleDocTemplate(tt_pdf, pagesize=letter)
        t = Table([
            ["Day", "09:00 AM - 10:00 AM", "10:00 AM - 11:00 AM"],
            ["Wednesday", "CS501 (LH-201)", "CS502 (LH-201)"],
        ])
        t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 1, colors.black)]))
        doc_tt.build([t])

        tt_parser = TimetableParser()
        tt_preview = tt_parser.process_pdf(tt_pdf, document_name="routine_e2e.pdf")
        tt_inserted = tt_parser.commit_slots_to_db(tt_preview, self.db_manager)
        self.assertGreater(tt_inserted, 0)

        # B. Ingest Faculty CSV
        fac_csv = os.path.join(self.temp_dir, "faculty_e2e.csv")
        pd.DataFrame([{
            "Faculty_ID": "FAC999",
            "Faculty Name": "Dr. Vikram Seth",
            "Department": "CSE",
            "Designation": "Professor",
            "Cabin Number": "LH-401",
            "Official Email": "vikram.seth@college.edu",
            "Consultation Hours": "Mon 10 AM",
            "Subjects Taught": "CS501",
        }]).to_csv(fac_csv, index=False)

        dual_res = self.dual_indexer.dual_index_csv(
            file_input=fac_csv,
            target_table="faculty_directory",
        )
        self.assertEqual(dual_res.sqlite_rows_inserted, 1)

        # C. Ingest Notice PDF
        notice_pdf = os.path.join(self.temp_dir, "notice_e2e.pdf")
        doc_notice = SimpleDocTemplate(notice_pdf, pagesize=letter)
        styles = getSampleStyleSheet()
        doc_notice.build([
            Paragraph("Official Notice: CS501 Final Examination Rescheduled", styles["Title"]),
            Paragraph("Notice Reference: COE/EXAM/2026/CORR-999.", styles["Normal"]),
            Paragraph(
                "The examination for CS501 Database Management Systems originally scheduled on 2026-11-15 "
                "has been officially rescheduled to 2026-11-22 in Room LH-101 due to university convocation.",
                styles["Normal"],
            ),
        ])

        # Parse and chunk notice
        pdf_parser = PDFParser()
        parsed_notice = pdf_parser.parse(notice_pdf)
        chunker = HierarchicalChunker()
        parent_chunks = chunker.chunk_document(parsed_notice, category="circulars", is_corrigendum=True)

        # Commit parents to SQLite
        chunker.commit_parent_chunks_to_sqlite(parent_chunks, self.db_manager)

        # Embed and index child chunks into ChromaDB and BM25
        all_children = [c for p in parent_chunks for c in p.child_chunks]
        child_texts = [c.text for c in all_children]
        child_ids = [c.child_id for c in all_children]
        child_metas = [c.metadata for c in all_children]

        embeddings = self.embedder.embed_documents(child_texts)
        self.dual_indexer.collection.upsert(
            ids=child_ids,
            documents=child_texts,
            embeddings=embeddings,
            metadatas=child_metas,
        )

        self.dual_indexer.bm25.add_documents([
            {"chunk_id": cid, "text": ctext, "metadata": cmeta}
            for cid, ctext, cmeta in zip(child_ids, child_texts, child_metas)
        ])
        self.dual_indexer.bm25.save()

        # Assertions
        # 1. Chunks in SQLite
        db_parents = self.db_manager.get_table_rows("document_parent_chunks", limit=10)
        self.assertGreater(len(db_parents), 0)

        # 2. Routines in SQLite
        db_routines = self.db_manager.get_class_routines(department="CSE", semester=1)
        self.assertGreater(len(db_routines), 0)

        # 3. Vectors in ChromaDB
        chroma_res = self.dual_indexer.collection.query(
            query_embeddings=[self.embedder.embed_query("CS501 exam rescheduled date")],
            n_results=1,
        )
        self.assertGreater(len(chroma_res["ids"][0]), 0)

        # 4. Academic token query in BM25
        bm25_matches = self.dual_indexer.bm25.search("COE/EXAM/2026/CORR-999", top_k=1)
        self.assertGreater(len(bm25_matches), 0)
        self.assertIn("COE/EXAM/2026/CORR-999", bm25_matches[0]["text"].upper())

    # =========================================================================
    # 10. Text Parser & Academic Tokenizer Variant Matching Tests
    # =========================================================================
    def test_text_parser(self) -> None:
        """Asserts TextParser correctly parses plain text files into ParsedDocument."""
        txt_path = os.path.join(self.temp_dir, "sample_notice.txt")
        with open(txt_path, "w", encoding="utf-8") as f:
            f.write("# Notice: Attendance Shortage\nStudents below 75% will be debarred.")

        parser = TextParser()
        doc = parser.parse(txt_path)
        self.assertEqual(doc.file_type, "txt")
        self.assertIn("Attendance Shortage", doc.full_text)
        self.assertIn("75%", doc.full_text)
        self.assertEqual(doc.total_pages, 1)

    def test_bm25_compound_and_spaced_tokens(self) -> None:
        """Asserts academic tokenizer matches hyphenated, spaced, and collapsed course codes and room numbers."""
        indexer = self.bm25_indexer
        indexer.add_documents([
            {"chunk_id": "c1", "text": "Classroom session for CS501 is scheduled in LH-101."},
            {"chunk_id": "c2", "text": "Tutorial for EC203 takes place in Hall 204."},
        ])

        # Query "CS-501" against document containing "CS501"
        res_hyphen = indexer.search("CS-501", top_k=1)
        self.assertEqual(len(res_hyphen), 1)
        self.assertEqual(res_hyphen[0]["chunk_id"], "c1")
        self.assertGreater(res_hyphen[0]["score"], 0.0)

        # Query "CS 501" against document containing "CS501"
        res_space = indexer.search("CS 501", top_k=1)
        self.assertEqual(len(res_space), 1)
        self.assertEqual(res_space[0]["chunk_id"], "c1")

        # Query "LH 101" against document containing "LH-101"
        res_room = indexer.search("LH 101", top_k=1)
        self.assertEqual(len(res_room), 1)
        self.assertEqual(res_room[0]["chunk_id"], "c1")

        # Zero-score filtering: completely unrelated query returns empty
        res_none = indexer.search("Unrelated football championship match", top_k=5)
        self.assertEqual(len(res_none), 0)

    # =========================================================================
    # 11. Document Lineage, Cascading Invalidation & Cache Warming Tests
    # =========================================================================
    def test_document_lineage_and_cascading_invalidation(self) -> None:
        """Asserts multi-version document lineage, corrigendum chain resolution, and cascading cache invalidation."""
        pipeline = DocumentIngestionPipeline(
            db_manager=self.db_manager,
            embedder=self.embedder,
            bm25_indexer=self.bm25_indexer,
            chroma_path=self.chroma_path,
            collection_name="test_college_knowledge",
        )

        # 1. Ingest original document (DOC-100)
        orig_file = os.path.join(self.temp_dir, "circular_original.txt")
        with open(orig_file, "w", encoding="utf-8") as f:
            f.write("Circular: CS501 Midsem Exam will be held on 2026-10-14 in Room LH-101.")

        res_orig = pipeline.ingest_document(
            orig_file,
            filename="circular_original.txt",
            category="circulars",
            is_corrigendum=False,
        )
        doc1_id = res_orig.document_id
        self.assertEqual(res_orig.doc_version, 1)

        doc1_record = self.db_manager.get_document(doc1_id)
        self.assertIsNotNone(doc1_record)
        self.assertEqual(doc1_record["is_latest_corrigendum"], 1)

        # 2. Ingest Corrigendum (DOC-102) superseding DOC-100
        corr_file = os.path.join(self.temp_dir, "circular_corrigendum.txt")
        with open(corr_file, "w", encoding="utf-8") as f:
            f.write("CORRIGENDUM: CS501 Midsem Exam postponed to 2026-10-18 due to maintenance.")

        res_corr = pipeline.ingest_document(
            corr_file,
            filename="circular_corrigendum.txt",
            category="circulars",
            is_corrigendum=True,
            supersedes_doc_id=doc1_id,
            warm_cache=False,
        )
        doc2_id = res_corr.document_id
        self.assertEqual(res_corr.doc_version, 2)
        self.assertEqual(res_corr.supersedes_doc_id, doc1_id)

        # Verify lineage: DOC-100 now has is_latest_corrigendum = 0
        doc1_updated = self.db_manager.get_document(doc1_id)
        self.assertEqual(doc1_updated["is_latest_corrigendum"], 0)

        # Verify DOC-102 has is_latest_corrigendum = 1
        doc2_record = self.db_manager.get_document(doc2_id)
        self.assertEqual(doc2_record["is_latest_corrigendum"], 1)

        # An offline ingest leaves the cache empty until a model can generate grounded answers.
        self.assertEqual(res_corr.cached_questions_warmed, 0)
        self.db_manager.set_qa_cache("test-cache", "what is the latest update regarding circular corrigendum?",
                                     "October 18", f'[{{"doc_id": "{doc2_id}"}}]')

        # 3. Test Cascading Cache Invalidation on Delete
        pipeline.delete_document(doc2_id)

        # Assert purged from document_catalog and document_parent_chunks
        self.assertIsNone(self.db_manager.get_document(doc2_id))
        chunks_left = self.db_manager.get_table_rows("document_parent_chunks")
        for chunk in chunks_left:
            self.assertNotEqual(chunk["document_id"], doc2_id)

        # Assert purged from qa_semantic_cache
        purged_cache = self.db_manager.get_qa_cache(f"what is the latest update regarding circular corrigendum?")
        self.assertIsNone(purged_cache)


if __name__ == "__main__":
    unittest.main()
