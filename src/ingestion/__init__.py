"""EduRAG Ingestion, Extraction & Indexing Subsystem (Slice 2)."""

from src.ingestion.schemas import (
    TimetableSlot,
    ValidatedSlot,
    IngestedDocumentMetadata,
    VALID_DAYS,
    COURSE_CODE_REGEX,
    ROOM_NUMBER_REGEX,
)
from src.ingestion.parsers import (
    PDFParser,
    DocxParser,
    TextParser,
    VisionOCRParser,
    CSVExcelNormalizer,
    ParsedDocument,
    ParsedPage,
    BoundingBox,
    compute_file_hash,
)
from src.ingestion.timetable_parser import (
    TimetableParser,
)
from src.ingestion.chunker import (
    HierarchicalChunker,
    ChildChunk,
    ParentChunk,
    CHILD_CHUNK_MIN_CHARS,
    CHILD_CHUNK_MAX_CHARS,
    PARENT_CHUNK_MIN_CHARS,
    PARENT_CHUNK_MAX_CHARS,
)
from src.ingestion.embedder import (
    GeminiEmbedder,
    DEFAULT_MODEL_NAME,
    DEFAULT_DIMENSIONS,
)
from src.ingestion.bm25_indexer import (
    BM25Indexer,
    academic_tokenizer,
)
from src.ingestion.dual_indexer import (
    DualIndexer,
    IngestionResult,
    EXPECTED_TABLE_COLUMNS,
)
from src.ingestion.pipeline import (
    DocumentIngestionPipeline,
    DocumentIngestionResult,
)

__all__ = [
    "TimetableSlot",
    "ValidatedSlot",
    "IngestedDocumentMetadata",
    "VALID_DAYS",
    "COURSE_CODE_REGEX",
    "ROOM_NUMBER_REGEX",
    "PDFParser",
    "DocxParser",
    "TextParser",
    "VisionOCRParser",
    "CSVExcelNormalizer",
    "ParsedDocument",
    "ParsedPage",
    "BoundingBox",
    "compute_file_hash",
    "TimetableParser",
    "HierarchicalChunker",
    "ChildChunk",
    "ParentChunk",
    "CHILD_CHUNK_MIN_CHARS",
    "CHILD_CHUNK_MAX_CHARS",
    "PARENT_CHUNK_MIN_CHARS",
    "PARENT_CHUNK_MAX_CHARS",
    "GeminiEmbedder",
    "DEFAULT_MODEL_NAME",
    "DEFAULT_DIMENSIONS",
    "BM25Indexer",
    "academic_tokenizer",
    "DualIndexer",
    "IngestionResult",
    "EXPECTED_TABLE_COLUMNS",
    "DocumentIngestionPipeline",
    "DocumentIngestionResult",
]
