"""Small, inspectable files used as inputs to real backend operations."""

from io import BytesIO

POLICY_SECTIONS = [
    ("Attendance policy", (
        "Students must maintain at least 75% attendance in each subject. "
        "A student with a medical absence must submit a signed certificate to the department office. "
        "The department reviews supporting records before approving any attendance adjustment. "
        "Students can ask their class coordinator to check the recorded attendance and report discrepancies. "
        "Approval is recorded by the academic office and does not automatically waive examination eligibility. "
    ) * 3),
    ("Examination information", (
        "The Operating Systems examination for CSE Semester 5 is scheduled on 25 November 2026. "
        "The session runs from 10:00 AM to 12:00 PM in room LH-204. The course code is CS501. "
        "Students must carry their college identity card and report thirty minutes before the session. "
        "Individual desk assignments are issued separately by the examination office. "
        "Any revision must be communicated in a signed corrigendum that identifies the earlier circular. "
    ) * 3),
]
FACULTY_ROWS = [
    {"Faculty ID": "LAB-F01", "Full Name": "Dr. Ananya Rao", "Department": "CSE", "Designation": "Professor", "Cabin Number": "LH-111", "Official Email": "ananya@example.edu"},
    {"Faculty ID": "LAB-F02", "Full Name": "Dr. Ravi Kumar", "Department": "ECE", "Designation": "Professor", "Cabin Number": "EC-204", "Official Email": "ravi@example.edu"},
    {"Faculty ID": "LAB-F03", "Full Name": "Dr. Meera Das", "Department": "CSE", "Designation": "Associate Professor", "Cabin Number": "LH-112", "Official Email": "meera@example.edu"},
]
SAMPLES = {
    "policy.pdf": "Two-page policy and examination circular",
    "policy.docx": "Word document with headings and a table",
    "policy.txt": "Plain text policy",
    "policy.md": "Markdown policy",
    "faculty.csv": "Faculty directory with readable column headers",
    "faculty.xlsx": "The same faculty directory as an Excel workbook",
    "timetable.pdf": "Timetable grid with a merged laboratory period",
    "timetable.csv": "Validated timetable rows for publication",
    "notice.png": "Image of an examination notice",
    "correction.txt": "A corrigendum changing the exam room",
    "corrupt.pdf": "Invalid bytes presented as a PDF",
    "empty.txt": "An empty document",
    "unsupported.exe": "An unsupported file format",
}


def sample_file(name):
    if name not in SAMPLES:
        raise ValueError("Choose a listed sample file.")
    stream = BytesIO()
    if name == "corrupt.pdf":
        return b"This is a deliberate invalid PDF fixture."
    if name == "empty.txt":
        return b""
    if name == "unsupported.exe":
        return b"MZ-unsupported-workbench-fixture"
    if name == "correction.txt":
        return (
            "OFFICIAL CORRIGENDUM\nThe CS501 Operating Systems exam on 25 November 2026 "
            "has moved from LH-204 to LH-310. The 10:00 AM to 12:00 PM session is unchanged. "
            "This amendment supersedes the earlier room allocation."
        ).encode()
    if name in {"policy.txt", "policy.md"}:
        return "\n\n".join(f"# {title}\n{text}" for title, text in POLICY_SECTIONS).encode()
    if name.startswith("faculty."):
        import pandas as pd
        frame = pd.DataFrame(FACULTY_ROWS)
        if name.endswith(".xlsx"):
            frame.to_excel(stream, index=False)
        else:
            stream.write(frame.to_csv(index=False).encode())
        return stream.getvalue()
    if name == "timetable.csv":
        return (
            "department,semester,section,day_of_week,period_slot,course_code,room_number\n"
            "CSE,5,A,Monday,09:00 AM - 10:00 AM,CS501,LH-204\n"
            "CSE,5,A,Monday,10:00 AM - 11:00 AM,CS502,LH-205\n"
        ).encode()
    if name == "policy.docx":
        from docx import Document
        document = Document()
        for title, text in POLICY_SECTIONS:
            document.add_heading(title, level=1)
            document.add_paragraph(text)
        table = document.add_table(rows=2, cols=2)
        table.cell(0, 0).text, table.cell(0, 1).text = "Course", "Room"
        table.cell(1, 0).text, table.cell(1, 1).text = "CS501", "LH-204"
        document.save(stream)
        return stream.getvalue()
    if name == "notice.png":
        from PIL import Image, ImageDraw
        image = Image.new("RGB", (1100, 650), "#fffcf3")
        draw = ImageDraw.Draw(image)
        for index, text in enumerate([
            "EXAMINATION NOTICE", "CSE - Semester 5", "Operating Systems - CS501",
            "25 November 2026", "10:00 AM - 12:00 PM", "Room LH-204",
            "Carry your college identity card.",
        ]):
            draw.text((70, 60 + index * 70), text, fill="#182b25", font_size=32)
        image.save(stream, format="PNG")
        return stream.getvalue()
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    styles = getSampleStyleSheet()
    if name == "timetable.pdf":
        document = SimpleDocTemplate(stream, pagesize=landscape(A4))
        grid = [
            ["Day / Period", "09:00 - 10:00", "10:00 - 11:00", "11:00 - 12:00", "12:00 - 13:00"],
            ["Monday", "CS501 LH-204", "CS502 LH-205", "CS503 LAB-101", ""],
            ["Tuesday", "CS504 LH-206", "CS501 LH-204", "CS502 LH-205", "CS505 LH-207"],
        ]
        table = Table(grid, colWidths=[105, 130, 130, 130, 130], rowHeights=55)
        table.setStyle(TableStyle([
            ("GRID", (0, 0), (-1, -1), 1, colors.black),
            ("SPAN", (3, 1), (4, 1)), ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e5ead9")),
        ]))
        document.build([Paragraph("CSE Semester 5 - Section A", styles["Title"]), Spacer(1, 20), table])
    else:
        document = SimpleDocTemplate(stream, pagesize=A4)
        story = []
        for index, (title, text) in enumerate(POLICY_SECTIONS):
            if index:
                story.append(PageBreak())
            story.extend([Paragraph(title, styles["Title"]), Spacer(1, 18), Paragraph(text, styles["BodyText"])])
        document.build(story)
    return stream.getvalue()
