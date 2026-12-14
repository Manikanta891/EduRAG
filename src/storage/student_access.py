"""Issue student credentials without storing recoverable passwords."""

from src.storage.pilot import audit, digest, hash_password, new_password


def issue_student_credentials(db, ids=None, *, reset=False, actor="pilot-admin", export=None):
    generated = []
    with db.get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if ids is None:
            ids = [row["student_id"] for row in conn.execute(
                "SELECT student_id FROM students WHERE NOT EXISTS "
                "(SELECT 1 FROM pilot_accounts WHERE username=students.student_id) ORDER BY student_id",
            )]
        ids = list(dict.fromkeys(value.strip().upper() for value in ids))
        if len(ids) > 2000:
            raise ValueError("Issue up to 2,000 logins at a time.")
        for student_id in ids:
            profile = conn.execute("SELECT full_name FROM students WHERE student_id=?", (student_id,)).fetchone()
            if profile is None:
                raise LookupError(f"Student {student_id} was not found.")
            account = conn.execute("SELECT role FROM pilot_accounts WHERE username=?", (student_id,)).fetchone()
            if account and (account["role"] != "student" or not reset):
                raise ValueError(f"{student_id} already has a login. Use Reset password to replace a student password.")
            if reset and not account:
                raise ValueError("Issue a login for this student first.")
            password = new_password()
            conn.execute(
                "INSERT INTO pilot_accounts VALUES (?, 'student', ?, ?) ON CONFLICT(username) DO UPDATE "
                "SET password_hash=excluded.password_hash, name=excluded.name",
                (student_id, profile["full_name"], hash_password(password)),
            )
            conn.execute("DELETE FROM pilot_sessions WHERE username=?", (student_id,))
            conn.execute("DELETE FROM pilot_login_limits WHERE subject=?", ("account:" + digest(student_id.casefold()),))
            audit(conn, "auth.reset_student" if reset else "auth.issue_student_login", actor, student_id, "success")
            generated.append({"username": student_id, "name": profile["full_name"], "password": password})
        if export and generated:
            export(generated)
    return generated
