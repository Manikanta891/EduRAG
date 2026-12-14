import json
from contextlib import closing
from unittest.mock import patch
from types import SimpleNamespace

import pytest

from src.generation.cache_manager import SemanticCacheManager
from src.ingestion.schedule_publishing import SchedulePublisher
from src.orchestration.conversation import load_context
from src.orchestration.contracts import ChatRequest, StudentContext
from src.retrieval.tabular_tool import execute_tabular_query
from src.storage.db import DatabaseManager
from src.storage.security import get_readonly_connection


@pytest.fixture
def db(tmp_path):
    db = DatabaseManager(tmp_path / "campus.db")
    db.insert_student("S1", "First", "s1@example.com", "CSE", 5, section="A")
    db.insert_student("S2", "Second", "s2@example.com", "CSE", 5, section="B")
    return db


def test_compacts_every_five_older_exchanges(db):
    request = ChatRequest(user_message="What next?", student=StudentContext(student_id="S1"))
    db.claim_chat_session(request.session_id, "S1")
    for i in range(9):
        db.save_chat_exchange(request.session_id, "S1", f"Question {i}", f"Reply {i}", [], {"exchange_id": str(i)})
    context = load_context(db, request)
    assert not context.summary
    assert len(context.exchanges) == 9
    db.save_chat_exchange(request.session_id, "S1", "Question 9", "Reply 9", [], {"exchange_id": "9"})
    context = load_context(db, request)
    assert "Question 0" in context.summary and "Reply 4" in context.summary
    assert [(question, answer) for _, question, answer in context.exchanges] == [
        (f"Question {i}", f"Reply {i}") for i in range(5, 10)
    ]
    assert not db.claim_chat_session(request.session_id, "S2")


def test_summarizes_early_without_splitting_exchanges(db):
    request = ChatRequest(user_message="Follow-up", student=StudentContext(student_id="S1"))
    db.claim_chat_session(request.session_id, "S1")
    for i in range(5):
        db.save_chat_exchange(request.session_id, "S1", f"Q{i}", str(i) * 4000, [], {"exchange_id": str(i)})
    context = load_context(db, request, [{"role": "system", "content": "x" * 16000}])
    assert 0 < len(context.exchanges) < 5
    assert context.summary
    assert context.exchanges[-1][1:] == ("Q4", "4" * 4000)


def test_sql_scope_precedes_fuzzy_search(db):
    db.insert_seating("Midterm", "CS501", "2026-11-18", "S1", "A", "Hall A", "A1", "09:00")
    db.insert_seating("Midterm", "CS501", "2026-11-18", "S2", "B", "Hall B", "B1", "09:00")
    profile = StudentContext(student_id="S1", department="CSE", section="A").to_profile_dict()
    with closing(get_readonly_connection(db.db_path)) as conn:
        args = {"table_name": "seating_arrangements"}
        assert execute_tabular_query(conn, args, student_scope=profile).data[0]["desk_id"] == "A1"
        args["filters"] = {"student_id": "S2"}
        assert execute_tabular_query(conn, args, student_scope=profile).row_count == 0


def test_review_publish_failure_and_restore(db):
    db.insert_class_routine("CSE", 5, "A", "Monday", "09:00-10:00", "CS501", "Room 1")
    publisher = SchedulePublisher(db)

    def rooms():
        return [row["room_number"] for row in db.get_class_routines("CSE", 5, section="A")]

    draft = publisher.prepare(
        b"day_of_week,period_slot,course_code,room_number\nMonday,09:00-10:00,CS501,Room 2\n",
        "routine.csv", "class_routines", "CSE", 5, "A", "ADMIN",
    )
    assert rooms() == ["Room 1"]
    with patch("src.ingestion.schedule_publishing.DocumentIngestionPipeline") as factory:
        indexer = factory.return_value
        indexer.ingest_document.side_effect = RuntimeError("Index unavailable")
        with pytest.raises(RuntimeError):
            publisher.publish(draft["version_id"], "ADMIN")
        assert rooms() == ["Room 1"]

        def stage(contents, filename, **kwargs):
            db.register_document(kwargs["stage_document_id"], filename, "class_routines", "hash",
                                 department="CSE", section="A", is_active=False)
            return SimpleNamespace(chroma_vectors_added=1, bm25_documents_indexed=1)

        indexer.ingest_document.side_effect = stage
        version = publisher.publish(draft["version_id"], "ADMIN")
        assert rooms() == ["Room 2"]
        assert db.get_document(version["document_id"])["is_active"]
        publisher.publish(draft["replaces"], "ADMIN", restore=True)
        assert rooms() == ["Room 1"]
        assert not db.get_document(version["document_id"])["is_active"]


def test_scoped_cache_is_invalidated_with_source(db):
    db.register_document("notice", "notice.txt", "notices", "hash")
    cache = SemanticCacheManager(db)
    scope = json.dumps(["student", "S1"])
    cache.set_cache_entry("Where is the exam?", "Room A", [{"doc_id": "notice"}], scope=scope)
    assert cache.check_cache("Where is the exam?", scope=scope).hit
    assert not cache.check_cache("Where is the exam?", scope=json.dumps(["student", "S2"])).hit
    db.delete_document("notice")
    assert not cache.check_cache("Where is the exam?", scope=scope).hit
    cache.set_cache_entry("Where is the exam?", "Room A", [{"doc_id": "notice"}], scope=scope)
    assert not cache.check_cache("Where is the exam?", scope=scope).hit

def test_seating_publication_uses_student_scoped_sql(db):
    day = "2026-11-18"
    db.insert_seating("Midterm", "CS501", day, "S1", "Main", "Hall 1", "A1", "09:00")
    db.insert_seating("Midterm", "CS501", day, "S2", "Main", "Hall 1", "B1", "09:00")
    publisher = SchedulePublisher(db)
    draft = publisher.prepare(
        b"course_code,exam_date,student_id,block_name,hall_room_number,desk_id,reporting_time\n"
        b"CS501,2026-11-18,S1,Main,Hall 2,A2,09:00\n"
        b"CS501,2026-11-18,S2,Main,Hall 2,B2,09:00\n",
        "seats.csv", "seating_arrangements", "CSE", 5, "Midterm", "ADMIN",
    )
    assert db.get_seating_by_student("S1", day)[0]["desk_id"] == "A1"
    version = publisher.publish(draft["version_id"], "ADMIN")
    assert version["document_id"] is None
    assert db.get_seating_by_student("S1", day)[0]["desk_id"] == "A2"
    publisher.publish(draft["replaces"], "ADMIN", restore=True)
    assert db.get_seating_by_student("S1", day)[0]["desk_id"] == "A1"


def test_notice_warmer_requires_a_source_quote(db):
    from src.ingestion.notice_publishing import NoticePublisher
    from unittest.mock import MagicMock

    doc_id = "NOTICE_TEST"
    db.register_document(doc_id, "notice.txt", "notices", "hash", department="CSE")
    with db.get_connection() as conn:
        conn.execute(
            "INSERT INTO document_parent_chunks (parent_id, document_id, full_text) VALUES (?, ?, ?)",
            ("notice-parent", doc_id, "The library closes at 6 p.m. on Saturdays."),
        )
    agent = MagicMock()
    completion = agent._init_groq_if_needed.return_value.chat.completions.create.return_value
    completion.choices = [SimpleNamespace(message=SimpleNamespace(content=json.dumps({
        "items": [
            {"question": "When does the library close on Saturday?", "answer": "The library closes at 6 p.m. on Saturdays."},
            {"question": "Where is the new library?", "answer": "The new library is in Hall 4."},
        ],
    })))]
    assert NoticePublisher(db, embedder=None, bm25=None).warm(doc_id, agent=agent) == 1
    cache = SemanticCacheManager(db)
    assert cache.check_cache("When does the library close on Saturday?", scope=json.dumps(["notice", "CSE", ""])).hit
    assert not cache.check_cache("When does the library close on Saturday?", scope=json.dumps(["notice", "ECE", ""])).hit
