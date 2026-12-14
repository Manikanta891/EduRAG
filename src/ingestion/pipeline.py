"""Unified Document Ingestion & Lifecycle Pipeline for EduRAG (Subsystem 2).

Orchestrates data readiness across formats:
1. Document Catalog & Hash Validator (SHA-256 deduplication).
2. Multi-Format Parsers (PDF, DOCX, CSV, TXT, Multimodal Vision).
3. Hierarchical Chunker (Child 300-400 chars, Parent 1,200-1,500 chars).
4. Dual Indexing (SQLite relational + ChromaDB 3,072-dim vectors + RAM/Disk BM25).
5. Multi-Version Document & Corrigendum Lineage Tracking.
6. Cascading Cache Invalidation (qa_semantic_cache, ChromaDB, BM25).
7. Offline Cache Warming (pre-generates top 5 anticipated questions for notices).
"""

from __future__ import annotations

import io
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, BinaryIO, Dict, List, Optional, Tuple, Union

import chromadb
import httpx

try:
    import httpx2
    _EMBEDDING_TIMEOUT_ERRORS: Tuple[type[BaseException], ...] = (
        httpx.TimeoutException,
        httpx2.TimeoutException,
        TimeoutError,
    )
except ImportError:
    _EMBEDDING_TIMEOUT_ERRORS = (httpx.TimeoutException, TimeoutError)

from src.ingestion.bm25_indexer import BM25Indexer
from src.ingestion.chunker import HierarchicalChunker, ParentChunk
from src.ingestion.dual_indexer import DualIndexer
from src.ingestion.embedder import GeminiEmbedder
from src.ingestion.parsers import (
    CSVExcelNormalizer,
    DocxParser,
    PDFParser,
    ParsedDocument,
    TextParser,
    VisionOCRParser,
    compute_file_hash,
)
from src.ingestion.schemas import IngestedDocumentMetadata
from src.ingestion.timetable_parser import TimetableParser
from src.storage.db import DatabaseManager

logger = logging.getLogger(__name__)


@dataclass
class DocumentIngestionResult:
    """Detailed telemetry and metadata of a completed document ingestion operation."""
    document_id: str
    filename: str
    category: str
    file_hash: str
    doc_version: int
    is_corrigendum: bool
    supersedes_doc_id: Optional[str]
    parent_chunks_count: int
    child_chunks_count: int
    total_characters: int
    chroma_vectors_added: int
    bm25_documents_indexed: int
    cached_questions_warmed: int
    is_duplicate: bool = False
    details: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "document_id": self.document_id,
            "filename": self.filename,
            "category": self.category,
            "file_hash": self.file_hash[:12] + "...",
            "doc_version": self.doc_version,
            "is_corrigendum": self.is_corrigendum,
            "supersedes_doc_id": self.supersedes_doc_id,
            "parent_chunks_count": self.parent_chunks_count,
            "child_chunks_count": self.child_chunks_count,
            "total_characters": self.total_characters,
            "chroma_vectors_added": self.chroma_vectors_added,
            "bm25_documents_indexed": self.bm25_documents_indexed,
            "cached_questions_warmed": self.cached_questions_warmed,
            "is_duplicate": self.is_duplicate,
        }


class DocumentIngestionPipeline:
    """Master pipeline managing end-to-end document ingestion, extraction, and indexing."""

    def __init__(
        self,
        db_manager: Optional[DatabaseManager] = None,
        embedder: Optional[GeminiEmbedder] = None,
        bm25_indexer: Optional[BM25Indexer] = None,
        chroma_path: Optional[str] = None,
        collection_name: str = "edurag_college_knowledge",
        collection=None,
    ) -> None:
        from src.config.settings import get_settings

        self.db = db_manager or DatabaseManager()
        chroma_path = chroma_path or str(get_settings().resolved_chroma_db_path)
        self.embedder = embedder or GeminiEmbedder()
        self.bm25 = bm25_indexer or BM25Indexer()
        self.dual_indexer = None
        if collection is None:
            self.dual_indexer = DualIndexer(
                db_manager=self.db, embedder=self.embedder, bm25_indexer=self.bm25,
                chroma_path=chroma_path, collection_name=collection_name,
            )
            collection = self.dual_indexer.collection

        self.chunker = HierarchicalChunker()
        self.pdf_parser = PDFParser(extract_word_boxes=True)
        self.docx_parser = DocxParser()
        self.text_parser = TextParser()
        self.vision_parser = VisionOCRParser()
        self.timetable_parser = TimetableParser()

        # Chroma collection reference
        self.collection = collection

    def ingest_document(
        self,
        file_input: Union[str, Path, bytes, BinaryIO],
        filename: str,
        category: str = "general",
        department: str = "ALL",
        is_corrigendum: bool = False,
        supersedes_doc_id: Optional[str] = None,
        drive_view_url: str = "",
        force_reindex: bool = False,
        warm_cache: bool = True,
        stage_document_id: Optional[str] = None,
        section: Optional[str] = None,
        dense: bool = True,
        allow_embedding_timeout: bool = False,
    ) -> DocumentIngestionResult:
        """Processes and indexes a document through the complete Subsystem 2 pipeline."""
        file_hash = compute_file_hash(file_input)

        # 1. Document Catalog & Deduplication Hash Check
        existing_doc = self.db.get_document_by_hash(file_hash)
        if existing_doc and not force_reindex and not stage_document_id:
            logger.info(f"Document with hash {file_hash[:12]} already exists as {existing_doc['document_id']}.")
            return DocumentIngestionResult(
                document_id=existing_doc["document_id"],
                filename=existing_doc["filename"],
                category=existing_doc["category"],
                file_hash=file_hash,
                doc_version=existing_doc["doc_version"],
                is_corrigendum=bool(existing_doc["is_corrigendum"]),
                supersedes_doc_id=existing_doc["supersedes_doc_id"],
                parent_chunks_count=0,
                child_chunks_count=0,
                total_characters=0,
                chroma_vectors_added=0,
                bm25_documents_indexed=0,
                cached_questions_warmed=0,
                is_duplicate=True,
                details={"message": "Document skipped due to SHA-256 hash match."},
            )

        # 2. Lineage & Versioning
        doc_version = 1
        if supersedes_doc_id:
            old_doc = self.db.get_document(supersedes_doc_id)
            if old_doc:
                doc_version = old_doc.get("doc_version", 1) + 1
                # If replacing a document, trigger cascading cache invalidation for the old version
                if not stage_document_id:
                    self.invalidate_document_cache(supersedes_doc_id)

        doc_id = stage_document_id or f"DOC_{file_hash[:8].upper()}"

        # 3. Format Parsing
        ext = Path(filename).suffix.lower()
        if ext == ".pdf":
            parsed_doc = self.pdf_parser.parse(file_input, filename=filename)
            if not parsed_doc.full_text.strip():
                parsed_doc = self.vision_parser.parse(file_input, filename=filename)
        elif ext == ".docx":
            parsed_doc = self.docx_parser.parse(file_input, filename=filename)
        elif ext in [".txt", ".md"]:
            parsed_doc = self.text_parser.parse(file_input, filename=filename)
        elif ext in [".png", ".jpg", ".jpeg"]:
            parsed_doc = self.vision_parser.parse(file_input, filename=filename)
        else:
            # Default text parser
            parsed_doc = self.text_parser.parse(file_input, filename=filename)

        if stage_document_id and (not parsed_doc.full_text.strip()
                                  or parsed_doc.metadata.get("engine") == "vision_unavailable"):
            raise ValueError("The uploaded document could not be transcribed.")
        # 4. Register in Document Catalog
        self.db.register_document(
            document_id=doc_id,
            filename=filename,
            category=category,
            file_hash=file_hash,
            drive_view_url=drive_view_url or f"https://drive.google.com/file/d/{doc_id}/view",
            department=department,
            doc_version=doc_version,
            academic_scheme="2026_SCHEME",
            is_corrigendum=is_corrigendum,
            supersedes_doc_id=supersedes_doc_id,
            is_latest_corrigendum=True,
            section=section,
            is_active=stage_document_id is None,
        )

        # 5. Two-Tier Hierarchical Chunking
        parent_chunks = self.chunker.chunk_document(
            document=parsed_doc,
            category=category,
            is_corrigendum=is_corrigendum,
            extra_metadata={
                "document_id": doc_id,
                "filename": filename,
                "category": category,
                "department": department,
                "is_corrigendum": is_corrigendum,
                "doc_version": doc_version,
            },
        )

        # 6. Save Parent Chunks to SQLite document_parent_chunks
        parents_saved = self.chunker.commit_parent_chunks_to_sqlite(parent_chunks, self.db)

        # 7. Collect Child Chunks for Search Indexing
        all_child_chunks = [c for p in parent_chunks for c in p.child_chunks]
        child_texts = [c.text for c in all_child_chunks]
        child_ids = [c.child_id for c in all_child_chunks]
        child_metas = [
            {
                "document_id": doc_id,
                "parent_id": c.parent_id,
                "filename": filename,
                "category": category,
                "department": department,
                "is_corrigendum": is_corrigendum,
                "doc_version": doc_version,
                "page_number": c.page_number or 1,
                "section_title": c.section_title or "General",
            }
            for c in all_child_chunks
        ]

        vectors_added = 0
        bm25_added = 0

        if all_child_chunks:
            # 8. Dense Vector Embeddings (3,072-dim) -> ChromaDB
            if dense:
                try:
                    embeddings = self.embedder.embed_documents(child_texts, task_type="retrieval_document")
                except _EMBEDDING_TIMEOUT_ERRORS:
                    if not allow_embedding_timeout:
                        raise
                    logger.warning("Embedding timed out for %s. Continuing with BM25 indexing.", doc_id)
                else:
                    self.collection.upsert(
                        ids=child_ids,
                        documents=child_texts,
                        embeddings=embeddings,
                        metadatas=child_metas,
                    )
                    vectors_added = len(child_ids)

            # 9. Sparse BM25 Indexing -> RAM & Joblib Disk Binary
            bm25_docs = [
                {"chunk_id": cid, "text": ctext, "metadata": cmeta}
                for cid, ctext, cmeta in zip(child_ids, child_texts, child_metas)
            ]
            bm25_added = self.bm25.add_documents(bm25_docs)
            self.bm25.save()

        # 10. Post-Ingestion Triggers: Offline Cache Warming for Notices/Circulars
        warmed_count = 0
        if warm_cache and category in ["circulars", "notices", "schedules"]:
            warmed_count = self.warm_offline_cache(doc_id)

        return DocumentIngestionResult(
            document_id=doc_id,
            filename=filename,
            category=category,
            file_hash=file_hash,
            doc_version=doc_version,
            is_corrigendum=is_corrigendum,
            supersedes_doc_id=supersedes_doc_id,
            parent_chunks_count=parents_saved,
            child_chunks_count=len(all_child_chunks),
            total_characters=parsed_doc.total_chars,
            chroma_vectors_added=vectors_added,
            bm25_documents_indexed=bm25_added,
            cached_questions_warmed=warmed_count,
            is_duplicate=False,
            details={"engine": parsed_doc.metadata.get("engine", "default")},
        )

    def invalidate_document_cache(self, document_id: str) -> Dict[str, int]:
        """Cascading Cache Invalidation (Architecture Invariant 8).
        
        Purges document from:
        1. qa_semantic_cache
        2. ChromaDB vector storage
        3. BM25 RAM/Disk inverted index
        """
        # A. Semantic cache purge
        qa_purged = self.db.invalidate_qa_cache_by_source(document_id)

        # B. ChromaDB vectors purge
        try:
            self.collection.delete(where={"document_id": document_id})
        except Exception as e:
            logger.debug(f"Chroma delete error for {document_id}: {e}")

        # C. BM25 inverted index purge
        bm25_purged = self.bm25.delete_by_document_id(document_id)
        if bm25_purged > 0:
            self.bm25.save()

        logger.info(f"Cascading Invalidation for {document_id}: {qa_purged} QA cache rows, {bm25_purged} BM25 tokens.")
        return {"qa_purged": qa_purged, "bm25_purged": bm25_purged}

    def delete_document(self, document_id: str) -> bool:
        """Permanently deletes document from SQLite catalog, cascading to chunks, cache, Chroma, and BM25."""
        self.invalidate_document_cache(document_id)
        return self.db.delete_document(document_id)

    def warm_offline_cache(self, document_id: str) -> int:
        """Prepare source-supported questions using the configured model."""
        from src.ingestion.notice_publishing import NoticePublisher

        return NoticePublisher(self.db, embedder=self.embedder, bm25=self.bm25).warm(document_id)
