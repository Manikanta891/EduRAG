"""EduRAG Preprocessing Subsystem (Subsystem 3).

Unified Gateway Agent, Daily Student Snapshot Pre-fetcher (Pattern 1A),
and Atomic Rate Limiter.
"""

from src.preprocessing.agent import (
    CET_MALPRACTICE_CODE,
    DEFAULT_GROQ_MODEL,
    GATEWAY_TOOLS,
    UGC_RAGGING_REGULATION,
    GatewayAgent,
    GatewayAgentDecision,
)
from src.preprocessing.gateway import (
    GatewayQuotaResult,
    StudentDailySnapshot,
    check_daily_quota,
    prefetch_daily_snapshot,
    validate_and_gate_inquiry,
)

__all__ = [
    "GatewayAgent",
    "GatewayAgentDecision",
    "GATEWAY_TOOLS",
    "UGC_RAGGING_REGULATION",
    "CET_MALPRACTICE_CODE",
    "DEFAULT_GROQ_MODEL",
    "GatewayQuotaResult",
    "StudentDailySnapshot",
    "check_daily_quota",
    "prefetch_daily_snapshot",
    "validate_and_gate_inquiry",
]
