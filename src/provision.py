"""Replayable local pilot setup and single-account password reset."""

import argparse
import csv
import hashlib
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SAMPLES = ROOT / "data" / "SRKR_complete_dataset"
PILOT_ADMIN = "pilot-admin"
DEMO_DATE = "2026-11-18"
MARKER = ".edurag-pilot"


def configure_paths(directory, *, create):
    directory = directory.expanduser().resolve()
    if directory == ROOT or directory.is_relative_to(ROOT / "data"):
        raise ValueError("Choose a dedicated pilot directory outside the workspace's data directory.")
    marker = directory / MARKER
    if not marker.is_file():
        if not create or (directory.exists() and any(directory.iterdir())):
            raise ValueError("Choose an empty directory or an existing EduRAG pilot directory.")
        directory.mkdir(parents=True, exist_ok=True)
        marker.touch()
    os.environ.update({
        "SQLITE_DB_PATH": str(directory / "edurag.db"),
        "CHROMA_DB_PATH": str(directory / "chroma"),
        "EMBEDDING_CACHE_DB_PATH": str(directory / "embedding_cache.db"),
        "BM25_INDEX_PATH": str(directory / "indices" / "bm25.joblib"),
    })
    return directory


def write_credentials(path, rows):
    descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as file:
            writer = csv.writer(file)
            writer.writerow(["username", "role", "password"])
            writer.writerows(rows)
            file.flush()
            os.fsync(file.fileno())
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def setup_accounts(db, output):
    from src.ingestion.schedule_publishing import SchedulePublisher
    from src.storage.pilot import audit, hash_password, new_password

    required_files = (
        SAMPLES / "01_directories" / "students.csv",
        SAMPLES / "01_directories" / "faculty.csv",
        SAMPLES / "04_documents" / "UPLOAD_INDEX.csv",
    )
    baseline_dirs = (
        SAMPLES / "02_baseline" / "v1" / "seating_arrangements",
        SAMPLES / "02_baseline" / "v1" / "exam_schedules",
        SAMPLES / "02_baseline" / "v1" / "class_routines",
    )
    if not all(path.is_file() for path in required_files) or not all(
        directory.is_dir() and any(directory.glob("*.csv")) for directory in baseline_dirs
    ):
        raise ValueError("Pilot setup requires the SRKR dataset directories, baseline v1 CSVs, and document index.")
    created = []
    exported = False
    try:
        with db.get_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if not conn.execute("SELECT 1 FROM pilot_seed_steps WHERE step = 'roster-v1'").fetchone():
                counts = db.seed_sample_data(SAMPLES, pilot=True, transaction=conn)
                if counts["students"] != 120 or conn.execute("SELECT count(*) FROM students").fetchone()[0] != 120:
                    raise ValueError("The pilot roster must contain exactly 120 distinct students.")
                # Seed a distinct pilot exam on DEMO_DATE alongside the SRKR baseline schedules.
                conn.executemany(
                    "INSERT INTO seating_arrangements (exam_name, course_code, exam_date, student_id, block_name, "
                    "hall_room_number, desk_id, reporting_time) VALUES ('Pilot Midterm', 'CS3101', ?, ?, ?, ?, ?, '09:00 AM')",
                    [(DEMO_DATE, "24B91A05U0", "GCC Block", "GCC-301", "A-01"),
                     (DEMO_DATE, "24B91A05X0", "GCC Block", "GCC-302", "B-01")],
                )
                conn.execute(
                    "INSERT INTO exam_schedules (academic_cycle, department, semester, course_code, course_title, "
                    "exam_date, session_timing) VALUES ('Pilot Midterm', 'CSE', 5, 'CS3101', "
                    "'Database Management Systems', ?, '09:30 AM - 12:30 PM')", (DEMO_DATE,),
                )
                publisher = SchedulePublisher(db)
                for kind, title, query in (
                    ("class_routines", "Sample weekly class routine",
                     "SELECT DISTINCT department, semester, section FROM class_routines"),
                    ("exam_schedules", "Sample exam timetable",
                     "SELECT DISTINCT department, semester, academic_cycle FROM exam_schedules"),
                    ("seating_arrangements", "Sample exam seating",
                     "SELECT DISTINCT s.department, s.current_semester, a.exam_name FROM seating_arrangements a "
                     "JOIN students s ON s.student_id = a.student_id"),
                ):
                    for row in conn.execute(query).fetchall():
                        publisher.seed_baseline(conn, kind, tuple(row), PILOT_ADMIN, title=title)
                conn.execute("INSERT INTO pilot_seed_steps VALUES ('roster-v1')")
            students = conn.execute("SELECT student_id, full_name FROM students ORDER BY student_id").fetchall()
            roster = [(row["student_id"], "student", row["full_name"]) for row in students]
            roster.append((PILOT_ADMIN, "admin", "Pilot Administrator"))
            existing = {row["username"].casefold() for row in conn.execute("SELECT username FROM pilot_accounts")}
            for username, role, name in roster:
                if username.casefold() in existing:
                    continue
                password = new_password()
                conn.execute("INSERT INTO pilot_accounts VALUES (?, ?, ?, ?)", (username, role, name, hash_password(password)))
                created.append((username, role, password))
            if created:
                write_credentials(output, created)
                exported = True
                audit(conn, "pilot.provision", PILOT_ADMIN, None, "success", accounts_created=len(created))
    except BaseException:
        if exported:
            output.unlink(missing_ok=True)
        raise
    return len(created)


def seed_notices(db, *, dense=False):
    from src.config.settings import get_settings
    from src.ingestion.embedder import GeminiEmbedder
    from src.ingestion.pipeline import DocumentIngestionPipeline
    from src.storage.pilot import audit

    if dense and not get_settings().gemini_api_key:
        raise ValueError("Configure GEMINI_API_KEY before using --dense-notices.")
    index_csv = SAMPLES / "04_documents" / "UPLOAD_INDEX.csv"
    if not index_csv.is_file():
        raise ValueError("The SRKR 04_documents/UPLOAD_INDEX.csv file is missing.")
    with open(index_csv, mode="r", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    if not rows:
        raise ValueError("The SRKR 04_documents/UPLOAD_INDEX.csv index is empty.")
    indexer = DocumentIngestionPipeline(db_manager=db, embedder=GeminiEmbedder(require_provider=dense))
    for row in rows:
        rel_path = row["File"].strip()
        path = SAMPLES / rel_path
        if not path.is_file():
            raise FileNotFoundError(f"Missing SRKR document: {path}")
        document_id = "DOC_" + hashlib.sha256(rel_path.encode("utf-8")).hexdigest()[:8].upper()
        initial_step = "doc:" + document_id
        with db.get_connection() as conn:
            if conn.execute("SELECT 1 FROM pilot_seed_steps WHERE step = ?", (initial_step,)).fetchone():
                continue
        raw = path.read_bytes()
        title = row["Title"].strip()
        category = row["Category"].strip()
        department = row["Department"].strip() or "ALL"
        semester = int(row["Semester"].strip()) if row.get("Semester", "").strip() else None
        section = row.get("Section", "").strip() or None
        academic_scheme = row.get("Academic_Regulation", "").strip() or None
        result = indexer.ingest_document(
            raw, path.name, category=category, department=department, section=section,
            drive_view_url=f"/api/student/documents/{document_id}", warm_cache=False, stage_document_id=document_id,
            dense=False,
        )
        if not result.bm25_documents_indexed:
            raise RuntimeError(f"SRKR document {rel_path} did not index.")
        with db.get_connection() as conn:
            conn.execute(
                "UPDATE document_catalog SET filename = ?, is_active = 1, semester = ?, academic_scheme = ? "
                "WHERE document_id = ?",
                (title, semester, academic_scheme, document_id),
            )
            conn.execute("INSERT INTO pilot_seed_steps VALUES (?)", (initial_step,))
            audit(conn, "document.seed", PILOT_ADMIN, document_id, "success", active=True)
    if dense:
        index_seeded_notices(db, indexer)


def index_seeded_notices(db, indexer):
    with db.get_connection() as conn:
        notices = conn.execute(
            "SELECT document_id FROM document_catalog WHERE document_id GLOB 'DOC_*' AND is_active = 1 "
            "AND NOT EXISTS (SELECT 1 FROM pilot_seed_steps WHERE step = 'dense:' || document_id)",
        ).fetchall()
    for notice in notices:
        document_id = notice["document_id"]
        chunks = [doc for doc in indexer.bm25.documents if doc["metadata"].get("document_id") == document_id]
        if not chunks:
            raise RuntimeError(f"Restore the sparse index before indexing {document_id}.")
        texts = [chunk["text"] for chunk in chunks]
        embeddings = indexer.embedder.embed_documents(texts, task_type="retrieval_document")
        indexer.collection.upsert(
            ids=[chunk["chunk_id"] for chunk in chunks], embeddings=embeddings, documents=texts,
            metadatas=[chunk["metadata"] for chunk in chunks],
        )
        with db.get_connection() as conn:
            conn.execute("INSERT INTO pilot_seed_steps VALUES (?)", ("dense:" + document_id,))


def reset_account(db, username, output):
    from src.storage.pilot import audit, digest, hash_password, new_password

    password = new_password()
    exported = False
    try:
        with db.get_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT username, role FROM pilot_accounts WHERE username = ?", (username,)).fetchone()
            if row is None:
                raise ValueError("Pilot account not found.")
            account = row["username"]
            conn.execute("UPDATE pilot_accounts SET password_hash = ? WHERE username = ?", (hash_password(password), account))
            conn.execute("DELETE FROM pilot_sessions WHERE username = ?", (account,))
            conn.execute("DELETE FROM pilot_login_limits WHERE subject = ?", ("account:" + digest(account.casefold()),))
            write_credentials(output, [(account, row["role"], password)])
            exported = True
            audit(conn, "auth.reset", PILOT_ADMIN, account, "success")
    except BaseException:
        if exported:
            output.unlink(missing_ok=True)
        raise


def issue_student_account(db, username, output):
    from src.storage.pilot import audit, hash_password, new_password

    username = username.strip().upper()
    exported = False
    try:
        with db.get_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            student = conn.execute("SELECT full_name FROM students WHERE student_id = ?", (username,)).fetchone()
            if student is None:
                raise ValueError("Import the student profile first.")
            if conn.execute("SELECT 1 FROM pilot_accounts WHERE username = ?", (username,)).fetchone():
                raise ValueError("This student already has a login. Use reset-account if needed.")
            password = new_password()
            conn.execute("INSERT INTO pilot_accounts VALUES (?, 'student', ?, ?)", (username, student["full_name"], hash_password(password)))
            write_credentials(output, [(username, "student", password)])
            exported = True
            audit(conn, "auth.issue_student_login", PILOT_ADMIN, username, "success")
    except BaseException:
        if exported:
            output.unlink(missing_ok=True)
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    setup = commands.add_parser("setup")
    setup.add_argument("--dense-notices", action="store_true")
    setup.add_argument("--credentials", required=True, type=Path)
    reset = commands.add_parser("reset-account")
    reset.add_argument("username")
    reset.add_argument("--credentials", required=True, type=Path)
    issue = commands.add_parser("issue-student-login")
    issue.add_argument("username")
    issue.add_argument("--credentials", required=True, type=Path)
    args = parser.parse_args(argv)
    output = args.credentials.expanduser().resolve()
    if output.is_relative_to(ROOT) or not output.parent.is_dir():
        parser.error("The credentials file must be in an existing private directory outside the source workspace.")
    try:
        directory = configure_paths(args.data_dir, create=args.command == "setup")
        from src.storage.db import DatabaseManager

        db = DatabaseManager(directory / "edurag.db")
        if args.command == "reset-account":
            reset_account(db, args.username.strip(), output)
            print("Reset 1 account and revoked its sessions.")
            return
        if args.command == "issue-student-login":
            issue_student_account(db, args.username, output)
            print("Issued 1 login for an imported student.")
            return
        created = setup_accounts(db, output)
        seed_notices(db, dense=args.dense_notices)
        with db.get_connection() as conn:
            accounts = conn.execute(
                "SELECT sum(role = 'student'), sum(role = 'admin') FROM pilot_accounts",
            ).fetchone()
            notices = conn.execute(
                "SELECT count(*) FROM document_catalog WHERE is_active = 1",
            ).fetchone()[0]
        print(json.dumps({"students": accounts[0], "admins": accounts[1], "new_credentials": created, "active_sample_notices": notices}))
    except FileExistsError:
        parser.error("The credentials file already exists. Use a new output path.")
    except ValueError as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
