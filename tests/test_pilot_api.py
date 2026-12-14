import asyncio
import json
import time
from hashlib import sha256
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from httpx import ReadTimeout
from fastapi.testclient import TestClient

from src.api.main import ChatInput, app, chat_endpoint, get_pipeline
from src.config.settings import get_settings
from src.generation.streamer import TokenStreamer
from src.ingestion.bm25_indexer import BM25Indexer
from src.orchestration.pipeline import EduRAGPipeline
from src.preprocessing.agent import GatewayAgent, GatewayAgentDecision
from src.retrieval.hybrid_search import HybridSearchEngine
from src.storage.db import DatabaseManager
from src.storage.pilot import hash_password

CSRF = {"X-EduRAG-CSRF": "1", "Origin": "http://testserver"}
PASSWORD = "edu_pw_fixture_test_secret_b9491e"
CHAT = {"user_message": "Where is my exam seat?", "stream_format": "pilot-v1"}


class Provider:
    def __init__(self):
        self.chat = SimpleNamespace(completions=self)
        self.prompts = []
        self.fail = False

    async def create(self, *, messages, **kwargs):
        self.prompts.append(messages)

        async def chunks():
            yield SimpleNamespace(choices=[SimpleNamespace(finish_reason=None, delta=SimpleNamespace(content="Campus answer."))])
            if self.fail:
                raise RuntimeError("Fake provider error")
            yield SimpleNamespace(choices=[SimpleNamespace(finish_reason="stop", delta=SimpleNamespace(content=None))])

        return chunks()


@pytest.fixture
def pilot(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "pilot_date", date(2026, 11, 18))
    monkeypatch.setattr(get_settings(), "daily_student_quota", 2)
    db = DatabaseManager(tmp_path / "db.sqlite")
    db.insert_student("A1", "First", "a@example.edu", "CSE", 1, section="A")
    db.insert_student("B1", "Second", "b@example.edu", "CSE", 1, section="B")
    db.insert_student("Y2", "Third", "y@example.edu", "CSE", 3, section="A")
    hashed = hash_password(PASSWORD)
    with db.get_connection() as conn:
        conn.executemany("INSERT INTO pilot_accounts VALUES (?, ?, ?, ?)", [
            ("A1", "student", "First", hashed), ("B1", "student", "Second", hashed),
            ("Y2", "student", "Third", hashed), ("pilot-admin", "admin", "Admin", hashed),
        ])
    db.insert_class_routine("CSE", 1, "A", "Wednesday", "09:00 AM - 10:00 AM", "CS101", "Class A")
    db.insert_class_routine("CSE", 1, "B", "Wednesday", "09:00 AM - 10:00 AM", "CS102", "Class B")
    db.insert_exam_schedule("Fall", "CSE", 1, "CS101", "Computing", "2026-11-18", "09:30 AM")
    embedder = MagicMock()
    embedder.embed_documents.side_effect = lambda texts, **kwargs: [[0.1, 0.2] for _ in texts]
    embedder.embed_query.return_value = [0.1, 0.2]
    collection = MagicMock()
    index = HybridSearchEngine(db, chroma_collection=collection, embedder=embedder,
                               bm25_indexer=BM25Indexer(index_path=str(tmp_path / "bm25.joblib")))
    gateway = GatewayAgent()
    gateway._init_groq_if_needed = MagicMock(return_value=None)
    gateway.process_inquiry = MagicMock(return_value=GatewayAgentDecision(decision_type="DIRECT_ANSWER", content="Legacy answer."))
    provider = Provider()
    pipeline = EduRAGPipeline(db, gateway_agent=gateway, hybrid_search_engine=index, token_streamer=TokenStreamer(provider))
    app.dependency_overrides[get_pipeline] = lambda: pipeline
    try:
        yield SimpleNamespace(db=db, pipeline=pipeline, provider=provider, index=index)
    finally:
        app.dependency_overrides.pop(get_pipeline, None)


def sign_in(client, username):
    response = client.post("/api/auth/login", json={"username": username, "password": PASSWORD}, headers=CSRF)
    assert response.status_code == 200, response.text
    return response


def test_admin_database_inspection_is_read_only_scoped_and_hides_secrets(pilot):
    with TestClient(app) as admin, TestClient(app) as student:
        assert admin.get("/api/admin/database/tables").status_code == 401
        sign_in(student, "A1")
        assert student.get("/api/admin/database/tables").status_code == 403
        sign_in(admin, "pilot-admin")
        tables = admin.get("/api/admin/database/tables")
        assert tables.status_code == 200
        names = {t["name"] for t in tables.json()["tables"]}
        assert {"pilot_accounts", "qa_semantic_cache", "chat_messages", "students"} <= names
        account_rows = admin.get("/api/admin/database/tables/pilot_accounts").json()
        assert all(row["password_hash"] == "[hidden]" for row in account_rows["rows"])
        sessions = admin.get("/api/admin/database/tables/pilot_sessions").json()
        assert all(row["token_hash"] == "[hidden]" for row in sessions["rows"])
        result = admin.get("/api/admin/database/tables/students", params={"q": "Second", "limit": 1}).json()
        assert result["total"] == 1 and result["rows"][0]["student_id"] == "B1"
        assert admin.get("/api/admin/database/tables/unknown").status_code == 404
        assert admin.get('/api/admin/database/tables/students%22').status_code == 404
        assert admin.post("/api/admin/database/tables/students", headers=CSRF, json={"delete": True}).status_code == 405
        assert pilot.db.get_student("A1")
        summary = admin.get("/api/admin/operations").json()
        assert summary["counts"]["students"] == 3
        assert summary["activity"]["queries"] == 0
        assert summary["activity"]["cache_entries"] == 0


def events(response):
    assert response.status_code == 200
    return [
        (event.removeprefix("event: "), json.loads(data.removeprefix("data: ")))
        for event, data in (chunk.splitlines() for chunk in response.text.strip().split("\n\n"))
    ]


def seed_cited_conversation(pilot, *, department="CSE", active=True):
    session = str(uuid4())
    pilot.db.claim_chat_session(session, "A1", create=True)
    pilot.db.register_document(
        "FOLLOWUP", "Library policy", "policies", "followup-hash", department=department,
        drive_view_url="/api/student/documents/FOLLOWUP", is_active=active,
    )
    with pilot.db.get_connection() as conn:
        conn.execute("INSERT INTO document_parent_chunks (parent_id,document_id,full_text) VALUES (?,?,?)",
                     ("FOLLOWUP-parent", "FOLLOWUP", "Students may borrow three books for fourteen days."))
    pilot.db.save_chat_exchange(session, "A1", "What is the borrowing rule?", "Three books for fourteen days.",
                                [{"doc_id": "FOLLOWUP"}], {"exchange_id": uuid4().hex})
    return session


@pytest.mark.parametrize("second_user,second_department", [("A1", "CSE"), ("B1", "CSE"), ("Y2", "CSE"), ("B1", "ECE")])
def test_cache_demo_repeated_fresh_chat_skips_retrieval_and_generation(pilot, second_user, second_department):
    from src.retrieval.contracts import ParentDocumentPassage
    seed_cited_conversation(pilot, department="ALL")
    with pilot.db.get_connection() as conn:
        conn.execute("UPDATE students SET department=? WHERE student_id=?", (second_department, second_user))
    query = "What is the library borrowing allowance?"
    # Distinct rewrites with matching meaning must hit via semantic embeddings, not the raw input key.
    compared = []
    def embed(text):
        compared.append(text)
        return [1.0, .01] if "loan policy" in text else [1.0, .02]
    pilot.pipeline.cache_manager.embedder = SimpleNamespace(_configured=True, embed_query=embed)
    pilot.pipeline.gateway_agent.process_inquiry.side_effect = [GatewayAgentDecision(
        decision_type="TOOL_CALL", tool_name="search_campus_knowledge",
        regenerated_query=rewrite, tool_args={"query": rewrite},
    ) for rewrite in ["library loan policy undergraduate borrowing limits", "undergraduate loan duration and maximum library books"]]
    lookups = []
    async def lookup(*args):
        lookups.append(args)
        return [], [ParentDocumentPassage(parent_id="FOLLOWUP-parent", document_id="FOLLOWUP", filename="Library policy",
                                         full_text="Students may borrow three books for fourteen days.",
                                         drive_view_url="/api/student/documents/FOLLOWUP")], None, "Campus records"
    pilot.pipeline._execute_tool = lookup
    class VerifiedProvider(Provider):
        async def create(self, *, messages, **kwargs):
            self.prompts.append(messages)
            async def chunks():
                yield SimpleNamespace(choices=[SimpleNamespace(finish_reason=None, delta=SimpleNamespace(content="Three books for fourteen days. [[VERIFIED_ANSWER]]"))])
                yield SimpleNamespace(choices=[SimpleNamespace(finish_reason="stop", delta=SimpleNamespace(content=None))])
            return chunks()
    provider = VerifiedProvider()
    pilot.pipeline.token_streamer = TokenStreamer(provider)
    with TestClient(app) as client:
        sign_in(client, "A1")
        payload = {"user_message": query, "stream_format": "pilot-v1"}
        first = events(client.post("/api/chat", headers=CSRF, json=payload))
        assert first[-1][0] == "complete"
        for _ in range(100):
            with pilot.db.get_connection() as conn:
                entry = conn.execute("SELECT * FROM qa_semantic_cache").fetchone()
            if entry: break
            time.sleep(.02)
        assert entry is not None
        assert json.loads(entry["scope"])[0] == "documents"
        assert "Name: Student | Roll No: Not provided" in provider.prompts[0][0]["content"]
        if second_user != "A1":
            sign_in(client, second_user)
        second = events(client.post("/api/chat", headers=CSRF, json=payload))
        assert second[-1][0] == "complete"
        assert len(lookups) == 1 and len(provider.prompts) == 1
        with pilot.db.get_connection() as conn:
            assert conn.execute("SELECT hit_count FROM qa_semantic_cache").fetchone()[0] == 1
            assert conn.execute("SELECT count(*) FROM qa_semantic_cache").fetchone()[0] == 1
            assert conn.execute("SELECT canonical_question FROM qa_semantic_cache").fetchone()[0] == "library loan policy undergraduate borrowing limits"
        assert "undergraduate loan duration and maximum library books" in compared
        assert pilot.pipeline.gateway_agent.process_inquiry.call_count == 2


def test_shared_cache_respects_source_department_semester_section_and_removal(pilot):
    from src.orchestration.contracts import ChatRequest, StudentContext
    seed_cited_conversation(pilot)
    with pilot.db.get_connection() as conn:
        conn.execute("UPDATE document_catalog SET semester=1, section='A' WHERE document_id='FOLLOWUP'")
    def req(user="A1", department="CSE", semester=1, section="A", college="Test College"):
        return ChatRequest(user_message="Library borrowing policy", student=StudentContext(
            student_id=user, department=department, semester=semester, section=section, college=college))
    first = req()
    sources = [{"doc_id": "FOLLOWUP"}]
    scope = pilot.pipeline._shared_cache_scope(first, sources)
    assert scope is not None
    pilot.pipeline.cache_manager.set_cache_entry("Library borrowing policy", "Three books.", sources, scope=scope)
    assert pilot.pipeline._cache_lookup("Library borrowing policy", req(user="A2"), "private-missing")
    for other in [req(user="B1", section="B"), req(user="Y2", semester=3), req(user="E1", department="ECE"), req(user="A2", college="Other College")]:
        assert pilot.pipeline._cache_lookup("Library borrowing policy", other, "private-missing") is None
    with pilot.db.get_connection() as conn:
        conn.execute("UPDATE document_catalog SET is_active=0 WHERE document_id='FOLLOWUP'")
    assert pilot.pipeline._cache_lookup("Library borrowing policy", first, "private-missing") is None


def test_followup_reuses_published_sources_without_rag(pilot):
    session = seed_cited_conversation(pilot)
    pilot.pipeline.gateway_agent.process_inquiry.return_value = GatewayAgentDecision(
        decision_type="HISTORY_ANSWER", content="You can keep those three books for fourteen days.",
        source_ids=["FOLLOWUP"],
    )
    pilot.index.retrieve_context = MagicMock(side_effect=AssertionError("A new search was not needed"))
    with TestClient(app) as client:
        sign_in(client, "A1")
        result = events(client.post("/api/chat", headers=CSRF, json={
            "user_message": "Explain that more simply", "session_id": session, "stream_format": "pilot-v1",
        }))
    assert result[-1][0] == "complete"
    assert next(data for name, data in result if name == "sources")["sources"][0]["id"] == "FOLLOWUP"
    profile = pilot.pipeline.gateway_agent.process_inquiry.call_args.args[0]
    assert profile["conversation_sources"][0]["excerpt"].startswith("Students may borrow")
    pilot.index.retrieve_context.assert_not_called()


def test_long_conversation_keeps_followup_evidence_and_completion(pilot):
    session = seed_cited_conversation(pilot)
    for turn in range(14):
        pilot.db.save_chat_exchange(session, "A1", f"Earlier explanation {turn}",
                                    "Three books for fourteen days. " * 200,
                                    [{"id": "FOLLOWUP"}], {"exchange_id": uuid4().hex})
    pilot.pipeline.gateway_agent.process_inquiry.return_value = GatewayAgentDecision(
        decision_type="HISTORY_ANSWER", content="The limit is three books, each for fourteen days.",
        source_ids=["FOLLOWUP"],
    )
    with TestClient(app) as client:
        sign_in(client, "A1")
        result = events(client.post("/api/chat", headers=CSRF, json={
            "user_message": "Remind me of that limit", "session_id": session, "stream_format": "pilot-v1",
        }))
    assert result[-1][0] == "complete"
    assert next(data for name, data in result if name == "sources")["sources"][0]["id"] == "FOLLOWUP"
    summary, _, exchanges = pilot.db.load_conversation(session, "A1")
    assert summary and len(exchanges) < 15


def test_explicit_gcc_compiler_question_keeps_programming_meaning(pilot):
    pilot.pipeline.gateway_agent.process_inquiry.return_value = GatewayAgentDecision(
        decision_type="DIRECT_ANSWER", content="GCC compiles C programs.",
    )
    with TestClient(app) as client:
        sign_in(client, "A1")
        result = events(client.post("/api/chat", headers=CSRF, json={
            "user_message": "What is GCC in C?", "stream_format": "pilot-v1",
        }))
    assert result[-1][0] == "complete"
    assert "GCC compiles C programs." in "".join(data["delta"] for name, data in result if name == "text")


@pytest.mark.parametrize("department,active", [("ECE", True), ("CSE", False)])
def test_followup_does_not_reuse_inaccessible_or_removed_sources(pilot, department, active):
    from src.orchestration.conversation import load_recent_evidence
    from src.orchestration.contracts import ChatRequest, StudentContext
    session = seed_cited_conversation(pilot, department=department, active=active)
    request = ChatRequest(user_message="Explain that", session_id=session,
                          student=StudentContext(student_id="A1", name="First", department="CSE", semester=1, section="A"))
    assert load_recent_evidence(pilot.db, request) == {}
    request.student.student_id = "B1"
    assert load_recent_evidence(pilot.db, request) == {}


@pytest.mark.parametrize("finish_reason", ["stop", "length"])
def test_large_stream_completion_and_explicit_output_limit(pilot, finish_reason):
    class LargeProvider:
        def __init__(self):
            self.chat = SimpleNamespace(completions=self)

        async def create(self, **options):
            assert options["max_completion_tokens"] >= 4096
            async def chunks():
                for _ in range(1100):
                    yield SimpleNamespace(choices=[SimpleNamespace(
                        finish_reason=None, delta=SimpleNamespace(content="More campus information. "))])
                yield SimpleNamespace(choices=[SimpleNamespace(
                    finish_reason=finish_reason, delta=SimpleNamespace(content=None))])
            return chunks()

    pilot.pipeline.token_streamer = TokenStreamer(LargeProvider())
    with TestClient(app) as client:
        sign_in(client, "A1")
        result = events(client.post("/api/chat", headers=CSRF, json=CHAT))
    assert sum(len(data["delta"]) for name, data in result if name == "text") > 20_000
    if finish_reason == "stop":
        assert result[-1][0] == "complete"
    else:
        assert result[-1][0] == "error"
        assert result[-1][1]["code"] == "response_too_long"
        assert not any(name == "complete" for name, _ in result)


@pytest.mark.parametrize("term", ["GCC", "Nexus"])
def test_model_selected_term_lookup_uses_retrieved_context_without_rewriting(pilot, term):
    from src.retrieval.contracts import ParentDocumentPassage
    question = f"What is {term}?"
    pilot.pipeline.gateway_agent.process_inquiry.return_value = GatewayAgentDecision(
        decision_type="TOOL_CALL", tool_name="search_campus_knowledge",
        regenerated_query=question, tool_args={"query": question},
    )
    async def lookup(*args):
        assert args[-1] == [question]
        return [], [ParentDocumentPassage(
            parent_id="term-parent", document_id="TERM", filename="Campus directory",
            full_text=f"{term} is a campus laboratory in Block B.",
            drive_view_url="https://example.edu/directory",
        )], None, "Campus records"
    pilot.pipeline._execute_tool = lookup
    with TestClient(app) as client:
        sign_in(client, "A1")
        result = events(client.post("/api/chat", headers=CSRF, json={
            "user_message": question, "stream_format": "pilot-v1",
        }))
    assert result[-1][0] == "complete"
    grounded_prompt = pilot.provider.prompts[-1][0]["content"]
    assert f"{term} is a campus laboratory in Block B." in grounded_prompt
    assert "Do not invent a full form" in grounded_prompt


def upload(client, *, kind="seating_arrangements", data=None, audience="Pilot Midterm"):
    data = data or (
        b"course_code,exam_date,student_id,block_name,hall_room_number,desk_id,reporting_time\n"
        b"CS101,2026-11-18,A1,Block A,Room 101,Desk-101,09:00 AM\n"
        b"CS101,2026-11-18,B1,Block B,Room 202,Desk-202,09:00 AM\n"
    )
    response = client.post("/api/admin/schedules", headers=CSRF, files={"file": ("demo.csv", data)},
                           data={"kind": kind, "department": "CSE", "semester": "1", "audience": audience})
    assert response.status_code == 201, response.text
    return response.json()


def test_cookie_csrf_throttle_and_expiration(pilot):
    with TestClient(app) as client:
        assert client.get("/api/auth/me").status_code == 401
        login = {"username": "A1", "password": PASSWORD}
        assert client.post("/api/auth/login", json=login).status_code == 403
        assert client.post("/api/auth/login", json=login, headers={**CSRF, "Origin": "https://other.example"}).status_code == 403
        assert PASSWORD not in client.post("/api/auth/login", json={"username": "A1", "password": PASSWORD * 20},
                                           headers=CSRF).text
        response = sign_in(client, "a1")
        assert {"HttpOnly", "SameSite=lax", "Max-Age=28800"} <= set(response.headers["set-cookie"].split("; "))
        assert response.json() == {"id": "A1", "username": "A1", "name": "First", "role": "student",
                                   "department": "CSE", "semester": 1, "section": "A"}
        assert client.post("/api/chat", json=CHAT).status_code == 403
        assert client.get("/api/admin/notices").status_code == 403
        assert client.post("/api/auth/logout", headers=CSRF).status_code == 204
        assert client.get("/api/auth/me").status_code == 401
        sign_in(client, "A1")
        with pilot.db.get_connection() as conn:
            conn.execute("UPDATE pilot_sessions SET expires_at = 0")
        assert client.get("/api/auth/me").status_code == 401
        for _ in range(6):
            assert client.post("/api/auth/login", json={**login, "password": "wrong"}, headers=CSRF).status_code == 401
        throttled = client.post("/api/auth/login", json=login, headers=CSRF)
        assert throttled.status_code == 429
        assert int(throttled.headers["Retry-After"]) > 0


def test_scoped_seat_chat_replacement_restore_and_audit(pilot):
    with TestClient(app) as admin, TestClient(app) as a, TestClient(app) as b, TestClient(app) as y2:
        sign_in(admin, "pilot-admin")
        sign_in(a, "A1")
        sign_in(b, "B1")
        sign_in(y2, "Y2")
        assert a.get("/api/student/seat").json() == {"status": "exam_scheduled", "seats": []}
        assert y2.get("/api/student/seat").json() == {"status": "no_published_seat", "seats": []}
        assert a.get("/api/student/timetable").json()["classes"][0]["room_number"] == "Class A"
        assert b.get("/api/student/timetable").json()["classes"][0]["room_number"] == "Class B"
        draft = upload(admin)
        assert a.get("/api/student/seat").json()["seats"] == []
        version = draft["version_id"]
        published = admin.post(f"/api/admin/schedules/{version}/publish", headers=CSRF).json()
        assert published["state"] == "published"
        stream = a.post("/api/chat", json=CHAT, headers=CSRF)
        session = stream.headers["X-Chat-Session"]
        frames = events(stream)
        assert [name for name, _ in frames] == ["progress", "progress", "text", "verified_result", "sources", "complete"]
        card = dict(frames)["verified_result"]["data"]
        assert card == a.get("/api/student/seat").json()
        assert card["seats"][0]["desk_id"] == "Desk-101"
        assert a.get("/api/student/proactive-card").json()["key_details"]["desk_id"] == "Desk-101"
        assert "Desk-101" in pilot.provider.prompts[0][0]["content"]
        assert "Desk-202" not in pilot.provider.prompts[0][0]["content"]
        source = dict(frames)["sources"]["sources"][0]
        assert a.get(source["url"]).json()["rows"][0]["desk_id"] == "Desk-101"
        assert b.get(source["url"]).json()["rows"][0]["desk_id"] == "Desk-202"
        assert y2.get(source["url"]).status_code == 404
        assert b.get(f"/api/student/chats/{session}").status_code == 404
        assert b.delete(f"/api/student/chats/{session}", headers=CSRF).status_code == 404
        for given in (session, str(uuid4())):
            assert b.post("/api/chat", json={**CHAT, "session_id": given}, headers=CSRF).status_code == 404
        assert a.get("/api/student/chats").json()["chats"][0]["title"] == CHAT["user_message"]
        transcript = a.get(f"/api/student/chats/{session}").json()["exchanges"][0]
        assert transcript["status"] == "complete"
        assert transcript["sources"][0] == source
        assert transcript["verified_results"] == [dict(frames)["verified_result"]]
        corrected = upload(admin, data=(
            b"course_code,exam_date,student_id,block_name,hall_room_number,desk_id,reporting_time\n"
            b"CS101,2026-11-18,A1,Block A,Room 111,Desk-111,09:00 AM\n"
        ))["version_id"]
        assert admin.post(f"/api/admin/schedules/{corrected}/publish", headers=CSRF).status_code == 200
        assert a.get("/api/student/proactive-card").json()["key_details"]["desk_id"] == "Desk-111"
        next_turn = events(a.post("/api/chat", json={**CHAT, "session_id": session}, headers=CSRF))
        assert dict(next_turn)["verified_result"]["data"]["seats"][0]["desk_id"] == "Desk-111"
        assert b.get("/api/student/seat").json()["status"] == "exam_scheduled"
        corrected_source = dict(next_turn)["sources"]["sources"][0]["url"]
        assert b.get(corrected_source).status_code == 404
        assert a.get(source["url"]).status_code == 404
        assert admin.post(f"/api/admin/schedules/{version}/restore", headers=CSRF).status_code == 200
        assert a.get("/api/student/seat").json()["seats"][0]["desk_id"] == "Desk-101"
        assert a.get(source["url"]).status_code == 200
        assert a.get("/api/daily-quota").json()["max_quota"] == 2
        over = events(a.post("/api/chat", json={**CHAT, "session_id": session}, headers=CSRF))
        assert [name for name, _ in over] == ["error"]
        assert over[0][1]["code"] == "quota_exceeded"
        assert a.delete(f"/api/student/chats/{session}", headers=CSRF).status_code == 204
        assert a.get("/api/student/chats").json() == {"chats": []}
        assert a.get(f"/api/student/chats/{session}").status_code == 404
        assert a.post("/api/chat", json={**CHAT, "session_id": session}, headers=CSRF).status_code == 404
        assert a.get("/api/admin/audit").status_code == 403
        audit_events = admin.get("/api/admin/audit").json()["events"]
        assert {event["action"] for event in audit_events} >= {"schedule.publish", "schedule.restore", "chat.submit",
                                                               "chat.complete", "chat.incomplete", "chat.remove"}
        assert any(e["action"] == "schedule.restore" and e["details"]["live_version"] == version for e in audit_events)
        assert PASSWORD not in json.dumps(audit_events)


def test_provider_failure_and_socket_disconnect_remain_incomplete(pilot):
    with TestClient(app) as client:
        sign_in(client, "A1")
        pilot.provider.fail = True
        response = client.post("/api/chat", json=CHAT, headers=CSRF)
        assert [name for name, _ in events(response)] == ["progress", "progress", "text", "error"]
        assert dict(events(response))["error"]["code"] == "provider_unavailable"
        failed = client.get("/api/student/chats/" + response.headers["X-Chat-Session"]).json()["exchanges"][0]
        assert failed["status"] == "incomplete"
        assert failed["answer_markdown"] == "Campus answer."
        assert failed["verified_results"] == []

    async def disconnect():
        pilot.provider.fail = False
        response = await chat_endpoint(ChatInput(**CHAT), {"role": "student", "id": "A1"}, pilot.pipeline)

        async def send(message):
            if b"event: text" in message.get("body", b""):
                raise OSError("Client disconnected")

        with pytest.raises(OSError):
            await response.stream_response(send)
        return response.headers["X-Chat-Session"]

    session = asyncio.run(disconnect())
    from src.storage.pilot_chat import read_chat

    restarted = DatabaseManager(pilot.db.db_path)
    assert read_chat(restarted, "A1", session)["exchanges"][0]["status"] == "incomplete"
    with restarted.get_connection() as conn:
        assert conn.execute("SELECT count(*) FROM chat_messages").fetchone()[0] == 0
        reasons = [json.loads(row["details_json"])["reason"] for row in conn.execute(
            "SELECT details_json FROM pilot_audit WHERE action = 'chat.incomplete'",
        )]
        assert reasons == ["provider_unavailable", "interrupted"]


def test_failed_index_and_admin_notice_audit(pilot):
    with TestClient(app) as admin, TestClient(app) as a, TestClient(app) as b:
        sign_in(admin, "pilot-admin")
        sign_in(a, "A1")
        sign_in(b, "B1")
        routine = b"day_of_week,period_slot,course_code,room_number\nWednesday,09:00 AM - 10:00 AM,CS101,New A\n"
        draft = upload(admin, kind="class_routines", data=routine, audience="A")
        version = draft["version_id"]
        pilot.index.collection.upsert.side_effect = RuntimeError("Offline index failure")
        failed = admin.post(f"/api/admin/schedules/{version}/publish", headers=CSRF)
        assert failed.status_code == 503
        assert a.get("/api/student/timetable").json()["classes"][0]["room_number"] == "Class A"
        versions = admin.get("/api/admin/schedules").json()
        assert next(v for v in versions if v["state"] == "published")["version_id"] == draft["replaces"]
        assert next(v for v in versions if v["version_id"] == version)["state"] == "draft"
        pilot.index.collection.upsert.side_effect = None
        changed = admin.post(f"/api/admin/schedules/{version}/publish", headers=CSRF)
        assert changed.status_code == 200
        assert a.get("/api/student/timetable").json()["classes"][0]["room_number"] == "New A"
        timetable = events(a.post("/api/chat", json={**CHAT, "user_message": "What classes do I have today?"}, headers=CSRF))
        assert dict(timetable)["verified_result"]["data"] == a.get("/api/student/timetable").json()
        assert b.get(dict(timetable)["sources"]["sources"][0]["url"]).status_code == 404
        notice = admin.post("/api/admin/notices", headers=CSRF,
                            files={"file": ("Library update.txt", b"The official library opens at 7:00 AM this week.")},
                            data={"drive_url": "https://docs.google.com/document/d/example/edit",
                                  "department": "CSE", "section": "A"})
        assert notice.status_code == 201, notice.text
        document = notice.json()["document_id"]
        assert admin.get("/api/admin/notices").json()["notices"][0]["document_id"] == document
        recent = events(a.post("/api/chat", json={**CHAT, "user_message": "What are the latest campus notices?"}, headers=CSRF))
        assert dict(recent)["sources"]["sources"][0]["id"] == document
        assert "7:00 AM" in pilot.provider.prompts[-1][0]["content"]
        assert b.get(f"/api/student/notices/{document}").status_code == 404
        assert admin.delete(f"/api/admin/notices/{document}", headers=CSRF).status_code == 204
        assert a.get(f"/api/student/notices/{document}").status_code == 404
        assert admin.get("/api/admin/notices").json()["notices"] == []
        audit_events = admin.get("/api/admin/audit").json()["events"]
        assert {(event["action"], event["outcome"]) for event in audit_events} >= {
            ("schedule.publish", "failed"), ("schedule.publish", "success"),
            ("notice.publish", "success"), ("notice.remove", "success"),
        }


def test_bearer_legacy_stream_uses_default_format_and_scope(pilot, monkeypatch):
    token = "legacy-test-credential-5b2b1a6159"
    monkeypatch.setenv("EDURAG_ACCESS_TOKENS", json.dumps({
        sha256(token.encode()).hexdigest(): {"role": "student", "id": "A1"},
    }))
    headers = {"Authorization": f"Bearer {token}"}
    with TestClient(app) as client:
        session_id = str(uuid4())
        response = client.post("/api/chat", json={"user_message": "Campus question", "session_id": session_id}, headers=headers)
        assert response.status_code == 200
        assert response.headers["X-Chat-Session"] == session_id
        assert response.text == "data: Legacy answer.\n\ndata: [DONE]\n\n"
        assert client.get(f"/api/student/chats/{session_id}", headers=headers).json()["exchanges"][0]["status"] == "complete"


def test_scoped_lookup_provider_failure_records_actual_retry(pilot):
    pilot.db.register_document("test-policy", "campus.txt", "policies", "sample-hash", department="CSE")
    pilot.index.embedder.embed_query.side_effect = RuntimeError("Fake embedding provider failure")
    gateway = pilot.pipeline.gateway_agent
    gateway.process_inquiry.return_value = GatewayAgentDecision(
        decision_type="TOOL_CALL", tool_name="search_campus_knowledge", regenerated_query="lab policy",
    )
    gateway.plan_retry = MagicMock(return_value=({"alternatives": ["laboratory rules"]}, True))
    with TestClient(app) as a, TestClient(app) as admin:
        sign_in(a, "A1")
        sign_in(admin, "pilot-admin")
        response = a.post("/api/chat", json={**CHAT, "user_message": "Can I use the lab early?"}, headers=CSRF)
        frames = events(response)
        assert [data["stage"] for name, data in frames if name == "progress"] == ["routing", "retrieval", "retry"]
        assert frames[-1] == ("error", {"code": "provider_unavailable", "retryable": True,
                                       "message": "The AI service is temporarily unavailable. Try again."})
        assert pilot.provider.prompts == []
        failure = next(event for event in admin.get("/api/admin/audit").json()["events"] if event["action"] == "chat.incomplete")
        assert failure["details"]["lookup_attempts"] == [
            {"tool": "search_campus_knowledge", "outcome": "RETRIEVAL_UNAVAILABLE"},
            {"tool": "search_campus_knowledge", "outcome": "RETRIEVAL_UNAVAILABLE"},
        ]


def test_retry_planner_can_exceed_previous_chat_deadline(pilot):
    gateway = pilot.pipeline.gateway_agent
    gateway.process_inquiry.return_value = GatewayAgentDecision(
        decision_type="TOOL_CALL", tool_name="search_campus_knowledge", regenerated_query="CS102 syllabus",
    )

    def slow_retry(*args, **kwargs):
        time.sleep(2.6)
        return {"alternatives": ["CS102 course syllabus"]}, True

    gateway.plan_retry = MagicMock(side_effect=slow_retry)
    with TestClient(app) as client:
        sign_in(client, "A1")
        frames = events(client.post(
            "/api/chat", json={**CHAT, "user_message": "Get data about CS102 syllabus"}, headers=CSRF,
        ))
    gateway.plan_retry.assert_called_once()
    assert [data["stage"] for name, data in frames if name == "progress"] == ["routing", "retrieval", "retry"]
    assert frames[-1][0] == "complete"


def test_chat_deadline_reports_retryable_timeout(pilot, monkeypatch):
    monkeypatch.setattr(pilot.pipeline, "total_pipeline_timeout_seconds", 0.25)

    async def slow_generation(**kwargs):
        await asyncio.sleep(1)

    monkeypatch.setattr(pilot.provider, "create", slow_generation)
    with TestClient(app) as client:
        sign_in(client, "A1")
        response = client.post("/api/chat", json=CHAT, headers=CSRF)
        assert events(response)[-1] == ("error", {
            "code": "response_timeout",
            "message": "The response took too long to complete. Try again.",
            "retryable": True,
        })
        saved = client.get("/api/student/chats/" + response.headers["X-Chat-Session"]).json()["exchanges"][0]
        assert saved["status"] == "incomplete"


def test_admin_browses_and_edits_only_campus_records(pilot):
    records = "/api/admin/records"
    with TestClient(app) as admin, TestClient(app) as student:
        assert admin.get(f"{records}/students").status_code == 401
        sign_in(student, "A1")
        assert student.get(f"{records}/students").status_code == 403
        sign_in(admin, "pilot-admin")
        for name in ("pilot_audit", "pilot_accounts", "pilot_sessions", "chat_messages", "qa_semantic_cache"):
            assert admin.get(f"{records}/{name}").status_code == 404
        students = admin.get(f"{records}/students", params={"q": "CSE Second", "limit": 1}).json()
        assert students["total"] == 1
        assert students["rows"][0]["student_id"] == "B1"
        assert students["rows"][0]["has_login"] == 1
        assert "password_hash" not in students["rows"][0]
        person = dict(student_id="A2", full_name="New Student", email="new@example.edu", department="CSE",
                      current_semester=1, section="a", academic_year="2026-2027", college_id="MAIN_CAMPUS")
        assert student.post(f"{records}/students", json=person, headers=CSRF).status_code == 403
        assert admin.post(f"{records}/students", json=person).status_code == 403
        assert admin.post(f"{records}/students", json=person, headers=CSRF).status_code == 201
        assert admin.post(f"{records}/students", json=person, headers=CSRF).status_code == 409
        assert admin.put(f"{records}/students/A2", json={**person, "section": "B"}, headers=CSRF).status_code == 200
        row = admin.get(f"{records}/students", params={"q": "new student"}).json()["rows"][0]
        assert row["section"] == "B" and row["has_login"] == 0
        faculty = dict(faculty_id="F1", full_name="Test Lecturer", department="CSE", designation="Lecturer",
                       cabin_number="C-101", official_email="faculty@example.edu", consultation_hours="Wednesday",
                       is_active=True)
        assert admin.post(f"{records}/faculty", json=faculty, headers=CSRF).status_code == 201
        assert admin.put(f"{records}/faculty/F1", json={**faculty, "cabin_number": "C-102"},
                         headers=CSRF).status_code == 200
        assert admin.get(f"{records}/faculty", params={"q": "C-102"}).json()["total"] == 1
        assert admin.get(f"{records}/class_routines").json()["total"] == 2
        assert admin.get(f"{records}/exam_schedules").json()["total"] == 1


def test_admin_record_edit_preserves_live_seating_until_publish(pilot):
    pilot.db.insert_seating("Campus exam", "CS101", "2026-11-18", "A1", "A", "Old Room", "A1", "09:00 AM")
    pilot.db.insert_seating("Campus exam", "CS101", "2026-11-18", "B1", "B", "Other Room", "B1", "09:00 AM")
    url = "/api/admin/schedule-records/seating_arrangements"
    with TestClient(app) as admin, TestClient(app) as student:
        sign_in(admin, "pilot-admin")
        sign_in(student, "A1")
        catalog = admin.get("/api/admin/records/seating_arrangements", params={"q": "Old Room"}).json()["rows"]
        payload = {
            "department": "CSE", "semester": 1, "audience": "Campus exam", "record_id": catalog[0]["allocation_id"],
            "row": dict(student_id="A1", course_code="CS101", exam_date="2026-11-18", block_name="A",
                        hall_room_number="New Room", desk_id="A2", reporting_time="09:00 AM"),
        }
        assert student.post(url, json=payload, headers=CSRF).status_code == 403
        draft = admin.post(url, json=payload, headers=CSRF)
        assert draft.status_code == 201, draft.text
        assert "Old Room" in student.get("/api/student/seat").text
        assert {row["hall_room_number"] for row in draft.json()["rows"]} == {"New Room", "Other Room"}
        version = draft.json()["version_id"]
        assert admin.post(f"/api/admin/schedules/{version}/publish", headers=CSRF).status_code == 200
        assert "New Room" in student.get("/api/student/seat").text
        assert admin.post(url, json=payload, headers=CSRF).status_code == 404


def test_admin_document_preview_upload_and_safe_replacement(pilot):
    metadata = {"title": "CS102 syllabus", "category": "syllabi", "department": "CSE", "semester": "1", "section": "A"}
    with TestClient(app) as admin, TestClient(app) as a, TestClient(app) as b:
        sign_in(admin, "pilot-admin")
        sign_in(a, "A1")
        sign_in(b, "B1")
        form = {"file": ("syllabus.txt", b"CS102 covers Boolean algebra and digital logic.")}
        response = admin.post("/api/admin/documents", data=metadata, files=form, headers=CSRF)
        assert response.status_code == 201, response.text
        original = response.json()["id"]
        admin_url = f"/api/admin/documents/{original}"
        source_url = f"/api/student/documents/{original}"
        assert "Boolean algebra" in admin.get(admin_url).json()["text"]
        assert a.get(admin_url).status_code == 403
        assert a.get(source_url).status_code == 200
        assert b.get(source_url).status_code == 404
        pilot.index.collection.upsert.side_effect = RuntimeError("Offline embedding index")
        assert admin.put(admin_url, data=metadata, files=form, headers=CSRF).status_code == 503
        assert a.get(source_url).status_code == 200
        pilot.index.collection.upsert.side_effect = None
        updated = admin.put(admin_url, data=metadata, files=form, headers=CSRF)
        assert updated.status_code == 200, updated.text
        assert a.get(source_url).status_code == 404
        assert a.get(f"/api/student/documents/{updated.json()['id']}").status_code == 200


def test_srkr_admin_uploads_preserve_cohorts_and_college_fields(pilot, tmp_path):
    from src.provision import issue_student_account

    sources = Path(__file__).resolve().parents[1] / "data" / "SRKR_complete_dataset"
    with TestClient(app) as admin, TestClient(app) as cse:
        sign_in(admin, "pilot-admin")
        for kind, rel_path, count in (
            ("students", "01_directories/students.csv", 120),
            ("faculty", "01_directories/faculty.csv", 24),
        ):
            resource = admin.post(f"/api/admin/record-imports/{kind}", headers=CSRF,
                                  files={"file": (Path(rel_path).name, (sources / rel_path).read_bytes())})
            assert resource.status_code == 201, resource.text
            assert resource.json()["imported"] == count
        student = admin.get("/api/admin/records/students", params={"q": "24B91A05U0"}).json()["rows"][0]
        assert (student["college_id"], student["current_semester"], student["study_year"]) == ("B9", 5, 3)
        assert admin.get("/api/admin/records/faculty", params={"q": "CS3101"}).json()["total"] > 0
        credentials = tmp_path / "private-fixture-credentials.csv"
        issue_student_account(pilot.db, student["student_id"], credentials)
        password = credentials.read_text().splitlines()[1].split(",")[2]
        assert cse.post("/api/auth/login", json={"username": student["student_id"], "password": password},
                        headers=CSRF).status_code == 200

        audience = "Semester Exam | B.Tech Semester 5 | 2026-27 | DEMO"
        for kind, rel_path, scope, count in (
            ("class_routines", "02_baseline/v1/class_routines/CSE_S5_a_v1.csv", "A", 30),
            ("exam_schedules", "02_baseline/v1/exam_schedules/CSE_S5_semester_exam_v1.csv", audience, 6),
            ("seating_arrangements", "02_baseline/v1/seating_arrangements/CSE_S5_semester_exam_v1.csv", audience, 360),
        ):
            form = {"kind": kind, "department": "CSE", "semester": "5", "audience": scope, "filter_scope": "true"}
            draft = admin.post("/api/admin/schedules", headers=CSRF, data=form,
                               files={"file": (Path(rel_path).name, (sources / rel_path).read_bytes())})
            assert draft.status_code == 201, draft.text
            preview = draft.json()
            assert len(preview["rows"]) == count
            version = admin.post(f"/api/admin/schedules/{preview['version_id']}/publish", headers=CSRF)
            assert version.status_code == 200, version.text

        seat = cse.get("/api/student/seat").json()["seats"]
        assert len(seat) == 1 and seat[0]["reporting_time"] == "09:10 AM"
        periods = cse.get("/api/student/timetable").json()["classes"]
        assert any(period["course_title"] == "Database Management Systems" and period["faculty_name"] for period in periods)
        syllabus = "04_documents/syllabi/CS3101_R23.txt"
        document = admin.post("/api/admin/documents", headers=CSRF,
                              data={"title": "CS3101 syllabus", "category": "syllabi", "department": "CSE",
                                    "semester": "5", "academic_scheme": "R23"},
                              files={"file": (Path(syllabus).name, (sources / syllabus).read_bytes())})
        assert document.status_code == 201, document.text
        assert admin.get(f"/api/admin/documents/{document.json()['id']}").json()["academic_scheme"] == "R23"
        original = admin.post("/api/admin/notices", headers=CSRF, data={"department": "CSE", "semester": "5"},
                              files={"file": ("baseline.txt", b"The original fictional exam is on November 20.")})
        assert original.status_code == 201, original.text
        original_id = original.json()["document_id"]
        corrigendum = "05_circulars/2026-11/2026-11-20_057.txt"
        revised = admin.post("/api/admin/notices", headers=CSRF,
                             data={"department": "CSE", "semester": "5", "supersedes_doc_id": original_id,
                                   "reference_number": "SRKREC/DEMO/2026/CIR-057"},
                             files={"file": (Path(corrigendum).name, (sources / corrigendum).read_bytes())})
        assert revised.status_code == 201, revised.text
        revised_id = revised.json()["document_id"]
        assert cse.get(f"/api/student/notices/{original_id}").status_code == 404
        assert cse.get(f"/api/student/notices/{revised_id}").status_code == 200
        assert admin.get(f"/api/admin/documents/{revised_id}").json()["supersedes_doc_id"] == original_id
        assert admin.delete(f"/api/admin/documents/{revised_id}", headers=CSRF).status_code == 204
        assert cse.get(f"/api/student/notices/{revised_id}").status_code == 404
        assert admin.get(f"/api/admin/documents/{revised_id}").status_code == 404


def test_schedule_removal_is_reviewed_and_unblocks_student_deletion(pilot):
    pilot.db.insert_seating("Test exam", "CS101", "2026-11-18", "A1", "GCC Block", "GCC-204", "D1", "09:30 AM")
    with TestClient(app) as admin, TestClient(app) as student:
        sign_in(admin, "pilot-admin")
        sign_in(student, "A1")
        student_url = "/api/admin/records/students/A1"
        assert student.delete(student_url, headers=CSRF).status_code == 403
        assert admin.delete(student_url, headers=CSRF).status_code == 409
        row = admin.get("/api/admin/records/seating_arrangements").json()["rows"][0]
        draft = admin.post(f"/api/admin/schedule-records/seating_arrangements/{row['allocation_id']}/remove",
                           json={"department": "CSE", "semester": 1, "audience": "Test exam"}, headers=CSRF)
        assert draft.status_code == 201 and draft.json()["rows"] == [], draft.text
        assert student.get("/api/student/seat").json()["status"] == "assigned"
        version = draft.json()["version_id"]
        assert admin.post(f"/api/admin/schedules/{version}/publish", headers=CSRF).status_code == 200
        assert student.get("/api/student/seat").json()["status"] == "exam_scheduled"
        assert admin.delete(student_url, headers=CSRF).status_code == 204
        assert student.get("/api/auth/me").status_code == 401
        assert admin.post(f"/api/admin/schedules/{draft.json()['replaces']}/restore", headers=CSRF).status_code == 409


def test_bulk_directory_deletion_is_admin_only_and_atomic(pilot):
    pilot.db.insert_seating("Test exam", "CS101", "2026-11-18", "A1", "Block", "GCC-204", "D1", "09:30 AM")
    with TestClient(app) as admin, TestClient(app) as student:
        sign_in(admin, "pilot-admin")
        sign_in(student, "B1")
        url = "/api/admin/record-deletions/students"
        body = {"ids": ["B1", "A1"]}
        assert student.post(url, json=body, headers=CSRF).status_code == 403
        assert admin.post(url, json=body).status_code == 403
        rejected = admin.post(url, json=body, headers=CSRF)
        assert rejected.status_code == 409 and "A1" in rejected.text
        assert student.get("/api/auth/me").status_code == 200
        accepted = admin.post(url, json={"ids": ["B1", "Y2", "B1"]}, headers=CSRF)
        assert accepted.status_code == 200 and accepted.json() == {"deleted": 2}
        assert student.get("/api/auth/me").status_code == 401
        assert admin.get("/api/admin/records/students").json()["total"] == 1


def test_first_schedule_publish_uses_keyword_index_after_embedding_timeout(pilot):
    from src.ingestion.schedule_publishing import SchedulePublisher

    with pilot.db.get_connection() as conn:
        conn.execute("DELETE FROM class_routines WHERE section = 'A'")
        placeholder = SchedulePublisher(pilot.db).seed_baseline(conn, "class_routines", ("CSE", 1, "E"), "pilot-admin")
    sheet = b"day_of_week,period_slot,course_code,room_number\nWednesday,09:00 AM - 10:00 AM,CS101,GCC-208\n"
    with TestClient(app) as admin, TestClient(app) as student:
        sign_in(admin, "pilot-admin")
        sign_in(student, "A1")
        draft = upload(admin, kind="class_routines", audience="A", data=sheet)
        assert draft["replaces"] is None
        before = admin.get("/api/admin/schedules").json()
        assert [item["version_id"] for item in before] == [draft["version_id"]]
        assert all(item["version_id"] != placeholder for item in before)
        pilot.index.embedder.embed_documents.side_effect = ReadTimeout("Embedding provider took too long")
        published = admin.post(f"/api/admin/schedules/{draft['version_id']}/publish", headers=CSRF)
        assert published.status_code == 200, published.text
        source = published.json()["document_id"]
        assert any(doc["metadata"]["document_id"] == source for doc in pilot.index.bm25.documents)
        pilot.index.collection.upsert.assert_not_called()
        assert student.get(f"/api/student/schedules/{source}").json()["rows"][0]["room_number"] == "GCC-208"


def test_admin_student_credentials_reset_and_quota_enforcement(pilot):
    from src.preprocessing.gateway import check_daily_quota

    pilot.db.insert_student("N1", "New", "n@example.edu", "CSE", 1, section="A")
    with TestClient(app) as admin, TestClient(app) as student:
        sign_in(admin, "pilot-admin")
        sign_in(student, "A1")
        url = "/api/admin/student-access"
        assert student.get(url).status_code == 403
        assert student.post(f"{url}/issue", json={}, headers=CSRF).status_code == 403
        assert admin.post(f"{url}/issue", json={}).status_code == 403
        assert admin.get(url).json()["missing_logins"] == 1
        assert "password" not in admin.get(url).text
        response = admin.post(f"{url}/issue", json={}, headers=CSRF)
        assert response.status_code == 200
        credentials = response.json()["credentials"]
        assert len(credentials) == 1 and credentials[0]["username"] == "N1"
        assert response.headers["cache-control"] == "no-store"
        assert admin.post(f"{url}/issue", json={}, headers=CSRF).json()["credentials"] == []
        assert admin.post(f"{url}/pilot-admin/reset-password", headers=CSRF).status_code == 404
        reset = admin.post(f"{url}/A1/reset-password", headers=CSRF)
        assert reset.status_code == 200
        password = reset.json()["credentials"][0]["password"]
        assert student.get("/api/auth/me").status_code == 401
        assert student.post("/api/auth/login", json={"username": "A1", "password": password}, headers=CSRF).status_code == 200
        quota_url = f"{url}/A1/quota"
        body = {"day": "2026-11-18", "used": 0, "limit_override": 1}
        assert student.put(quota_url, json=body, headers=CSRF).status_code == 403
        assert admin.put(quota_url, json=body, headers=CSRF).status_code == 200
        assert student.get("/api/daily-quota").json()["max_quota"] == 1
        assert check_daily_quota(pilot.db, "A1", "2026-11-18", max_quota=2).allowed
        assert not check_daily_quota(pilot.db, "A1", "2026-11-18", max_quota=2).allowed
        assert admin.put(quota_url, json={**body, "used": 0, "limit_override": 0}, headers=CSRF).status_code == 200
        assert not check_daily_quota(pilot.db, "A1", "2026-11-18", max_quota=2).allowed
        assert admin.put(quota_url, json={**body, "limit_override": None}, headers=CSRF).status_code == 200
        assert student.get("/api/daily-quota").json()["max_quota"] == 2
        assert pilot.db.get_quota_limit("A1", "2026-11-19", 2) == 2
        assert admin.post(f"{url}/A1/revoke-sessions", headers=CSRF).status_code == 204
        assert student.get("/api/auth/me").status_code == 401
        assert admin.get("/api/admin/operations").json()["counts"]["student_logins"] == 4
        with pilot.db.get_connection() as conn:
            events = conn.execute("SELECT details_json FROM pilot_audit").fetchall()
        assert all(password not in row[0] for row in events)
