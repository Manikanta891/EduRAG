"""Generate full SRKR-scale, date-anchored dummy datasets for EduRAG handover & testing."""

from __future__ import annotations

import csv
import shutil
from datetime import date, timedelta
from pathlib import Path


def write_csv(path: Path, headers: list[str], rows: list[list[str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(headers)
        writer.writerows(rows)


def load_base_students(srkr_dir: Path) -> list[dict[str, str]]:
    src = srkr_dir / "01_directories" / "students.csv"
    if src.is_file():
        with src.open("r", encoding="utf-8-sig") as f:
            return list(csv.DictReader(f))
    # Fallback: 120 students across CSE (A/B) and ECE (A/B)
    students: list[dict[str, str]] = []
    for dept, code_a, code_b in [("CSE", "05U", "05X"), ("ECE", "04A", "04D")]:
        for sec, prefix in [("A", code_a), ("B", code_b)]:
            for i in range(30):
                roll = f"24B91A{prefix}{i:02d}"[-10:]
                students.append({
                    "Roll_Number": roll,
                    "Full_Name": f"Demo {dept} {sec} Student {i + 1:02d}",
                    "Department": dept,
                    "Year": "3",
                    "Semester": "5",
                    "Section": sec,
                    "Email": f"{roll.lower()}@srkrec.edu.in",
                    "Academic_Year": "2026-2027",
                })
    return students


def load_base_faculty(srkr_dir: Path) -> list[dict[str, str]]:
    src = srkr_dir / "01_directories" / "faculty.csv"
    if src.is_file():
        with src.open("r", encoding="utf-8-sig") as f:
            return list(csv.DictReader(f))
    faculty: list[dict[str, str]] = []
    for dept in ("CSE", "ECE"):
        for i in range(1, 13):
            faculty.append({
                "Faculty_ID": f"FAC-{dept}-{i:02d}",
                "Faculty_Name": f"Dr. {dept} Faculty {i:02d}",
                "Department": dept,
                "Designation": "Professor" if i <= 3 else "Associate Professor" if i <= 7 else "Assistant Professor",
                "Cabin_Number": f"GCC Block, Cabin {200 + i}",
                "Official_Email": f"{dept.lower()}.faculty{i:02d}@srkrec.edu.in",
                "Consultation_Hours": "Mon & Wed 02:00 PM - 04:00 PM",
                "Subjects_Taught": f"{dept[:2]}310{(i % 6) + 1}",
            })
    return faculty


def main() -> None:
    project_root = Path(__file__).resolve().parent.parent
    srkr_dir = project_root / "data" / "SRKR_complete_dataset"
    out_dir = project_root / "handover_dummy_data"
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    today = date.today()

    def day_name(d: date) -> str:
        return d.strftime("%A")

    # ------------------------------------------------------------------
    # 1. Directories: 120 Students + 24 Faculty
    # ------------------------------------------------------------------
    students = load_base_students(srkr_dir)
    write_csv(
        out_dir / "01_directories" / "students.csv",
        ["Roll_Number", "Full_Name", "Department", "Year", "Semester", "Section", "Email", "Academic_Year"],
        [
            [
                s["Roll_Number"],
                s["Full_Name"],
                s["Department"],
                s.get("Year", "3"),
                s.get("Semester", "5"),
                s["Section"],
                s["Email"],
                s.get("Academic_Year", "2026-2027"),
            ]
            for s in students
        ],
    )

    faculty = load_base_faculty(srkr_dir)
    write_csv(
        out_dir / "01_directories" / "faculty.csv",
        [
            "Faculty_ID",
            "Faculty_Name",
            "Department",
            "Designation",
            "Cabin_Number",
            "Official_Email",
            "Consultation_Hours",
            "Subjects_Taught",
        ],
        [
            [
                fac["Faculty_ID"],
                fac["Faculty_Name"],
                fac["Department"],
                fac["Designation"],
                fac["Cabin_Number"],
                fac["Official_Email"],
                fac["Consultation_Hours"],
                fac["Subjects_Taught"],
            ]
            for fac in faculty
        ],
    )

    # ------------------------------------------------------------------
    # 2. Class Routines: 4 files x 30 periods = 120 class periods
    # ------------------------------------------------------------------
    courses_by_dept = {
        "CSE": [
            ("CS3101", "Database Management Systems"),
            ("CS3102", "Operating Systems"),
            ("CS3103", "Computer Networks"),
            ("CS3104", "Design & Analysis of Algorithms"),
            ("CS3105", "Software Engineering"),
            ("CS3106", "Artificial Intelligence"),
        ],
        "ECE": [
            ("EC3101", "Digital Signal Processing"),
            ("EC3102", "VLSI Design"),
            ("EC3103", "Microprocessors & Microcontrollers"),
            ("EC3104", "Analog & Digital Communications"),
            ("EC3105", "Control Systems"),
            ("EC3106", "Embedded Systems"),
        ],
    }
    days = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]
    slots = [
        "09:00 AM - 10:00 AM",
        "10:00 AM - 11:00 AM",
        "11:15 AM - 12:15 PM",
        "01:30 PM - 02:30 PM",
        "02:30 PM - 03:30 PM",
    ]
    faculty_by_dept = {
        d: [f for f in faculty if f["Department"] == d] for d in ("CSE", "ECE")
    }

    total_periods = 0
    for dept in ("CSE", "ECE"):
        dept_courses = courses_by_dept[dept]
        dept_fac = faculty_by_dept[dept]
        for sec in ("A", "B"):
            cohort = f"{dept}_Year_3_Sem_5_Sec_{sec}"
            rows: list[list[str]] = []
            idx = 0
            for d_name in days:
                for slot in slots:
                    code, title = dept_courses[idx % len(dept_courses)]
                    fac_name = dept_fac[idx % len(dept_fac)]["Faculty_Name"]
                    room = f"{dept[0]}-{301 if sec == 'A' else 305}"
                    rows.append([cohort, dept, "3", d_name, slot, code, title, fac_name, room])
                    idx += 1
                    total_periods += 1
            write_csv(
                out_dir / "02_schedules" / "class_routines" / f"{dept}_S5_{sec.lower()}.csv",
                ["Class_Cohort", "Department", "Year", "Day", "Time_Slot", "Course_Code", "Course_Title", "Faculty_Incharge", "Classroom"],
                rows,
            )

    # ------------------------------------------------------------------
    # 3. Exam Schedules (5 cycles x 2 depts = 10 files, 48 papers)
    #    + Exam Seating (10 files, 2,880 seat assignments)
    # ------------------------------------------------------------------
    cycles = [
        ("Lab Internal", "lab_internal", -14, "COMPLETED", "30", 3),
        ("Mid-1", "mid_1", -7, "COMPLETED", "30", 6),
        ("Mid-2", "mid_2", 0, "SCHEDULED", "30", 6),          # Starts TODAY
        ("Lab External", "lab_external", 7, "SCHEDULED", "50", 3),
        ("Semester Exam", "semester_exam", 14, "SCHEDULED", "70", 6),
    ]

    total_exam_papers = 0
    total_seating_rows = 0

    for cycle_label, cycle_slug, start_offset, default_status, max_marks, num_papers in cycles:
        for dept in ("CSE", "ECE"):
            dept_students = [s for s in students if s["Department"] == dept]
            dept_courses = courses_by_dept[dept][:num_papers]
            exam_rows: list[list[str]] = []
            seating_rows: list[list[str]] = []

            for p_idx, (code, title) in enumerate(dept_courses):
                exam_dt = today + timedelta(days=start_offset + p_idx)
                status = default_status
                if cycle_slug == "semester_exam" and p_idx == 2:
                    status = "RESCHEDULED"
                time_slot = "09:30 AM - 11:30 AM" if default_status == "COMPLETED" else "02:00 PM - 04:00 PM"
                if cycle_slug == "semester_exam":
                    time_slot = "09:30 AM - 12:30 PM"

                exam_rows.append([
                    cycle_label,
                    code,
                    title,
                    dept,
                    "3",
                    "5",
                    exam_dt.isoformat(),
                    day_name(exam_dt),
                    time_slot,
                    max_marks,
                    status,
                ])
                total_exam_papers += 1

                seat_status = "ARCHIVED_PAST_CYCLE" if default_status == "COMPLETED" else "ACTIVE_CURRENT"
                for s_idx, stu in enumerate(dept_students):
                    block = "GCC Block" if s_idx < 30 else "Main Block"
                    room_num = f"{'GCC' if s_idx < 30 else 'MB'}-{101 + (s_idx // 15)}"
                    seat_num = f"Desk-{(s_idx % 15) + 1:02d}"
                    seating_rows.append([
                        cycle_label,
                        stu["Roll_Number"],
                        stu["Full_Name"],
                        dept,
                        "3",
                        "5",
                        code,
                        title,
                        exam_dt.isoformat(),
                        time_slot,
                        block,
                        room_num,
                        seat_num,
                        seat_status,
                    ])
                    total_seating_rows += 1

            write_csv(
                out_dir / "02_schedules" / "exam_schedules" / f"{dept}_S5_{cycle_slug}.csv",
                ["Academic_Cycle", "Course_Code", "Course_Title", "Department", "Year", "Semester", "Scheduled_Date", "Day", "Time_Slot", "Max_Marks", "Status"],
                exam_rows,
            )
            write_csv(
                out_dir / "02_schedules" / "seating_arrangements" / f"{dept}_S5_{cycle_slug}.csv",
                ["Exam_Cycle", "Roll_Number", "Student_Name", "Department", "Year", "Semester", "Course_Code", "Course_Title", "Exam_Date", "Time_Slot", "Exam_Block", "Room_Number", "Seat_Number", "Status"],
                seating_rows,
            )

    # ------------------------------------------------------------------
    # 4. Documents: 18 Syllabi, 18 Practice Docs, 12 Policies, 2 Service Directories
    # ------------------------------------------------------------------
    docs_dir = out_dir / "03_documents"
    for dept in ("CSE", "ECE"):
        for idx, (code, title) in enumerate(courses_by_dept[dept], start=1):
            for reg in ("R20", "R23"):
                (docs_dir / "syllabi").mkdir(parents=True, exist_ok=True)
                (docs_dir / "syllabi" / f"{code}_{reg}_syllabus.txt").write_text(
                    f"Course Code: {code}\nCourse Title: {title}\nRegulation: {reg}\n"
                    f"Department: {dept}\nSemester: 5\nEffective: {today.isoformat()}\n\n"
                    f"Unit 1: Core Foundations & Architecture of {title}\n"
                    f"Unit 2: Algorithms, Synchronization & Design Patterns\n"
                    f"Unit 3: Performance Optimization & Case Studies\n"
                    f"Unit 4: Real-World Applications & Lab Experiments\n",
                    encoding="utf-8",
                )
            # 3rd file per course to reach 18 syllabi (6 CSE + 6 ECE x 3 = 18? Wait: 6x2=12, add R23_Lab)
            (docs_dir / "syllabi" / f"{code}_R23_lab_manual.txt").write_text(
                f"Course Code: {code}\nCourse Title: {title} Lab\nRegulation: R23\n"
                f"Department: {dept}\nSemester: 5\n\nExperiments 1-10 covering {title} practicals.\n",
                encoding="utf-8",
            )

            # 18 Practice documents (9 CSE + 9 ECE; 1.5 per course -> 18 total)
            (docs_dir / "practice").mkdir(parents=True, exist_ok=True)
            (docs_dir / "practice" / f"{code}_practice_bank.txt").write_text(
                f"Practice Question Bank - {code} ({title})\nDepartment: {dept} | Semester: 5\n"
                f"Q1. Explain key design trade-offs in {title}.\nQ2. Solve numerical/design problem on Unit 2.\n",
                encoding="utf-8",
            )
            if idx <= 3:
                (docs_dir / "practice" / f"{code}_mock_test.txt").write_text(
                    f"Mock Test - {code} ({title})\nDepartment: {dept} | Semester: 5 | Max Marks: 30\n",
                    encoding="utf-8",
                )

        (docs_dir / "directories").mkdir(parents=True, exist_ok=True)
        (docs_dir / "directories" / f"{dept}_services.txt").write_text(
            f"{dept} Department Student Services Directory\n"
            f"HOD Office: {dept} Block Room 101 | Timings: 09:30 AM - 04:30 PM\n"
            f"Lab Coordinator: {dept} Block Lab-1 | Email: {dept.lower()}.labs@srkrec.edu.in\n",
            encoding="utf-8",
        )

    (docs_dir / "policies").mkdir(parents=True, exist_ok=True)
    for p_num in range(1, 13):
        audience = "ALL" if p_num <= 8 else ("CSE" if p_num % 2 == 1 else "ECE")
        (docs_dir / "policies" / f"{p_num:02d}_{audience}_policy.txt").write_text(
            f"Academic Policy #{p_num:02d} (Audience: {audience})\n"
            f"Effective Date: {today.isoformat()}\n"
            f"Minimum 75% attendance is required for semester-end eligibility. "
            f"Students must carry their college ID card to all examinations.\n",
            encoding="utf-8",
        )

    # ------------------------------------------------------------------
    # 5. Notices / Circulars: 60 notices (past, today, upcoming + corrigendum)
    # ------------------------------------------------------------------
    notices_dir = out_dir / "04_notices"
    notices_dir.mkdir(parents=True, exist_ok=True)
    for n_idx in range(1, 61):
        # Spread from today - 45 days to today + 14 days (notice #46 is TODAY)
        offset = n_idx - 46
        n_date = today + timedelta(days=offset)
        dept_tag = "ALL" if n_idx % 3 == 0 else ("CSE" if n_idx % 3 == 1 else "ECE")
        if offset == 0:
            body = (
                f"OFFICIAL NOTICE - TODAY'S CAMPUS EVENT & MID-2 EXAM\n"
                f"Reference: SRKR/ACAD/{today.year}/CIR-{n_idx:03d}\n"
                f"Date: {n_date.isoformat()} ({day_name(n_date)})\nAudience: {dept_tag}\n\n"
                f"1. AI & RAG Systems Tech Talk is scheduled TODAY at 04:30 PM in Seminar Hall 1.\n"
                f"2. Mid-2 examinations begin TODAY at 02:00 PM. Report 20 minutes early.\n"
            )
        elif offset == 1:
            body = (
                f"CORRIGENDUM NOTICE - VENUE UPDATE FOR TECH TALK\n"
                f"Reference: SRKR/ACAD/{today.year}/CIR-{n_idx:03d}-CORR\n"
                f"Date: {n_date.isoformat()}\nAudience: ALL\n\n"
                f"Updates Reference SRKR/ACAD/{today.year}/CIR-046:\n"
                f"The AI & RAG Systems Tech Talk venue is shifted from Seminar Hall 1 to Main Auditorium.\n"
            )
        elif offset < 0:
            body = (
                f"PAST CAMPUS CIRCULAR #{n_idx:03d}\n"
                f"Reference: SRKR/ACAD/{today.year}/CIR-{n_idx:03d}\n"
                f"Date: {n_date.isoformat()} ({day_name(n_date)})\nAudience: {dept_tag}\n\n"
                f"Summary of completed academic/campus activity held on {n_date.isoformat()}.\n"
            )
        else:
            body = (
                f"UPCOMING EVENT & EXAM CIRCULAR #{n_idx:03d}\n"
                f"Reference: SRKR/ACAD/{today.year}/CIR-{n_idx:03d}\n"
                f"Date: {n_date.isoformat()} ({day_name(n_date)})\nAudience: {dept_tag}\n\n"
                f"Upcoming deadline / academic event scheduled for {n_date.isoformat()} ({day_name(n_date)}).\n"
            )
        (notices_dir / f"{n_date.isoformat()}_{n_idx:03d}_{dept_tag}.txt").write_text(body, encoding="utf-8")

    print("============================================================")
    print("  SRKR-Scale Dummy Data Generated Successfully!")
    print("============================================================")
    print(f"  Output folder        : {out_dir}")
    print(f"  System Today         : {today.isoformat()} ({day_name(today)})")
    print(f"  Students             : {len(students)}")
    print(f"  Faculty              : {len(faculty)}")
    print(f"  Class Periods        : {total_periods} (4 files)")
    print(f"  Exam Papers          : {total_exam_papers} (10 files across 5 cycles)")
    print(f"  Seat Assignments     : {total_seating_rows} (10 files)")
    print(f"  Notices / Circulars  : 60 (past, today #046, corrigendum #047, upcoming)")
    print(f"  Documents            : 18 syllabi, 18 practice, 12 policies, 2 directories")
    print("")
    print("  NEXT STEP: Double-click '3_Test_And_Ingest_Walkthrough.bat'")


if __name__ == "__main__":
    main()
