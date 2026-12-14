"""Standardized Contracts & Schemas for EduRAG Retrieval Subsystem (Subsystem 4).

Defines:
- ToolResult: Universal return type for all agent tools, eliminating unhandled 500 errors.
- TabularQueryArgs: Parameters for universal tabular queries against SQLite.
- SearchCandidate: Candidate chunk representation with dual rank, RRF, and corrigendum flags.
- ParentDocumentPassage: Context passage resolved from SQLite document_parent_chunks.
- GraderResult: 3-tier hybrid confidence evaluation and sufficiency decision.
- RetrievalContextResult: Complete retrieval bundle returned to Call 2 / generation.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Union
from pydantic import BaseModel, Field


class ToolResult(BaseModel):
    """Universal return type for all agent tools. Eliminates unhandled 500 errors."""
    success: bool = Field(description="Whether the tool operation succeeded")
    data: Optional[Union[List[Dict[str, Any]], Dict[str, Any]]] = Field(
        default=None, description="Resulting rows or payload"
    )
    row_count: int = Field(default=0, description="Number of rows or items returned")
    error_type: Optional[str] = Field(
        default=None,
        description="Error classification: 'INVALID_SCHEMA', 'TIMEOUT', 'ZERO_ROWS', 'INFRA_ERROR', etc.",
    )
    error_message: Optional[str] = Field(
        default=None, description="Descriptive error explanation with schema hints"
    )
    fallback_suggested: Optional[str] = Field(
        default=None,
        description="Suggested recovery path: 'DOCUMENT_RAG', 'BM25_ONLY', 'INSTITUTIONAL_NOTICE'",
    )

    def to_dict(self) -> Dict[str, Any]:
        return self.model_dump()


class TabularQueryArgs(BaseModel):
    """Structured arguments for query_college_table Universal Tabular Tool."""
    table_name: str = Field(
        description="Target SQLite table (e.g. 'faculty_directory', 'seating_arrangements', 'exam_schedules', 'class_routines')"
    )
    filters: Dict[str, Any] = Field(
        default_factory=dict,
        description="Column-value filter pairs (e.g. {'department': 'CSE', 'full_name': 'Sharma'})",
    )
    desired_fields: List[str] = Field(
        default_factory=list,
        description="Columns to return (e.g. ['cabin_number', 'consultation_hours']). Empty list returns all columns.",
    )
    limit: int = Field(default=20, le=50, description="Max rows to return (hard capped at 20)")


class SearchCandidate(BaseModel):
    """A candidate child chunk returned by dense or sparse retrieval with fusion scores."""
    chunk_id: str
    text: str
    metadata: Dict[str, Any] = Field(default_factory=dict)
    dense_rank: Optional[int] = None
    dense_score: float = 0.0
    sparse_rank: Optional[int] = None
    sparse_score: float = 0.0
    base_rrf_score: float = 0.0
    boosted_rrf_score: float = 0.0
    is_corrigendum: bool = False
    parent_id: Optional[str] = None
    document_id: Optional[str] = None


class ParentDocumentPassage(BaseModel):
    """Authoritative parent chunk resolved from SQLite document_parent_chunks."""
    parent_id: str
    document_id: str
    page_number: Optional[int] = 1
    section_title: Optional[str] = "General"
    full_text: str
    filename: str = ""
    category: str = ""
    department: str = "ALL"
    drive_view_url: str = ""
    uploaded_at: Optional[str] = None
    effective_date: Optional[str] = None
    doc_version: int = 1
    is_corrigendum: bool = False
    supersedes_doc_id: Optional[str] = None
    is_latest_corrigendum: bool = True
    is_authoritative: bool = False
    override_banner: Optional[str] = None
    child_chunk_ids: List[str] = Field(default_factory=list)


class GraderResult(BaseModel):
    """Result of the 3-Tier Hybrid Retrieval Grader."""
    tier: str = Field(
        description="Grader tier: 'TIER_1_PASS', 'TIER_2_LLM_PASS', 'TIER_2_LLM_FAIL', 'TIER_3_FAIL'"
    )
    pass_grade: bool = Field(description="Whether context passed evaluation and can proceed to generation")
    confidence_score: float = Field(description="Confidence percentage (0.0 to 100.0 or 0.0 to 1.0)")
    action: str = Field(description="Action to take: 'PROCEED', 'RETRY', 'FALLBACK'")
    reasoning: str = Field(description="Explanation of grading verdict")
    llm_called: bool = Field(default=False, description="Whether Groq LLM was called in Tier 2")


class RetrievalContextResult(BaseModel):
    """Aggregated retrieval result package for Call 2 grounded generation."""
    query: str
    dense_candidates: List[Dict[str, Any]] = Field(default_factory=list)
    sparse_candidates: List[Dict[str, Any]] = Field(default_factory=list)
    fused_candidates: List[SearchCandidate] = Field(default_factory=list)
    parent_passages: List[ParentDocumentPassage] = Field(default_factory=list)
    suppressed_passages: List[Dict[str, Any]] = Field(default_factory=list)
    grader_result: Optional[GraderResult] = None
    retrieval_ms: float = 0.0
