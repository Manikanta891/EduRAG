"""BM25 Academic Lexical Indexer for EduRAG (Subsystem 2).

Features:
- Academic sparse tokenizer preserving course codes (CS501, CS-501, CS 501), room numbers (LH-111, LH 111),
  roll numbers (26CS001), circular reference numbers (COE/EXAM/2026/CORR-142),
  dates (2026-11-20), and percentages (75%).
- High-speed in-memory search (< 2ms) using rank-bm25.
- Zero-score filtering to eliminate non-matching irrelevant results.
- Disk persistence at data/indices/bm25_academic_index.joblib via joblib.
- Full cascading deletion support for architecture invariant 8.
"""

from __future__ import annotations

import logging
import os
from tempfile import NamedTemporaryFile
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple, Union

import joblib
import numpy as np
from rank_bm25 import BM25Okapi

logger = logging.getLogger(__name__)

# Base project root for anchoring relative database paths and preventing CWD drift
PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_INDEX_PATH = str(PROJECT_ROOT / "data" / "indices" / "bm25_academic_index.joblib")
ACADEMIC_TOKEN_PATTERN = re.compile(r"[a-z0-9]+(?:[/\-_][a-z0-9]+)*%?|[0-9]+(?:\.[0-9]+)?%", re.IGNORECASE)
SPACED_CODE_PATTERN = re.compile(r"\b([a-z]{2,4})\s*(\d{2,4}[a-z]?)\b", re.IGNORECASE)
SPACED_ROOM_PATTERN = re.compile(r"\b(lh|hall|room|lab|sem|aud|lt)\s*(\d{2,4}[a-z]?)\b", re.IGNORECASE)


def academic_tokenizer(text: str) -> List[str]:
    """Preserves and expands academic tokens:
    - Course codes: 'CS-501' -> ['cs-501', 'cs501', 'cs', '501']
    - Spaced codes: 'CS 501' -> ['cs 501', 'cs501', 'cs-501', 'cs', '501']
    - Rooms: 'LH-101' -> ['lh-101', 'lh101', 'lh', '101']
    - Circulars: 'COE/EXAM/2026/CORR-142' -> full path + collapsed + components
    - Roll numbers: '26CS001' -> ['26cs001']
    - Percentages: '75%', '65%'
    - Dates: '2026-11-20'
    """
    if not text:
        return []

    clean = text.lower()
    raw_tokens = ACADEMIC_TOKEN_PATTERN.findall(clean)
    token_set: Set[str] = set()

    for tok in raw_tokens:
        tok_clean = tok.strip()
        if not tok_clean:
            continue
        token_set.add(tok_clean)

        # Expand hyphenated/slashed/underscored compound codes
        if any(c in tok_clean for c in "-_/"):
            collapsed = re.sub(r"[/\-_]", "", tok_clean)
            if collapsed:
                token_set.add(collapsed)
            parts = [p for p in re.split(r"[/\-_]", tok_clean) if p]
            for p in parts:
                if len(p) >= 2:
                    token_set.add(p)

    # Detect space-separated course codes in original text, e.g. "cs 501"
    for m in SPACED_CODE_PATTERN.finditer(clean):
        prefix, num = m.group(1), m.group(2)
        token_set.add(f"{prefix}{num}")
        token_set.add(f"{prefix}-{num}")
        token_set.add(prefix)
        token_set.add(num)

    # Detect space-separated rooms, e.g. "lh 101"
    for m in SPACED_ROOM_PATTERN.finditer(clean):
        prefix, num = m.group(1), m.group(2)
        token_set.add(f"{prefix}{num}")
        token_set.add(f"{prefix}-{num}")
        token_set.add(prefix)
        token_set.add(num)

    return list(token_set)


class BM25Indexer:
    """In-memory BM25 Okapi indexer with disk serialization and academic tokenization."""

    def __init__(self, index_path: Optional[Union[str, Path]] = None) -> None:
        if index_path is None:
            from src.config.settings import get_settings

            self.index_path = str(get_settings().resolved_bm25_index_path)
        else:
            p = Path(index_path)
            self.index_path = str(p if p.is_absolute() else (PROJECT_ROOT / p))

        # Proactively ensure parent directory exists upon initialization
        parent_dir = os.path.dirname(self.index_path)
        if parent_dir:
            os.makedirs(parent_dir, exist_ok=True)

        self.bm25: Optional[BM25Okapi] = None
        self.documents: List[Dict[str, Any]] = []
        self.tokenized_corpus: List[List[str]] = []
        self._id_to_index: Dict[str, int] = {}

    @property
    def total_documents(self) -> int:
        return len(self.documents)

    def add_documents(self, docs: List[Dict[str, Any]]) -> int:
        """Adds or updates documents in the index and rebuilds BM25Okapi in RAM.
        
        Each doc must have at least:
        - 'chunk_id' or 'id'
        - 'text'
        - optional 'metadata'
        """
        if not docs:
            return 0

        added_or_updated = 0
        for doc in docs:
            c_id = str(doc.get("chunk_id") or doc.get("id") or f"doc_{len(self.documents)}")
            text = str(doc.get("text") or "")
            meta = doc.get("metadata", {})

            entry = {
                "chunk_id": c_id,
                "text": text,
                "metadata": meta,
            }

            tokens = academic_tokenizer(text)

            if c_id in self._id_to_index:
                idx = self._id_to_index[c_id]
                self.documents[idx] = entry
                self.tokenized_corpus[idx] = tokens
            else:
                self._id_to_index[c_id] = len(self.documents)
                self.documents.append(entry)
                self.tokenized_corpus.append(tokens)

            added_or_updated += 1

        self._rebuild_bm25()
        return added_or_updated

    def delete_documents(self, chunk_ids: Sequence[str]) -> int:
        """Removes documents by chunk_id and rebuilds BM25 index in RAM."""
        to_delete = set(str(cid) for cid in chunk_ids)
        if not to_delete or not self.documents:
            return 0

        new_docs: List[Dict[str, Any]] = []
        new_corpus: List[List[str]] = []
        new_id_map: Dict[str, int] = {}
        removed_count = 0

        for doc, tokens in zip(self.documents, self.tokenized_corpus):
            if doc["chunk_id"] in to_delete:
                removed_count += 1
            else:
                new_id_map[doc["chunk_id"]] = len(new_docs)
                new_docs.append(doc)
                new_corpus.append(tokens)

        if removed_count > 0:
            self.documents = new_docs
            self.tokenized_corpus = new_corpus
            self._id_to_index = new_id_map
            self._rebuild_bm25()

        return removed_count

    def delete_by_document_id(self, document_id: str) -> int:
        """Removes all chunks associated with a document_id (Cascading Invalidation)."""
        target_doc_id = str(document_id)
        matching_chunk_ids = [
            doc["chunk_id"]
            for doc in self.documents
            if doc.get("metadata", {}).get("document_id") == target_doc_id
            or doc["chunk_id"].startswith(f"{target_doc_id}_")
            or doc["chunk_id"] == target_doc_id
        ]
        return self.delete_documents(matching_chunk_ids)

    def _rebuild_bm25(self) -> None:
        """Rebuilds the BM25Okapi instance with a positive floor on IDF values."""
        if self.tokenized_corpus:
            self.bm25 = BM25Okapi(self.tokenized_corpus)
            for k in self.bm25.idf:
                if self.bm25.idf[k] <= 0:
                    self.bm25.idf[k] = 0.25
        else:
            self.bm25 = None

    def search(self, query: str, top_k: int = 5, document_ids: Optional[set[str]] = None) -> List[Dict[str, Any]]:
        """Executes fast in-memory BM25 search (< 2ms) with zero-score filtering."""
        if self.bm25 is None or not self.documents:
            return []

        q_tokens = academic_tokenizer(query)
        if not q_tokens:
            return []

        scores = self.bm25.get_scores(q_tokens)
        if len(scores) == 0:
            return []

        # Sort indices descending
        sorted_indices = np.argsort(scores)[::-1]

        results: List[Dict[str, Any]] = []
        rank = 1
        for idx in sorted_indices:
            score = float(scores[idx])
            if score <= 0.0:
                # Do not return non-matching 0-score entries
                break

            doc = self.documents[idx]
            if document_ids is not None and doc.get("metadata", {}).get("document_id") not in document_ids:
                continue
            results.append({
                "chunk_id": doc["chunk_id"],
                "score": round(score, 4),
                "text": doc["text"],
                "metadata": doc.get("metadata", {}),
                "rank": rank,
            })
            rank += 1
            if len(results) >= top_k:
                break

        return results

    def get_scores(self, query: str) -> np.ndarray:
        """Returns raw array of BM25 scores for all indexed documents."""
        if self.bm25 is None or not self.documents:
            return np.array([])
        q_tokens = academic_tokenizer(query)
        if not q_tokens:
            return np.zeros(len(self.documents), dtype=np.float32)
        return self.bm25.get_scores(q_tokens)

    def save(self, target_path: Optional[str] = None) -> str:
        """Persists the inverted index data to disk via joblib."""
        path = str(Path(target_path or self.index_path))
        os.makedirs(os.path.dirname(path), exist_ok=True)

        payload = {
            "tokenized_corpus": self.tokenized_corpus,
            "documents": self.documents,
            "metadata": {
                "total_documents": len(self.documents),
                "saved_at": datetime.now().isoformat(),
                "version": "1.0",
            },
        }

        with NamedTemporaryFile(dir=Path(path).parent, delete=False) as temp:
            temporary_path = Path(temp.name)
        try:
            joblib.dump(payload, temporary_path, compress=3)
            os.replace(temporary_path, path)
        finally:
            temporary_path.unlink(missing_ok=True)
        logger.info(f"BM25 Index serialized to {path} ({len(self.documents)} documents).")
        return path

    def load(self, source_path: Optional[str] = None) -> bool:
        """Loads inverted index from disk into RAM."""
        path = str(Path(source_path or self.index_path))
        if not os.path.exists(path):
            logger.warning(f"BM25 index file not found at {path}")
            return False

        t0 = time.perf_counter()
        payload = joblib.load(path)
        self.tokenized_corpus = payload.get("tokenized_corpus", [])
        self.documents = payload.get("documents", [])
        self._id_to_index = {doc["chunk_id"]: idx for idx, doc in enumerate(self.documents)}
        self._rebuild_bm25()

        load_ms = (time.perf_counter() - t0) * 1000
        logger.info(f"Loaded BM25 Index from {path} in {load_ms:.2f}ms ({len(self.documents)} documents).")
        return True
