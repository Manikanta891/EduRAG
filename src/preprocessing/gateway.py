"""Pattern 1A Daily Student Snapshot Pre-fetcher & Rate Limiting Gateway (Subsystem 3).

Enforces:
1. Pattern 1A Daily Student Snapshot Pre-fetcher:
   - 1ms micro-query for today's exam seating and class timetable routines.
   - Formats clean `<student_daily_snapshot>` context injected into Call 1.
2. Atomic Daily Quota Verification:
   - Atomic O(1) query against `student_daily_quotas` (Architecture Invariant 17).
   - Strictly enforces 10 queries per student per calendar day (IST).
   - Rejects empty queries upfront with zero LLM cost.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from xml.sax.saxutils import escape
from typing import Any, Dict, List, Optional, Tuple

from src.storage.db import DatabaseManager, IST, get_current_ist_date

logger = logging.getLogger(__name__)

DEFAULT_MAX_DAILY_QUOTA = 10
QUOTA_EXCEEDED_MESSAGE = (
    "Daily query quota exceeded. Each student is allocated 10 queries per calendar day "
    "to ensure equitable system access. Please try again tomorrow or contact academic counseling "
    "for urgent assistance."
)
EMPTY_QUERY_MESSAGE = "Query cannot be empty. Please enter your academic or campus inquiry."


@dataclass
class GatewayQuotaResult:
    """Result of atomic rate limit and daily quota verification."""
    allowed: bool
    current_count: int
    max_quota: int = DEFAULT_MAX_DAILY_QUOTA
    remaining: int = 0
    message: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "allowed": self.allowed,
            "current_count": self.current_count,
            "max_quota": self.max_quota,
            "remaining": self.remaining,
            "message": self.message,
        }


@dataclass
class StudentDailySnapshot:
    """Bounded snapshot of official exams, personal seating and today's classes."""
    student_id: str
    student_name: str
    roll_number: str
    department: str
    semester: int
    date: str
    day_of_week: str
    seating_records: List[Dict[str, Any]] = field(default_factory=list)
    class_records: List[Dict[str, Any]] = field(default_factory=list)
    snapshot_xml: str = ""
    execution_ms: float = 0.0
    section: Optional[str] = None
    exam_records: List[Dict[str, Any]] = field(default_factory=list)
    upcoming_seating_records: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "student_id": self.student_id,
            "student_name": self.student_name,
            "roll_number": self.roll_number,
            "department": self.department,
            "semester": self.semester,
            "date": self.date,
            "day_of_week": self.day_of_week,
            "seating_count": len(self.seating_records),
            "class_count": len(self.class_records),
            "section": self.section,
            "exam_count": len(self.exam_records),
            "upcoming_seating_count": len(self.upcoming_seating_records),
            "snapshot_xml": self.snapshot_xml,
            "execution_ms": self.execution_ms,
        }


def check_daily_quota(
    db: DatabaseManager,
    student_id: str,
    quota_date: Optional[str] = None,
    max_quota: int = DEFAULT_MAX_DAILY_QUOTA,
) -> GatewayQuotaResult:
    """Atomically increments and enforces the daily query quota for a student.

    Uses atomic SQLite UPSERT with RETURNING query_count (O(1)).
    If query_count > max_quota, rejects upfront with zero LLM cost.
    """
    clean_id = student_id.strip().upper()
    if not clean_id:
        return GatewayQuotaResult(
            allowed=False,
            current_count=0,
            max_quota=max_quota,
            remaining=0,
            message="Invalid student ID provided.",
        )

    target_date = quota_date.strip() if quota_date else get_current_ist_date()
    current_count, max_quota = db.claim_daily_query(clean_id, target_date, max_quota)

    if current_count > max_quota:
        logger.warning(
            f"Daily quota exceeded for student '{clean_id}' on {target_date}: "
            f"{current_count}/{max_quota}"
        )
        return GatewayQuotaResult(
            allowed=False,
            current_count=current_count,
            max_quota=max_quota,
            remaining=0,
            message=QUOTA_EXCEEDED_MESSAGE,
        )

    remaining = max(0, max_quota - current_count)
    return GatewayQuotaResult(
        allowed=True,
        current_count=current_count,
        max_quota=max_quota,
        remaining=remaining,
        message=None,
    )


def prefetch_daily_snapshot(
    db: DatabaseManager,
    student_id: str,
    target_date: Optional[str] = None,
    section: Optional[str] = None,
    day_of_week: Optional[str] = None,
) -> StudentDailySnapshot:
    """Load current campus records for Call 1 using the authoritative student profile."""
    t0 = time.perf_counter()
    clean_id = student_id.strip().upper()
    snapshot_date = date.fromisoformat(target_date or get_current_ist_date())
    target_date = snapshot_date.isoformat()
    day_of_week = day_of_week or snapshot_date.strftime("%A")
    upcoming_through = (snapshot_date + timedelta(days=7)).isoformat()

    requested_section = section
    profile = db.get_student(clean_id)
    student_name = profile["full_name"] if profile else f"Student {clean_id}"
    department = profile["department"] if profile else ""
    semester = profile["current_semester"] if profile else 0
    section = (profile["section"] or None) if profile else None
    if requested_section is not None and requested_section.casefold() != (section or "").casefold():
        section = None

    today_seats, upcoming_seats = [], []
    exams, classes = [], []
    if profile:
        for record in db.get_seating_by_student(clean_id):
            exam_date = record["exam_date"]
            if exam_date == target_date:
                today_seats.append(record)
            elif target_date < exam_date <= upcoming_through:
                upcoming_seats.append(record)
        exams = db.get_exam_schedules(
            department, semester, from_date=target_date, through_date=upcoming_through, limit=7,
        )
        classes = db.get_class_routines(
            department=department, semester=semester, day_of_week=day_of_week,
            section=section or "", limit=10,
        )

    def fields(record, labels):
        return " | ".join(
            f"{label}: {escape(str(record[key]).strip()[:100])}"
            for key, label in labels if record.get(key)
        )

    lines = [
        "<student_daily_snapshot>",
        f"Campus date: {target_date} ({escape(day_of_week)})",
        f"Department: {escape(department)} | Semester: {semester or 'Unavailable'}"
        f" | Section: {escape(section or 'Unavailable')}",
        "",
        f"--- OFFICIAL EXAM TIMETABLE ({target_date} to {upcoming_through}, up to 7 records) ---",
    ]
    exam_fields = (
        ("exam_date", "Date"), ("course_code", "Course"), ("course_title", "Title"),
        ("session_timing", "Exam time"), ("academic_cycle", "Exam cycle"),
    )
    lines.extend(f"- {fields(record, exam_fields)}" for record in exams)
    if not exams:
        lines.append("No official timetable entries found for this department and semester in this period.")

    lines.extend(("", "--- PERSONAL EXAM SEAT ASSIGNMENTS ---"))
    seat_fields = (
        ("exam_date", "Date"), ("course_code", "Course"), ("exam_name", "Exam"),
        ("reporting_time", "Report at"), ("hall_room_number", "Hall"),
        ("desk_id", "Desk"), ("block_name", "Block"),
    )
    lines.append("Today:")
    if not today_seats:
        lines.append("No personal seating assignment found for today.")
    lines.extend(f"- {fields(record, seat_fields)}" for record in today_seats[:4])
    if upcoming_seats:
        lines.append("Next published seat assignments within the next seven days (up to two):")
        lines.extend(f"- {fields(record, seat_fields)}" for record in upcoming_seats[:2])

    lines.extend(("", f"--- TODAY'S CLASS SCHEDULE ({escape(day_of_week.upper())}) ---"))
    faculty = {}
    for record in classes:
        faculty_id = record.get("faculty_id")
        if faculty_id and faculty_id not in faculty:
            faculty[faculty_id] = (db.get_faculty(faculty_id) or {}).get("full_name")
        lines.append("- " + fields(
            {**record, "faculty_name": faculty.get(faculty_id)},
            (("period_slot", "Time"), ("course_code", "Course"), ("room_number", "Room"),
             ("section", "Section"), ("faculty_name", "Faculty")),
        ))
    if not classes:
        lines.append("No class timetable entries found for today in this student's scope.")
    lines.append("</student_daily_snapshot>")

    return StudentDailySnapshot(
        student_id=clean_id,
        student_name=student_name,
        roll_number=clean_id,
        department=department,
        semester=semester,
        date=target_date,
        day_of_week=day_of_week,
        seating_records=today_seats[:4] or upcoming_seats[:2],
        class_records=classes,
        snapshot_xml="\n".join(lines),
        execution_ms=round((time.perf_counter() - t0) * 1000.0, 2),
        section=section,
        exam_records=exams,
        upcoming_seating_records=upcoming_seats[:2],
    )


def validate_and_gate_inquiry(
    db: DatabaseManager,
    student_id: str,
    query: str,
    quota_date: Optional[str] = None,
    max_quota: int = DEFAULT_MAX_DAILY_QUOTA,
    section: Optional[str] = None,
) -> Tuple[bool, Optional[str], Optional[StudentDailySnapshot], GatewayQuotaResult]:
    """Complete pre-processing gateway pipeline.

    1. Validates non-empty inquiry string (rejects empty queries upfront).
    2. Atomically checks and increments daily quota.
    3. If quota allowed, pre-fetches 1ms daily snapshot.

    Returns:
        (is_allowed, error_message, daily_snapshot, quota_result)
    """
    clean_query = query.strip() if query else ""

    # 1. Upfront empty query rejection (zero LLM cost)
    if not clean_query:
        quota_res = GatewayQuotaResult(
            allowed=False,
            current_count=db.get_daily_quota(student_id, quota_date),
            max_quota=max_quota,
            remaining=max(0, max_quota - db.get_daily_quota(student_id, quota_date)),
            message=EMPTY_QUERY_MESSAGE,
        )
        return False, EMPTY_QUERY_MESSAGE, None, quota_res

    # 2. Atomic daily quota check
    quota_res = check_daily_quota(db, student_id, quota_date=quota_date, max_quota=max_quota)
    if not quota_res.allowed:
        return False, quota_res.message, None, quota_res

    # 3. Pre-fetch snapshot (1ms micro-query)
    snapshot = prefetch_daily_snapshot(db, student_id, target_date=quota_date, section=section)

    return True, None, snapshot, quota_res
