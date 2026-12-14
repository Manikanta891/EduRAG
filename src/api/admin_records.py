"""Campus data that administrators can browse and maintain."""

import csv
from datetime import date
from io import StringIO
import logging
from pathlib import Path
import sqlite3
from typing import Literal
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from src.api.auth import authenticate, load_student, require_admin
from src.api.dependencies import get_pipeline
from src.ingestion.pipeline import DocumentIngestionPipeline
from src.ingestion.schedule_publishing import SCHEDULES, SchedulePublisher, _PUBLISH_LOCK
from src.ingestion.parsers import CSVExcelNormalizer
from src.ingestion.srkr import department_code, normalize_roster_row
from src.retrieval.access import NOTICE_CATEGORIES, OFFICIAL_CATEGORIES, visible_document
from src.storage.pilot import audit

router = APIRouter(prefix="/api/admin", dependencies=[Depends(require_admin)])
source_router = APIRouter(prefix="/api/student")
logger = logging.getLogger(__name__)
ScheduleKind = Literal["seating_arrangements", "exam_schedules", "class_routines"]
PeopleKind = Literal["students", "faculty"]

DOCUMENT_FIELDS = (
    "document_id, filename, category, department, semester, section, drive_view_url, doc_version, "
    "academic_scheme, reference_number, is_corrigendum, supersedes_doc_id, effective_date, valid_until, is_active, uploaded_at"
)
MANAGED_CATEGORIES = OFFICIAL_CATEGORIES - {"class_routines", "exam_schedules", "schedules"}
DOCUMENT_CATEGORIES = ", ".join("'" + value + "'" for value in sorted(OFFICIAL_CATEGORIES))
RECORDS = {
    "students": ("students", "student_id, full_name, email, department, current_semester, (current_semester + 1) / 2 AS study_year, section, academic_year, college_id, created_at, "
                 "EXISTS (SELECT 1 FROM pilot_accounts WHERE username = students.student_id AND role = 'student') AS has_login",
                 "student_id", ("student_id", "full_name", "email", "department", "section", "current_semester", "academic_year")),
    "faculty": ("faculty_directory", "faculty_id, full_name, department, designation, cabin_number, official_email, consultation_hours, subjects_taught, is_active",
                "faculty_id", ("faculty_id", "full_name", "department", "designation", "cabin_number", "official_email", "consultation_hours", "subjects_taught")),
    "seating_arrangements": ("seating_arrangements a JOIN students s ON s.student_id = a.student_id",
                             "allocation_id, a.student_id, s.full_name, department, current_semester AS semester, section, exam_name, "
                             "course_code, course_title, exam_date, block_name, hall_room_number, desk_id, reporting_time, status",
                             "exam_date DESC, allocation_id", ("student_id", "full_name", "department", "semester", "section", "exam_name",
                                                                "course_code", "exam_date", "block_name", "hall_room_number", "desk_id")),
    "exam_schedules": ("exam_schedules", "schedule_id, department, semester, academic_cycle, course_code, course_title, exam_date, "
                       "session_timing, max_marks, status, is_corrigendum, supersedes_schedule_id",
                       "exam_date DESC, schedule_id", ("department", "semester", "academic_cycle", "course_code", "course_title", "exam_date")),
    "class_routines": ("class_routines", "routine_id, department, semester, section, day_of_week, period_slot, course_code, course_title, faculty_id, faculty_name, room_number",
                       "department, semester, section, routine_id", ("department", "semester", "section", "day_of_week", "course_code", "course_title", "faculty_id", "faculty_name", "room_number")),
    "documents": (f"document_catalog WHERE lower(category) IN ({DOCUMENT_CATEGORIES})", DOCUMENT_FIELDS,
                  "uploaded_at DESC, document_id", ("document_id", "filename", "category", "department", "semester", "section")),
}


@router.get("/records/{kind}")
def list_records(
    kind: str,
    response: Response,
    q: str = Query("", max_length=120),
    offset: int = Query(0, ge=0),
    limit: int = Query(20, ge=1, le=100),
    pipeline=Depends(get_pipeline),
):
    dataset = RECORDS.get(kind)
    if dataset is None:
        raise HTTPException(404, "Campus record type not found.")
    response.headers["Cache-Control"] = "no-store"
    table, fields, order, search_fields = dataset
    query = f"FROM (SELECT {fields} FROM {table})"
    terms = q.split()
    where = " OR ".join(f"instr(lower(CAST({field} AS TEXT)), lower(?)) > 0" for field in search_fields)
    if terms:
        query += " WHERE " + " AND ".join(f"({where})" for _ in terms)
    args = [term for term in terms for _ in search_fields]
    with pipeline.db.get_connection() as conn:
        conn.execute("BEGIN")
        total = conn.execute(f"SELECT count(*) {query}", args).fetchone()[0]
        rows = conn.execute(f"SELECT * {query} ORDER BY {order} LIMIT ? OFFSET ?", (*args, limit, offset))
        return {"total": total, "rows": [dict(row) for row in rows]}


class RecordInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    full_name: str = Field(min_length=1, max_length=150)
    department: str = Field(min_length=1, max_length=50, pattern=r"^[A-Za-z0-9][A-Za-z0-9 /&-]*$")


class StudentInput(RecordInput):
    student_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,49}$")
    email: str = Field(max_length=150, pattern=r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
    current_semester: int = Field(ge=1, le=8)
    section: str | None = Field(None, max_length=10)
    academic_year: str = Field(min_length=1, max_length=20)
    college_id: str = Field(min_length=1, max_length=50)


class FacultyInput(RecordInput):
    faculty_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,49}$")
    designation: str = Field(min_length=1, max_length=100)
    cabin_number: str = Field(min_length=1, max_length=50)
    official_email: str = Field(max_length=150, pattern=r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
    consultation_hours: str | None = Field(None, max_length=400)
    subjects_taught: str | None = Field(None, max_length=1000)
    is_active: bool = True


def person_dataset(kind):
    return (
        ("students", "student_id", StudentInput) if kind == "students"
        else ("faculty_directory", "faculty_id", FacultyInput)
    )


def person_values(kind, body, *, new):
    _, key, model = person_dataset(kind)
    fields = model.model_validate(body).model_dump()
    identifier = fields.pop(key)
    fields["department"] = fields["department"].upper()
    if fields["department"] == "ALL":
        raise ValueError("Choose a specific department.")
    if kind == "students":
        fields["section"] = (fields["section"] or "").upper() or None
    return identifier.upper() if new else identifier, fields


def insert_person(conn, table, key, identifier, fields):
    columns = [key, *fields]
    conn.execute(f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({', '.join('?' for _ in columns)})",
                 (identifier, *fields.values()))


def save_person(kind, body, record_id, admin, db):
    table, key, _ = person_dataset(kind)
    try:
        identifier, fields = person_values(kind, body, new=record_id is None)
    except ValidationError as error:
        raise HTTPException(422, error.errors(include_context=False, include_input=False, include_url=False)) from error
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    try:
        with db.get_connection() as conn:
            if record_id is None:
                insert_person(conn, table, key, identifier, fields)
            else:
                if identifier != record_id:
                    raise HTTPException(422, "The record ID cannot be changed.")
                assignments = ", ".join(f"{column} = ?" for column in fields)
                updated = conn.execute(f"UPDATE {table} SET {assignments} WHERE {key} = ?", (*fields.values(), identifier))
                if updated.rowcount == 0:
                    raise HTTPException(404, "This record no longer exists.")
            audit(conn, f"records.{kind}.{'create' if record_id is None else 'update'}", admin, identifier, "success")
    except sqlite3.IntegrityError as error:
        raise HTTPException(409, "The ID or student email already belongs to another record.") from error
    return {"id": identifier}


@router.post("/records/{kind}", status_code=201)
def create_person(kind: PeopleKind, body: dict, admin=Depends(require_admin), pipeline=Depends(get_pipeline)):
    return save_person(kind, body, None, admin, pipeline.db)


@router.put("/records/{kind}/{record_id}")
def update_person(kind: PeopleKind, record_id: str, body: dict, admin=Depends(require_admin), pipeline=Depends(get_pipeline)):
    return save_person(kind, body, record_id, admin, pipeline.db)


@router.delete("/records/{kind}/{record_id}", status_code=204)
def delete_person(kind: PeopleKind, record_id: str, admin=Depends(require_admin), pipeline=Depends(get_pipeline)):
    delete_people(pipeline.db, kind, [record_id], admin)


class DirectoryRemoval(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=2000)


@router.post("/record-deletions/{kind}")
def delete_directory_selection(
    kind: PeopleKind, body: DirectoryRemoval, admin=Depends(require_admin), pipeline=Depends(get_pipeline),
):
    ids = list(dict.fromkeys(body.ids))
    delete_people(pipeline.db, kind, ids, admin)
    return {"deleted": len(ids)}


def delete_people(db, kind, record_ids, admin):
    table, key, _ = person_dataset(kind)
    with db.get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        for record_id in record_ids:
            args = (record_id,)
            if not conn.execute(f"SELECT 1 FROM {table} WHERE {key} = ?", args).fetchone():
                raise HTTPException(404, "A selected record no longer exists. Refresh the list and select again.")
            if kind == "students":
                if conn.execute("SELECT 1 FROM seating_arrangements WHERE student_id = ?", args).fetchone():
                    raise HTTPException(409, f"Student {record_id} has exam seating. Remove those assignments and publish the change first.")
                for chat_table in ("pilot_exchanges", "chat_messages"):
                    conn.execute(
                        f"DELETE FROM {chat_table} WHERE session_id IN (SELECT session_id FROM chat_sessions WHERE student_id = ?)",
                        args,
                    )
                conn.execute("DELETE FROM chat_sessions WHERE student_id = ?", args)
                conn.execute("DELETE FROM student_daily_quotas WHERE student_id = ?", args)
                conn.execute("DELETE FROM pilot_accounts WHERE username = ? AND role = 'student'", args)
                conn.execute(
                    "DELETE FROM qa_semantic_cache WHERE CASE WHEN json_valid(scope) THEN "
                    "json_extract(scope, '$[0]') = 'student' AND json_extract(scope, '$[1]') = ? END", args,
                )
            elif conn.execute("SELECT 1 FROM class_routines WHERE faculty_id = ?", args).fetchone():
                raise HTTPException(409, f"Faculty member {record_id} has class assignments. Reassign or clear them and publish the change first.")
            conn.execute(f"DELETE FROM {table} WHERE {key} = ?", args)
            audit(conn, f"records.{kind}.delete", admin, record_id, "success")


@router.post("/record-imports/{kind}", status_code=201)
def import_people(kind: PeopleKind, file: UploadFile = File(...), admin=Depends(require_admin), pipeline=Depends(get_pipeline)):
    data = file.file.read(2 * 1024 * 1024 + 1)
    if not 0 < len(data) <= 2 * 1024 * 1024 or Path(file.filename or "").suffix.lower() != ".csv":
        raise HTTPException(422, "Choose a CSV file between 1 byte and 2 MiB.")
    table, key, model = person_dataset(kind)
    entries = []
    try:
        reader = csv.DictReader(StringIO(data.decode("utf-8-sig"), newline=""), strict=True)
        columns = [CSVExcelNormalizer.normalize_header(name) for name in reader.fieldnames or []]
        srkr = "roll_number" in columns if kind == "students" else "faculty_name" in columns
        aliases = {"roll_number": "student_id", "semester": "current_semester", "faculty_name": "full_name"}
        if srkr:
            columns = [aliases.get(name, name) for name in columns]
        reader.fieldnames = columns
        required = {name for name, field in model.model_fields.items() if field.is_required()}
        allowed = set(model.model_fields)
        if srkr and kind == "students":
            required -= {"academic_year", "college_id"}
            allowed.add("year")
        if len(set(columns)) != len(columns) or set(columns) - allowed or required - set(columns):
            raise HTTPException(422, "Use the SRKR roster or faculty CSV headings, or the EduRAG upload template.")
        for record in reader:
            line = reader.line_num
            if len(entries) >= 2000 or None in record or any(value is None for value in record.values()):
                raise HTTPException(422, f"Invalid CSV at line {line}. A file can contain up to 2,000 records.")
            try:
                row = {key: value.strip() for key, value in record.items() if value.strip()}
                if srkr and kind == "students" and required <= row.keys():
                    row = normalize_roster_row(row)
                elif srkr and kind == "faculty" and row.get("department"):
                    row["department"] = department_code(row["department"])
                identifier, fields = person_values(kind, row, new=True)
            except ValidationError as error:
                names = ", ".join(str(item["loc"][-1]).replace("_", " ") for item in error.errors())
                raise HTTPException(422, f"Check {names} on CSV line {line}.") from error
            except ValueError as error:
                raise HTTPException(422, f"CSV line {line}. {error}") from error
            entries.append((line, identifier, fields))
    except (UnicodeDecodeError, csv.Error) as error:
        raise HTTPException(422, "Use a valid UTF-8 CSV file.") from error
    if not entries:
        raise HTTPException(422, "The CSV file has no records.")
    with pipeline.db.get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        for line, identifier, fields in entries:
            try:
                insert_person(conn, table, key, identifier, fields)
            except sqlite3.IntegrityError as error:
                raise HTTPException(409, f"Duplicate ID or email on CSV line {line}. No records were imported.") from error
        audit(conn, f"records.{kind}.import", admin, None, "success", records=len(entries))
    return {"imported": len(entries)}


class ScheduleScopeInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    department: str = Field(min_length=1, max_length=50, pattern=r"^[A-Za-z0-9][A-Za-z0-9 /&-]*$")
    semester: int = Field(ge=1, le=8)
    audience: str = Field(min_length=1, max_length=80)

    def scope(self):
        if self.department.upper() == "ALL":
            raise HTTPException(422, "Choose a specific department.")
        return self.department, self.semester, self.audience


class ScheduleInput(ScheduleScopeInput):
    row: dict[str, str | None]
    record_id: int | None = Field(default=None, ge=1)


@router.post("/schedule-records/{kind}", status_code=201)
def prepare_schedule_record(kind: ScheduleKind, body: ScheduleInput, admin=Depends(require_admin), pipeline=Depends(get_pipeline)):
    fields = SCHEDULES[kind][0].model_fields
    row = {key: value.strip() if value is not None else None for key, value in body.row.items() if key in fields}
    if any(not row.get(key) and field.is_required() for key, field in fields.items()):
        raise HTTPException(422, "Fill in all required schedule fields.")
    if not row.get("faculty_id") and kind == "class_routines":
        row["faculty_id"] = None
    return prepare_schedule_change(pipeline.db, kind, body.scope(), row, admin, body.record_id)


@router.post("/schedule-records/{kind}/{record_id}/remove", status_code=201)
def remove_schedule_record(
    kind: ScheduleKind, record_id: int, body: ScheduleScopeInput, admin=Depends(require_admin), pipeline=Depends(get_pipeline),
):
    return prepare_schedule_change(pipeline.db, kind, body.scope(), None, admin, record_id)


def prepare_schedule_change(db, kind, scope, row, admin, record_id):
    try:
        return SchedulePublisher(db).prepare_record(kind, scope, row, admin, record_id=record_id)
    except LookupError as error:
        raise HTTPException(404, str(error)) from error
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


def document_preview(conn, document_id):
    parts = conn.execute(
        "SELECT full_text FROM document_parent_chunks WHERE document_id = ? ORDER BY rowid LIMIT 21",
        (document_id,),
    ).fetchall()
    return {"text": "\n\n".join(part["full_text"] for part in parts[:20]), "truncated": len(parts) > 20}


@router.get("/documents/{document_id}")
def read_document(document_id: str, response: Response, pipeline=Depends(get_pipeline)):
    response.headers["Cache-Control"] = "no-store"
    with pipeline.db.get_connection() as conn:
        row = conn.execute(
            f"SELECT {DOCUMENT_FIELDS} FROM document_catalog WHERE document_id = ? "
            f"AND lower(category) IN ({DOCUMENT_CATEGORIES})", (document_id,),
        ).fetchone()
        if row is None:
            raise HTTPException(404, "Campus document not found.")
        return {**dict(row), **document_preview(conn, document_id)}


@router.delete("/documents/{document_id}", status_code=204)
def delete_document(document_id: str, admin=Depends(require_admin), pipeline=Depends(get_pipeline)):
    db = pipeline.db
    with _PUBLISH_LOCK:
        with db.get_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            document = conn.execute(
                "SELECT category, supersedes_doc_id FROM document_catalog WHERE document_id = ?", (document_id,),
            ).fetchone()
            if document is None:
                raise HTTPException(404, "Campus document not found.")
            if document["category"].lower() not in MANAGED_CATEGORIES:
                raise HTTPException(409, "Manage schedule sources through Schedules.")
            conn.execute(
                "UPDATE document_catalog SET supersedes_doc_id = ? WHERE supersedes_doc_id = ?",
                (document["supersedes_doc_id"], document_id),
            )
            conn.execute("DELETE FROM qa_semantic_cache WHERE sources_json LIKE ?", (f'%"{document_id}"%',))
            conn.execute("DELETE FROM document_catalog WHERE document_id = ?", (document_id,))
            audit(conn, "records.documents.delete", admin, document_id, "success")
        search = pipeline.hybrid_search_engine
        indexer = DocumentIngestionPipeline(
            db_manager=db, embedder=search.embedder, bm25_indexer=search.bm25, collection=search.collection,
        )
        try:
            indexer.invalidate_document_cache(document_id)
        except Exception as error:
            logger.warning("Index cleanup for deleted document %s failed (%s)", document_id, type(error).__name__)


@source_router.get("/documents/{document_id}")
def read_student_document(document_id: str, response: Response, account=Depends(authenticate), pipeline=Depends(get_pipeline)):
    student = load_student(pipeline.db, account)
    response.headers["Cache-Control"] = "no-store"
    with pipeline.db.get_connection() as conn:
        conn.execute("BEGIN")
        doc = conn.execute("SELECT * FROM document_catalog WHERE document_id = ?", (document_id,)).fetchone()
        if not visible_document(doc, student.to_profile_dict()) or doc["category"].lower() not in MANAGED_CATEGORIES:
            raise HTTPException(404, "Campus document not found.")
        return {"title": doc["filename"], **document_preview(conn, document_id)}


@router.post("/documents", status_code=201)
@router.put("/documents/{document_id}")
def save_document(
    title: str = Form(..., max_length=255),
    category: str = Form(..., max_length=50),
    department: str = Form(..., max_length=50),
    semester: int | None = Form(None, ge=1, le=8),
    section: str | None = Form(None, max_length=20),
    effective_date: date | None = Form(None),
    valid_until: date | None = Form(None),
    academic_scheme: Literal["R20", "R23"] | None = Form(None),
    drive_url: str | None = Form(None, max_length=2000),
    file: UploadFile | None = File(None),
    document_id: str | None = None,
    admin=Depends(require_admin),
    pipeline=Depends(get_pipeline),
):
    title, category, department = title.strip(), category.strip().lower(), department.strip().upper()
    section = (section or "").strip().upper() or None
    url = (drive_url or "").strip()
    if not title or not department or category not in MANAGED_CATEGORIES:
        raise HTTPException(422, "Enter a title, a department and a campus document category.")
    if department == "ALL" and (section or semester):
        raise HTTPException(422, "Select a department for semester or section access.")
    if effective_date and valid_until and valid_until < effective_date:
        raise HTTPException(422, "Valid until must be on or after the effective date.")
    if url:
        try:
            parsed = urlsplit(url)
            if parsed.scheme != "https" or not parsed.hostname or parsed.username is not None:
                raise ValueError
        except ValueError as error:
            raise HTTPException(422, "Enter a valid HTTPS source link.") from error
    if file:
        if Path(file.filename or "").suffix.lower() not in {".txt", ".md", ".pdf", ".docx"}:
            raise HTTPException(422, "Choose a text, Markdown, PDF or Word document.")
        contents = file.file.read(10 * 1024 * 1024 + 1)
        if not 0 < len(contents) <= 10 * 1024 * 1024:
            raise HTTPException(422, "Choose a document between 1 byte and 10 MiB.")
    elif document_id is None:
        raise HTTPException(422, "Choose a file to index.")
    db = pipeline.db
    with _PUBLISH_LOCK:
        original = db.get_document(document_id) if document_id else None
        if document_id and original is None:
            raise HTTPException(404, "Campus document not found.")
        if original and (original["category"].lower() not in MANAGED_CATEGORIES or original["category"].lower() != category):
            raise HTTPException(422, "Manage schedule sources through Schedules. An existing document keeps its category.")
        if document_id and file:
            with db.get_connection() as conn:
                replaced = conn.execute(
                    "SELECT 1 FROM document_catalog WHERE supersedes_doc_id = ? AND is_active = 1 LIMIT 1",
                    (document_id,),
                ).fetchone()
            if replaced and not original["is_active"]:
                raise HTTPException(409, "This document already has a replacement. Open the current version to edit it.")
        target = document_id
        if file:
            prefix = "NOTICE_" if category in NOTICE_CATEGORIES else "CAMPUS_"
            target = prefix + uuid4().hex
            search = pipeline.hybrid_search_engine
            indexer = DocumentIngestionPipeline(
                db_manager=db, embedder=search.embedder, bm25_indexer=search.bm25, collection=search.collection,
            )
            try:
                indexed = indexer.ingest_document(
                    contents, file.filename, category=category, department=department, section=section,
                    drive_view_url=url or f"/api/student/documents/{target}", stage_document_id=target,
                    supersedes_doc_id=document_id, is_corrigendum=bool(document_id), warm_cache=False,
                )
                if not indexed.chroma_vectors_added or not indexed.bm25_documents_indexed:
                    raise RuntimeError("The file produced no searchable text.")
            except Exception as error:
                with db.get_connection() as conn:
                    audit(conn, "records.documents.save", admin, target, "failed", reason=type(error).__name__)
                raise HTTPException(503, "The document could not be indexed. Any existing version is still available.") from error
        internal_url = f"/api/student/documents/{target}"
        if target.startswith("NOTICE_"):
            internal_url = f"/api/student/notices/{target}"
        if not file and original["drive_view_url"].startswith("/api/"):
            internal_url = original["drive_view_url"]
        with db.get_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if document_id and file:
                conn.execute("UPDATE document_catalog SET is_active=0, is_latest_corrigendum=0 WHERE document_id=?", (document_id,))
            conn.execute(
                "UPDATE document_catalog SET filename=?, department=?, semester=?, section=?, drive_view_url=?, "
                "effective_date=?, valid_until=?, academic_scheme=COALESCE(?, academic_scheme), is_active=? WHERE document_id=?",
                (title, department, semester, section, url or internal_url,
                 effective_date.isoformat() if effective_date else None, valid_until.isoformat() if valid_until else None,
                 academic_scheme or (original["academic_scheme"] if original else None),
                 1 if file else original["is_active"], target),
            )
            if document_id:
                conn.execute("DELETE FROM qa_semantic_cache WHERE sources_json LIKE ?", (f'%"{document_id}"%',))
            audit(conn, "records.documents.save", admin, target, "success", previous_document=document_id if file else None)
    return {"id": target}
