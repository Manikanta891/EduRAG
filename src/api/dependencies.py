"""Shared application services and FastAPI dependency overrides."""

from threading import Lock

from src.config.settings import get_settings
from src.ingestion.embedder import GeminiEmbedder
from src.orchestration.pipeline import EduRAGPipeline
from src.retrieval.hybrid_search import HybridSearchEngine
from src.storage.db import DatabaseManager

_pipeline = None
_lock = Lock()


def get_pipeline() -> EduRAGPipeline:
    global _pipeline
    with _lock:
        if _pipeline is None:
            settings = get_settings()
            db = DatabaseManager(settings.resolved_sqlite_db_path)
            _pipeline = EduRAGPipeline(
                db_manager=db,
                hybrid_search_engine=HybridSearchEngine(
                    db_manager=db, embedder=GeminiEmbedder(require_provider=True),
                    timeout_seconds=settings.retrieval_timeout_seconds,
                ),
                retrieval_timeout_seconds=settings.retrieval_timeout_seconds,
                total_pipeline_timeout_seconds=settings.total_pipeline_timeout_seconds,
                max_tool_calls=settings.max_tool_call_budget,
                max_llm_calls=settings.max_llm_call_budget,
            )
        return _pipeline
