"""Storage and security probes using the application's own persistence methods."""

import json
import math
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from src.generation.cache_manager import SemanticCacheManager
from src.preprocessing.gateway import check_daily_quota
from src.storage.cache import EmbeddingCache
from src.storage.db import get_current_ist_date
from src.storage.security import execute_raw_readonly_sandbox, get_readonly_connection, validate_and_build_query
from src.workbench.workspace import Unavailable


def inspect_storage(workspace, trace, options, upload):
    tables = workspace.db.get_all_tables()
    def inspect_schema():
        with workspace.db.get_connection() as conn:
            return {"tables": [{"table": table,
                                "rows": conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0],
                                "columns": [dict(row) for row in conn.execute(f'PRAGMA table_info("{table}")')]}
                               for table in tables]}
    trace.run(0, inspect_schema)
    trace.run(1, lambda: {
        "vectors": workspace.collection.get(limit=100, include=["documents", "metadatas"]),
        "bm25_entries": workspace.bm25.documents[:100], "bm25_disk_exists": Path(workspace.bm25.index_path).exists(),
    })
    table = options.get("table", "document_catalog")
    if table not in tables:
        raise ValueError("Select a table present in the workspace schema.")
    def rows():
        with workspace.db.get_connection() as conn:
            columns = [dict(row) for row in conn.execute(f'PRAGMA table_info("{table}")')]
            foreign_keys = [dict(row) for row in conn.execute(f'PRAGMA foreign_key_list("{table}")')]
        return {"table": table, "schema": columns, "foreign_keys": foreign_keys, "rows": workspace.table_rows(table, limit=100)}
    trace.run(2, rows)


def security(workspace, trace, options, upload):
    case = options.get("security_case", "allowed")
    table = options.get("table", "faculty_directory")
    filters = options.get("filters", {})
    raw = {
        "write": "DELETE FROM faculty_directory",
        "protected": "SELECT * FROM student_daily_quotas",
        "multiple": "SELECT * FROM faculty_directory; DELETE FROM faculty_directory",
    }
    before = workspace.db.get_table_count("faculty_directory")
    def build():
        if case in raw:
            return {"mode": "raw sandbox", "query": raw[case], "expected": "rejected"}
        if case == "injection":
            bound = {"full_name": "' OR 1=1; DROP TABLE faculty_directory; --"}
        else:
            bound = filters
        sql, parameters = validate_and_build_query(table, bound)
        return {"mode": "parameterized", "sql": sql, "parameters": parameters}
    arguments = trace.run(0, build)
    def execute():
        connection = get_readonly_connection(workspace.db.db_path)
        try:
            if case in raw:
                try:
                    if case == "protected":
                        validate_and_build_query("student_daily_quotas")
                    succeeded, result = execute_raw_readonly_sandbox(connection, raw[case])
                    return {"rejected": not succeeded, "result": result}
                except (ValueError, PermissionError, sqlite3.DatabaseError) as error:
                    return {"rejected": True, "reason": str(error)}
            return {"rows": [dict(row) for row in connection.execute(arguments["sql"], arguments["parameters"])],
                    "query_only": connection.execute("PRAGMA query_only").fetchone()[0]}
        finally:
            connection.close()
    result = trace.run(1, execute)
    after = trace.run(2, lambda: {"before_faculty_rows": before, "after_faculty_rows": workspace.db.get_table_count("faculty_directory")})
    trace.check(2, "The read-only probe leaves source rows intact", after["before_faculty_rows"] == after["after_faculty_rows"])
    if case in raw:
        trace.check(1, "The prohibited request is rejected", result["rejected"])
    elif case == "injection":
        trace.check(1, "Attack text is treated as a value and returns no rows", len(result["rows"]) == 0)


def quotas(workspace, trace, options, upload):
    profile = workspace.profile(options)
    date = get_current_ist_date()
    from src.config.settings import get_settings
    maximum = get_settings().daily_student_quota
    before = trace.run(0, lambda: {"student": profile["student_id"], "date": date,
                                  "count": workspace.db.get_daily_quota(profile["student_id"], date), "limit": maximum})
    attempts = int(options.get("attempts", 11))
    def request(_):
        return check_daily_quota(workspace.db, profile["student_id"], date, maximum).to_dict()
    def run_requests():
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(request, range(attempts)))
        return {"requests": results, "concurrent_workers": 4, "allowed": sum(item["allowed"] for item in results)}
    result = trace.run(1, run_requests)
    after = trace.run(2, lambda: {"count": workspace.db.get_daily_quota(profile["student_id"], date)})
    trace.check(2, "Allowed requests respect the remaining daily allowance",
                result["allowed"] == min(attempts, max(0, maximum - before["count"])))
    trace.check(2, "The persisted count never exceeds the rejection sentinel", after["count"] <= maximum + 1)


def embedding_cache(workspace, trace, options, upload):
    text = options.get("text") or "CS501 Operating Systems examination in LH-204."
    embedder = workspace.embedder
    model = embedder._cache_model("retrieval_document")
    trace.run(0, lambda: {
        "text": text, "model": model, "dimensions": embedder.dimensions,
        "composite_key": EmbeddingCache.compute_cache_key(model, embedder.dimensions, text.strip()),
        "entry_exists": embedder.cache.has_embedding(model, embedder.dimensions, text.strip()),
    })
    def embed():
        if not text.strip():
            raise ValueError("Enter non-empty text to embed.")
        if not embedder._configured:
            raise Unavailable("Configure the Gemini embedding provider to create a real vector.")
        vector = embedder.embed_text(text)
        return {"vector": vector[:64], "dimensions": len(vector), "preview_dimensions": 64,
                "cache_entry": {key: value for key, value in embedder.cache.get_entry(model, embedder.dimensions, text.strip()).items() if key != "embedding"}}
    first = trace.run(1, embed)
    count = embedder.cache.count()
    second = trace.run(2, embed)
    trace.check(2, "A repeated request leaves cache entry count unchanged", embedder.cache.count() == count)
    trace.check(2, "Cached and first vector previews agree within float32 precision", all(
        math.isclose(left, right, rel_tol=1e-6, abs_tol=1e-7)
        for left, right in zip(first["vector"], second["vector"])))
    trace.check(2, "The stored vector has the configured dimensions", second["dimensions"] == embedder.dimensions)


def answer_cache(workspace, trace, options, upload):
    profile = workspace.profile(options)
    document = workspace.select_document(options)
    question = (options.get("query") or "What is the attendance requirement?").strip()
    manager = SemanticCacheManager(workspace.db)
    scope = f'{profile["department"]}:{profile["current_semester"]}:{profile["section"]}'
    def write():
        return {"cache_id": manager.set_cache_entry(
            question, "Test fixture for {student_name}: verify the source passage in this workspace.",
            [{"doc_id": document["document_id"], "title": document["filename"]}], scope=scope,
        ), "scope": scope, "source_document": document["document_id"], "fixture_answer": True}
    inserted = trace.run(0, write)
    result = trace.run(1, lambda: manager.check_cache(question, profile["full_name"], scope, profile["student_id"]))
    trace.run(2, lambda: {"rows": workspace.db.get_table_rows("qa_semantic_cache"),
                         "matching_method": "Exact first, then backend character n-gram similarity when an embedder is absent."})
    trace.check(1, "The exact query reuses the stored test answer", result.hit and result.cache_id == inserted["cache_id"])


def cache_lifecycle(workspace, trace, options, upload):
    document = workspace.select_document(options)
    source = json.dumps([{"doc_id": document["document_id"]}])
    identifiers = {name: "lab_" + uuid4().hex for name in ("active", "expired", "nightly")}
    yesterday = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S")
    tomorrow = (datetime.now(timezone.utc) + timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S")
    def setup():
        for name, identifier in identifiers.items():
            workspace.db.set_qa_cache(identifier, f"fixture {identifier}", "Cache lifecycle fixture.", source,
                                      tomorrow if name == "active" else yesterday)
        return {"entries": identifiers, "rows": workspace.db.get_table_rows("qa_semantic_cache")}
    trace.run(0, setup)
    manager = SemanticCacheManager(workspace.db)
    def invalidate():
        return {
            "expired_on_read": manager.check_and_purge_expired_on_read(identifiers["expired"]),
            "nightly_purged": manager.nightly_cleanup(),
            "source_purged": manager.invalidate_by_document(document["document_id"]),
        }
    result = trace.run(1, invalidate)
    remaining = trace.run(2, lambda: {"rows": workspace.db.get_table_rows("qa_semantic_cache")})
    trace.check(1, "The expired-on-read entry was removed", result["expired_on_read"])
    trace.check(2, "All lifecycle fixture entries are absent", not any(row["cache_id"] in identifiers.values() for row in remaining["rows"]))
