"""Review and atomically publish complete schedule versions."""

import io
import json
import threading
import uuid
from typing import Literal
from datetime import date
from pathlib import Path

import pandas as pd
import pdfplumber
from pydantic import BaseModel, Field

from src.ingestion.parsers import CSVExcelNormalizer
from src.ingestion.pipeline import DocumentIngestionPipeline
from src.ingestion.srkr import department_code, normalize_schedule_row
from src.storage.db import parse_to_iso_date
from src.storage.pilot import audit


class ClassRow(BaseModel):
    day_of_week: str
    period_slot: str = Field(min_length=3, max_length=60)
    course_code: str = Field(min_length=2, max_length=30)
    room_number: str = Field(min_length=1, max_length=60)
    faculty_id: str | None = None
    faculty_name: str | None = Field(None, max_length=150)
    course_title: str | None = Field(None, max_length=150)


class ExamRow(BaseModel):
    course_code: str = Field(min_length=2, max_length=30)
    course_title: str = Field(min_length=1, max_length=150)
    exam_date: date
    session_timing: str = Field(min_length=3, max_length=60)
    max_marks: Literal[30, 70] | None = None
    status: Literal["SCHEDULED", "RESCHEDULED", "COMPLETED"] | None = None


class SeatingRow(BaseModel):
    course_code: str = Field(min_length=2, max_length=30)
    exam_date: date
    student_id: str = Field(min_length=1, max_length=50)
    block_name: str = Field(min_length=1, max_length=60)
    hall_room_number: str = Field(min_length=1, max_length=60)
    desk_id: str = Field(min_length=1, max_length=24)
    reporting_time: str = Field(min_length=3, max_length=60)
    course_title: str | None = Field(None, max_length=150)
    status: Literal["ACTIVE", "ACTIVE_CURRENT", "ARCHIVED_PAST_CYCLE"] | None = None


SCHEDULES = {
    "class_routines": (ClassRow, ("department", "semester", "section")),
    "exam_schedules": (ExamRow, ("department", "semester", "academic_cycle")),
    "seating_arrangements": (SeatingRow, ("department", "semester", "exam_name")),
}
RECORD_KEYS = {
    "class_routines": "routine_id",
    "exam_schedules": "schedule_id",
    "seating_arrangements": "allocation_id",
}
WEEKDAYS = {"Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"}
_PUBLISH_LOCK = threading.Lock()
EXISTING_SCHEDULE_TITLE = "Existing schedule"


class ScheduleConflict(ValueError):
    pass


class SchedulePublisher:
    def __init__(self, db, *, embedder=None, bm25=None, collection=None):
        self.db = db
        self.embedder = embedder
        self.bm25 = bm25
        self.collection = collection

    def prepare(self, file_bytes, filename, kind, department, semester, audience, admin, mapping=None, filter_scope=False):
        if kind not in SCHEDULES or not 1 <= semester <= 8:
            raise ValueError("Choose a schedule type and a semester between 1 and 8.")
        department = department.strip().upper()
        audience = audience.strip()
        if not department or department == "ALL" or not audience:
            raise ValueError("Specify the schedule department and section or academic cycle.")
        if kind == "class_routines":
            audience = audience.upper()
        scope = (department, semester, audience)
        ext = Path(filename).suffix.lower()
        warnings = []
        if ext == ".pdf" and kind == "class_routines":
            from src.ingestion.timetable_parser import TimetableParser
            preview = TimetableParser().process_pdf(file_bytes, filename, department, semester, audience)
            if preview["invalid_slots_count"]:
                raise ValueError("Correct the invalid timetable slots before uploading a new draft.")
            records = preview["slots"]
            warnings = [warning for slot in preview["slots"] for warning in slot.get("warnings", [])]
        elif ext == ".pdf" and kind == "exam_schedules":
            records = self._exam_pdf_rows(file_bytes)
        elif ext in {".csv", ".tsv", ".xls", ".xlsx"}:
            frame, _, _ = CSVExcelNormalizer.parse_file(file_bytes, filename)
            records = frame.astype(object).where(pd.notna(frame), None).to_dict("records")
        else:
            raise ValueError("Upload a supported schedule file. Seating assignments require a spreadsheet.")
        records = [normalize_schedule_row(kind, row, mapping or {}) for row in records]
        if filter_scope:
            if ext not in {".csv", ".tsv", ".xls", ".xlsx"}:
                raise ValueError("Select a cohort from a schedule spreadsheet.")
            scope = (department_code(department), semester, audience)
            columns = SCHEDULES[kind][1]
            if any(not all(row.get(key) for key in columns) for row in records):
                raise ValueError("Every row must specify a department, semester, and section or exam cycle.")
            target = tuple(str(value).casefold() for value in scope)
            all_rows = records
            records = [row for row in all_rows if tuple(str(row[key]).casefold() for key in columns) == target]
            if not records:
                raise ValueError("The file has no rows for the selected cohort.")
            if len(records) < len(all_rows):
                warnings.append(f"This draft contains {len(records)} of {len(all_rows)} rows for the selected cohort. Publish the other cohorts separately.")
        with self.db.get_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            return self._prepare_rows(conn, records, filename, kind, scope, admin, warnings)

    def prepare_record(self, kind, scope, record, admin, *, record_id=None):
        """Save an individual change as a full draft for its schedule scope."""
        department, semester, audience = scope
        if kind == "class_routines":
            audience = audience.upper()
        scope = department.upper(), semester, audience
        with self.db.get_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if record_id is None:
                rows = self._live_rows(conn, kind, scope)
                rows.append(record)
            else:
                key = RECORD_KEYS[kind]
                rows = self._live_rows(conn, kind, scope, key=key)
                for index, row in enumerate(rows):
                    if row[key] == record_id:
                        if record is None:
                            rows.pop(index)
                        else:
                            rows[index] = {**row, **record}
                        break
                else:
                    raise LookupError("This record changed. Refresh the list to open its current version.")
            title = "Remove schedule row" if record is None else "Record update"
            return self._prepare_rows(conn, rows, f"{title} · {audience}", kind, scope, admin, [],
                                      direct_edit=True, allow_empty=record is None)

    def prepare_scope_removal(self, version, admin):
        with self.db.get_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            item = conn.execute("SELECT * FROM schedule_versions WHERE version_id = ?", (version,)).fetchone()
            if item is None:
                raise LookupError("Schedule version not found.")
            kind = item["kind"]
            scope = (item["department"], item["semester"], item["audience"])
            if item["state"] != "published" or not self._live_rows(conn, kind, scope):
                raise ScheduleConflict("Choose a currently live schedule with rows to remove.")
            return self._prepare_rows(conn, [], f"Remove live schedule · {scope[2]}", kind, scope, admin, [],
                                      allow_empty=True)

    def _prepare_rows(self, conn, records, filename, kind, scope, admin, warnings, *, direct_edit=False, allow_empty=False):
        if len(records) > 2000 or (not records and not allow_empty):
            raise ValueError("A schedule must contain 1 to 2,000 rows.")
        model, scope_columns = SCHEDULES[kind]
        audience = scope[2]
        validated = []
        keys = set()
        for record in records:
            row = dict(record)
            for field, value in zip(scope_columns, scope):
                if field in row and row[field] is not None and str(row[field]).strip().casefold() != str(value).casefold():
                    label = field.replace("_", " ")
                    uploaded = str(row[field]).strip()[:80]
                    raise ValueError(f'The spreadsheet contains {label} "{uploaded}". The preview is set to "{value}". Match the scope to the spreadsheet.')
            if kind == "class_routines":
                row["day_of_week"] = str(row.get("day_of_week", "")).title().strip()
                if row["day_of_week"] not in WEEKDAYS:
                    raise ValueError("Class schedules require valid weekday names.")
                if name := (row.get("faculty_incharge") or (row.get("faculty_name") if not direct_edit else None)):
                    matches = conn.execute(
                        "SELECT faculty_id FROM faculty_directory WHERE faculty_id = ? COLLATE NOCASE "
                        "OR (full_name = ? COLLATE NOCASE AND department = ? COLLATE NOCASE)", (name, name, scope[0]),
                    ).fetchall()
                    if len(matches) == 1:
                        row["faculty_id"] = matches[0]["faculty_id"]
                    elif not row.get("faculty_id"):
                        warning = f'Faculty name "{name}" could not be uniquely matched in the directory.'
                        if warning not in warnings:
                            warnings.append(warning)
                    row["faculty_name"] = name
            else:
                raw_date = row.get("exam_date")
                if isinstance(raw_date, date):
                    row["exam_date"] = raw_date.strftime("%Y-%m-%d")
                elif raw_date:
                    row["exam_date"] = parse_to_iso_date(str(raw_date))
            if kind == "seating_arrangements" and row.get("student_id"):
                row["student_id"] = str(row["student_id"]).strip().upper()
            if row.get("status"):
                row["status"] = str(row["status"]).upper()
            if kind == "exam_schedules" and row.get("max_marks") is not None:
                marks = str(row["max_marks"]).removesuffix(".0")
                if marks not in {"30", "70"}:
                    raise ValueError("SRKR exam marks must be 30 for CIE or 70 for SEE.")
                row["max_marks"] = int(marks)
            data = model.model_validate(row).model_dump(mode="json")
            if kind == "exam_schedules" and direct_edit:
                data["is_corrigendum"] = int(bool(row.get("is_corrigendum")))
                data["supersedes_schedule_id"] = row.get("supersedes_schedule_id")
            key = json.dumps(data, sort_keys=True)
            if direct_edit and key in keys:
                raise ValueError("This change would create a duplicate schedule row.")
            if key not in keys:
                keys.add(key)
                row_scope = {"exam_name": audience} if kind == "seating_arrangements" else dict(zip(scope_columns, scope))
                validated.append({**row_scope, **data})
        self._validate_references(conn, kind, validated, scope)
        active = self._active(conn, kind, scope)
        if active is None:
            rows = self._live_rows(conn, kind, scope)
            if rows:
                active = self._insert_version(conn, kind, scope, EXISTING_SCHEDULE_TITLE, rows, admin, state="published")
        version = self._insert_version(conn, kind, scope, filename, validated, admin, parent=active)
        return {"version_id": version, "status": "draft", "replaces": active, "rows": validated, "warnings": warnings}

    def _validate_references(self, conn, kind, rows, scope):
        if kind == "seating_arrangements":
            self._validate_seating_roster(conn, rows, scope)
        if kind == "class_routines":
            for faculty_id in {row["faculty_id"] for row in rows if row.get("faculty_id")}:
                if not conn.execute("SELECT 1 FROM faculty_directory WHERE faculty_id = ?", (faculty_id,)).fetchone():
                    raise ValueError(f"Unknown faculty ID {faculty_id}.")

    @staticmethod
    def _exam_pdf_rows(file_bytes):
        records = []
        with pdfplumber.open(io.BytesIO(file_bytes)) as pdf:
            for page in pdf.pages:
                for table in page.extract_tables():
                    if not table:
                        continue
                    headers = [CSVExcelNormalizer.normalize_header(cell or "") for cell in table[0]]
                    if "exam_date" not in headers:
                        continue
                    for values in table[1:]:
                        if any(cell for cell in values):
                            records.append(dict(zip(headers, values)))
        return records

    @staticmethod
    def _validate_seating_roster(conn, rows, scope):
        student_ids = {row["student_id"] for row in rows}
        roster_ids = {row["student_id"] for row in conn.execute(
            "SELECT student_id FROM students WHERE department = ? COLLATE NOCASE AND current_semester = ?", scope[:2],
        )}
        if not student_ids.issubset(roster_ids):
            raise ValueError("The file contains students outside this department and semester.")
        assignments = set()
        seats = set()
        for row in rows:
            exam = (row["course_code"], row["exam_date"])
            assignment = (*exam, row["student_id"])
            seat = (*exam, row["block_name"], row["hall_room_number"], row["desk_id"])
            if assignment in assignments or seat in seats:
                raise ValueError("The file has conflicting assignments or duplicate seats for one exam.")
            assignments.add(assignment)
            seats.add(seat)

    @staticmethod
    def _where(kind):
        if kind == "seating_arrangements":
            return ("student_id IN (SELECT student_id FROM students WHERE department = ? COLLATE NOCASE "
                    "AND current_semester = ?) AND exam_name = ? COLLATE NOCASE")
        return " AND ".join(f"{column} = ? COLLATE NOCASE" for column in SCHEDULES[kind][1])

    def _live_rows(self, conn, kind, scope, *, key=None):
        model, columns = SCHEDULES[kind]
        fields = ["exam_name", *model.model_fields] if kind == "seating_arrangements" else [*columns, *model.model_fields]
        if kind == "exam_schedules":
            fields.extend(("is_corrigendum", "supersedes_schedule_id"))
        if key:
            fields.append(key)
        return [dict(row) for row in conn.execute(
            f"SELECT {', '.join(fields)} FROM {kind} WHERE {self._where(kind)}", scope,
        )]

    @staticmethod
    def _active(conn, kind, scope):
        row = conn.execute(
            "SELECT version_id FROM schedule_versions WHERE kind = ? AND department = ? AND semester = ? "
            "AND audience = ? COLLATE NOCASE AND state = 'published'", (kind, *scope),
        ).fetchone()
        return row["version_id"] if row else None

    @staticmethod
    def _insert_version(conn, kind, scope, filename, rows, admin, *, state="draft", parent=None):
        version = uuid.uuid4().hex
        conn.execute(
            "INSERT INTO schedule_versions (version_id, kind, department, semester, audience, filename, "
            "rows_json, created_by, state, parent_version) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (version, kind, *scope, filename, json.dumps(rows), admin, state, parent),
        )
        return version

    def seed_baseline(self, conn, kind, scope, admin, title=EXISTING_SCHEDULE_TITLE):
        rows = self._live_rows(conn, kind, scope)
        return self._insert_version(conn, kind, scope, title, rows, admin, state="published")

    def list_versions(self):
        with self.db.get_connection() as conn:
            return [dict(row) for row in conn.execute(
                "SELECT version_id, kind, department, semester, audience, filename, state, "
                "parent_version, created_by, published_by, published_at, json_array_length(rows_json) AS row_count "
                "FROM schedule_versions WHERE NOT (filename = ? AND state IN ('published', 'superseded') "
                "AND published_by IS NULL AND published_at IS NULL AND parent_version IS NULL "
                "AND document_id IS NULL AND json_array_length(rows_json) = 0) ORDER BY rowid DESC",
                (EXISTING_SCHEDULE_TITLE,),
            )]

    def get(self, version):
        with self.db.get_connection() as conn:
            row = conn.execute("SELECT * FROM schedule_versions WHERE version_id = ?", (version,)).fetchone()
        if row is None:
            raise LookupError("Schedule version not found.")
        result = dict(row)
        result["rows"] = json.loads(result.pop("rows_json"))
        return result

    def publish(self, version, admin, *, restore=False):
        action = "schedule.restore" if restore else "schedule.publish"
        with _PUBLISH_LOCK:
            item = self.get(version)
            kind = item["kind"]
            scope = (item["department"], item["semester"], item["audience"])
            with self.db.get_connection() as conn:
                conn.execute("BEGIN IMMEDIATE")
                active = self._active(conn, kind, scope)
                if active == version:
                    audit(conn, action, admin, version, "already_live", live_version=active)
                    return item
            if restore and item["state"] != "superseded":
                raise ScheduleConflict("Only a previously published version may be restored.")
            if not restore and (item["state"] != "draft" or item["parent_version"] != active):
                raise ScheduleConflict("The current version changed. Review a new draft.")
            doc_id = item["document_id"]
            if item["rows"] and not doc_id and kind != "seating_arrangements":
                doc_id = "SCHEDULE_" + version
                indexer = DocumentIngestionPipeline(
                    db_manager=self.db, embedder=self.embedder, bm25_indexer=self.bm25, collection=self.collection,
                )
                correction = self.get(active) if active else {}
                contents = "\n".join(
                    " | ".join(f"{key.replace('_', ' ')}: {value}" for key, value in row.items() if value is not None)
                    for row in item["rows"]
                )
                indexed = indexer.ingest_document(
                    contents.encode("utf-8"), Path(item["filename"]).stem + ".txt",
                    category=kind, department=scope[0], warm_cache=False,
                    section=scope[2] if kind == "class_routines" and scope[2] != "ALL" else None,
                    stage_document_id=doc_id, supersedes_doc_id=correction.get("document_id"),
                    is_corrigendum=bool(correction.get("document_id")),
                    drive_view_url=f"/api/student/schedules/{doc_id}",
                    allow_embedding_timeout=True,
                )
                if not indexed.bm25_documents_indexed:
                    raise RuntimeError("The schedule did not produce a searchable index.")
            with self.db.get_connection() as conn:
                conn.execute("BEGIN IMMEDIATE")
                if self._active(conn, kind, scope) != active:
                    raise ScheduleConflict("The current version changed during indexing. Review a new draft.")
                try:
                    self._validate_references(conn, kind, item["rows"], scope)
                except ValueError as error:
                    raise ScheduleConflict(str(error)) from error
                conn.execute(f"DELETE FROM {kind} WHERE {self._where(kind)}", scope)
                for row in item["rows"]:
                    cols = tuple(row)
                    conn.execute(
                        f"INSERT INTO {kind} ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})",
                        tuple(row.values()),
                    )
                if active:
                    previous = conn.execute(
                        "SELECT document_id FROM schedule_versions WHERE version_id = ?", (active,),
                    ).fetchone()
                    if previous["document_id"]:
                        conn.execute("UPDATE document_catalog SET is_active = 0 WHERE document_id = ?", (previous["document_id"],))
                        conn.execute("DELETE FROM qa_semantic_cache WHERE sources_json LIKE ?", (f'%"{previous["document_id"]}"%',))
                    conn.execute("UPDATE schedule_versions SET state = 'superseded' WHERE version_id = ?", (active,))
                if doc_id and kind != "seating_arrangements":
                    conn.execute(
                        "UPDATE document_catalog SET is_active = 1, is_latest_corrigendum = 1, semester = ?, "
                        "uploaded_at = CURRENT_TIMESTAMP WHERE document_id = ?", (scope[1], doc_id),
                    )
                conn.execute(
                    "UPDATE schedule_versions SET state = 'published', document_id = ?, published_by = ?, "
                    "published_at = CURRENT_TIMESTAMP WHERE version_id = ?", (doc_id, admin, version),
                )
                audit(conn, action, admin, version, "success", live_version=version, previous_version=active)
                committed = dict(conn.execute("SELECT * FROM schedule_versions WHERE version_id = ?", (version,)).fetchone())
                committed["rows"] = json.loads(committed.pop("rows_json"))
        return committed

    def audit_failed_change(self, version, admin, restore, reason):
        with self.db.get_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            item = conn.execute(
                "SELECT kind, department, semester, audience FROM schedule_versions WHERE version_id = ?", (version,),
            ).fetchone()
            active = self._active(conn, item["kind"], (item["department"], item["semester"], item["audience"])) if item else None
            audit(conn, "schedule.restore" if restore else "schedule.publish", admin, version,
                  "failed", reason=reason, live_version=active)
