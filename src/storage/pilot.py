"""Pilot credentials, sessions, and restricted audit storage."""

import hashlib
import hmac
import json
import re
import secrets
import time

from src.config.settings import get_settings

SESSION_SECONDS = 8 * 60 * 60
LOGIN_WINDOW = 15 * 60
_ISSUED_SECRET = re.compile(r"\bedu_(?:pw|sid)_[A-Za-z0-9_-]{20,}")
_AUTH_SECRET = re.compile(r"(?i)(\bbearer\s+|\b(?:password|api[_ -]?key|token)\s*[:=]\s*)[^\s,\"']+")
_PROVIDER_KEY = re.compile(r"\b(?:gsk_[A-Za-z0-9]+|AIza[A-Za-z0-9_-]{30,})\b")


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def new_password():
    return "edu_pw_" + secrets.token_urlsafe(24)


def hash_password(password, salt=None):
    salt = salt if salt is not None else secrets.token_bytes(16)
    hashed = hashlib.scrypt(password.encode(), salt=salt, n=2**15, r=8, p=1, maxmem=64 * 1024 * 1024)
    return f"{salt.hex()}:{hashed.hex()}"


def verify_password(password, stored):
    salt = bytes.fromhex(stored.split(":", 1)[0]) if stored else bytes(16)
    actual = hash_password(password, salt)
    return bool(stored and hmac.compare_digest(actual, stored))


def redact(value):
    if isinstance(value, dict):
        return {key: redact(item) for key, item in value.items()}
    if isinstance(value, list):
        return [redact(item) for item in value]
    if not isinstance(value, str):
        return value
    for key in (get_settings().groq_api_key, get_settings().gemini_api_key):
        if key:
            value = value.replace(key, "[redacted]")
    value = _ISSUED_SECRET.sub("[redacted]", value)
    value = _PROVIDER_KEY.sub("[redacted]", value)
    return _AUTH_SECRET.sub(r"\1[redacted]", value)


def audit(conn, action, actor_id, target_id, outcome, **details):
    conn.execute(
        "INSERT INTO pilot_audit (action, actor_id, target_id, outcome, details_json) VALUES (?, ?, ?, ?, ?)",
        (action, redact(actor_id), redact(target_id), outcome, json.dumps(redact(details))),
    )


def account_payload(row):
    return {
        "id": row["username"], "username": row["username"], "role": row["role"],
        "name": row["full_name"] or row["name"], "department": row["department"],
        "semester": row["current_semester"], "section": row["section"],
    }


_ACCOUNT_COLUMNS = ("a.username, a.role, a.name, a.password_hash, "
                    "s.full_name, s.department, s.current_semester, s.section")


def login(db, username, password, address):
    now = int(time.time())
    subjects = (("account:" + digest(username.casefold()), 8), ("address:" + digest(address), 60))
    with db.get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DELETE FROM pilot_login_limits WHERE expires_at <= ?", (now,))
        conn.execute("DELETE FROM pilot_sessions WHERE expires_at <= ?", (now,))
        waits = []
        for subject, limit in subjects:
            row = conn.execute(
                "SELECT attempts, expires_at FROM pilot_login_limits WHERE subject = ?", (subject,),
            ).fetchone()
            if row and row["attempts"] >= limit:
                waits.append(row["expires_at"] - now)
        if waits:
            audit(conn, "auth.login", None, None, "throttled")
            return None, None, max(waits)
        for subject, _ in subjects:
            conn.execute(
                "INSERT INTO pilot_login_limits VALUES (?, ?, 1) "
                "ON CONFLICT(subject) DO UPDATE SET attempts = attempts + 1", (subject, now + LOGIN_WINDOW),
            )
        row = conn.execute(
            f"SELECT {_ACCOUNT_COLUMNS} FROM pilot_accounts a "
            "LEFT JOIN students s ON s.student_id = a.username WHERE a.username = ?", (username,),
        ).fetchone()

    current_hash = row["password_hash"] if row else None
    verified = verify_password(password, current_hash)
    token = "edu_sid_" + secrets.token_urlsafe(32)
    with db.get_connection() as conn:
        if verified:
            inserted = conn.execute(
                "INSERT INTO pilot_sessions SELECT ?, username, ? FROM pilot_accounts "
                "WHERE username = ? AND password_hash = ?", (digest(token), now + SESSION_SECONDS, username, current_hash),
            )
            if inserted.rowcount == 1:
                audit(conn, "auth.login", row["username"], row["username"], "success")
                return account_payload(row), token, None
        audit(conn, "auth.login", row["username"] if row else None, None, "invalid_credentials")
    return None, None, None


def session_account(db, token):
    if not token.startswith("edu_sid_") or len(token) != 51:
        return None
    with db.get_connection() as conn:
        row = conn.execute(
            f"SELECT {_ACCOUNT_COLUMNS} FROM pilot_sessions p "
            "JOIN pilot_accounts a ON a.username = p.username LEFT JOIN students s ON s.student_id = a.username "
            "WHERE p.token_hash = ? AND p.expires_at > ?", (digest(token), int(time.time())),
        ).fetchone()
        return account_payload(row) if row else None


def revoke_session(db, token, actor):
    with db.get_connection() as conn:
        conn.execute("DELETE FROM pilot_sessions WHERE token_hash = ?", (digest(token),))
        audit(conn, "auth.logout", actor, actor, "success")


def list_audit(db, *, before=None, limit=200):
    with db.get_connection() as conn:
        rows = conn.execute(
            "SELECT event_id, action, actor_id, target_id, outcome, details_json, created_at "
            "FROM pilot_audit WHERE (? IS NULL OR event_id < ?) ORDER BY event_id DESC LIMIT ?",
            (before, before, limit),
        )
        events = []
        for row in rows:
            event = dict(row)
            event["details"] = json.loads(event.pop("details_json"))
            events.append(event)
        return events
