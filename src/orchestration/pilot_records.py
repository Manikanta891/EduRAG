"""Authoritative scoped records for the pilot student views."""

import re
from datetime import datetime, timedelta

from src.config.settings import get_settings
from src.storage.db import IST

SEAT_FIELDS = ("course_code", "exam_name", "exam_date", "block_name", "hall_room_number", "desk_id", "reporting_time")
CLASS_FIELDS = ("day_of_week", "period_slot", "course_code", "room_number", "faculty_id")


def campus_date():
    return get_settings().pilot_date or datetime.now(IST).date()


def version_source(row, title=None):
    doc_id = row["document_id"] or "SCHEDULE_" + row["version_id"]
    return {"id": doc_id, "title": title or row["filename"], "url": f"/api/student/schedules/{doc_id}", "excerpt": None}


def seat_result(db, student, today):
    start, end = today.isoformat(), (today + timedelta(days=7)).isoformat()
    with db.get_connection() as conn:
        conn.execute("BEGIN")
        seats = [dict(row) for row in conn.execute(
            f"SELECT {', '.join(SEAT_FIELDS)} FROM seating_arrangements "
            "WHERE student_id = ? AND exam_date BETWEEN ? AND ? AND COALESCE(status, '') != 'ARCHIVED_PAST_CYCLE' "
            "ORDER BY exam_date, course_code, exam_name",
            (student.student_id, start, end),
        )]
        # Keep the next assigned day consistent with the dashboard's upcoming card.
        if seats:
            seats = [row for row in seats if row["exam_date"] == seats[0]["exam_date"]]
        exam = conn.execute(
            "SELECT exam_date FROM exam_schedules WHERE department = ? COLLATE NOCASE AND semester = ? "
            "AND exam_date BETWEEN ? AND ? ORDER BY exam_date LIMIT 1",
            (student.department, student.semester, start, end),
        ).fetchone()
        names = {row["exam_name"].casefold() for row in seats}
        sources = [
            version_source(row, row["audience"]) for row in conn.execute(
                "SELECT version_id, document_id, filename, audience FROM schedule_versions WHERE kind = 'seating_arrangements' "
                "AND department = ? COLLATE NOCASE AND semester = ? AND state = 'published'",
                (student.department, student.semester),
            ) if row["audience"].casefold() in names
        ]
    status = "assigned" if seats else "exam_scheduled" if exam else "no_published_seat"
    return {"status": status, "seats": seats}, sources, exam["exam_date"] if exam else None


def timetable_result(db, student, today):
    section = student.section or ""
    with db.get_connection() as conn:
        conn.execute("BEGIN")
        rows = conn.execute(
            f"SELECT {', '.join('r.' + field for field in CLASS_FIELDS)}, r.course_title, "
            "COALESCE(f.full_name, r.faculty_name) AS faculty_name FROM class_routines r "
            "LEFT JOIN faculty_directory f ON r.faculty_id = f.faculty_id "
            "WHERE r.department = ? COLLATE NOCASE AND semester = ? AND section COLLATE NOCASE IN (?, 'ALL') "
            "ORDER BY CASE day_of_week WHEN 'Monday' THEN 1 WHEN 'Tuesday' THEN 2 WHEN 'Wednesday' THEN 3 "
            "WHEN 'Thursday' THEN 4 WHEN 'Friday' THEN 5 WHEN 'Saturday' THEN 6 ELSE 7 END, "
            "CASE WHEN period_slot LIKE '%PM%' AND instr(period_slot, 'PM') < instr(period_slot, '-') THEN "
            "(CAST(period_slot AS INTEGER) % 12) + 12 ELSE CAST(period_slot AS INTEGER) % 12 END, "
            "period_slot, course_code",
            (student.department, student.semester, section),
        )
        classes = [dict(row) for row in rows]
        sources = [version_source(row) for row in conn.execute(
            "SELECT version_id, document_id, filename FROM schedule_versions WHERE kind = 'class_routines' "
            "AND department = ? COLLATE NOCASE AND semester = ? "
            "AND audience COLLATE NOCASE IN (?, 'ALL') AND state = 'published' AND json_array_length(rows_json) > 0",
            (student.department, student.semester, section),
        )]
    return {"today": today.strftime("%A"), "classes": classes}, sources


def daily_card(db, student, today):
    seat_data, _, exam_date = seat_result(db, student, today)
    first_seat = next(iter(seat_data["seats"]), None)
    if first_seat and first_seat["exam_date"] == today.isoformat():
        return "EXAM_SEATING", "Today's Exam Seating Allocation", first_seat
    timetable, _ = timetable_result(db, student, today)
    classes = [row for row in timetable["classes"] if row["day_of_week"] == timetable["today"]]
    if classes:
        return "CLASS_SCHEDULE", f"Today's Class Schedule ({timetable['today']})", {
            "day_of_week": timetable["today"], "classes": classes, "total_classes": len(classes),
        }
    if first_seat:
        return "UPCOMING_EXAM", f"Upcoming Exam ({first_seat['exam_date']})", first_seat
    if exam_date:
        return "UPCOMING_EXAM", f"Exam Scheduled ({exam_date})", {
            "exam_date": exam_date, "status": "exam_scheduled",
        }
    return "NO_SCHEDULE", "No Academic Activities Scheduled Today", {"status": "No exams or classes scheduled for today."}


def direct_intent(question):
    words = " ".join(re.findall("[a-z0-9]+", question.replace("’", "'").casefold()))
    if re.fullmatch(r"(?:where is |show me |show |find )?(?:my )?(?:(?:exam )?seat(?:ing)?(?: assignment| allocation)?)", words):
        return "seat"
    if re.fullmatch(
        r"(?:show me |show |what are |what is )?(?:my )?(?:today s (?:classes|class schedule|timetable)"
        r"|(?:classes|class schedule|timetable) today|(?:class )?(?:schedule|timetable))|what classes do i have today",
        words,
    ):
        return "timetable"
    if re.fullmatch(r"(?:show me |show |what are the )?(?:latest|recent) (?:campus )?(?:notices|circulars)", words):
        return "notices"
    return None
