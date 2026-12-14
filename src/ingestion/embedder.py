"""Gemini Dense Vector Embedder for EduRAG (Subsystem 2).

Integrates Google Gemini (models/gemini-embedding-001, 3,072 dimensions)
with the local composite embedding disk cache (data/embedding_cache.db).
Ensures zero redundant API calls and resilience across model versions.
"""

from __future__ import annotations

import hashlib
import logging
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Union

import numpy as np

from src.storage.cache import EmbeddingCache

logger = logging.getLogger(__name__)

DEFAULT_MODEL_NAME = "models/gemini-embedding-001"
DEFAULT_DIMENSIONS = 3072


class GeminiEmbedder:
    """Dense embedding client for Gemini 3,072-dim embeddings with composite disk caching."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        model_name: str = DEFAULT_MODEL_NAME,
        dimensions: int = DEFAULT_DIMENSIONS,
        cache_db_path: Optional[str] = None,
        require_provider: bool = False,
    ) -> None:
        from src.config.settings import get_settings

        self.api_key = api_key or get_settings().gemini_api_key
        self.model_name = model_name
        self.dimensions = dimensions
        self.require_provider = require_provider
        self.cache = EmbeddingCache(db_path=cache_db_path or get_settings().resolved_embedding_cache_db_path)

        self._configured = False
        if self.api_key:
            self._init_client()

    def _init_client(self) -> None:
        """Initializes the underlying Google Generative AI SDK."""
        try:
            from google import genai
            from google.genai import types

            self._genai = genai.Client(
                api_key=self.api_key,
                http_options=types.HttpOptions(timeout=15000, retry_options=types.HttpRetryOptions(attempts=1)),
            )
            self._configured = True
        except Exception as error:
            logger.warning("Failed to initialize Gemini embeddings (%s).", type(error).__name__)
            self._configured = False

    def _cache_model(self, task_type):
        provider = "gemini" if self._configured else "offline"
        return f"{self.model_name}:{provider}:{task_type}"

    def embed_text(
        self,
        text: str,
        task_type: str = "retrieval_document",
    ) -> List[float]:
        """Generates a 3,072-dim embedding for a single text chunk, checking the disk cache first."""
        clean_text = text.strip()
        if not clean_text:
            return [0.0] * self.dimensions
        if self.require_provider and not self._configured:
            raise RuntimeError("Gemini embeddings are unavailable.")

        # 1. Check composite disk cache
        cached_vec = self.cache.get_embedding(
            model_name=self._cache_model(task_type),
            dimensions=self.dimensions,
            chunk_text=clean_text,
        )
        if cached_vec is not None:
            return cached_vec

        # 2. Cache miss -> Call Gemini API
        vec = self._embed_online_single(clean_text, task_type=task_type)

        # 3. Save to disk cache
        self.cache.set_embedding(
            model_name=self._cache_model(task_type),
            dimensions=self.dimensions,
            chunk_text=clean_text,
            embedding=vec,
        )
        return vec

    def embed_query(self, query: str) -> List[float]:
        """Generates embedding for a retrieval query (task_type='retrieval_query')."""
        return self.embed_text(query, task_type="retrieval_query")

    def embed_documents(
        self,
        texts: List[str],
        task_type: str = "retrieval_document",
        batch_size: int = 50,
    ) -> List[List[float]]:
        """Batch-embeds a list of texts, checking the disk cache for each and batching misses."""
        if not texts:
            return []
        if self.require_provider and not self._configured:
            raise RuntimeError("Gemini embeddings are unavailable.")

        results: List[Optional[List[float]]] = [None] * len(texts)
        miss_indices: List[int] = []
        miss_texts: List[str] = []

        # Check cache for every text
        for idx, text in enumerate(texts):
            clean_text = text.strip()
            if not clean_text:
                results[idx] = [0.0] * self.dimensions
                continue

            cached = self.cache.get_embedding(
                model_name=self._cache_model(task_type),
                dimensions=self.dimensions,
                chunk_text=clean_text,
            )
            if cached is not None:
                results[idx] = cached
            else:
                miss_indices.append(idx)
                miss_texts.append(clean_text)

        # If all hit cache, return immediately
        if not miss_texts:
            return [r for r in results if r is not None]

        logger.info(f"Embedding Cache: {len(texts) - len(miss_texts)} hits, {len(miss_texts)} misses to embed.")

        # Batch embed cache misses
        for b_start in range(0, len(miss_texts), batch_size):
            b_texts = miss_texts[b_start : b_start + batch_size]
            b_indices = miss_indices[b_start : b_start + batch_size]

            embedded_batch = self._embed_online_batch(b_texts, task_type=task_type)

            for text, orig_idx, vec in zip(b_texts, b_indices, embedded_batch):
                results[orig_idx] = vec
                self.cache.set_embedding(
                    model_name=self._cache_model(task_type),
                    dimensions=self.dimensions,
                    chunk_text=text,
                    embedding=vec,
                )

        return [r if r is not None else [0.0] * self.dimensions for r in results]

    def _embed_online_single(self, text: str, task_type: str) -> List[float]:
        return self._embed_online_batch([text], task_type)[0]

    def _embed_online_batch(self, texts: List[str], task_type: str) -> List[List[float]]:
        if self._configured:
            from google.genai import types

            response = self._genai.models.embed_content(
                model=self.model_name, contents=texts,
                config=types.EmbedContentConfig(task_type=task_type.upper(), output_dimensionality=self.dimensions),
            )
            vectors = [embedding.values for embedding in response.embeddings or []]
            if len(vectors) != len(texts) or any(len(vector or []) != self.dimensions for vector in vectors):
                raise RuntimeError("Gemini returned an incomplete embedding batch.")
            return vectors
        return [self._generate_deterministic_fallback(text) for text in texts]

    def _generate_deterministic_fallback(self, text: str) -> List[float]:
        """Generates a reproducible 3,072-dim pseudo-random vector for offline development & tests."""
        seed_hash = hashlib.sha256(f"{self.model_name}:{self.dimensions}:{text}".encode("utf-8")).digest()
        seed_int = int.from_bytes(seed_hash[:4], "big")
        rng = np.random.default_rng(seed_int)
        vec = rng.normal(0.0, 1.0, size=self.dimensions).astype(np.float32)
        # Normalize to unit length
        norm = np.linalg.norm(vec)
        if norm > 0:
            vec = vec / norm
        return vec.tolist()
