"""EduRAG Production FastAPI Application (Subsystem 6).

Exposes:
- POST /api/chat: Server-Sent Events (SSE) token streaming endpoint.
- GET /api/student/proactive-card: Zero-LLM proactive dashboard card (Pattern 1B).
- GET /api/daily-quota: Atomic daily rate-limit verification.
- GET /api/health: Database, vector store, and service health check.
"""

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import aclosing
from datetime import date
from typing import AsyncIterator, Literal
from uuid import UUID, uuid4

from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, Response, UploadFile
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from src.config.settings import get_settings
from src.api.admin_records import router as admin_records_router, source_router as campus_documents_router
from src.api.auth import COOKIE, authenticate, load_student, require_admin, router as auth_router
from src.api.dependencies import get_pipeline
from src.api.dev_workbench import router as dev_workbench_router
from src.api.admin_access import router as admin_access_router
from src.ingestion.notice_publishing import NoticePublisher
from src.ingestion.schedule_publishing import ScheduleConflict, SchedulePublisher
from src.orchestration.contracts import ChatRequest, PilotEvent, ProactiveCardResponse
from src.orchestration.lifecycle import app_lifespan, track_background_task
from src.orchestration.pipeline import EduRAGPipeline
from src.orchestration.pilot_records import SEAT_FIELDS, campus_date, daily_card, seat_result, timetable_result
from src.retrieval.access import NOTICE_CATEGORIES, visible_document
from src.storage.pilot import audit, list_audit, session_account
from src.storage.pilot_chat import list_chats, read_chat, record_incomplete, remove_chat, start_exchange

logger = logging.getLogger(__name__)

# Initialize FastAPI app with lifespan manager (Architecture Invariant 30)
app = FastAPI(
    title="EduRAG Enterprise Campus Assistant API",
    description="High-performance, strictly grounded multi-tier RAG assistant for engineering colleges.",
    version="1.0.0",
    lifespan=app_lifespan,
)
app.include_router(auth_router)
app.include_router(admin_records_router)
app.include_router(admin_access_router)
app.include_router(campus_documents_router)
app.include_router(dev_workbench_router)


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, error: RequestValidationError):
    if request.url.path == "/api/auth/login":
        return JSONResponse(status_code=422, content={"detail": "Enter a valid username and password."})
    return await request_validation_exception_handler(request, error)

# CORS Middleware for frontend and workbench integration
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    expose_headers=["X-Chat-Session"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/")
async def root():
    """Root discovery endpoint."""
    return {
        "service": "EduRAG Enterprise Campus Assistant API",
        "version": "1.0.0",
        "status": "ONLINE",
        "docs_url": "/docs",
        "endpoints": [
            "POST /api/chat (SSE streaming)",
            "GET /api/student/proactive-card (Pattern 1B)",
            "GET /api/daily-quota",
            "GET /api/health",
        ],
    }


class ChatInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    user_message: str = Field(min_length=1, max_length=3000)
    session_id: UUID | None = None
    stream_format: Literal["pilot-v1"] | None = None


def sse(event, data):
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def stream_error(trace):
    if trace and trace.decision_type == "QUOTA_REJECTION":
        return {"code": "quota_exceeded", "message": "Your daily query quota has been reached.", "retryable": False}
    if trace and trace.error_note == "TimeoutError":
        return {"code": "response_timeout", "message": "The response took too long to complete. Try again.", "retryable": True}
    if trace and trace.error_note == "GenerationTruncatedError":
        return {"code": "response_too_long", "message": "The answer reached the model's response limit. Ask for one section at a time or a shorter answer.", "retryable": True}
    if trace and trace.error_note in {"GatewayUnavailableError", "GenerationUnavailableError"}:
        return {"code": "provider_unavailable", "message": "The AI service is temporarily unavailable. Try again.", "retryable": True}
    return {"code": "stream_failed", "message": "The response could not be completed. Try again.", "retryable": True}


class ChatStreamingResponse(StreamingResponse):
    async def stream_response(self, send):
        # When socket writes fail, close the body iterator before leaving the response.
        async with aclosing(self.body_iterator):
            await super().stream_response(send)


@app.post("/api/chat")
async def chat_endpoint(
    request: ChatInput,
    account=Depends(authenticate),
    pipeline: EduRAGPipeline = Depends(get_pipeline),
):
    if not request.user_message.strip():
        raise HTTPException(422, "Enter a question.")
    student = await asyncio.to_thread(load_student, pipeline.db, account)
    session = str(request.session_id or uuid4())
    pilot = request.stream_format == "pilot-v1"
    if pilot and len(request.user_message.strip().encode("utf-8")) > 4000:
        raise HTTPException(422, "Shorten the question.")
    exchange_id = uuid4().hex
    req = ChatRequest(user_message=request.user_message, student=student, session_id=session, server_owned=True,
                      pilot_stream=pilot, audit_exchange_id=exchange_id)
    if not await asyncio.to_thread(
        start_exchange, pipeline.db, req, exchange_id, create=request.session_id is None or not pilot,
    ):
        raise HTTPException(404, "Chat session not found.")

    async def events() -> AsyncIterator[str]:
        trace, metrics = {}, {}
        chunks = []
        reason = "interrupted"
        try:
            async with aclosing(pipeline.process_query_stream(req, _trace_out=trace, _metrics_out=metrics)) as response:
                async for token in response:
                    if isinstance(token, PilotEvent):
                        yield sse(token.name, token.data)
                    else:
                        chunks.append(token)
                        yield sse("text", {"delta": token}) if pilot else (
                            "".join(f"data: {line}\n" for line in token.split("\n")) + "\n"
                        )
            result = trace.get("trace")
            failed = result is None or result.error_note or result.decision_type == "QUOTA_REJECTION"
            if failed:
                error = stream_error(result)
                reason = error["code"]
                if pilot:
                    yield sse("error", error)
                elif result and result.decision_type == "QUOTA_REJECTION":
                    yield "data: [DONE]\n\n"
                else:
                    yield "event: error\ndata: The response could not be completed.\n\n"
            else:
                reason = None
                yield sse("complete", {"session_id": session, "exchange_id": exchange_id}) if pilot else "data: [DONE]\n\n"
        except Exception as error:
            reason = type(error).__name__
            logger.warning("Chat stream failed for session %s (%s)", session, reason)
            yield sse("error", stream_error(trace.get("trace"))) if pilot else (
                "event: error\ndata: The response could not be completed.\n\n"
            )
        finally:
            if reason:
                record_incomplete(pipeline.db, req, exchange_id, "".join(chunks), reason,
                                  trace.get("trace"), metrics.get("metrics"))

    return ChatStreamingResponse(
        events(), media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no", "X-Chat-Session": session},
    )


@app.get("/api/student/proactive-card", response_model=ProactiveCardResponse)
def proactive_card_endpoint(account=Depends(authenticate), pipeline=Depends(get_pipeline)):
    student = load_student(pipeline.db, account)
    kind, title, details = daily_card(pipeline.db, student, campus_date())
    return ProactiveCardResponse(card_type=kind, title=title, key_details={
        "student_id": student.student_id, "department": student.department, "semester": student.semester, **details,
    })


@app.get("/api/daily-quota")
def daily_quota_endpoint(account=Depends(authenticate), pipeline=Depends(get_pipeline)):
    student = load_student(pipeline.db, account)
    maximum = pipeline.db.get_quota_limit(student.student_id, campus_date().isoformat(), get_settings().daily_student_quota)
    count = min(maximum, pipeline.db.get_daily_quota(student.student_id, campus_date().isoformat()))
    return {"student_id": student.student_id, "daily_count": count, "max_quota": maximum, "remaining": maximum - count}


@app.get("/api/student/seat")
def student_seat(account=Depends(authenticate), pipeline=Depends(get_pipeline)):
    student = load_student(pipeline.db, account)
    return seat_result(pipeline.db, student, campus_date())[0]


@app.get("/api/student/timetable")
def student_timetable(account=Depends(authenticate), pipeline=Depends(get_pipeline)):
    student = load_student(pipeline.db, account)
    return timetable_result(pipeline.db, student, campus_date())[0]


@app.get("/api/student/chats")
def student_chats(account=Depends(authenticate), pipeline=Depends(get_pipeline)):
    student = load_student(pipeline.db, account)
    return {"chats": list_chats(pipeline.db, student.student_id)}


@app.get("/api/student/chats/{session_id}")
def student_chat(session_id: str, account=Depends(authenticate), pipeline=Depends(get_pipeline)):
    student = load_student(pipeline.db, account)
    chat = read_chat(pipeline.db, student.student_id, session_id)
    if chat is None:
        raise HTTPException(404, "Chat session not found.")
    return chat


@app.delete("/api/student/chats/{session_id}", status_code=204)
def delete_student_chat(session_id: str, account=Depends(authenticate), pipeline=Depends(get_pipeline)):
    student = load_student(pipeline.db, account)
    if not remove_chat(pipeline.db, student.student_id, session_id):
        raise HTTPException(404, "Chat session not found.")
    return Response(status_code=204)


def get_schedule_publisher(pipeline=Depends(get_pipeline)):
    return SchedulePublisher(pipeline.db, embedder=pipeline.hybrid_search_engine.embedder,
                             bm25=pipeline.hybrid_search_engine.bm25, collection=pipeline.hybrid_search_engine.collection)


async def read_upload(file: UploadFile) -> bytes:
    limit = 10 * 1024 * 1024
    contents = await file.read(limit + 1)
    if not contents:
        raise HTTPException(422, "The uploaded file is empty.")
    if len(contents) > limit:
        raise HTTPException(413, "The upload exceeds 10 MiB.")
    return contents


@app.post("/api/admin/schedules", status_code=201)
async def prepare_schedule(
    file: UploadFile = File(...),
    kind: Literal["class_routines", "exam_schedules", "seating_arrangements"] = Form(...),
    department: str = Form(..., max_length=50),
    semester: int = Form(..., ge=1, le=8),
    audience: str = Form(..., max_length=80),
    column_mapping: str = Form("{}"),
    filter_scope: bool = Form(False),
    admin=Depends(require_admin),
    publisher=Depends(get_schedule_publisher),
):
    contents = await read_upload(file)
    try:
        mapping = json.loads(column_mapping)
        if not isinstance(mapping, dict) or any(not isinstance(value, str) for value in mapping.values()):
            raise ValueError("Column mapping must map uploaded column names to schedule fields.")
        return await asyncio.to_thread(
            publisher.prepare, contents, file.filename or "schedule.csv", kind, department,
            semester, audience, admin, mapping, filter_scope,
        )
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


@app.get("/api/admin/schedules")
def list_schedules(admin=Depends(require_admin), publisher=Depends(get_schedule_publisher)):
    return publisher.list_versions()


@app.get("/api/student/schedules/{document_id}")
def published_schedule(document_id: str, account=Depends(authenticate), pipeline=Depends(get_pipeline)):
    student = load_student(pipeline.db, account)
    version_id = document_id[len("SCHEDULE_"):] if document_id.startswith("SCHEDULE_") else None
    with pipeline.db.get_connection() as conn:
        conn.execute("BEGIN")
        version = conn.execute(
            "SELECT kind, filename, audience, rows_json FROM schedule_versions WHERE (version_id = ? OR document_id = ?) "
            "AND state = 'published' AND json_array_length(rows_json) > 0 "
            "AND department = ? COLLATE NOCASE AND semester = ?",
            (version_id, document_id, student.department, student.semester),
        ).fetchone()
        if not version:
            raise HTTPException(404, "Published schedule not found.")
        rows = json.loads(version["rows_json"])
        if version["kind"] == "seating_arrangements":
            rows = [{field: row[field] for field in SEAT_FIELDS} for row in rows
                    if row["student_id"] == student.student_id and row.get("status") != "ARCHIVED_PAST_CYCLE"]
            if not rows:
                raise HTTPException(404, "Published schedule not found.")
        elif version["kind"] == "class_routines" and version["audience"].casefold() not in {
            "all", (student.section or "").casefold(),
        }:
            raise HTTPException(404, "Published schedule not found.")
    return {"filename": version["filename"], "rows": rows}


@app.get("/api/student/notices/{document_id}")
def published_notice(document_id: str, account=Depends(authenticate), pipeline=Depends(get_pipeline)):
    student = load_student(pipeline.db, account)
    with pipeline.db.get_connection() as conn:
        conn.execute("BEGIN")
        notice = conn.execute("SELECT * FROM document_catalog WHERE document_id = ?", (document_id,)).fetchone()
        if not visible_document(notice, student.to_profile_dict()) or notice["category"] not in NOTICE_CATEGORIES:
            raise HTTPException(404, "Published notice not found.")
        parts = conn.execute("SELECT full_text FROM document_parent_chunks WHERE document_id = ? ORDER BY rowid",
                             (document_id,))
        return {"title": notice["filename"], "text": "\n\n".join(row["full_text"] for row in parts)}


@app.get("/api/admin/schedules/{version}")
def preview_schedule(version: str, admin=Depends(require_admin), publisher=Depends(get_schedule_publisher)):
    try:
        return publisher.get(version)
    except LookupError as error:
        raise HTTPException(404, str(error)) from error


def change_schedule(publisher, version, admin, *, restore=False):
    try:
        return publisher.publish(version, admin, restore=restore)
    except LookupError as error:
        raise HTTPException(404, str(error)) from error
    except ScheduleConflict as error:
        publisher.audit_failed_change(version, admin, restore, "conflict")
        raise HTTPException(409, str(error)) from error
    except Exception as error:
        publisher.audit_failed_change(version, admin, restore, type(error).__name__)
        logger.warning("Schedule version %s could not be published (%s)", version, type(error).__name__)
        raise HTTPException(503, "The schedule change failed. The previously published schedule remains live.") from error


@app.post("/api/admin/schedules/{version}/publish")
def publish_schedule(version: str, admin=Depends(require_admin), publisher=Depends(get_schedule_publisher)):
    return change_schedule(publisher, version, admin)


@app.post("/api/admin/schedules/{version}/restore")
def restore_schedule(version: str, admin=Depends(require_admin), publisher=Depends(get_schedule_publisher)):
    return change_schedule(publisher, version, admin, restore=True)


@app.post("/api/admin/schedules/{version}/remove", status_code=201)
def prepare_schedule_removal(version: str, admin=Depends(require_admin), publisher=Depends(get_schedule_publisher)):
    try:
        return publisher.prepare_scope_removal(version, admin)
    except LookupError as error:
        raise HTTPException(404, str(error)) from error
    except ScheduleConflict as error:
        raise HTTPException(409, str(error)) from error


def get_notice_publisher(pipeline=Depends(get_pipeline)):
    return NoticePublisher(pipeline.db, embedder=pipeline.hybrid_search_engine.embedder,
                           bm25=pipeline.hybrid_search_engine.bm25, collection=pipeline.hybrid_search_engine.collection)


@app.get("/api/admin/notices")
def list_notices(admin=Depends(require_admin), publisher=Depends(get_notice_publisher)):
    return {"notices": publisher.list_notices()}


@app.get("/api/admin/audit")
def list_pilot_audit(
    request: Request, before: int | None = Query(None, ge=1), limit: int = Query(200, ge=1, le=500),
    admin=Depends(require_admin), pipeline=Depends(get_pipeline),
):
    account = session_account(pipeline.db, request.cookies.get(COOKIE, ""))
    if not account or account["id"] != "pilot-admin" or admin != account["id"]:
        raise HTTPException(403, "Pilot administrator access is required.")
    return {"events": list_audit(pipeline.db, before=before, limit=limit)}


@app.post("/api/admin/notices", status_code=201)
async def publish_notice(
    file: UploadFile = File(...),
    drive_url: str | None = Form(None, max_length=2000),
    title: str | None = Form(None, max_length=255),
    department: str = Form("ALL", max_length=50),
    section: str | None = Form(None, max_length=20),
    semester: int | None = Form(None, ge=1, le=8),
    reference_number: str | None = Form(None, max_length=120),
    effective_date: date | None = Form(None),
    supersedes_doc_id: str | None = Form(None, max_length=100),
    admin=Depends(require_admin),
    publisher=Depends(get_notice_publisher),
    pipeline=Depends(get_pipeline),
):
    contents = await read_upload(file)
    try:
        document_id = await asyncio.to_thread(
            publisher.publish, contents, file.filename or "notice.txt", department, section, drive_url, admin=admin, title=title,
            semester=semester, reference_number=reference_number, effective_date=effective_date.isoformat() if effective_date else None,
            supersedes_doc_id=supersedes_doc_id,
        )
    except ValueError as error:
        with publisher.db.get_connection() as conn:
            audit(conn, "notice.publish", admin, None, "rejected", reason=type(error).__name__)
        raise HTTPException(422, str(error)) from error
    except Exception as error:
        with publisher.db.get_connection() as conn:
            audit(conn, "notice.publish", admin, None, "failed", reason=type(error).__name__)
        logger.warning("Notice publication failed (%s)", type(error).__name__)
        raise HTTPException(503, "The notice could not be published.") from error
    track_background_task(asyncio.to_thread(publisher.warm, document_id, pipeline.gateway_agent))
    return {"document_id": document_id, "status": "published"}


@app.delete("/api/admin/notices/{document_id}", status_code=204)
def delete_notice(document_id: str, admin=Depends(require_admin), publisher=Depends(get_notice_publisher)):
    try:
        publisher.remove(document_id, admin=admin)
    except LookupError as error:
        raise HTTPException(404, str(error)) from error


@app.get("/api/health")
async def health_check(pipeline: EduRAGPipeline = Depends(get_pipeline)):
    """Health check validating relational database, vector store, and system services."""
    db_ok = False
    try:
        pipeline.db.get_table_count("students")
        db_ok = True
    except Exception as e:
        logger.error(f"Database health check failed: {e}")

    chroma_ok = False
    try:
        if pipeline.hybrid_search_engine.collection:
            pipeline.hybrid_search_engine.collection.count()
            chroma_ok = True
    except Exception as e:
        logger.error(f"Chroma health check failed: {e}")

    bm25_ok = pipeline.hybrid_search_engine.bm25.total_documents > 0

    status = "HEALTHY" if (db_ok and chroma_ok and bm25_ok) else "DEGRADED"

    return {
        "status": status,
        "service": "EduRAG",
        "version": "1.0.0",
        "checks": {
            "sqlite_database": "UP" if db_ok else "DOWN",
            "chroma_vector_store": "UP" if chroma_ok else "DOWN",
            "bm25_sparse_index": "UP" if bm25_ok else "DOWN",
        },
    }
