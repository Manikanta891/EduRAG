"""Normalize the college spreadsheet formats without changing legacy uploads."""

import re

from src.storage.db import get_current_ist_date

ROLL = re.compile(r"[0-9]{2}B9[15]A[0-9]{2}[0-9A-Z]{2}")
COHORT = re.compile(r"(.+)_Year_([1-4])_Sem_([1-8])_Sec_([A-E]|ALL)", re.IGNORECASE)
DEPARTMENT_ALIASES = {"CE": "CIVIL", "MECH": "ME"}
SCHEDULE_ALIASES = {
    "class_routines": {"day": "day_of_week", "time_slot": "period_slot", "classroom": "room_number"},
    "exam_schedules": {"scheduled_date": "exam_date", "time_slot": "session_timing"},
    "seating_arrangements": {
        "exam_cycle": "exam_name", "roll_number": "student_id", "time_slot": "reporting_time",
        "exam_block": "block_name", "room_number": "hall_room_number", "seat_number": "desk_id",
    },
}


def department_code(value):
    code = str(value).strip().upper()
    return DEPARTMENT_ALIASES.get(code, code)


def validate_year(year, semester):
    if year is not None and str(year).strip() != str((int(semester) + 1) // 2):
        raise ValueError("Year of study must match the semester.")


def normalize_roster_row(row):
    student_id = row["student_id"].upper()
    if not ROLL.fullmatch(student_id):
        raise ValueError("Enter a 10-character SRKR B.Tech roll number such as 23B91A0501.")
    if row["email"].lower() != f"{student_id.lower()}@srkrec.edu.in":
        raise ValueError("Use the student's roll number followed by @srkrec.edu.in.")
    semester = row["current_semester"]
    if not re.fullmatch(r"[1-8]", semester):
        raise ValueError("Semester must be between 1 and 8.")
    validate_year(row.pop("year", None), semester)
    section = row.get("section", "A").upper()
    if section not in {"A", "B", "C", "D", "E"}:
        raise ValueError("SRKR roster sections use A through E.")
    today = get_current_ist_date()
    start = int(today[:4]) - (int(today[5:7]) < 7)
    return {
        **row, "student_id": student_id, "email": row["email"].lower(), "section": section,
        "department": department_code(row["department"]), "college_id": row.get("college_id", "B9"),
        "academic_year": row.get("academic_year", f"{start}-{start + 1}"),
    }


def normalize_schedule_row(kind, record, mapping):
    aliases = SCHEDULE_ALIASES[kind]
    row = {}
    for column, value in record.items():
        key = mapping.get(column, aliases.get(column, column))
        if key in row:
            raise ValueError(f"More than one column maps to {key.replace('_', ' ')}.")
        row[key] = value.strip() if isinstance(value, str) else value
    if row.get("class_cohort"):
        match = COHORT.fullmatch(row["class_cohort"])
        if not match:
            raise ValueError(f"Invalid class cohort {row['class_cohort']!r}. Use CSE_Year_3_Sem_5_Sec_A.")
        department, year, semester, section = match.groups()
        validate_year(year, semester)
        for key, value in (("department", department), ("semester", semester), ("section", section)):
            normalize = department_code if key == "department" else lambda item: str(item).upper()
            if row.get(key) is not None and normalize(row[key]) != normalize(value):
                raise ValueError(f"The {key} column conflicts with class cohort {row['class_cohort']!r}.")
            row[key] = int(value) if key == "semester" else value
    if row.get("year") is not None and row.get("semester") is not None:
        validate_year(row["year"], row["semester"])
    if record.keys() & {"class_cohort", "scheduled_date", "exam_cycle", "faculty_incharge", "max_marks"}:
        if row.get("department"):
            row["department"] = department_code(row["department"])
    if kind == "seating_arrangements" and isinstance(row.get("reporting_time"), str):
        match = re.search(r"\b(\d{1,2}:\d{2}\s*[AP]M)\b", row["reporting_time"], re.IGNORECASE)
        if match:
            row["reporting_time"] = match[1].upper()
    return row
