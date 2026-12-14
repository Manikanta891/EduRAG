"""EduRAG Orchestration, Lifespan Management & Master Pipeline (Subsystem 6)."""

from src.orchestration.lifecycle import ACTIVE_BACKGROUND_TASKS, app_lifespan, track_background_task
from src.orchestration.contracts import (
    ChatRequest,
    EduRAGResponse,
    ExecutionTrace,
    PerformanceMetrics,
    ProactiveCardResponse,
    StudentContext,
)
from src.orchestration.pipeline import EduRAGPipeline

__all__ = [
    "ACTIVE_BACKGROUND_TASKS",
    "app_lifespan",
    "track_background_task",
    "ChatRequest",
    "EduRAGResponse",
    "ExecutionTrace",
    "PerformanceMetrics",
    "ProactiveCardResponse",
    "StudentContext",
    "EduRAGPipeline",
]
