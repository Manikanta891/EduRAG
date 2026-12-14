"""Sync all CSV credential files from the workspace credentials/ folder into .pilot/demo."""

from __future__ import annotations

import csv
import sqlite3
import sys
from pathlib import Path


def sync_credentials(project_root: Path, pilot_data_dir: Path) -> int:
    sys.path.insert(0, str(project_root))
    from src.storage.pilot import hash_password

    creds_dir = project_root / "credentials"
    db_path = pilot_data_dir / "edurag.db"

    if not creds_dir.is_dir():
        print(f"[WARN] Credentials folder not found: {creds_dir}")
        return 0
    if not db_path.is_file():
        print(f"[ERROR] Pilot database not found: {db_path}")
        return 1

    csv_files = sorted(creds_dir.glob("*.csv"))
    if not csv_files:
        print(f"[WARN] No CSV files found in {creds_dir}")
        return 0

    conn = sqlite3.connect(str(db_path))
    total_synced = 0
    try:
        for csv_file in csv_files:
            with csv_file.open("r", encoding="utf-8-sig", newline="") as f:
                reader = csv.DictReader(f)
                rows = list(reader)
            count = 0
            for row in rows:
                username = (row.get("username") or "").strip()
                role = (row.get("role") or "").strip().lower()
                password = (row.get("password") or "").strip()
                if not username or role not in ("student", "admin") or not password:
                    continue
                display_name = "Pilot Administrator" if role == "admin" else username
                pw_hash = hash_password(password)
                conn.execute(
                    """
                    INSERT INTO pilot_accounts (username, role, name, password_hash)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(username) DO UPDATE SET
                        role = excluded.role,
                        password_hash = excluded.password_hash
                    """,
                    (username, role, display_name, pw_hash),
                )
                count += 1
                total_synced += 1
            print(f"  Synced {count} account(s) from credentials\\{csv_file.name}")
        conn.commit()
    finally:
        conn.close()

    print(f"Total credentials synced from credentials\\: {total_synced}")
    return 0


def main() -> None:
    project_root = Path(__file__).resolve().parent.parent
    pilot_data_dir = project_root / ".pilot" / "demo"
    raise SystemExit(sync_credentials(project_root, pilot_data_dir))


if __name__ == "__main__":
    main()
