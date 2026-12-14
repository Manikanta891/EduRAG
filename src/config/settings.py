"""EduRAG System Configuration & Environment Settings.

Loads configuration from environment variables or .env file using Pydantic BaseSettings.
Governed by Invariant 25 and Subsystems 1-6 specification in docs/master_architecture_specification.md.
"""

from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional, Union
from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

# Base directory for resolving relative paths and default .env location
PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent


class Settings(BaseSettings):
    """Core application settings for EduRAG."""

    # 1. API Keys (LLM & Dense Semantic Embeddings)
    groq_api_key: Optional[str] = Field(
        default=None,
        description="Groq API key for language-model inference.",
        validation_alias="GROQ_API_KEY",
    )
    gemini_api_key: Optional[str] = Field(
        default=None,
        description="Google Gemini API key for 3,072-dim embeddings and Vision OCR.",
        validation_alias=AliasChoices("GEMINI_API_KEY", "GOOGLE_API_KEY"),
    )

    # 2. Campus & Identity Configuration
    campus_name: str = Field(
        default="Apex Institute of Technology",
        description="Official campus/institution name.",
        validation_alias="CAMPUS_NAME",
    )

    # 3. Latency & Timeout SLAs (Invariant 25)
    retrieval_timeout_seconds: float = Field(
        default=1.5,
        description="Timeout for parallel hybrid retrieval (ChromaDB + BM25) in seconds.",
        validation_alias="RETRIEVAL_TIMEOUT_SECONDS",
    )
    total_pipeline_timeout_seconds: float = Field(
        default=120.0,
        gt=0,
        allow_inf_nan=False,
        description="Global hard circuit-breaker timeout for end-to-end inquiry.",
        validation_alias="TOTAL_PIPELINE_TIMEOUT_SECONDS",
    )
    groq_request_timeout_seconds: float = Field(
        default=30.0,
        gt=0,
        allow_inf_nan=False,
        description="Groq client timeout in seconds for routing, retry planning, and generation.",
        validation_alias="GROQ_REQUEST_TIMEOUT_SECONDS",
    )

    # 4. Storage & Persistence File Paths (Subsystem 1)
    sqlite_db_path: str = Field(
        default="data/edurag.db",
        description="Path to primary 15-table SQLite relational database.",
        validation_alias="SQLITE_DB_PATH",
    )
    chroma_db_path: str = Field(
        default="data/chroma_db",
        description="Directory path for ChromaDB vector store.",
        validation_alias="CHROMA_DB_PATH",
    )
    embedding_cache_db_path: str = Field(
        default="data/embedding_cache.db",
        description="Path to composite embedding SQLite disk cache.",
        validation_alias="EMBEDDING_CACHE_DB_PATH",
    )
    bm25_index_path: str = Field(
        default="data/indices/bm25_academic_index.joblib",
        description="Path to serialized BM25 index on disk.",
        validation_alias="BM25_INDEX_PATH",
    )

    # 5. Model Configuration
    groq_model: str = Field(
        default="openai/gpt-oss-120b",
        description="Default Groq LLM model name for reasoning & generation.",
        validation_alias="GROQ_MODEL",
    )
    groq_fast_model: str = Field(
        default="openai/gpt-oss-20b",
        description="Fast Groq LLM model for quick checks.",
        validation_alias="GROQ_FAST_MODEL",
    )
    gemini_embedding_model: str = Field(
        default="models/gemini-embedding-001",
        description="Gemini embedding model identifier.",
        validation_alias="GEMINI_EMBEDDING_MODEL",
    )
    embedding_dimensions: int = Field(
        default=3072,
        description="Dimensionality of dense semantic embeddings.",
        validation_alias="EMBEDDING_DIMENSIONS",
    )

    # 6. Operational Guardrails & Quotas (Invariants 15, 17)
    max_tool_call_budget: int = Field(
        default=2,
        description="Maximum tool invocations per user inquiry.",
        validation_alias="MAX_TOOL_CALL_BUDGET",
    )
    max_llm_call_budget: int = Field(
        default=3,
        description="Maximum LLM calls per user inquiry.",
        validation_alias="MAX_LLM_CALL_BUDGET",
    )
    daily_student_quota: int = Field(
        default=10,
        description="Maximum queries allowed per student per calendar day.",
        validation_alias="DAILY_STUDENT_QUOTA",
    )
    pilot_date: Optional[date] = Field(
        default=None,
        description="Optional server-controlled academic date for a repeatable local pilot.",
        validation_alias="EDURAG_PILOT_DATE",
    )

    model_config = SettingsConfigDict(
        env_file=str(PROJECT_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
        case_sensitive=False,
    )

    def resolve_path(self, path: Union[str, Path]) -> Path:
        """Resolves a relative path string or Path against PROJECT_ROOT to avoid CWD drift."""
        p = Path(path)
        return p if p.is_absolute() else (PROJECT_ROOT / p)

    @property
    def resolved_sqlite_db_path(self) -> Path:
        """Absolute, root-anchored path to SQLite database."""
        return self.resolve_path(self.sqlite_db_path)

    @property
    def resolved_chroma_db_path(self) -> Path:
        """Absolute, root-anchored path to ChromaDB vector store directory."""
        return self.resolve_path(self.chroma_db_path)

    @property
    def resolved_embedding_cache_db_path(self) -> Path:
        """Absolute, root-anchored path to embedding cache SQLite database."""
        return self.resolve_path(self.embedding_cache_db_path)

    @property
    def resolved_bm25_index_path(self) -> Path:
        """Absolute, root-anchored path to BM25 index joblib file."""
        return self.resolve_path(self.bm25_index_path)

    def ensure_directories(self) -> None:
        """Proactively provisions all essential runtime persistence directories."""
        self.resolved_sqlite_db_path.parent.mkdir(parents=True, exist_ok=True)
        self.resolved_chroma_db_path.mkdir(parents=True, exist_ok=True)
        self.resolved_embedding_cache_db_path.parent.mkdir(parents=True, exist_ok=True)
        self.resolved_bm25_index_path.parent.mkdir(parents=True, exist_ok=True)
        (PROJECT_ROOT / "data" / "SRKR_complete_dataset").mkdir(parents=True, exist_ok=True)
        (PROJECT_ROOT / "reports").mkdir(parents=True, exist_ok=True)

    def model_post_init(self, __context: Any) -> None:
        super().model_post_init(__context)
        self.ensure_directories()


@lru_cache()
def get_settings() -> Settings:
    """Return cached singleton instance of application settings."""
    return Settings()


# Convenient global singleton instance
settings = get_settings()
