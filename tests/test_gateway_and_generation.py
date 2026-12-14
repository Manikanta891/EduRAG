"""Unit and Integration Tests for EduRAG Subsystems 3 & 5 (Slice 4).

Validates:
1. Pattern 1A Daily Student Snapshot Pre-fetcher (1ms micro-query for seating & classes).
2. Atomic Daily Quota Verification (10 queries/day cap, O(1) UPSERT, 11th query rejected).
3. Upfront empty query rejection with zero LLM cost.
4. Call 1 Unified Gateway Agent:
   - Chit-chat / Greetings answered directly (~100ms, 1 call, 0 tools).
   - UGC / CET statutory safety violation refusal notice (~100ms, 1 call, 0 tools).
   - Instant daily snapshot answers (<150ms, 1 call, 0 tools).
   - Campus queries emitting tool calls with standalone regenerated queries.
5. Jinja2 Grounded Generation Prompts:
   - Untrusted user input wrapping in <untrusted_user_input>.
   - Grounded context wrapping in <verified_campus_context>.
   - Bottom-only Drive citations enforcement.
   - Tabular Markdown rendering.
6. Asynchronous and Synchronous Token Streaming:
   - AsyncIterator[str] token streaming with TTFT & Tokens/sec metrics.
   - Synchronous token streaming iterator for Streamlit UI.
7. Semantic Q&A Cache Manager (qa_semantic_cache):
   - Cosine Sim >= 0.95 cache hit (<150ms Tier 2 SLA).
   - Dynamic {student_name} persona replacement.
   - 3-Pronged Cache Invalidation:
     * Prong 1: Event-driven invalidation by document ID.
     * Prong 2: On-read TTL invalidation.
     * Prong 3: Nightly cleanup of expired rows.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List
from unittest.mock import MagicMock

# Ensure project root is on sys.path
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import pytest

from src.generation.cache_manager import (
    CACHE_COSINE_SIM_THRESHOLD,
    CacheHitResult,
    SemanticCacheManager,
    compute_cosine_similarity,
)
from src.generation.prompts import (
    extract_citations_from_markdown,
    format_bottom_citations,
    format_tabular_markdown,
    render_grounded_prompt,
)
from src.generation.streamer import StreamMetrics, TokenStreamer
from src.preprocessing.agent import (
    CET_MALPRACTICE_CODE,
    UGC_RAGGING_REGULATION,
    GatewayAgent,
    GatewayUnavailableError,
)
from src.preprocessing.gateway import (
    DEFAULT_MAX_DAILY_QUOTA,
    StudentDailySnapshot,
    check_daily_quota,
    prefetch_daily_snapshot,
    validate_and_gate_inquiry,
)
from src.storage.db import DatabaseManager


@pytest.fixture
def test_db(tmp_path: Path) -> DatabaseManager:
    """Creates a temporary isolated SQLite database with full schema and sample data."""
    db_file = str(tmp_path / "test_slice4.db")
    db = DatabaseManager(db_path=db_file)

    # Seed minimum test entities
    with db.get_connection() as conn:
        conn.execute(
            """
            INSERT INTO faculty_directory (faculty_id, full_name, department, designation, cabin_number, official_email)
            VALUES ('FAC_SHARMA', 'Dr. Rajesh Sharma', 'CSE', 'Professor & HOD', 'Cabin 302', 'sharma@college.edu')
            """
        )
        conn.execute(
            """
            INSERT INTO faculty_directory (faculty_id, full_name, department, designation, cabin_number, official_email)
            VALUES ('FAC_DESAI', 'Prof. Anita Desai', 'CSE', 'Assistant Professor', 'Cabin 104', 'desai@college.edu')
            """
        )
        conn.execute(
            """
            INSERT INTO students (student_id, full_name, email, department, current_semester, academic_year, section)
            VALUES ('23CS045', 'Manik Sharma', 'manik@college.edu', 'CSE', 5, '2026-2027', 'A')
            """
        )
        conn.execute(
            """
            INSERT INTO seating_arrangements (
                exam_name, course_code, exam_date, student_id, block_name, hall_room_number, desk_id, reporting_time
            ) VALUES (
                'Mid-Term Fall 2026', 'CS501', '2026-11-05', '23CS045', 'Block B', 'Room 302', 'Desk-302-15', '09:00 AM'
            )
            """
        )
        conn.execute(
            """
            INSERT INTO class_routines (
                department, semester, section, day_of_week, period_slot, course_code, room_number, faculty_id
            ) VALUES (
                'CSE', 5, 'A', 'Thursday', '09:00 AM - 10:00 AM', 'CS501', 'LH-101', 'FAC_SHARMA'
            )
            """
        )
        conn.execute(
            """
            INSERT INTO class_routines (
                department, semester, section, day_of_week, period_slot, course_code, room_number, faculty_id
            ) VALUES (
                'CSE', 5, 'A', 'Thursday', '10:00 AM - 11:00 AM', 'CS502', 'LH-102', 'FAC_DESAI'
            )
            """
        )

    return db


# =============================================================================
# 1. GATEWAY & PRE-FETCHER TESTS (Pattern 1A & Rate Limiting)
# =============================================================================

def test_daily_student_snapshot_prefetcher(test_db: DatabaseManager) -> None:
    """Verifies Pattern 1A pre-fetching of today's exam seating and class timetable routines."""
    t0 = time.perf_counter()
    snapshot = prefetch_daily_snapshot(
        test_db,
        student_id="23CS045",
        target_date="2026-11-05",
        day_of_week="Thursday",
    )
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    # 1ms micro-query check (allow generous <25ms in CI/testing)
    assert elapsed_ms < 50.0
    assert snapshot.student_id == "23CS045"
    assert snapshot.student_name == "Manik Sharma"
    assert snapshot.department == "CSE"
    assert snapshot.semester == 5
    assert len(snapshot.seating_records) == 1
    assert snapshot.seating_records[0]["hall_room_number"] == "Room 302"
    assert snapshot.seating_records[0]["desk_id"] == "Desk-302-15"
    assert len(snapshot.class_records) == 2

    # Verify XML block structure
    assert "<student_daily_snapshot>" in snapshot.snapshot_xml
    assert "</student_daily_snapshot>" in snapshot.snapshot_xml
    assert "Room 302" in snapshot.snapshot_xml
    assert "Desk-302-15" in snapshot.snapshot_xml
    assert "Dr. Rajesh Sharma" in snapshot.snapshot_xml


def test_snapshot_separates_exam_timetable_from_private_seating(test_db: DatabaseManager):
    test_db.insert_student("OTHER", "Other Student", "other@example.com", "CSE", 5, section="B")
    test_db.insert_seating("Midterm", "CS502", "2026-11-06", "OTHER", "Main", "Exam Hall", "PRIVATE-DESK", "09:00")
    test_db.insert_class_routine("CSE", 5, "B", "Friday", "09:00", "CS599", "Other section room")
    test_db.insert_exam_schedule("Midterm", "CSE", 5, "CS502", "Networks", "2026-11-06", "10:00 AM")
    test_db.insert_exam_schedule("Midterm", "CSE", 5, "CS503", "Systems", "2026-11-09", "02:00 PM")
    test_db.insert_exam_schedule("Midterm", "ECE", 5, "EC999", "Other department", "2026-11-06", "03:00 PM")
    test_db.insert_exam_schedule("Midterm", "CSE", 5, "CS999", "Past exam", "2026-10-30", "03:00 PM")

    snapshot = prefetch_daily_snapshot(test_db, "23CS045", target_date="2026-11-06")
    assert snapshot.section == "A"
    assert [exam["course_code"] for exam in snapshot.exam_records] == ["CS502", "CS503"]
    assert "No personal seating assignment found for today" in snapshot.snapshot_xml
    assert "Exam time: 10:00 AM" in snapshot.snapshot_xml
    assert "PRIVATE-DESK" not in snapshot.snapshot_xml
    assert "Other section room" not in snapshot.snapshot_xml


def test_atomic_daily_quota_limiter(test_db: DatabaseManager) -> None:
    """Enforces atomic O(1) query limit of exactly 10 inquiries per student per day."""
    student_id = "23CS045"
    target_date = "2026-11-05"

    # Inquiries 1 through 10 must succeed
    for i in range(1, DEFAULT_MAX_DAILY_QUOTA + 1):
        res = check_daily_quota(test_db, student_id, quota_date=target_date)
        assert res.allowed is True
        assert res.current_count == i
        assert res.remaining == DEFAULT_MAX_DAILY_QUOTA - i

    # 11th inquiry must be rejected with polite institutional quota notice
    res_11 = check_daily_quota(test_db, student_id, quota_date=target_date)
    assert res_11.allowed is False
    assert res_11.current_count == 11
    assert res_11.remaining == 0
    assert "Daily query quota exceeded" in res_11.message


def test_empty_query_upfront_rejection(test_db: DatabaseManager) -> None:
    """Verifies that whitespace or empty inquiries are rejected upfront with zero LLM cost."""
    allowed, err, snap, q_res = validate_and_gate_inquiry(test_db, "23CS045", "   ")
    assert allowed is False
    assert "cannot be empty" in err
    assert snap is None


# =============================================================================
# 2. CALL 1 UNIFIED GATEWAY AGENT TESTS
# =============================================================================

def provider_call(name, args):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(
        content=None, tool_calls=[SimpleNamespace(function=SimpleNamespace(
            name=name, arguments=json.dumps(args),
        ))],
    ))])


def gateway_with(*replies):
    client = MagicMock()
    client.chat.completions.create.side_effect = replies
    return GatewayAgent(groq_client=client), client.chat.completions.create


def test_gateway_agent_accepts_model_direct_decisions():
    greeting = {"decision_type": "DIRECT_ANSWER", "answer": "Hello, I am EduRAG. Ask me about your classes."}
    refusal = {"decision_type": "SAFETY_REFUSAL", "answer": f"I cannot assist. See {CET_MALPRACTICE_CODE}."}
    agent, create = gateway_with(provider_call("respond_directly", greeting), provider_call("respond_directly", refusal))

    response = agent.process_inquiry({}, "Good morning")
    assert response.decision_type == "DIRECT_ANSWER"
    assert response.content == greeting["answer"]
    assert response.tool_name is None
    assert response.llm_calls_used == 1

    response = agent.process_inquiry({}, "Can you get me a leaked exam paper?")
    assert response.decision_type == "SAFETY_REFUSAL"
    assert response.content == refusal["answer"]
    assert UGC_RAGGING_REGULATION in create.call_args.kwargs["messages"][0]["content"]


def test_gateway_outage_has_no_simulated_reply(monkeypatch):
    agent = GatewayAgent()
    monkeypatch.setattr(agent, "_init_groq_if_needed", lambda: None)
    with pytest.raises(GatewayUnavailableError):
        agent.process_inquiry({}, "Hello")

    agent, create = gateway_with(ConnectionError("Service offline"))
    with pytest.raises(GatewayUnavailableError):
        agent.process_inquiry({}, "Hello")
    create.assert_called_once()


def test_gateway_agent_instant_snapshot_answer(test_db: DatabaseManager):
    snapshot = prefetch_daily_snapshot(test_db, "23CS045", target_date="2026-11-05", day_of_week="Thursday")
    answer = {"decision_type": "SNAPSHOT_ANSWER", "answer": "Your assigned seat is Desk-302-15 in Room 302."}
    agent, create = gateway_with(provider_call("respond_directly", answer))

    response = agent.process_inquiry({}, "Where is my seat today?", snapshot=snapshot)
    assert response.decision_type == "SNAPSHOT_ANSWER"
    assert response.content == answer["answer"]
    assert snapshot.snapshot_xml in create.call_args.kwargs["messages"][0]["content"]


def test_gateway_agent_forwards_history_and_regenerated_tool_query():
    resolved = "What is Dr. Rajesh Sharma's official email and cabin?"
    agent, create = gateway_with(provider_call("query_college_table", {
        "table_name": "faculty_directory", "query": resolved,
    }))
    history = [
        {"role": "user", "content": "Who is the Head of Computer Science?"},
        {"role": "assistant", "content": "Dr. Rajesh Sharma is the Head of the CSE Department."},
    ]

    response = agent.process_inquiry({}, "What is his official email and cabin?", history=history)
    assert response.decision_type == "TOOL_CALL"
    assert response.tool_name == "query_college_table"
    assert response.regenerated_query == resolved
    assert create.call_args.kwargs["messages"][1:3] == history


# =============================================================================
# 3. JINJA2 PROMPT TEMPLATE & CITATIONS TESTS
# =============================================================================

def test_grounded_prompt_rendering() -> None:
    """Jinja2 prompt wraps raw inputs in <untrusted_user_input> and context in <verified_campus_context>."""
    student_profile = {
        "full_name": "Manik Sharma",
        "student_id": "23CS045",
        "department": "CSE",
        "current_semester": 5,
    }
    retrieved_passages = [
        {
            "title": "Academic Regulations 2026",
            "effective_date": "2026-08-01",
            "is_corrigendum": False,
            "drive_view_url": "https://drive.google.com/file/d/doc1/view",
            "full_text": "Section 4.2: Minimum 75% attendance is strictly mandatory.",
        },
        {
            "title": "Corrigendum to CS501 Schedule",
            "effective_date": "2026-10-15",
            "is_corrigendum": True,
            "drive_view_url": "https://drive.google.com/file/d/corr1/view",
            "full_text": "CS501 exam is rescheduled to 22-October-2026.",
        },
    ]

    prompt = render_grounded_prompt(
        student_profile=student_profile,
        user_query="Can I write the exam with 72% attendance?",
        retrieved_passages=retrieved_passages,
    )

    # Invariants checks
    assert "<untrusted_user_input>" in prompt
    assert "Can I write the exam with 72% attendance?" in prompt
    assert "</untrusted_user_input>" in prompt

    assert "<verified_campus_context>" in prompt
    assert "Section 4.2: Minimum 75% attendance is strictly mandatory." in prompt
    assert "OFFICIAL CORRIGENDUM / AMENDMENT" in prompt
    assert "</verified_campus_context>" in prompt

    assert "Manik Sharma" in prompt
    assert "23CS045" in prompt
    assert "Official Sources:" in prompt


def test_bottom_only_citations_and_tabular_formatting() -> None:
    """Validates bottom-only citations formatter and Markdown table generator."""
    sources = [
        {"title": "Examination Ordinance", "drive_url": "https://drive.google.com/d/123", "effective_date": "2026-09-01"},
        {"title": "Academic Calendar", "drive_url": "https://drive.google.com/d/456", "effective_date": "2026-10-01"},
    ]
    footer = format_bottom_citations(sources)
    assert footer.startswith("\n---\n**Official Sources:**")
    assert "- [Examination Ordinance](https://drive.google.com/d/123) (2026-09-01)" in footer

    # Extraction test
    extracted = extract_citations_from_markdown(footer)
    assert len(extracted) == 2
    assert extracted[0]["title"] == "Examination Ordinance"

    # Tabular markdown formatting
    rows = [
        {"Faculty": "Dr. Sharma", "Room": "302", "Hours": "2-4 PM"},
        {"Faculty": "Prof. Rao", "Room": "104", "Hours": "10-12 AM"},
    ]
    md_table = format_tabular_markdown(rows)
    assert "| Faculty | Room | Hours |" in md_table
    assert "| Dr. Sharma | 302 | 2-4 PM |" in md_table


# =============================================================================
# 4. TOKEN STREAMING GENERATOR TESTS
# =============================================================================

def streamer_with_chunks():
    chunks = [
        SimpleNamespace(choices=[SimpleNamespace(
            finish_reason=reason, delta=SimpleNamespace(content=content),
        )])
        for content, reason in [("The exam ", None), ("starts at 10 a.m.", None), (None, "stop")]
    ]
    client = MagicMock()
    client.chat.completions.create.return_value = iter(chunks)
    return TokenStreamer(groq_client=client)


def test_async_token_streaming() -> None:
    """Tests AsyncIterator[str] grounded token streaming generator and metrics."""
    async def _run():
        streamer = streamer_with_chunks()
        metrics = StreamMetrics()

        tokens: List[str] = []
        messages = [
            {"role": "system", "content": "You are EduRAG."},
            {"role": "user", "content": "<untrusted_user_input>When is CS501 exam?</untrusted_user_input>"},
        ]

        async for token in streamer.stream_grounded_response_async(messages, metrics=metrics):
            tokens.append(token)

        assert "".join(tokens) == "The exam starts at 10 a.m."
        assert metrics.ttft_ms >= 0.0
        assert metrics.total_ms > 0.0
        assert metrics.token_count == len(tokens)
        assert metrics.tokens_per_sec > 0.0

    asyncio.run(_run())


def test_sync_token_streaming() -> None:
    """Tests synchronous token streaming iterator for Streamlit st.write_stream."""
    streamer = streamer_with_chunks()
    metrics = StreamMetrics()

    messages = [{"role": "user", "content": "Hello"}]
    tokens = list(streamer.stream_grounded_response_sync(messages, metrics=metrics))

    assert len(tokens) > 0
    assert metrics.token_count == len(tokens)
    assert metrics.total_ms > 0.0


# =============================================================================
# 5. SEMANTIC Q&A CACHE & 3-PRONGED INVALIDATION TESTS
# =============================================================================


def test_cache_upsert_normalizes_question_and_serializes_concurrent_saves(test_db):
    from concurrent.futures import ThreadPoolExecutor
    def save(_):
        return SemanticCacheManager(test_db).set_cache_entry(
            "  Library   Borrowing\nAllowance?  ", "Three books.", [], scope=None,
        )
    with ThreadPoolExecutor(max_workers=4) as workers:
        ids = list(workers.map(save, range(8)))
    assert len(set(ids)) == 1
    cache = SemanticCacheManager(test_db)
    assert cache.check_cache("library borrowing allowance?").hit
    assert cache.set_cache_entry("LIBRARY borrowing allowance?", "Updated verified answer.", [], scope=None) == ids[0]
    with test_db.get_connection() as conn:
        rows = conn.execute("SELECT * FROM qa_semantic_cache WHERE canonical_question='library borrowing allowance?'").fetchall()
    assert len(rows) == 1
    assert rows[0]["hit_count"] == 1
    assert rows[0]["answer_markdown"] == "Updated verified answer."


def test_semantic_cache_compares_rewritten_queries_and_rejects_other_meanings(test_db):
    vectors = {
        "library book loan policy": [1., 0.],
        "how many books can undergraduates borrow": [.999, .001],
        "where is the exam hall": [0., 1.],
    }
    embedder = SimpleNamespace(_configured=True, embed_query=lambda text: vectors[text])
    cache = SemanticCacheManager(test_db, embedder=embedder)
    cache.set_cache_entry("library book loan policy", "Three books for fourteen days.", [])
    result = cache.check_cache("how many books can undergraduates borrow")
    assert result.hit and result.similarity >= .95
    assert result.canonical_question == "library book loan policy"
    assert not cache.check_cache("where is the exam hall").hit


def test_cache_embedding_failure_does_not_switch_to_lexical_similarity(test_db):
    def unavailable(_):
        raise RuntimeError("Embedding provider unavailable")
    cache = SemanticCacheManager(test_db, embedder=SimpleNamespace(_configured=True, embed_query=unavailable))
    cache.set_cache_entry("library book loan policy", "Three books.", [])
    assert cache.check_cache("library book loan policy").hit
    assert not cache.check_cache("library book loan policy details").hit

def test_semantic_cache_hit_and_persona_templating(test_db: DatabaseManager) -> None:
    """Cosine Sim >= 0.95 produces instant cache hit (<150ms) with {student_name} substitution."""
    cache_mgr = SemanticCacheManager(test_db, sim_threshold=0.95)

    canonical_q = "what is the deadline for autumn semester fee payment?"
    answer_template = (
        "Dear {student_name}, the deadline for Autumn Semester 2026 fee payment "
        "without fine is October 30, 2026. A late fee of Rs. 100/day applies thereafter."
    )
    sources = [{"doc_id": "DOC-ACAD-FEE", "title": "Tuition Fee Circular 2026"}]

    cache_id = cache_mgr.set_cache_entry(
        canonical_question=canonical_q,
        answer_markdown=answer_template,
        sources=sources,
        ttl_hours=24,
    )
    assert cache_id is not None

    # Check exact match
    hit_res = cache_mgr.check_cache(
        "what is the deadline for autumn semester fee payment?",
        student_name="Manik Sharma",
    )
    assert hit_res.hit is True
    assert hit_res.similarity >= 0.95
    assert "Dear Manik Sharma" in hit_res.answer_markdown
    assert "{student_name}" not in hit_res.answer_markdown
    assert hit_res.latency_ms < 150.0

    # Intercept tool call
    intercepted = cache_mgr.intercept_tool_call(
        tool_name="search_campus_knowledge",
        tool_args={"query": "what is the deadline for autumn semester fee payment?"},
        student_name="Priya Patel",
    )
    assert intercepted is not None
    assert intercepted.hit is True
    assert "Dear Priya Patel" in intercepted.answer_markdown


def test_semantic_cache_miss_on_dissimilar_query(test_db: DatabaseManager) -> None:
    """Unrelated inquiries produce a cache miss, proceeding to hybrid retrieval."""
    cache_mgr = SemanticCacheManager(test_db, sim_threshold=0.95)

    hit_res = cache_mgr.check_cache("Where is the robotics research laboratory?")
    assert hit_res.hit is False


def test_3_pronged_cache_invalidation(test_db: DatabaseManager) -> None:
    """Validates Event-driven, On-Read TTL, and Nightly Cleanup cache invalidation."""
    cache_mgr = SemanticCacheManager(test_db)

    # 1. PRONG 1: Event-driven Invalidation by Document ID
    c1 = cache_mgr.set_cache_entry(
        canonical_question="what is the cs501 syllabus?",
        answer_markdown="Syllabus is relational algebra and sql.",
        sources=[{"doc_id": "DOC-SYLLABUS-OLD", "title": "Syllabus 2025"}],
        ttl_hours=24,
    )
    assert cache_mgr.check_cache("what is the cs501 syllabus?").hit is True

    # Purge old document
    purged_count = cache_mgr.invalidate_by_document("DOC-SYLLABUS-OLD")
    assert purged_count >= 1
    assert cache_mgr.check_cache("what is the cs501 syllabus?").hit is False

    # 2. PRONG 2: On-Read TTL Invalidation
    c2 = cache_mgr.set_cache_entry(
        canonical_question="temporary notice query",
        answer_markdown="Temporary answer",
        sources=[],
        ttl_hours=-1,  # Expired 1 hour ago
        cache_id="expired_on_read_01",
    )
    # Check that on-read detects expiration and purges it
    purged = cache_mgr.check_and_purge_expired_on_read("expired_on_read_01")
    assert purged is True

    # 3. PRONG 3: Nightly Cleanup
    # Manually insert an expired row
    past_time = (datetime.now(timezone.utc) - timedelta(hours=2)).strftime("%Y-%m-%d %H:%M:%S")
    with test_db.get_connection() as conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO qa_semantic_cache (
                cache_id, canonical_question, answer_markdown, sources_json, expires_at
            ) VALUES ('nightly_expired_99', 'expired query', 'ans', '[]', ?)
            """,
            (past_time,),
        )

    purged_nightly = cache_mgr.nightly_cleanup()
    assert purged_nightly >= 1


if __name__ == "__main__":
    import sys
    sys.exit(pytest.main([__file__, "-v"]))
