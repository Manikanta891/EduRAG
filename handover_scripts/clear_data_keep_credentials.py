"""Clear all ingested data, caches, and vector/BM25 indices while keeping pilot_accounts credentials."""

from __future__ import annotations

import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

from sync_credentials_from_folder import sync_credentials

DATA_TABLES = [
    "chat_messages",
    "chat_sessions",
    "seating_arrangements",
    "exam_schedules",
    "class_routines",
    "schedule_versions",
    "document_parent_chunks",
    "document_catalog",
    "qa_semantic_cache",
    "student_daily_quotas",
    "query_performance_logs",
    "retrieval_diagnostics_log",
    "unanswered_queries_log",
    "system_error_logs",
    "faculty_directory",
    "students",
    "pilot_sessions",
    "pilot_login_limits",
    "pilot_audit",
    "pilot_exchanges",
    "pilot_seed_steps",
]


def stop_edurag_servers() -> None:
    """Stop any running EduRAG uvicorn/vite processes so SQLite/Chroma files are unlocked."""
    ps_cmd = (
        "Get-CimInstance Win32_Process | Where-Object { "
        "$_.CommandLine -match 'src\\.api\\.main:app' -or "
        "($_.CommandLine -match 'vite' -and $_.CommandLine -match '5173') "
        "} | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
    )
    subprocess.run(
        ["powershell", "-NoProfile", "-Command", ps_cmd],
        capture_output=True,
        check=False,
    )
    time.sleep(1.0)


def main() -> None:
    project_root = Path(__file__).resolve().parent.parent
    pilot_dir = project_root / ".pilot" / "demo"
    db_path = pilot_dir / "edurag.db"

    if not db_path.is_file():
        print(f"[ERROR] Pilot database not found at {db_path}.")
        print("Run 1_Setup_Env_And_API_Keys.bat first.")
        raise SystemExit(1)

    stop_edurag_servers()
    print("Clearing all ingested data from .pilot\\demo (keeping credentials)...")
    conn = sqlite3.connect(str(db_path), timeout=5.0)
    try:
        conn.execute("PRAGMA foreign_keys = OFF;")
        existing_tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        cleared = 0
        for table in DATA_TABLES:
            if table in existing_tables:
                conn.execute(f"DELETE FROM {table};")
                cleared += 1
        conn.commit()
        print(f"  Cleared {cleared} data table(s) in edurag.db (pilot_accounts preserved).")
    except sqlite3.OperationalError as exc:
        print(f"[ERROR] Could not clear database ({exc}).")
        print("Make sure the Backend & Frontend server windows are closed before clearing data!")
        raise SystemExit(1)
    finally:
        conn.close()

    # Clear ChromaDB, Embedding Cache, and BM25 index
    try:
        chroma_dir = pilot_dir / "chroma"
        if chroma_dir.exists():
            shutil.rmtree(chroma_dir)
            print("  Removed .pilot\\demo\\chroma")

        emb_cache = pilot_dir / "embedding_cache.db"
        if emb_cache.exists():
            emb_cache.unlink()
            print("  Removed .pilot\\demo\\embedding_cache.db")

        indices_dir = pilot_dir / "indices"
        if indices_dir.exists():
            shutil.rmtree(indices_dir)
            print("  Removed .pilot\\demo\\indices")
    except PermissionError as exc:
        print(f"[ERROR] A file is still locked by another process: {exc}")
        print("Please close any open terminals, DB viewers, or Python processes using .pilot\\demo and try again.")
        raise SystemExit(1)

    # Re-sync credentials from workspace credentials/ folder so logins are guaranteed ready
    print("")
    print("Syncing credentials from credentials\\ folder...")
    rc = sync_credentials(project_root, pilot_dir)
    if rc != 0:
        raise SystemExit(rc)

    print("")
    print("============================================================")
    print("  Data Cleared Successfully! Credentials Preserved & Synced.")
    print("============================================================")
    print("  You can now run 3_Test_And_Ingest_Walkthrough.bat to ingest fresh data.")


if __name__ == "__main__":
    main()
