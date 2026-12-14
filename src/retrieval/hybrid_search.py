"""Parallel Hybrid Search & Reciprocal Rank Fusion (RRF) for EduRAG (Subsystem 4).

Features:
1. Parallel asynchronous execution: asyncio.gather(search_chroma(), search_bm25()).
2. Reciprocal Rank Fusion (RRF, k=60) merging dense and sparse ranks.
3. +20% RRF score bump for chunks with is_corrigendum == 1.
4. Top-8 child chunk selection.
5. Resolves winning child chunks to unique parent chunks from SQLite document_parent_chunks.
6. Automatic corrigendum lineage suppression and authoritative tagging.
7. 3-tier hybrid grading integration.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sqlite3
import time
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

import chromadb

from src.ingestion.bm25_indexer import BM25Indexer
from src.ingestion.embedder import GeminiEmbedder
from src.retrieval.contracts import (
    GraderResult,
    ParentDocumentPassage,
    RetrievalContextResult,
    SearchCandidate,
)
from src.retrieval.corrigendum_lineage import (
    CorrigendumLineageResolver,
    format_override_banner,
)
from src.retrieval.grader import HybridRetrievalGrader
from src.storage.db import DatabaseManager

logger = logging.getLogger(__name__)

RRF_K = 60
CORRIGENDUM_BOOST_MULTIPLIER = 1.20
DEFAULT_RETRIEVAL_TIMEOUT = float(os.getenv("RETRIEVAL_TIMEOUT_SECONDS", "1.5"))


def compute_rrf_score(rank: int, k: int = RRF_K) -> float:
    """Computes RRF score component for a 1-based rank: 1 / (k + rank)."""
    return 1.0 / (float(k) + float(rank))


def fuse_ranks(
    dense_candidates: Sequence[Dict[str, Any]],
    sparse_candidates: Sequence[Dict[str, Any]],
    k: int = RRF_K,
    corrigendum_multiplier: float = CORRIGENDUM_BOOST_MULTIPLIER,
) -> List[SearchCandidate]:
    """Merges dense and sparse candidates using Reciprocal Rank Fusion (RRF, k=60) and +20% Corrigendum Boost.

    Formula:
        RRF(d) = sum(1 / (k + rank_m(d))) for m in {dense, sparse}
        If is_corrigendum: RRF_final = RRF * 1.20
    """
    candidate_map: Dict[str, SearchCandidate] = {}

    # Process Dense candidates
    for rank, item in enumerate(dense_candidates, start=1):
        cid = str(item.get("chunk_id") or item.get("id"))
        text = str(item.get("text") or item.get("document") or "")
        meta = dict(item.get("metadata") or {})
        dist = float(item.get("distance", 0.0))
        sim = float(item.get("dense_score", max(0.0, 1.0 - dist)))

        is_corr = bool(
            meta.get("is_corrigendum") in [1, True, "1", "True", "true"]
            or "corrigendum" in cid.lower()
            or "rescheduled" in text.lower()
        )
        parent_id = meta.get("parent_id")
        doc_id = meta.get("document_id")

        rrf_dense = compute_rrf_score(rank, k=k)

        cand = SearchCandidate(
            chunk_id=cid,
            text=text,
            metadata=meta,
            dense_rank=rank,
            dense_score=sim,
            sparse_rank=None,
            sparse_score=0.0,
            base_rrf_score=rrf_dense,
            boosted_rrf_score=rrf_dense,
            is_corrigendum=is_corr,
            parent_id=parent_id,
            document_id=doc_id,
        )
        candidate_map[cid] = cand

    # Process Sparse candidates
    for rank, item in enumerate(sparse_candidates, start=1):
        cid = str(item.get("chunk_id") or item.get("id"))
        text = str(item.get("text") or "")
        meta = dict(item.get("metadata") or {})
        score = float(item.get("score") or item.get("bm25_score") or 0.0)

        is_corr = bool(
            meta.get("is_corrigendum") in [1, True, "1", "True", "true"]
            or "corrigendum" in cid.lower()
            or "rescheduled" in text.lower()
        )
        parent_id = meta.get("parent_id")
        doc_id = meta.get("document_id")

        rrf_sparse = compute_rrf_score(rank, k=k)

        if cid in candidate_map:
            cand = candidate_map[cid]
            cand.sparse_rank = rank
            cand.sparse_score = score
            cand.base_rrf_score += rrf_sparse
            if is_corr:
                cand.is_corrigendum = True
            if not cand.parent_id and parent_id:
                cand.parent_id = parent_id
            if not cand.document_id and doc_id:
                cand.document_id = doc_id
        else:
            cand = SearchCandidate(
                chunk_id=cid,
                text=text,
                metadata=meta,
                dense_rank=None,
                dense_score=0.0,
                sparse_rank=rank,
                sparse_score=score,
                base_rrf_score=rrf_sparse,
                boosted_rrf_score=rrf_sparse,
                is_corrigendum=is_corr,
                parent_id=parent_id,
                document_id=doc_id,
            )
            candidate_map[cid] = cand

    # Apply Corrigendum Boost (+20%)
    for cand in candidate_map.values():
        if cand.is_corrigendum:
            cand.boosted_rrf_score = cand.base_rrf_score * corrigendum_multiplier
        else:
            cand.boosted_rrf_score = cand.base_rrf_score

    # Sort descending by boosted RRF score
    sorted_candidates = sorted(
        candidate_map.values(),
        key=lambda c: c.boosted_rrf_score,
        reverse=True,
    )
    return sorted_candidates


class HybridSearchEngine:
    """Coordinates parallel dense and sparse search, RRF fusion, parent resolution, and lineage."""

    def __init__(
        self,
        db_manager: Optional[DatabaseManager] = None,
        chroma_collection: Optional[Any] = None,
        bm25_indexer: Optional[BM25Indexer] = None,
        embedder: Optional[GeminiEmbedder] = None,
        grader: Optional[HybridRetrievalGrader] = None,
        lineage_resolver: Optional[CorrigendumLineageResolver] = None,
        timeout_seconds: float = DEFAULT_RETRIEVAL_TIMEOUT,
    ) -> None:
        self.db = db_manager or DatabaseManager()
        self.embedder = embedder or GeminiEmbedder()
        self.bm25 = bm25_indexer or BM25Indexer()
        self.grader = grader or HybridRetrievalGrader()
        self.lineage_resolver = lineage_resolver or CorrigendumLineageResolver()
        self.timeout_seconds = timeout_seconds

        # Chroma collection initialization
        if chroma_collection is not None:
            self.collection = chroma_collection
        else:
            from src.config.settings import get_settings

            chroma_client = chromadb.PersistentClient(path=str(get_settings().resolved_chroma_db_path))
            self.collection = chroma_client.get_or_create_collection("edurag_college_knowledge")

        # Ensure BM25 index is loaded into RAM
        if self.bm25.total_documents == 0 and os.path.exists(self.bm25.index_path):
            self.bm25.load()

    def search_chroma(self, query: str, top_k: int = 15, document_ids: Optional[set[str]] = None) -> List[Dict[str, Any]]:
        """Dense semantic search in ChromaDB using Gemini embeddings."""
        if not query or not query.strip() or document_ids == set():
            return []

        try:
            q_vec = self.embedder.embed_query(query)
            n_samples = self.collection.count()
            if n_samples == 0:
                return []

            actual_k = min(top_k, n_samples)
            results = self.collection.query(
                query_embeddings=[q_vec],
                n_results=actual_k,
                where={"document_id": {"$in": sorted(document_ids)}} if document_ids is not None else None,
            )

            candidates: List[Dict[str, Any]] = []
            if results["ids"] and results["ids"][0]:
                for rank, cid in enumerate(results["ids"][0], start=1):
                    dist = float(results["distances"][0][rank - 1]) if "distances" in results else 0.0
                    sim = max(0.0, 1.0 - dist)
                    doc_text = results["documents"][0][rank - 1]
                    meta = results["metadatas"][0][rank - 1] if "metadatas" in results else {}

                    candidates.append({
                        "chunk_id": cid,
                        "text": doc_text,
                        "metadata": meta,
                        "distance": dist,
                        "dense_score": sim,
                        "dense_rank": rank,
                    })
            return candidates
        except Exception as error:
            logger.warning("ChromaDB dense search failed (%s).", type(error).__name__)
            if document_ids is not None:
                raise
            return []

    def search_bm25(self, query: str, top_k: int = 15, document_ids: Optional[set[str]] = None) -> List[Dict[str, Any]]:
        """Sparse lexical search using in-memory BM25 Okapi."""
        if not query or not query.strip():
            return []
        try:
            return self.bm25.search(query, top_k=top_k, document_ids=document_ids)
        except Exception as error:
            logger.warning("BM25 sparse search failed (%s).", type(error).__name__)
            if document_ids is not None:
                raise
            return []

    async def search_parallel(
        self,
        query: str,
        top_k: int = 15,
        document_ids: Optional[set[str]] = None,
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        """Runs dense ChromaDB and sparse BM25 searches concurrently via asyncio.gather()."""
        args = (query, top_k) if document_ids is None else (query, top_k, document_ids)
        try:
            dense_task = asyncio.to_thread(self.search_chroma, *args)
            sparse_task = asyncio.to_thread(self.search_bm25, *args)

            dense_res, sparse_res = await asyncio.wait_for(
                asyncio.gather(dense_task, sparse_task, return_exceptions=document_ids is not None),
                timeout=self.timeout_seconds,
            )
            if isinstance(dense_res, Exception):
                if sparse_res and not isinstance(sparse_res, Exception):
                    return [], sparse_res
                raise RuntimeError("No scoped records available after dense retrieval failed.") from dense_res
            if isinstance(sparse_res, Exception):
                if dense_res:
                    return dense_res, []
                raise RuntimeError("No scoped records available after sparse retrieval failed.") from sparse_res
            return dense_res, sparse_res
        except asyncio.TimeoutError:
            logger.warning(f"Parallel hybrid search exceeded {self.timeout_seconds}s timeout; falling back.")
            # Fall back to synchronous in-memory BM25
            sparse_res = await asyncio.to_thread(self.search_bm25, *args)
            if document_ids and not sparse_res:
                raise TimeoutError("No scoped records available after retrieval timed out.")
            return [], sparse_res
        except Exception as error:
            logger.warning("Parallel search failed (%s).", type(error).__name__)
            if document_ids is not None:
                raise
            return [], self.search_bm25(query, top_k=top_k)

    def resolve_parent_chunks(
        self,
        child_candidates: Sequence[SearchCandidate],
        max_parents: int = 5,
    ) -> List[ParentDocumentPassage]:
        """Resolves winning child chunks to unique parent chunks from SQLite document_parent_chunks."""
        if not child_candidates:
            return []

        # Deduplicate parent_ids in rank order
        seen_parents: Set[str] = set()
        parent_child_map: Dict[str, List[str]] = {}
        ordered_parent_ids: List[str] = []

        # Also keep track of child fallback if parent_id is missing or not in SQLite
        fallback_children: List[SearchCandidate] = []

        for cand in child_candidates:
            p_id = cand.parent_id or cand.metadata.get("parent_id")
            if p_id:
                if p_id not in seen_parents:
                    seen_parents.add(p_id)
                    ordered_parent_ids.append(p_id)
                    parent_child_map[p_id] = [cand.chunk_id]
                else:
                    parent_child_map[p_id].append(cand.chunk_id)
            else:
                fallback_children.append(cand)

        parent_passages: List[ParentDocumentPassage] = []

        with self.db.get_connection() as conn:
            cursor = conn.cursor()
            for p_id in ordered_parent_ids:
                if len(parent_passages) >= max_parents:
                    break

                cursor.execute(
                    """
                    SELECT p.parent_id, p.document_id, p.page_number, p.section_title, p.full_text,
                           d.filename, d.category, d.department, d.drive_view_url, d.effective_date,
                           d.doc_version, d.is_corrigendum, d.supersedes_doc_id, d.is_latest_corrigendum, d.uploaded_at
                    FROM document_parent_chunks p
                    LEFT JOIN document_catalog d ON p.document_id = d.document_id
                    WHERE p.parent_id = ?
                    """,
                    (p_id,),
                )
                row = cursor.fetchone()
                if row:
                    parent_passages.append(
                        ParentDocumentPassage(
                            parent_id=row["parent_id"],
                            document_id=row["document_id"],
                            page_number=row["page_number"] or 1,
                            section_title=row["section_title"] or "General",
                            full_text=row["full_text"],
                            filename=row["filename"] or "",
                            category=row["category"] or "",
                            department=row["department"] or "ALL",
                            drive_view_url=row["drive_view_url"] or f"https://drive.google.com/file/d/{row['document_id']}/view",
                            effective_date=row["effective_date"],
                            uploaded_at=row["uploaded_at"],
                            doc_version=row["doc_version"] or 1,
                            is_corrigendum=bool(row["is_corrigendum"]),
                            supersedes_doc_id=row["supersedes_doc_id"],
                            is_latest_corrigendum=bool(row["is_latest_corrigendum"]),
                            child_chunk_ids=parent_child_map.get(p_id, []),
                        )
                    )

        # If some candidates don't have parents in SQLite (e.g. dual-indexed tabular rows or notices without parents)
        for cand in fallback_children:
            if len(parent_passages) >= max_parents:
                break
            doc_id = cand.document_id or cand.metadata.get("document_id") or cand.chunk_id
            parent_passages.append(
                ParentDocumentPassage(
                    parent_id=f"parent_{cand.chunk_id}",
                    document_id=doc_id,
                    page_number=cand.metadata.get("page_number", 1),
                    section_title=cand.metadata.get("section_title", "General"),
                    full_text=cand.text,
                    filename=cand.metadata.get("filename", ""),
                    category=cand.metadata.get("category", "General"),
                    department=cand.metadata.get("department", "ALL"),
                    drive_view_url=cand.metadata.get("drive_view_url", f"https://drive.google.com/file/d/{doc_id}/view"),
                    effective_date=cand.metadata.get("effective_date"),
                    doc_version=cand.metadata.get("doc_version", 1),
                    is_corrigendum=cand.is_corrigendum,
                    supersedes_doc_id=cand.metadata.get("supersedes_doc_id"),
                    is_latest_corrigendum=True,
                    child_chunk_ids=[cand.chunk_id],
                )
            )

        return parent_passages

    def _visible_document_ids(self, student_scope):
        from src.retrieval.access import visible_document

        with self.db.get_connection() as conn:
            return {row["document_id"] for row in conn.execute("SELECT * FROM document_catalog")
                    if visible_document(row, student_scope)}

    async def execute_hybrid_retrieval_async(
        self,
        query: str,
        top_child_k: int = 8,
        max_parents: int = 5,
        student_scope=None,
        allow_llm: bool = True,
    ) -> RetrievalContextResult:
        """Executes full Subsystem 4 async pipeline:

        1. Parallel dense + sparse retrieval.
        2. Reciprocal Rank Fusion (k=60) + 20% Corrigendum Boost.
        3. Winning top-8 child chunk selection.
        4. Parent resolution from SQLite.
        5. Corrigendum lineage resolution (suppressing obsolete circulars).
        6. 3-Tier hybrid grading.
        """
        t0 = time.perf_counter()

        # 1. Parallel dense & sparse search
        if student_scope is None:
            dense_candidates, sparse_candidates = await self.search_parallel(query, top_k=15)
        else:
            allowed = await asyncio.to_thread(self._visible_document_ids, student_scope)
            dense_candidates, sparse_candidates = await self.search_parallel(query, top_k=15, document_ids=allowed)

        # 2. Reciprocal Rank Fusion
        fused = fuse_ranks(dense_candidates, sparse_candidates, k=RRF_K, corrigendum_multiplier=CORRIGENDUM_BOOST_MULTIPLIER)

        # 3. Winning Top-8 child chunks
        if student_scope is not None:
            from src.retrieval.access import visible_document
            with self.db.get_connection() as conn:
                catalog = {row["document_id"]: row for row in conn.execute("SELECT * FROM document_catalog")}
            fused = [
                candidate for candidate in fused
                if visible_document(catalog.get(candidate.document_id), student_scope)
                and not candidate.metadata.get("table_name") == "seating_arrangements"
            ]
        winning_children = fused[:top_child_k]

        # 4. Resolve to unique parent chunks
        parent_passages = await asyncio.to_thread(self.resolve_parent_chunks, winning_children, max_parents)

        # 5. Corrigendum lineage resolution
        lineage_result = await asyncio.to_thread(self._resolve_lineage, parent_passages)

        # 6. 3-Tier Grader
        grader_res = self.grader.grade(
            query=query,
            candidates=winning_children,
            passages=lineage_result.authoritative_passages,
            allow_llm=allow_llm,
        )

        retrieval_ms = (time.perf_counter() - t0) * 1000.0

        return RetrievalContextResult(
            query=query,
            dense_candidates=dense_candidates,
            sparse_candidates=sparse_candidates,
            fused_candidates=winning_children,
            parent_passages=lineage_result.authoritative_passages,
            suppressed_passages=lineage_result.suppressed_passages,
            grader_result=grader_res,
            retrieval_ms=round(retrieval_ms, 2),
        )

    def _resolve_lineage(self, passages):
        with self.db.get_connection() as conn:
            return self.lineage_resolver.resolve_lineage(passages, db_conn=conn)

    def execute_hybrid_retrieval(
        self,
        query: str,
        top_child_k: int = 8,
        max_parents: int = 5,
        **kwargs: Any,
    ) -> RetrievalContextResult:
        """Synchronous wrapper for execute_hybrid_retrieval_async()."""
        try:
            loop = asyncio.get_event_loop()
            if loop.is_running():
                # For environments where an event loop is already running (e.g. Tornado, Streamlit)
                import concurrent.futures
                with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                    future = pool.submit(
                        asyncio.run,
                        self.execute_hybrid_retrieval_async(query, top_child_k, max_parents),
                    )
                    return future.result()
            else:
                return loop.run_until_complete(
                    self.execute_hybrid_retrieval_async(query, top_child_k, max_parents)
                )
        except RuntimeError:
            return asyncio.run(self.execute_hybrid_retrieval_async(query, top_child_k, max_parents))
