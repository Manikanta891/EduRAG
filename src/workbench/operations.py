"""Map the lesson catalog to concrete backend experiments."""

from src.workbench import ingestion, queries, runtime, storage

OPERATIONS = {
    "storage": storage.inspect_storage, "sql-security": storage.security, "quotas": storage.quotas,
    "embedding-cache": storage.embedding_cache, "answer-cache": storage.answer_cache,
    "cache-lifecycle": storage.cache_lifecycle,
    "extract": ingestion.extract, "pages": ingestion.extract, "invalid-file": ingestion.invalid_file,
    "pdf-fallback": ingestion.extract, "vision": ingestion.extract, "timetable": ingestion.timetable,
    "tabular": ingestion.tabular, "chunks": ingestion.extract, "index": ingestion.index_document,
    "duplicate": ingestion.duplicate, "delete": ingestion.delete_document, "publishing": ingestion.publishing,
    "identity": queries.identity, "snapshot": queries.snapshot, "context": queries.context,
    "gateway": queries.gateway, "injection": queries.gateway, "bm25": queries.bm25,
    "dense-search": queries.retrieval, "hybrid": queries.retrieval, "corrigendum": ingestion.corrigendum,
    "grader": queries.grader, "sql-tool": queries.sql_tool, "retrieval-fallback": queries.retrieval,
    "prompt": queries.prompt, "citations": queries.citations, "generate": queries.generate,
    "cache-warm": queries.warm_cache, "chat": runtime.chat, "stream": runtime.chat,
    "budgets": runtime.chat, "telemetry": runtime.telemetry, "benchmark": runtime.benchmark,
    "lifecycle": runtime.lifecycle,
}


def execute(workspace, trace, options, upload):
    OPERATIONS[trace.topic](workspace, trace, options, upload)
