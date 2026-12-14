"""Persistent, isolated stores and measured execution for developer experiments."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import threading
import time
from dataclasses import asdict, is_dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from uuid import uuid4

import chromadb

from src.config.settings import get_settings
from src.ingestion.bm25_indexer import BM25Indexer
from src.ingestion.embedder import GeminiEmbedder
from src.ingestion.pipeline import DocumentIngestionPipeline
from src.ingestion.parsers import compute_file_hash
from src.storage.db import ALL_RELATIONAL_TABLES, DatabaseManager, get_current_ist_date
from src.storage.pilot import redact
from src.workbench.catalog import LESSONS
from src.workbench.fixtures import sample_file

logger = logging.getLogger(__name__)


class Unavailable(RuntimeError):
    """A required provider or source is currently unavailable."""


def plain(value):
    if hasattr(value, "model_dump"):
        return plain(value.model_dump())
    if hasattr(value, "to_dict"):
        return plain(value.to_dict())
    if is_dataclass(value):
        return plain(asdict(value))
    if isinstance(value, dict):
        return {str(key): plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [plain(item) for item in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if hasattr(value, "tolist"):
        return plain(value.tolist())
    if isinstance(value, (Path, date, datetime)):
        return str(value)
    return value


def write_json(path, value):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(plain(value), ensure_ascii=False, allow_nan=False), encoding="utf-8")
    temporary.replace(path)


class Trace:
    def __init__(self, topic, emit):
        self.topic = topic
        self.emit = emit
        self.steps = []
        self.started = time.perf_counter()
        self.failed = False

    def run(self, index, operation):
        checkpoint = LESSONS[self.topic]["steps"][index]
        self.emit("step_start", {"index": index, **checkpoint})
        started = time.perf_counter()
        try:
            data = operation()
        except Exception as error:
            status = "unavailable" if isinstance(error, Unavailable) else "failed"
            message = f"{type(error).__name__}: {redact(str(error))[:2000]}"
            self.steps.append({
                **checkpoint, "index": index, "status": status, "data": {"error": message},
                "duration_ms": round((time.perf_counter() - started) * 1000, 2), "checks": [],
            })
            self.emit("step", self.steps[-1])
            self.failed = True
            raise
        result = {
            **checkpoint, "index": index, "status": "observed", "data": plain(data),
            "duration_ms": round((time.perf_counter() - started) * 1000, 2), "checks": [],
        }
        self.steps.append(result)
        self.emit("step", result)
        return data

    def check(self, index, label, condition):
        record = next(item for item in self.steps if item["index"] == index)
        record["checks"].append({"label": label, "passed": bool(condition)})
        record["status"] = "passed" if all(item["passed"] for item in record["checks"]) else "failed"
        self.failed = self.failed or not condition
        self.emit("step", record)


class Workspace:
    def __init__(self, path):
        self.path = Path(path)
        self.id = self.path.name
        self.lock = threading.Lock()
        self.db = DatabaseManager(self.path / "edurag.db")
        self.bm25 = BM25Indexer(self.path / "bm25.joblib")
        if Path(self.bm25.index_path).exists():
            self.bm25.load()
        settings = get_settings()
        self.embedder = GeminiEmbedder(
            model_name=settings.gemini_embedding_model, dimensions=settings.embedding_dimensions,
            cache_db_path=str(self.path / "embedding_cache.db"), require_provider=True,
        )
        client = chromadb.PersistentClient(path=str(self.path / "chroma"))
        self.collection = client.get_or_create_collection("dev2_knowledge")
        self.ingestion = DocumentIngestionPipeline(
            db_manager=self.db, embedder=self.embedder, bm25_indexer=self.bm25, collection=self.collection,
        )
        self._seed()

    def _seed(self):
        if self.db.get_student("LAB-CSE-A"):
            return
        self.db.insert_student("LAB-CSE-A", "Aarav · CSE A", "aarav@example.edu", "CSE", 5, section="A")
        self.db.insert_student("LAB-CSE-B", "Meera · CSE B", "meera@example.edu", "CSE", 5, section="B")
        self.db.insert_student("LAB-ECE-A", "Riya · ECE A", "riya@example.edu", "ECE", 5, section="A")
        self.db.insert_faculty("LAB-F01", "Dr. Ananya Rao", "CSE", "Professor", "LH-111", "ananya@example.edu")
        today = get_current_ist_date()
        self.db.insert_exam_schedule("LAB", "CSE", 5, "CS501", "Operating Systems", today, "10:00 AM - 12:00 PM")
        self.db.insert_seating("Lab midsemester", "CS501", today, "LAB-CSE-A", "Academic Block", "LH-204", "A-01")
        self.db.insert_seating("Lab midsemester", "CS501", today, "LAB-CSE-B", "Academic Block", "LH-204", "B-02")
        day = datetime.fromisoformat(today).strftime("%A")
        self.db.insert_class_routine("CSE", 5, "A", day, "09:00 AM - 10:00 AM", "CS501", "LH-204")
        self.db.insert_class_routine("CSE", 5, "B", day, "09:00 AM - 10:00 AM", "CS502", "LH-205")
        for filename, data, department in [
            ("policy.txt", sample_file("policy.txt"), "ALL"),
            ("library.txt", b"Library books can be borrowed for fourteen days. Renewals are approved by the librarian.", "ALL"),
            ("ece-notice.txt", b"The ECE laboratory inspection is on Friday in EC-204. This notice is for ECE students.", "ECE"),
        ]:
            fingerprint = compute_file_hash(data)
            directory = self.path / "uploads"
            directory.mkdir(exist_ok=True)
            (directory / f"{fingerprint}.txt").write_bytes(data)
            self.ingestion.ingest_document(
                data, filename, category="notices", department=department, dense=False, warm_cache=False,
                drive_view_url=f"/api/dev2/workspaces/{self.id}/files/{fingerprint}",
            )

    def profile(self, options):
        profile = self.db.get_student(options.get("student", "LAB-CSE-A"))
        if not profile:
            raise ValueError("Choose a student from this test workspace.")
        return profile

    def summary(self):
        from src.ingestion.schedule_publishing import SchedulePublisher
        tables = self.db.get_all_tables()
        with self.db.get_connection() as conn:
            counts = {table: conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0] for table in tables}
        return {
            "id": self.id, "counts": counts, "vectors": self.collection.count(),
            "bm25_entries": self.bm25.total_documents, "embedding_cache": self.embedder.cache.count(),
            "documents": self.db.get_all_documents(limit=200), "students": self.db.get_all_students(limit=1000),
            "versions": SchedulePublisher(self.db).list_versions(),
        }

    def table_rows(self, table, limit=100):
        if table in ALL_RELATIONAL_TABLES:
            return self.db.get_table_rows(table, limit=limit)
        if table not in self.db.get_all_tables():
            raise ValueError("Choose a table from this workspace's schema.")
        from src.storage.security import validate_identifier
        validate_identifier(table, "table")
        with self.db.get_connection() as conn:
            return [dict(row) for row in conn.execute(f'SELECT * FROM "{table}" LIMIT ?', (limit,))]

    def linked_counts(self, document):
        with self.db.get_connection() as conn:
            parents = conn.execute("SELECT COUNT(*) FROM document_parent_chunks WHERE document_id = ?", (document,)).fetchone()[0]
            answers = conn.execute("SELECT COUNT(*) FROM qa_semantic_cache WHERE sources_json LIKE ?", (f'%"{document}"%',)).fetchone()[0]
        return {
            "catalog": int(self.db.get_document(document) is not None), "parents": parents,
            "vectors": len(self.collection.get(where={"document_id": document})["ids"]),
            "bm25": sum(item.get("metadata", {}).get("document_id") == document for item in self.bm25.documents),
            "answer_cache": answers,
        }

    def select_document(self, options):
        identifier = options.get("document")
        documents = self.db.get_all_documents(limit=200)
        if not identifier and documents:
            identifier = next((item["document_id"] for item in documents if item["filename"] == "policy.txt"), documents[0]["document_id"])
        document = self.db.get_document(identifier) if identifier else None
        if not document:
            raise ValueError("Select an existing workspace document.")
        return document

    def parents(self, identifier):
        with self.db.get_connection() as conn:
            return [dict(row) for row in conn.execute(
                "SELECT * FROM document_parent_chunks WHERE document_id = ? ORDER BY page_number, parent_id",
                (identifier,),
            )]

    def engine(self):
        from src.retrieval.hybrid_search import HybridSearchEngine
        return HybridSearchEngine(
            db_manager=self.db, chroma_collection=self.collection, bm25_indexer=self.bm25,
            embedder=self.embedder, timeout_seconds=get_settings().retrieval_timeout_seconds,
        )

    def pipeline(self):
        from src.generation.cache_manager import SemanticCacheManager
        from src.orchestration.pipeline import EduRAGPipeline
        return EduRAGPipeline(
            db_manager=self.db, hybrid_search_engine=self.engine(),
            cache_manager=SemanticCacheManager(self.db, embedder=self.embedder),
            total_pipeline_timeout_seconds=get_settings().total_pipeline_timeout_seconds,
        )

    def run(self, topic, options, upload, emit):
        from src.workbench.operations import execute
        trace = Trace(topic, emit)
        identifier = uuid4().hex
        before = self.summary()
        error = None
        try:
            execute(self, trace, options, upload)
        except Exception as cause:
            logger.warning("Developer experiment %s failed (%s)", topic, type(cause).__name__)
            error = trace.steps[-1]["data"].get("error") if trace.steps else "The experiment could not start."
        after = self.summary()
        status = "failed" if trace.failed else "observed"
        if trace.steps and any(item["status"] == "unavailable" for item in trace.steps):
            status = "unavailable"
        elif trace.steps and not trace.failed and any(item["checks"] for item in trace.steps):
            status = "passed"
        result = {
            "id": identifier, "topic": topic, "status": status, "steps": trace.steps,
            "error": error, "created_at": datetime.now(timezone.utc).isoformat(),
            "duration_ms": round((time.perf_counter() - trace.started) * 1000, 2),
            "before": before, "after": after, "input": {
                "options": options, "filename": upload[0],
                "source": {
                    "filename": upload[0], "bytes": len(upload[1]), "sha256": compute_file_hash(upload[1]),
                    "url": f"/api/dev2/workspaces/{self.id}/files/{compute_file_hash(upload[1])}",
                } if upload[0] else None,
            },
        }
        directory = self.path / "runs"
        directory.mkdir(exist_ok=True)
        write_json(directory / f"{identifier}.json", result)
        emit("result", result)
        return result


def await_result(coroutine):
    return asyncio.run(coroutine)
