"""Validate the extracted dataset's counts, upload scopes and linked records."""

from collections import Counter
import csv
from datetime import date, datetime
import hashlib
import json
from pathlib import Path
import re
import sys

default = Path(__file__).parent
if not (default / "COUNTS.json").exists():
    default = default / "SRKR_complete_dataset"
ROOT = Path(sys.argv[1]) if len(sys.argv) > 1 else default
ROOT = ROOT.resolve()


def records(path):
    with (ROOT / path).open(encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file)
        assert reader.fieldnames and len(reader.fieldnames) == len(set(reader.fieldnames)), path
        data = list(reader)
        assert all(None not in row and all(value is not None for value in row.values()) for row in data), path
        return data


students = records("01_directories/students.csv")
faculty = records("01_directories/faculty.csv")
courses = {row["Course_Code"]: row for row in records("06_reference/course_catalog.csv")}
rooms = {row["Room"]: row for row in records("06_reference/rooms.csv")}
students_by_id = {row["Roll_Number"]: row for row in students}
faculty_by_id = {row["Faculty_ID"]: row for row in faculty}
assert len(students_by_id) == len(students) == 120
assert len(faculty_by_id) == len(faculty) == 24
assert Counter((row["Department"], row["Section"]) for row in students) == {
    ("CSE", "A"): 30, ("CSE", "B"): 30, ("ECE", "A"): 30, ("ECE", "B"): 30,
}
assert all(re.fullmatch(r"24B91A(?:05|04)[A-Z][0-9]", row["Roll_Number"]) for row in students)
assert all(row["Email"] == row["Roll_Number"].lower() + "@srkrec.edu.in" for row in students)
assert len({row["Email"] for row in students}) == 120
assert len(courses) == 18
for item in records("06_reference/teaching_assignments.csv"):
    assert item["Faculty_ID"] in faculty_by_id
    assert item["Course_Code"] in faculty_by_id[item["Faculty_ID"]]["Subjects_Taught"]

index = records("SCHEDULE_UPLOAD_INDEX.csv")
assert len(index) == 40
schedule_rows = {}
scope_versions = Counter()
baseline = Counter()
for item in index:
    rows = records(item["File"])
    schedule_rows[item["File"]] = rows
    assert len(rows) == int(item["Expected_Rows"])
    kind, dept, audience, version = item["Kind"], item["Department"], item["Audience"], int(item["Version"])
    scope_versions[kind, dept, audience] += 1
    if version == 1:
        baseline[kind] += len(rows)
    for row in rows:
        assert row["Department"] == dept
        code = row["Course_Code"]
        assert code in courses and courses[code]["Department"] == dept
        assert row["Course_Title"] == courses[code]["Course_Title"]
        if kind == "class_routines":
            assert row["Class_Cohort"] == f"{dept}_Year_3_Sem_5_Sec_{audience}"
            teacher = faculty_by_id[row["Faculty_Incharge"]]
            assert teacher["Department"] == dept and code in teacher["Subjects_Taught"]
            assert row["Classroom"] in rooms
        elif kind == "exam_schedules":
            assert row["Academic_Cycle"] == audience and row["Semester"] == "5"
            assert date.fromisoformat(row["Scheduled_Date"]).strftime("%A") == row["Day"]
            assert courses[code]["Course_Type"] == ("Lab" if audience.startswith("Lab") else "Theory")
        else:
            assert row["Exam_Cycle"] == audience and row["Semester"] == "5"
            student = students_by_id[row["Roll_Number"]]
            assert student["Full_Name"] == row["Student_Name"] and student["Department"] == dept
            assert row["Room_Number"] in rooms
            assert row["Seat_Number"].startswith(student["Section"] + "-")
    if kind == "seating_arrangements":
        paper_candidates = [
            candidate for candidate in index if candidate["Kind"] == "exam_schedules"
            and candidate["Department"] == dept and candidate["Audience"] == audience and candidate["Version"] == str(version)
        ]
        assert len(paper_candidates) == 1
        papers = records(paper_candidates[0]["File"])
        paper_keys = {(r["Course_Code"], r["Scheduled_Date"]): r for r in papers}
        assignments, taken_seats = set(), set()
        for row in rows:
            key = row["Course_Code"], row["Exam_Date"]
            assert key in paper_keys
            assignment = (*key, row["Roll_Number"])
            seat = (*key, row["Room_Number"], row["Seat_Number"])
            assert assignment not in assignments and seat not in taken_seats
            assignments.add(assignment)
            taken_seats.add(seat)
            start = paper_keys[key]["Time_Slot"].split(" - ")[0]
            assert datetime.strptime(row["Time_Slot"], "%I:%M %p") < datetime.strptime(start, "%I:%M %p")
        assert all(count == 60 for count in Counter((row["Course_Code"], row["Exam_Date"]) for row in rows).values())
        assert all(count == len(papers) for count in Counter(row["Roll_Number"] for row in rows).values())
        for (code, day, room), count in Counter((row["Course_Code"], row["Exam_Date"], row["Room_Number"]) for row in rows).items():
            assert count <= int(rooms[room]["Capacity"])
assert baseline == {"class_routines": 120, "exam_schedules": 48, "seating_arrangements": 2880}

for version in ("1", "2", "3"):
    taught = {}
    occupied = {}
    for item in index:
        if item["Kind"] != "class_routines" or item["Version"] != version:
            continue
        for row in schedule_rows[item["File"]]:
            teacher_key = row["Day"], row["Time_Slot"], row["Faculty_Incharge"]
            room_key = row["Day"], row["Time_Slot"], row["Classroom"]
            assert teacher_key not in taught, ("Teacher clash", teacher_key)
            assert room_key not in occupied, ("Room clash", room_key)
            taught[teacher_key] = row["Class_Cohort"]
            occupied[room_key] = row["Class_Cohort"]
for kind, dept, audience in scope_versions:
    expected = 3 if kind == "class_routines" or audience.startswith("Semester Exam") else 1
    assert scope_versions[kind, dept, audience] == expected

documents = records("04_documents/UPLOAD_INDEX.csv")
assert len(documents) == 50
assert len(records("TEST_QUESTIONS.csv")) == 60
assert Counter(row["Category"] for row in documents) == {
    "syllabi": 18, "lecture_notes": 18, "policies": 12, "resource_links": 2,
}
word_counts = []
for row in documents:
    text = (ROOT / row["File"]).read_text(encoding="utf-8")
    words = len(text.split())
    assert words >= 180, (row["File"], words)
    if row["Category"] == "syllabi":
        assert words >= 500, (row["File"], words)
    word_counts.append(words)
notices = records("05_circulars/UPLOAD_INDEX.csv")
assert len(notices) == 60
assert Counter(row["Effective_Date"][:7] for row in notices) == {"2026-09": 20, "2026-10": 20, "2026-11": 20}
seen = {}
for row in notices:
    if row["Supersedes_Reference"]:
        previous = seen[row["Supersedes_Reference"]]
        assert (row["Department"], row["Semester"], row["Section"]) == (previous["Department"], previous["Semester"], previous["Section"])
    assert row["Reference_Number"] not in seen
    seen[row["Reference_Number"]] = row
    assert len((ROOT / row["File"]).read_text(encoding="utf-8").split()) >= 170

inventory = json.loads((ROOT / "FILE_INVENTORY.json").read_text(encoding="utf-8"))
for item in inventory:
    path = ROOT / item["file"]
    assert path.is_file()
    if "rows" in item:
        assert len(records(item["file"])) == item["rows"]
    if "words" in item:
        assert len(path.read_text(encoding="utf-8").split()) == item["words"]
report = {
    "status": "passed",
    "students": len(students), "faculty": len(faculty), "courses": len(courses),
    "baseline_rows": dict(baseline),
    "schedule_upload_files": len(index),
    "baseline_schedule_files": sum(item["Version"] == "1" for item in index),
    "revision_schedule_files": sum(item["Version"] != "1" for item in index),
    "text_documents": len(documents), "circulars": len(notices), "test_questions": 60,
    "circulars_per_month": dict(Counter(row["Effective_Date"][:7] for row in notices)),
    "minimum_document_words": min(word_counts),
    "checks": [
        "120 unique students in four groups of 30",
        "Every class instructor exists and teaches the assigned course",
        "No weekly faculty or room clash in any class timetable version",
        "Every seat references a student, course, room and matching exam date",
        "Every student is assigned every paper in their department",
        "No duplicate exam seats or student assignments",
        "Room capacities and reporting times checked",
        "Each schedule CSV contains one supported upload scope",
        "All version sets complete and notice correction audiences match",
        "Every indexed file exists and its counted rows or words agree",
    ],
}
report["sha256"] = {
    path.relative_to(ROOT).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
    for path in sorted(ROOT.rglob("*")) if path.is_file() and path.name != "VALIDATION_REPORT.json"
}
(ROOT / "VALIDATION_REPORT.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
print(json.dumps({key: value for key, value in report.items() if key != "sha256"}, indent=2))
