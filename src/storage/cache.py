"""Local Composite Embedding Disk Cache for EduRAG (Subsystem 1).

Stores dense vector embeddings in data/embedding_cache.db using composite keys:
SHA256(model_name + ':' + str(dimensions) + ':' + chunk_text)
This prevents stale vector collisions when upgrading embedding models or dimensions.
"""

from __future__ import annotations

import hashlib
import logging
import os
import sqlite3
import struct
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Generator, List, Optional, Sequence, Tuple, Union

logger = logging.getLogger(__name__)

# Base project root for anchoring relative database paths and preventing CWD drift
PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CACHE_DB_PATH = PROJECT_ROOT / "data" / "embedding_cache.db"

CACHE_SCHEMA_DDL = """
CREATE TABLE IF NOT EXISTS embedding_cache (
    cache_key VARCHAR(64) PRIMARY KEY,     -- SHA256(model_name + ':' + dimensions + ':' + chunk_text)
    model_name VARCHAR(100) NOT NULL,
    dimensions INTEGER NOT NULL,
    text_hash VARCHAR(64) NOT NULL,
    embedding_blob BLOB NOT NULL,           -- float32 binary array
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_embedding_text_hash ON embedding_cache(text_hash);
CREATE INDEX IF NOT EXISTS idx_embedding_model ON embedding_cache(model_name, dimensions);
"""


class EmbeddingCache:
    """Manages disk-backed SQLite caching of vector embeddings with composite hash keys."""

    def __init__(
        self,
        db_path: Optional[Union[str, Path]] = None,
        enable_wal: bool = True,
    ) -> None:
        """Initializes the embedding cache.

        Args:
            db_path: Path to SQLite DB. If None or relative, resolved against PROJECT_ROOT.
                     Supports ':memory:' for transient in-memory instances.
            enable_wal: If True and using a file database, configures WAL journal mode for concurrency.
        """
        if db_path is None:
            self.db_path = str(DEFAULT_CACHE_DB_PATH)
        elif str(db_path) == ":memory:":
            self.db_path = ":memory:"
        else:
            path = Path(db_path)
            self.db_path = str(path if path.is_absolute() else (PROJECT_ROOT / path))

        self.enable_wal = enable_wal
        self._persistent_conn: Optional[sqlite3.Connection] = None

        if self.db_path != ":memory:":
            db_dir = os.path.dirname(self.db_path)
            if db_dir:
                os.makedirs(db_dir, exist_ok=True)

        self._init_db()

    def _configure_connection(self, conn: sqlite3.Connection) -> None:
        """Applies concurrency, performance, and row-factory settings to connection."""
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 10000;")
        if self.enable_wal and self.db_path != ":memory:":
            conn.execute("PRAGMA journal_mode = WAL;")
            conn.execute("PRAGMA synchronous = NORMAL;")

    @contextmanager
    def _get_connection(
        self, conn: Optional[sqlite3.Connection] = None
    ) -> Generator[sqlite3.Connection, None, None]:
        """Provides a SQLite connection context.

        Reuses caller-provided connection if supplied; otherwise manages a single-use connection.
        """
        if conn is not None:
            yield conn
            return

        if self._persistent_conn is not None:
            yield self._persistent_conn
            return

        new_conn = sqlite3.connect(self.db_path, timeout=10.0)
        self._configure_connection(new_conn)
        try:
            yield new_conn
            new_conn.commit()
        except Exception:
            new_conn.rollback()
            raise
        finally:
            new_conn.close()

    @contextmanager
    def connection(self) -> Generator[sqlite3.Connection, None, None]:
        """Context manager providing an explicit managed connection for batch operations."""
        conn = sqlite3.connect(self.db_path, timeout=10.0)
        self._configure_connection(conn)
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def close(self) -> None:
        """Closes any persistent connection associated with this cache instance."""
        if self._persistent_conn is not None:
            try:
                self._persistent_conn.close()
            except Exception:
                pass
            self._persistent_conn = None

    def __enter__(self) -> "EmbeddingCache":
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()

    def _init_db(self) -> None:
        with self._get_connection() as conn:
            conn.executescript(CACHE_SCHEMA_DDL)

    @staticmethod
    def compute_cache_key(model_name: str, dimensions: int, chunk_text: str) -> str:
        """Computes composite key: SHA256(model_name + ':' + str(dimensions) + ':' + chunk_text)."""
        raw_token = f"{model_name}:{dimensions}:{chunk_text}"
        return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()

    @staticmethod
    def compute_text_hash(chunk_text: str) -> str:
        """Computes SHA256 digest of chunk text."""
        return hashlib.sha256(chunk_text.encode("utf-8")).hexdigest()

    @staticmethod
    def _pack_embedding(embedding: Sequence[float]) -> bytes:
        """Packs a sequence of floats into binary float32 bytes."""
        try:
            import numpy as np  # type: ignore
            return np.asarray(embedding, dtype=np.float32).tobytes()
        except ImportError:
            return struct.pack(f"{len(embedding)}f", *embedding)

    @staticmethod
    def _unpack_embedding(blob: bytes, expected_dims: Optional[int] = None) -> List[float]:
        """Unpacks binary float32 bytes into a list of floats, validating expected dimensions."""
        if len(blob) % 4 != 0:
            raise ValueError(f"Corrupt embedding blob length: {len(blob)} bytes is not a multiple of 4.")

        try:
            import numpy as np  # type: ignore
            arr = np.frombuffer(blob, dtype=np.float32)
            result = arr.tolist()
        except ImportError:
            count = len(blob) // 4
            result = list(struct.unpack(f"{count}f", blob))

        if expected_dims is not None and len(result) != expected_dims:
            raise ValueError(
                f"Embedding dimension mismatch: expected {expected_dims}, got {len(result)}"
            )

        return result

    def get_embedding(
        self,
        model_name: str,
        dimensions: int,
        chunk_text: str,
        conn: Optional[sqlite3.Connection] = None,
    ) -> Optional[List[float]]:
        """Retrieves a cached embedding vector, or None on cache miss."""
        cache_key = self.compute_cache_key(model_name=model_name, dimensions=dimensions, chunk_text=chunk_text)
        with self._get_connection(conn=conn) as c:
            cur = c.execute(
                "SELECT embedding_blob FROM embedding_cache WHERE cache_key = ?",
                (cache_key,),
            )
            row = cur.fetchone()
            if not row:
                return None
            return self._unpack_embedding(row["embedding_blob"], expected_dims=dimensions)

    def set_embedding(
        self,
        model_name: str,
        dimensions: int,
        chunk_text: str,
        embedding: Sequence[float],
        conn: Optional[sqlite3.Connection] = None,
    ) -> str:
        """Caches an embedding vector using composite key. Returns cache_key."""
        if len(embedding) != dimensions:
            raise ValueError(
                f"Embedding dimension mismatch: expected {dimensions}, got {len(embedding)}"
            )

        cache_key = self.compute_cache_key(model_name=model_name, dimensions=dimensions, chunk_text=chunk_text)
        text_hash = self.compute_text_hash(chunk_text=chunk_text)
        blob = self._pack_embedding(embedding)

        with self._get_connection(conn=conn) as c:
            c.execute(
                """
                INSERT INTO embedding_cache (cache_key, model_name, dimensions, text_hash, embedding_blob)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    embedding_blob = excluded.embedding_blob,
                    created_at = CURRENT_TIMESTAMP
                """,
                (cache_key, model_name, dimensions, text_hash, blob),
            )
        return cache_key

    def set_embeddings_batch(
        self,
        items: Sequence[Tuple[str, int, str, Sequence[float]]],
        conn: Optional[sqlite3.Connection] = None,
    ) -> List[str]:
        """Batch caches multiple embeddings in a single atomic transaction.

        Args:
            items: Sequence of tuples: (model_name, dimensions, chunk_text, embedding)
            conn: Optional existing sqlite3 connection.

        Returns:
            List of generated cache_keys.
        """
        records = []
        cache_keys = []
        for model_name, dimensions, chunk_text, embedding in items:
            if len(embedding) != dimensions:
                raise ValueError(
                    f"Embedding dimension mismatch for text '{chunk_text[:30]}...': "
                    f"expected {dimensions}, got {len(embedding)}"
                )
            key = self.compute_cache_key(model_name, dimensions, chunk_text)
            text_hash = self.compute_text_hash(chunk_text)
            blob = self._pack_embedding(embedding)
            records.append((key, model_name, dimensions, text_hash, blob))
            cache_keys.append(key)

        with self._get_connection(conn=conn) as c:
            c.executemany(
                """
                INSERT INTO embedding_cache (cache_key, model_name, dimensions, text_hash, embedding_blob)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    embedding_blob = excluded.embedding_blob,
                    created_at = CURRENT_TIMESTAMP
                """,
                records,
            )
        return cache_keys

    def has_embedding(
        self,
        model_name: str,
        dimensions: int,
        chunk_text: str,
        conn: Optional[sqlite3.Connection] = None,
    ) -> bool:
        """Checks if an embedding exists in cache for the given model, dimensions, and text."""
        cache_key = self.compute_cache_key(model_name=model_name, dimensions=dimensions, chunk_text=chunk_text)
        with self._get_connection(conn=conn) as c:
            cur = c.execute("SELECT 1 FROM embedding_cache WHERE cache_key = ?", (cache_key,))
            return cur.fetchone() is not None

    def get_entry(
        self,
        model_name: str,
        dimensions: int,
        chunk_text: str,
        conn: Optional[sqlite3.Connection] = None,
    ) -> Optional[Dict[str, Any]]:
        """Returns full metadata entry for the cached embedding."""
        cache_key = self.compute_cache_key(model_name=model_name, dimensions=dimensions, chunk_text=chunk_text)
        with self._get_connection(conn=conn) as c:
            cur = c.execute(
                "SELECT cache_key, model_name, dimensions, text_hash, embedding_blob, created_at FROM embedding_cache WHERE cache_key = ?",
                (cache_key,),
            )
            row = cur.fetchone()
            if not row:
                return None
            return {
                "cache_key": row["cache_key"],
                "model_name": row["model_name"],
                "dimensions": row["dimensions"],
                "text_hash": row["text_hash"],
                "created_at": row["created_at"],
                "embedding": self._unpack_embedding(row["embedding_blob"], expected_dims=dimensions),
            }

    def count(self, conn: Optional[sqlite3.Connection] = None) -> int:
        """Returns the total number of cached embeddings."""
        with self._get_connection(conn=conn) as c:
            cur = c.execute("SELECT COUNT(*) FROM embedding_cache")
            return int(cur.fetchone()[0])

    def clear(
        self,
        model_name: Optional[str] = None,
        conn: Optional[sqlite3.Connection] = None,
    ) -> int:
        """Administrative/Development maintenance method to clear cached embeddings.

        CAUTION: This permanently deletes cached vectors which can be expensive to recompute.
        Restricted to development workflows, testing fixtures, and administrative dashboards.

        Args:
            model_name: Optional model identifier. If provided, only purges cache entries
                        for this specific model. If None, deletes all entries.
            conn: Optional existing connection.

        Returns:
            Number of deleted cache rows.
        """
        logger.warning(
            "EmbeddingCache.clear() invoked (target model: %s). Restricted admin/dev operation.",
            model_name or "ALL_MODELS",
        )
        with self._get_connection(conn=conn) as c:
            if model_name:
                cur = c.execute("DELETE FROM embedding_cache WHERE model_name = ?", (model_name,))
            else:
                cur = c.execute("DELETE FROM embedding_cache")
            return cur.rowcount
