"""Semantic Q&A Cache Manager with 3-Pronged Invalidation (Subsystem 5).

Implements Architecture Specification Invariants:
4. Semantic Q&A Cache (qa_semantic_cache):
   - Caches answers for Cosine Similarity >= 0.95.
   - Cache hits take strictly 1 LLM call total (Call 1 resolves pronouns/history,
     emits standalone tool query, where Python intercepts the cache hit and skips Call 2).
   - Templated with {student_name} to preserve individual persona context.
   - Served in < 150ms SLA (Tier 2).
8. 3-Pronged Cache Invalidation:
   - Prong 1: Event-driven Invalidation (invalidates by superseded document_id or source).
   - Prong 2: On-read TTL Invalidation (discards expired entries on access).
   - Prong 3: Nightly Cleanup (purges all expired rows via scheduled/cron task).
14. Cache Interception before Retrieval:
   - The pipeline compares regenerated queries with cached canonical rewritten questions before retrieval.
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from src.ingestion.embedder import GeminiEmbedder
from src.storage.db import DatabaseManager

logger = logging.getLogger(__name__)

CACHE_COSINE_SIM_THRESHOLD = 0.95


@dataclass
class CacheHitResult:
    """Outcome of semantic cache evaluation."""
    hit: bool
    cache_id: Optional[str] = None
    canonical_question: Optional[str] = None
    answer_markdown: Optional[str] = None
    sources: List[Dict[str, Any]] = field(default_factory=list)
    similarity: float = 0.0
    latency_ms: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "hit": self.hit,
            "cache_id": self.cache_id,
            "canonical_question": self.canonical_question,
            "answer_markdown": self.answer_markdown,
            "sources": self.sources,
            "similarity": self.similarity,
            "latency_ms": self.latency_ms,
        }


def compute_cosine_similarity(vec1: Sequence[float], vec2: Sequence[float]) -> float:
    """Calculates cosine similarity between two float vectors."""
    a = np.array(vec1, dtype=np.float32)
    b = np.array(vec2, dtype=np.float32)
    norm_a = float(np.linalg.norm(a))
    norm_b = float(np.linalg.norm(b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return float(np.dot(a, b) / (norm_a * norm_b))


def _text_to_char_ngram_vector(text: str, n: int = 3, dim: int = 512) -> List[float]:
    """Fallback deterministic vector representation when no embedding API key is present."""
    clean = text.lower().strip()
    vec = [0.0] * dim
    if len(clean) < n:
        clean = clean.ljust(n)
    for i in range(len(clean) - n + 1):
        gram = clean[i : i + n]
        idx = hash(gram) % dim
        vec[idx] += 1.0
    arr = np.array(vec, dtype=np.float32)
    norm = np.linalg.norm(arr)
    if norm > 0:
        arr = arr / norm
    return arr.tolist()


class SemanticCacheManager:
    """Manages qa_semantic_cache retrieval, Cosine Sim >= 0.95 matching, and 3-pronged invalidation."""

    def __init__(
        self,
        db: DatabaseManager,
        embedder: Optional[GeminiEmbedder] = None,
        sim_threshold: float = CACHE_COSINE_SIM_THRESHOLD,
    ) -> None:
        self.db = db
        self.embedder = embedder
        self.sim_threshold = sim_threshold
        # In-memory vector index for rapid <5ms cosine similarity lookup
        self._vector_cache: Dict[str, List[float]] = {}

    def _get_embedding_for_text(self, text: str) -> List[float]:
        """Use query embeddings for both texts; never mix provider and fallback vectors."""
        if self.embedder is not None and getattr(self.embedder, "_configured", False) is True:
            return self.embedder.embed_query(text)
        if self.embedder is not None and getattr(self.embedder, "require_provider", False) is True:
            raise RuntimeError("Semantic cache embeddings are unavailable.")
        return _text_to_char_ngram_vector(text)

    def check_cache(
        self,
        query: str,
        student_name: str = "Student",
        scope: Optional[str] = None,
        student_roll: str = "",
    ) -> CacheHitResult:
        """Evaluates semantic cache for a query (Cosine Sim >= 0.95).

        1. Exact string match check (instant hit).
        2. Vector cosine similarity check against active, non-expired cache entries.
        3. On-read TTL enforcement (purges expired entries on read).
        4. Replaces {student_name} in answer markdown.
        """
        t0 = time.perf_counter()
        clean_query = " ".join(query.split()).lower()
        if not clean_query:
            return CacheHitResult(hit=False, latency_ms=0.0)

        # 1. Exact canonical question match check
        with self.db.get_connection() as conn:
            conn.execute("DELETE FROM qa_semantic_cache WHERE scope IS ? AND expires_at <= CURRENT_TIMESTAMP", (scope,))
        exact_entry = self.db.get_qa_cache(clean_query.lower(), scope)
        if exact_entry:
            ans = exact_entry["answer_markdown"].replace("{student_name}", student_name).replace("{student_roll}", student_roll)
            try:
                sources = json.loads(exact_entry.get("sources_json") or "[]")
            except Exception:
                sources = []

            elapsed = (time.perf_counter() - t0) * 1000.0
            return CacheHitResult(
                hit=True,
                cache_id=exact_entry["cache_id"],
                canonical_question=exact_entry["canonical_question"],
                answer_markdown=ans,
                sources=sources,
                similarity=1.0,
                latency_ms=round(elapsed, 2),
            )

        # 2. Vector cosine similarity comparison across non-expired rows
        with self.db.get_connection() as conn:
            cur = conn.execute(
                """
                SELECT cache_id, canonical_question, answer_markdown, sources_json, expires_at
                FROM qa_semantic_cache
                WHERE scope IS ? AND (expires_at IS NULL OR expires_at > CURRENT_TIMESTAMP)
                """,
                (scope,),
            )
            rows = [dict(r) for r in cur.fetchall()]

        if not rows:
            elapsed = (time.perf_counter() - t0) * 1000.0
            return CacheHitResult(hit=False, latency_ms=round(elapsed, 2))

        try:
            query_vec = self._get_embedding_for_text(clean_query)
        except Exception:
            logger.warning("Skipping approximate cache reuse because query embedding is unavailable.")
            return CacheHitResult(hit=False)

        best_sim = 0.0
        best_row: Optional[Dict[str, Any]] = None

        for row in rows:
            cid = row["cache_id"]
            c_question = row["canonical_question"]

            # Retrieve or generate cached question embedding
            if cid in self._vector_cache:
                c_vec = self._vector_cache[cid]
            else:
                try:
                    c_vec = self._get_embedding_for_text(c_question)
                except Exception:
                    logger.warning("Skipping a cache candidate because its embedding is unavailable.")
                    continue
                self._vector_cache[cid] = c_vec

            sim = compute_cosine_similarity(query_vec, c_vec)
            if sim > best_sim:
                best_sim = sim
                best_row = row

        elapsed = (time.perf_counter() - t0) * 1000.0

        if best_row and best_sim >= self.sim_threshold:
            # Hit! Increment hit_count
            with self.db.get_connection() as conn:
                conn.execute(
                    "UPDATE qa_semantic_cache SET hit_count = hit_count + 1 WHERE cache_id = ?",
                    (best_row["cache_id"],),
                )

            ans = best_row["answer_markdown"].replace("{student_name}", student_name).replace("{student_roll}", student_roll)
            try:
                sources = json.loads(best_row.get("sources_json") or "[]")
            except Exception:
                sources = []

            return CacheHitResult(
                hit=True,
                cache_id=best_row["cache_id"],
                canonical_question=best_row["canonical_question"],
                answer_markdown=ans,
                sources=sources,
                similarity=round(best_sim, 4),
                latency_ms=round(elapsed, 2),
            )

        return CacheHitResult(
            hit=False,
            similarity=round(best_sim, 4),
            latency_ms=round(elapsed, 2),
        )

    def intercept_tool_call(
        self,
        tool_name: str,
        tool_args: Dict[str, Any],
        student_name: str = "Student",
    ) -> Optional[CacheHitResult]:
        """Intercepts Call 1 tool query to check qa_semantic_cache before executing search.

        Invariant 14: If search_campus_knowledge has a semantic cache hit, skips Call 2!
        """
        if tool_name == "search_campus_knowledge":
            query = tool_args.get("query", "")
            hit_res = self.check_cache(query, student_name=student_name)
            if hit_res.hit:
                logger.info(
                    f"Semantic cache HIT (Cosine Sim: {hit_res.similarity:.4f}) "
                    f"for query '{query}'. Skipping retrieval and Call 2!"
                )
                return hit_res
        return None

    def set_cache_entry(
        self,
        canonical_question: str,
        answer_markdown: str,
        sources: Sequence[Dict[str, Any]],
        ttl_hours: Optional[int] = 24,
        cache_id: Optional[str] = None,
        scope: Optional[str] = None,
    ) -> str:
        """Stores or updates an entry in qa_semantic_cache with expires_at."""
        cid = cache_id or f"cache_{uuid.uuid4().hex[:12]}"
        sources_json = json.dumps(list(sources))

        expires_at = None
        if ttl_hours is not None:
            exp_dt = datetime.now(timezone.utc) + timedelta(hours=ttl_hours)
            expires_at = exp_dt.strftime("%Y-%m-%d %H:%M:%S")

        cid = self.db.set_qa_cache(
            cache_id=cid,
            canonical_question=" ".join(canonical_question.split()).lower(),
            answer_markdown=answer_markdown,
            sources_json=sources_json,
            expires_at=expires_at,
            scope=scope,
        )

        # Cache the vector
        try:
            self._vector_cache[cid] = self._get_embedding_for_text(canonical_question)
        except Exception:
            logger.warning("Cache entry saved; its semantic embedding will be retried on a later lookup.")
        return cid

    # -------------------------------------------------------------------------
    # 3-PRONGED CACHE INVALIDATION
    # -------------------------------------------------------------------------

    def invalidate_by_document(self, document_id: str) -> int:
        """PRONG 1: Event-driven Invalidation.

        Purges all cached answers whose sources reference the superseded document_id.
        Architecture Invariant 8.
        """
        count = self.db.invalidate_qa_cache_by_source(document_id)
        # Clear vector cache to avoid stale references
        self._vector_cache.clear()
        logger.info(f"Prong 1 Invalidation: purged {count} cache entries for doc '{document_id}'")
        return count

    def check_and_purge_expired_on_read(self, cache_id: str) -> bool:
        """PRONG 2: On-Read TTL Invalidation.

        Validates whether a specific entry has expired; if so, purges it from SQLite.
        Returns True if purged, False if still valid.
        """
        with self.db.get_connection() as conn:
            cur = conn.execute(
                "SELECT expires_at FROM qa_semantic_cache WHERE cache_id = ?",
                (cache_id,),
            )
            row = cur.fetchone()
            if not row:
                return False

            expires_at_str = row["expires_at"]
            if expires_at_str:
                try:
                    exp_dt = datetime.strptime(expires_at_str, "%Y-%m-%d %H:%M:%S")
                    if exp_dt < datetime.now(timezone.utc).replace(tzinfo=None):
                        conn.execute("DELETE FROM qa_semantic_cache WHERE cache_id = ?", (cache_id,))
                        self._vector_cache.pop(cache_id, None)
                        return True
                except ValueError:
                    pass
        return False

    def nightly_cleanup(self) -> int:
        """PRONG 3: Nightly Scheduled Invalidation.

        Purges all expired cache records across qa_semantic_cache.
        """
        with self.db.get_connection() as conn:
            cur = conn.execute(
                """
                DELETE FROM qa_semantic_cache
                WHERE expires_at IS NOT NULL AND expires_at <= CURRENT_TIMESTAMP
                """
            )
            purged = cur.rowcount
            self._vector_cache.clear()
            logger.info(f"Prong 3 Nightly Cleanup: purged {purged} expired entries from qa_semantic_cache")
            return purged

    def warm_cache(self, qa_entries: Sequence[Dict[str, Any]], ttl_hours: int = 48) -> int:
        """Pre-seeds high-frequency questions into qa_semantic_cache."""
        count = 0
        for entry in qa_entries:
            q = entry.get("question") or entry.get("canonical_question")
            a = entry.get("answer") or entry.get("answer_markdown")
            s = entry.get("sources") or []
            if q and a:
                self.set_cache_entry(q, a, s, ttl_hours=ttl_hours)
                count += 1
        return count
