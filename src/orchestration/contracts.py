"""Data Contracts and Schemas for EduRAG Orchestration & API (Subsystem 6).

Standardizes:
- StudentContext: Authenticated student persona (Invariant 16).
- ChatRequest: API payload for POST /api/chat.
- ProactiveCardResponse: API payload for Pattern 1B GET /api/student/proactive-card.
- ExecutionTrace: Granular multi-call decision trace.
- PerformanceMetrics: Calibrated 6-Tier SLA telemetry.
- EduRAGResponse: End-to-end response bundle with answer, metrics, and trace.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field


class StudentContext(BaseModel):
    """Authenticated student persona carried across every campus inquiry (Invariant 16)."""
    student_id: str = Field(description="Unique Student ID (e.g., '23CS045')")
    name: str = Field(default="Student", description="Student's full name")
    department: str = Field(default="CSE", description="Academic Department (e.g., 'CSE', 'ECE')")
    semester: int = Field(default=5, description="Current semester number (1-8)")
    section: Optional[str] = None
    roll_number: Optional[str] = Field(default=None, description="Official college roll number")
    college: str = Field(default="State Institute of Technology", description="College name")

    def to_profile_dict(self) -> Dict[str, Any]:
        return {
            "student_id": self.student_id,
            "full_name": self.name,
            "department": self.department,
            "current_semester": self.semester,
            "section": self.section,
            "roll_number": self.roll_number or self.student_id,
            "college": self.college,
        }


class ChatRequest(BaseModel):
    """Payload for POST /api/chat and pipeline execution."""
    user_message: str = Field(description="Student's raw natural language inquiry")
    student: StudentContext = Field(description="Authenticated student persona")
    session_id: str = Field(
        default_factory=lambda: str(uuid.uuid4()),
        description="Persistent dialogue session identifier",
    )
    history: List[Dict[str, str]] = Field(
        default_factory=list,
        description="Sliding history of previous dialogue turns [{'role': 'user', 'content': '...'}, ...]",
    )
    server_owned: bool = False
    pilot_stream: bool = False
    audit_exchange_id: Optional[str] = None
    quota_date: Optional[str] = Field(
        default=None,
        description="Optional ISO date (YYYY-MM-DD) for deterministic testing of daily quotas",
    )


class ProactiveCardResponse(BaseModel):
    """Zero-LLM proactive dashboard card payload (Pattern 1B)."""
    card_type: str = Field(
        description="Card type: 'EXAM_SEATING', 'CLASS_SCHEDULE', 'UPCOMING_EXAM', 'NO_SCHEDULE'"
    )
    title: str = Field(description="Human-readable card header")
    key_details: Dict[str, Any] = Field(
        default_factory=dict,
        description="Structured operational details (room, bench, classes, times)",
    )
    generated_at: str = Field(
        default_factory=lambda: time.strftime("%Y-%m-%d %H:%M:%S"),
        description="Timestamp of card synthesis",
    )


class ExecutionTrace(BaseModel):
    """Complete diagnostic trace of internal agent decisions and retrieval steps."""
    session_id: str
    exchange_id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    turn_index: int = 1
    raw_query: str
    decision_type: Optional[str] = None
    retrieval_tool_called: Optional[str] = None
    tool_args: Optional[Dict[str, Any]] = None
    regenerated_query: Optional[str] = None
    cache_status: Optional[str] = None  # "HIT" | "MISS"
    cache_similarity: Optional[float] = None
    fused_candidate_count: int = 0
    active_parents_count: int = 0
    suppressed_obsolete_count: int = 0
    citations: List[Any] = Field(default_factory=list)
    llm_calls_used: int = 1
    tool_calls_used: int = 0
    lookup_attempts: List[Dict[str, str]] = Field(default_factory=list)
    error_note: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return self.model_dump()


class PerformanceMetrics(BaseModel):
    """SLA latency breakdown across the calibrated 6-tier hierarchy."""
    tier: str = Field(default="Tier 1: Call 1 Instant Answer (<150ms)")
    call1_gateway_ms: float = 0.0
    snapshot_prefetch_ms: float = 0.0
    cache_lookup_ms: float = 0.0
    retrieval_ms: float = 0.0
    call2_generation_ms: float = 0.0
    total_latency_ms: float = 0.0
    ttft_ms: float = 0.0
    tokens_per_sec: float = 0.0
    token_count: int = 0
    llm_calls: int = 1
    tool_calls: int = 0
    cache_hit: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return self.model_dump()


class EduRAGResponse(BaseModel):
    """Complete unified response produced by EduRAGPipeline."""
    answer_markdown: str
    trace: ExecutionTrace
    metrics: PerformanceMetrics
    citations: List[Any] = Field(default_factory=list)
    session_id: str


@dataclass
class PilotEvent:
    name: str
    data: Dict[str, Any]
