"""Retrieval, Lineage & Knowledge Routing Subsystem (Subsystem 4).

Exports:
- ToolResult, TabularQueryArgs, SearchCandidate, ParentDocumentPassage, GraderResult, RetrievalContextResult
- execute_tabular_query
- HybridSearchEngine, fuse_ranks, compute_rrf_score
- CorrigendumLineageResolver, format_override_banner, LineageResolutionResult
- HybridRetrievalGrader, normalize_confidence_score
"""

from src.retrieval.contracts import (
    GraderResult,
    ParentDocumentPassage,
    RetrievalContextResult,
    SearchCandidate,
    TabularQueryArgs,
    ToolResult,
)
from src.retrieval.tabular_tool import execute_tabular_query
from src.retrieval.hybrid_search import (
    HybridSearchEngine,
    compute_rrf_score,
    fuse_ranks,
)
from src.retrieval.corrigendum_lineage import (
    CorrigendumLineageResolver,
    LineageResolutionResult,
    format_override_banner,
)
from src.retrieval.grader import (
    HybridRetrievalGrader,
    normalize_confidence_score,
)

__all__ = [
    "ToolResult",
    "TabularQueryArgs",
    "SearchCandidate",
    "ParentDocumentPassage",
    "GraderResult",
    "RetrievalContextResult",
    "execute_tabular_query",
    "HybridSearchEngine",
    "compute_rrf_score",
    "fuse_ranks",
    "CorrigendumLineageResolver",
    "LineageResolutionResult",
    "format_override_banner",
    "HybridRetrievalGrader",
    "normalize_confidence_score",
]
