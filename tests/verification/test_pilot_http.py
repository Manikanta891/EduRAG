"""Exercise scoped pilot reads and transactional publication over live HTTP."""

import json
import re
import sqlite3

import httpx

from tests.verification.conftest import CSRF, expire_sessions, login
from tests.verification.pilot_server import ADMIN, DATE, PARTIAL, STUDENT_A, STUDENT_B

SEAT_MAPPING = {
    "roll_number": "student_id", "exam_block": "block_name", "room_number": "hall_room_number",
    "seat_number": "desk_id", "time_slot": "reporting_time", "exam_cycle": "exam_name",
}
SEAT_KIND = "seating_arrangements"
CLASS_KIND = "class_routines"
SEAT_SCOPE = "Verification Midterm"
CHAT = "/api/chat"
CHATS = "/api/student/chats"
AUDIT = "/api/admin/audit"
SCHEDULES = "/api/admin/schedules"


def seat_csv(room_a, desk_a):
    return (
        "course_code,exam_date,roll_number,exam_block,room_number,seat_number,time_slot,exam_cycle\n"
        f"CS101,{DATE},{STUDENT_A},Block A,{room_a},{desk_a},09:00 AM,{SEAT_SCOPE}\n"
        f"CS101,{DATE},{STUDENT_B},Block B,Room 202,Desk-B-02,09:00 AM,{SEAT_SCOPE}\n"
    ).encode()


def class_csv(room):
    return f"day_of_week,period_slot,course_code,room_number\nWednesday,09:00 AM - 10:00 AM,CS101,{room}\n".encode()


def upload(admin, filename, contents, *, kind=SEAT_KIND, audience=SEAT_SCOPE, mapping=SEAT_MAPPING):
    response = admin.post(
        SCHEDULES, headers=CSRF, files={"file": (filename, contents, "text/csv")},
        data={"department": "CSE", "semester": "1", "audience": audience,
              "kind": kind, "column_mapping": json.dumps(mapping)},
    )
    assert response.status_code == 201, response.text
    assert response.json()["status"] == "draft"
    return response.json()


def change(admin, version, operation="publish", status=200):
    response = admin.post(f"{SCHEDULES}/{version}/{operation}", headers=CSRF)
    assert response.status_code == status, response.text
    if status == 200:
        assert response.json()["version_id"] == version
        assert response.json()["state"] == "published"
    return response


def send(client, prompt, session=None):
    return client.post(CHAT, headers=CSRF, json={
        "user_message": prompt, "session_id": session, "stream_format": "pilot-v1",
    })


def read_events(response):
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/event-stream")
    frames = re.split(r"\r?\n\r?\n", response.text)
    events = []
    for frame in frames:
        lines = [line for line in frame.splitlines() if not line.startswith(":")]
        name = next((line.removeprefix("event: ") for line in lines if line.startswith("event: ")), None)
        if name:
            payload = "\n".join(line.removeprefix("data: ") for line in lines if line.startswith("data: "))
            events.append((name, json.loads(payload)))
    return events


def verify_seat(client, pilot, username, room, desk, *, exercise_chat=True):
    response = client.get("/api/student/seat")
    assert response.status_code == 200, response.text
    assigned = response.json()
    assert assigned == {"status": "assigned", "seats": [{
        "course_code": "CS101", "exam_name": SEAT_SCOPE, "exam_date": DATE, "block_name": "Block B" if username == STUDENT_B else "Block A",
        "hall_room_number": room, "desk_id": desk, "reporting_time": "09:00 AM",
    }]}
    with sqlite3.connect(pilot.db) as connection:
        assert connection.execute(
            "SELECT hall_room_number, desk_id FROM seating_arrangements WHERE student_id=? AND exam_date=?",
            (username, DATE),
        ).fetchall() == [(room, desk)]
    card = client.get("/api/student/proactive-card")
    assert card.status_code == 200, card.text
    assert room in card.text and desk in card.text
    if exercise_chat:
        response = send(client, "Where is my exam seat?")
        events = read_events(response)
        assert ("verified_result", {"kind": "seat", "data": assigned}) in events
        assert events[-1][0] == "complete"
        return response.headers["X-Chat-Session"]


def test_sessions_csrf_and_role_boundaries(pilot):
    with httpx.Client(base_url=pilot.api) as student, httpx.Client(base_url=pilot.api) as admin:
        assert student.get("/api/auth/me").status_code == 401
        credentials = {"username": STUDENT_A, "password": pilot.passwords[STUDENT_A]}
        assert student.post("/api/auth/login", json=credentials).status_code == 403
        assert student.post("/api/auth/login", json=credentials, headers={
            **CSRF, "Origin": "https://untrusted.example.invalid",
        }).status_code == 403
        response = login(student, pilot, STUDENT_A)
        cookie = response.headers["set-cookie"].casefold()
        assert all(guard in cookie for guard in ("httponly", "samesite=lax", "max-age=", "path=/api"))
        assert student.get("/api/auth/me").json()["section"] == "A"
        assert student.get(SCHEDULES).status_code == 403
        assert student.get(AUDIT).status_code == 403
        login(admin, pilot, ADMIN)
        assert admin.get("/api/student/seat").status_code == 403
        token = student.cookies.get("edurag_session")
        with sqlite3.connect(pilot.db) as conn:
            stored_hashes = conn.execute("SELECT token_hash FROM pilot_sessions").fetchall()
            assert all(token != stored[0] for stored in stored_hashes)
        expire_sessions(pilot, STUDENT_A)
        assert student.get("/api/auth/me").status_code == 401
        assert send(student, "Where is my exam seat?").status_code == 401
        login(student, pilot, STUDENT_A)
        assert student.post("/api/auth/logout", headers=CSRF).status_code == 204
        assert student.get("/api/auth/me").status_code == 401


def test_schedule_correction_restore_and_failures(pilot):
    with httpx.Client(base_url=pilot.api) as admin, httpx.Client(base_url=pilot.api) as a, httpx.Client(base_url=pilot.api) as b:
        login(admin, pilot, ADMIN)
        login(a, pilot, STUDENT_A)
        login(b, pilot, STUDENT_B)
        first = upload(admin, "original.csv", seat_csv("Room 101", "Desk-A-01"))["version_id"]
        assert a.get("/api/student/seat").json()["status"] == "no_published_seat"
        change(admin, first)
        first_chat = verify_seat(a, pilot, STUDENT_A, "Room 101", "Desk-A-01")
        verify_seat(b, pilot, STUDENT_B, "Room 202", "Desk-B-02")
        assert b.get(f"{CHATS}/{first_chat}").status_code == 404
        assert send(b, "Continue", first_chat).status_code == 404

        correction = upload(admin, "correction.csv", seat_csv("Room 103", "Desk-A-03"))["version_id"]
        change(admin, correction)
        verify_seat(a, pilot, STUDENT_A, "Room 103", "Desk-A-03")
        verify_seat(b, pilot, STUDENT_B, "Room 202", "Desk-B-02", exercise_chat=False)

        change(admin, first, "restore")
        verify_seat(a, pilot, STUDENT_A, "Room 101", "Desk-A-01")
        failed = upload(admin, "failed.csv", seat_csv("Room 109", "FAIL_COMMIT"))["version_id"]
        change(admin, failed, status=503)
        verify_seat(a, pilot, STUDENT_A, "Room 101", "Desk-A-01")

        base_class = upload(admin, "classes.csv", class_csv("LH-111"), kind=CLASS_KIND, audience="A", mapping={})["version_id"]
        published = change(admin, base_class).json()
        source_id = published.get("document_id") or f"SCHEDULE_{base_class}"
        source_url = f"/api/student/schedules/{source_id}"
        assert a.get(source_url).json()["rows"][0]["room_number"] == "LH-111"
        assert b.get(source_url).status_code == 404
        assert httpx.get(pilot.api + source_url).status_code == 401
        late_class = upload(admin, "broken-classes.csv", class_csv("FAIL_INDEX"), kind=CLASS_KIND, audience="A", mapping={})["version_id"]
        change(admin, late_class, status=503)
        assert a.get(source_url).json()["rows"][0]["room_number"] == "LH-111"
        assert a.get("/api/student/timetable").json()["classes"][0]["room_number"] == "LH-111"
        assert b.get("/api/student/timetable").json()["classes"] == []
        versions = {item["version_id"]: item["state"] for item in admin.get(SCHEDULES).json()}
        assert versions[first] == versions[base_class] == "published"
        assert versions[correction] == "superseded"
        assert versions[failed] == versions[late_class] == "draft"

        response = admin.get(AUDIT)
        assert response.status_code == 200
        events = response.json()["events"]
        assert any(e["action"] == "schedule.publish" and e["actor_id"] == ADMIN and
                   e["target_id"] == correction and e["outcome"] == "success" and
                   e["details"]["live_version"] == correction for e in events)
        assert any(e["action"] == "schedule.restore" and e["actor_id"] == ADMIN and
                   e["target_id"] == first and e["outcome"] == "success" and
                   e["details"]["live_version"] == first for e in events)
        for version, live in ((failed, first), (late_class, base_class)):
            assert any(e["action"] == "schedule.publish" and e["actor_id"] == ADMIN and
                       e["target_id"] == version and e["outcome"] != "success" and
                       e["details"]["live_version"] == live for e in events)


def test_incomplete_and_removed_chat_audit(pilot):
    with httpx.Client(base_url=pilot.api) as admin, httpx.Client(base_url=pilot.api) as a, httpx.Client(base_url=pilot.api) as b:
        login(admin, pilot, ADMIN)
        login(a, pilot, STUDENT_A)
        login(b, pilot, STUDENT_B)
        response = send(a, "When does the verification library open?")
        transcript = read_events(response)
        session_id = response.headers["X-Chat-Session"]
        assert transcript[-1][0] == "complete"
        sources_index = next(i for i, item in enumerate(transcript) if item[0] == "sources")
        assert sources_index > max(i for i, item in enumerate(transcript) if item[0] == "text")
        assert transcript[sources_index][1]["sources"][0]["id"] == "DOC_FA11BACC"
        assert transcript[sources_index][1]["sources"][0]["url"] == "https://example.invalid/campus/library-notice"

        canary = "edu_pw_REDACTEDTESTSECRET0123456789"
        response = send(a, "Send an interrupted verification answer. " + canary, session_id)
        interrupted = read_events(response)
        assert any(name == "text" and PARTIAL in body["delta"] for name, body in interrupted)
        assert interrupted[-1][0] == "error"
        assert not any(name == "complete" for name, _ in interrupted)
        reopened = a.get(f"{CHATS}/{session_id}").json()["exchanges"]
        assert [item["status"] for item in reopened] == ["complete", "incomplete"]
        assert canary not in reopened[1]["user_message"]
        assert PARTIAL in reopened[1]["answer_markdown"]
        assert b.get(f"{CHATS}/{session_id}").status_code == 404
        assert a.delete(f"{CHATS}/{session_id}", headers=CSRF).status_code == 204
        assert a.get(CHATS).json()["chats"] == []
        assert a.get(f"{CHATS}/{session_id}").status_code == 404
        assert send(a, "Continue", session_id).status_code == 404
        assert a.get(AUDIT).status_code == 403

        audit = admin.get(AUDIT)
        assert audit.status_code == 200, audit.text
        checks = {
            "chat.complete": (reopened[0]["exchange_id"], "complete"),
            "chat.incomplete": (reopened[1]["exchange_id"], "incomplete"),
            "chat.remove": (session_id, "success"),
        }
        for action, (target, outcome) in checks.items():
            assert any(event["action"] == action and event["actor_id"] == STUDENT_A and
                       event["target_id"] == target and event["outcome"] == outcome for event in audit.json()["events"])
        secrets = [canary, *pilot.passwords.values(), *[client.cookies.get("edurag_session") for client in (a, b, admin)]]
        assert all(value and value not in audit.text for value in secrets)

