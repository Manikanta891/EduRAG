"""EduRAG Generation & Grounding Subsystem (Subsystem 5).

Includes:
- Jinja2 Grounded Prompt Template & Bottom Citations Formatter
- Asynchronous Token Streamer (AsyncIterator[str])
- Semantic Q&A Cache Manager with 3-Pronged Invalidation
"""

from src.generation.cache_manager import (
    CACHE_COSINE_SIM_THRESHOLD,
    CacheHitResult,
    SemanticCacheManager,
    compute_cosine_similarity,
)
from src.generation.prompts import (
    GROUNDED_SYSTEM_PROMPT_TEMPLATE,
    extract_citations_from_markdown,
    format_bottom_citations,
    format_tabular_markdown,
    render_grounded_prompt,
)
from src.generation.streamer import (
    DEFAULT_GROQ_MODEL,
    StreamMetrics,
    TokenStreamer,
)

__all__ = [
    "render_grounded_prompt",
    "format_bottom_citations",
    "extract_citations_from_markdown",
    "format_tabular_markdown",
    "GROUNDED_SYSTEM_PROMPT_TEMPLATE",
    "TokenStreamer",
    "StreamMetrics",
    "DEFAULT_GROQ_MODEL",
    "SemanticCacheManager",
    "CacheHitResult",
    "compute_cosine_similarity",
    "CACHE_COSINE_SIM_THRESHOLD",
]
