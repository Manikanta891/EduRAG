"""Student accounts, daily allowances, and operational summary for administrators."""

from datetime import date
import time

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field

from src.api.auth import require_admin
from src.api.dependencies import get_pipeline
from src.config.settings import get_settings
from src.orchestration.pilot_records import campus_date
from src.storage.pilot import audit, redact
from src.storage.student_access import issue_student_credentials

router = APIRouter(prefix="/api/admin", dependencies=[Depends(require_admin)])


@router.get("/student-access")
def list_student_access(
    response: Response, day: date | None = None, q: str = Query("", max_length=120),
    offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100), pipeline=Depends(get_pipeline),
):
    response.headers["Cache-Control"] = "no-store"
    selected_day = (day or campus_date()).isoformat()
    default = get_settings().daily_student_quota
    with pipeline.db.get_connection() as conn:
        conn.execute("BEGIN")
        sql = (
            "FROM students s LEFT JOIN pilot_accounts a ON a.username=s.student_id AND a.role='student' "
            "LEFT JOIN student_daily_quotas d ON d.student_id=s.student_id AND d.quota_date=? "
            "WHERE instr(lower(s.student_id || ' ' || s.full_name || ' ' || s.department || ' ' || COALESCE(s.section,'')), lower(?)) > 0"
        )
        args = (selected_day, q.strip())
        total = conn.execute(f"SELECT count(*) {sql}", args).fetchone()[0]
        rows = [dict(row) for row in conn.execute(
            "SELECT s.student_id, s.full_name, s.department, s.current_semester, s.section, "
            "a.username IS NOT NULL AS has_login, COALESCE(d.query_count,0) AS used, d.limit_override, "
            "(SELECT count(*) FROM pilot_sessions p WHERE p.username=a.username AND p.expires_at>?) AS active_sessions "
            + sql + " ORDER BY s.student_id LIMIT ? OFFSET ?", (int(time.time()), *args, limit, offset),
        )]
        for row in rows:
            row["daily_limit"] = row["limit_override"] if row["limit_override"] is not None else default
            row["remaining"] = max(0, row["daily_limit"] - row["used"])
        missing = conn.execute(
            "SELECT count(*) FROM students s WHERE NOT EXISTS (SELECT 1 FROM pilot_accounts WHERE username=s.student_id)",
        ).fetchone()[0]
    return {"day": selected_day, "default_limit": default, "missing_logins": missing, "total": total, "rows": rows}


class CredentialInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ids: list[str] | None = Field(None, min_length=1, max_length=2000)


@router.post("/student-access/issue")
def issue_credentials(body: CredentialInput, response: Response, admin=Depends(require_admin), pipeline=Depends(get_pipeline)):
    response.headers["Cache-Control"] = "no-store"
    try:
        return {"credentials": issue_student_credentials(pipeline.db, body.ids, actor=admin)}
    except LookupError as error:
        raise HTTPException(404, str(error)) from error
    except ValueError as error:
        raise HTTPException(409, str(error)) from error


@router.post("/student-access/{student_id}/reset-password")
def reset_student_password(student_id: str, response: Response, admin=Depends(require_admin), pipeline=Depends(get_pipeline)):
    response.headers["Cache-Control"] = "no-store"
    try:
        return {"credentials": issue_student_credentials(pipeline.db, [student_id], reset=True, actor=admin)}
    except LookupError as error:
        raise HTTPException(404, str(error)) from error
    except ValueError as error:
        raise HTTPException(409, str(error)) from error


@router.post("/student-access/{student_id}/revoke-sessions", status_code=204)
def revoke_student_sessions(student_id: str, admin=Depends(require_admin), pipeline=Depends(get_pipeline)):
    with pipeline.db.get_connection() as conn:
        if not conn.execute("SELECT 1 FROM students WHERE student_id=?", (student_id,)).fetchone():
            raise HTTPException(404, "Student not found.")
        conn.execute("DELETE FROM pilot_sessions WHERE username=? AND username IN "
                     "(SELECT username FROM pilot_accounts WHERE role='student')", (student_id,))
        audit(conn, "auth.revoke_student_sessions", admin, student_id, "success")


class QuotaInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    day: date
    used: int = Field(ge=0, le=1000000)
    limit_override: int | None = Field(None, ge=0, le=10000)


@router.put("/student-access/{student_id}/quota")
def edit_quota(student_id: str, body: QuotaInput, admin=Depends(require_admin), pipeline=Depends(get_pipeline)):
    with pipeline.db.get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if not conn.execute("SELECT 1 FROM students WHERE student_id=?", (student_id,)).fetchone():
            raise HTTPException(404, "Student not found.")
        conn.execute(
            "INSERT INTO student_daily_quotas (student_id,quota_date,query_count,limit_override) VALUES (?,?,?,?) "
            "ON CONFLICT(student_id,quota_date) DO UPDATE SET query_count=excluded.query_count,limit_override=excluded.limit_override",
            (student_id, body.day.isoformat(), body.used, body.limit_override),
        )
        audit(conn, "quota.update", admin, student_id, "success", day=body.day.isoformat(),
              used=body.used, limit_override=body.limit_override)
    return {"saved": True}


@router.get("/operations")
def operational_summary(response: Response, pipeline=Depends(get_pipeline)):
    response.headers["Cache-Control"] = "no-store"
    with pipeline.db.get_connection() as conn:
        counts = {name: conn.execute(f"SELECT count(*) FROM {name}").fetchone()[0] for name in (
            "students", "faculty_directory", "class_routines", "exam_schedules", "seating_arrangements",
        )}
        counts["published_documents"] = conn.execute("SELECT count(*) FROM document_catalog WHERE is_active=1").fetchone()[0]
        counts["student_logins"] = conn.execute("SELECT count(*) FROM pilot_accounts WHERE role='student'").fetchone()[0]
        counts["active_student_sessions"] = conn.execute(
            "SELECT count(*) FROM pilot_sessions p JOIN pilot_accounts a ON a.username=p.username "
            "WHERE a.role='student' AND p.expires_at>?", (int(time.time()),),
        ).fetchone()[0]
        stats = conn.execute("SELECT count(*) AS queries, COALESCE(sum(cache_hit),0) AS cache_hits, "
                             "COALESCE(avg(total_latency_ms),0) AS average_latency_ms FROM query_performance_logs").fetchone()
        activity = dict(stats)
        activity["cache_entries"] = conn.execute("SELECT count(*) FROM qa_semantic_cache WHERE expires_at IS NULL OR expires_at>CURRENT_TIMESTAMP").fetchone()[0]
        activity["cache_reuses"] = conn.execute("SELECT COALESCE(sum(hit_count),0) FROM qa_semantic_cache").fetchone()[0]
        activity["incomplete_responses"] = conn.execute("SELECT count(*) FROM pilot_exchanges WHERE status='incomplete'").fetchone()[0]
        activity["draft_schedules"] = conn.execute("SELECT count(*) FROM schedule_versions WHERE state='draft'").fetchone()[0]
    return {"day": campus_date().isoformat(), "default_daily_limit": get_settings().daily_student_quota, "counts": counts, "activity": activity}


def _tables(conn):
    return [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]


def _identifier(name):
    return '"' + name.replace('"', '""') + '"'


_SECRET_COLUMNS = {"password_hash", "token_hash", "password", "token", "subject"}


@router.get("/database/tables")
def database_tables(response: Response, pipeline=Depends(get_pipeline)):
    response.headers["Cache-Control"] = "no-store"
    with pipeline.db.get_connection() as conn:
        return {"tables": [{"name": t, "count": conn.execute(f"SELECT count(*) FROM {_identifier(t)}").fetchone()[0]}
                           for t in _tables(conn)]}


@router.get("/database/tables/{table}")
def inspect_table(table: str, response: Response, q: str = Query("", max_length=120),
                  offset: int = Query(0, ge=0), limit: int = Query(25, ge=1, le=100), pipeline=Depends(get_pipeline)):
    response.headers["Cache-Control"] = "no-store"
    with pipeline.db.get_connection() as conn:
        conn.execute("BEGIN")
        if table not in _tables(conn):
            raise HTTPException(404, "Application table not found.")
        name = _identifier(table)
        columns = [dict(r) for r in conn.execute(f"PRAGMA table_info({name})")]
        visible = [c["name"] for c in columns if c["name"].lower() not in _SECRET_COLUMNS]
        # Identifiers come only from the database schema; user input is always a bound value.
        where = " WHERE " + " OR ".join(f"instr(lower(CAST({_identifier(c)} AS TEXT)), lower(?))>0" for c in visible) if q and visible else ""
        args = [q] * len(visible) if where else []
        total = conn.execute(f"SELECT count(*) FROM {name}{where}", args).fetchone()[0]
        selected = ",".join("'[hidden]' AS " + _identifier(c["name"]) if c["name"].lower() in _SECRET_COLUMNS
                             else _identifier(c["name"]) for c in columns)
        rows = []
        for raw in conn.execute(f"SELECT {selected} FROM {name}{where} ORDER BY rowid LIMIT ? OFFSET ?", (*args, limit, offset)):
            rows.append({key: "[binary data]" if isinstance(value, bytes) else redact(value) for key, value in dict(raw).items()})
        return {"table": table, "columns": columns, "foreign_keys": [dict(r) for r in conn.execute(f"PRAGMA foreign_key_list({name})")],
                "rows": rows, "total": total, "offset": offset, "limit": limit, "hidden_columns": sorted(_SECRET_COLUMNS.intersection(c["name"].lower() for c in columns))}
