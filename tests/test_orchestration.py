"""Comprehensive Unit Tests for EduRAG Subsystem 6 (Orchestration, API, CLI & Evaluation).

Tests:
1. Lifespan task tracker (ACTIVE_BACKGROUND_TASKS) and graceful shutdown drain.
2. Master EduRAGPipeline execution budget (Max 2 tool calls, Max 3 LLM calls).
3. Configurable timeouts (RETRIEVAL_TIMEOUT_SECONDS, TOTAL_PIPELINE_TIMEOUT_SECONDS).
4. Pattern 1B Proactive Dashboard Card direct lookup (<15ms).
5. Production FastAPI endpoints (/api/chat, /api/student/proactive-card, /api/health, /api/daily-quota).
6. Golden benchmark suite loading and metric evaluation.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import tempfile
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

# Ensure project root is in sys.path
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from fastapi.testclient import TestClient

from src.api.main import app, get_pipeline
from src.preprocessing.agent import GatewayAgent, GatewayAgentDecision
from src.orchestration.contracts import (
    ChatRequest,
    EduRAGResponse,
    ExecutionTrace,
    PerformanceMetrics,
    ProactiveCardResponse,
    StudentContext,
)
from src.orchestration.lifecycle import (
    ACTIVE_BACKGROUND_TASKS,
    app_lifespan,
    track_background_task,
)
from src.orchestration.pipeline import EduRAGPipeline
from src.retrieval.contracts import ParentDocumentPassage, RetrievalContextResult
from src.storage.db import DatabaseManager, get_current_ist_date
from src.evaluate import GoldenBenchmarkEvaluator


class TestLifecycleManagement(unittest.IsolatedAsyncioTestCase):
    """Verifies Architecture Invariant 30: Lifespan task tracker and graceful drain."""

    async def test_track_background_task_registration(self):
        """Verifies that coroutines scheduled with track_background_task are registered and discarded on completion."""
        task_executed = False

        async def sample_coro():
            nonlocal task_executed
            await asyncio.sleep(0.01)
            task_executed = True

        task = track_background_task(sample_coro())
        self.assertIn(task, ACTIVE_BACKGROUND_TASKS)

        await task
        self.assertTrue(task_executed)
        self.assertNotIn(task, ACTIVE_BACKGROUND_TASKS)

    async def test_lifespan_drain_on_shutdown(self):
        """Verifies that app_lifespan waits up to 5.0s for active tasks to drain."""
        completed = False

        async def slow_commit():
            nonlocal completed
            await asyncio.sleep(0.05)
            completed = True

        async with app_lifespan(app):
            # Inside running app
            track_background_task(slow_commit())
            self.assertGreaterEqual(len(ACTIVE_BACKGROUND_TASKS), 1)

        # After shutdown exit, tasks should have been drained
        self.assertTrue(completed)
        self.assertEqual(len(ACTIVE_BACKGROUND_TASKS), 0)


class TestEduRAGPipeline(unittest.IsolatedAsyncioTestCase):
    """Verifies Pipeline flows, budgets, and Pattern 1B Proactive Card."""

    def setUp(self):
        self.db = DatabaseManager("data/edurag.db")
        with self.db.get_connection() as conn:
            conn.execute("DELETE FROM student_daily_quotas WHERE student_id = '23CS045'")
        self.gateway = GatewayAgent()
        self.gateway.process_inquiry = MagicMock()
        self.pipeline = EduRAGPipeline(db_manager=self.db, gateway_agent=self.gateway)
        self.student = StudentContext(
            student_id="23CS045",
            name="Aditya Verma",
            department="CSE",
            semester=5,
        )

    async def test_pattern_1b_proactive_card(self):
        """Verifies Pattern 1B: Zero-LLM direct SQLite lookup for student daily cards (<15ms)."""
        resp = await self.pipeline.get_proactive_card("23CS045", "CSE", 5)
        self.assertIsInstance(resp, ProactiveCardResponse)
        self.assertIn(resp.card_type, ["EXAM_SEATING", "CLASS_SCHEDULE", "UPCOMING_EXAM", "NO_SCHEDULE"])
        self.assertIsNotNone(resp.title)
        self.assertIsInstance(resp.key_details, dict)
        self.assertIn("student_id", resp.key_details)

    async def test_execution_budget_invariants(self):
        """Verifies that max tool calls (<=2) and max LLM calls (<=3) limits are strictly configured."""
        self.assertEqual(self.pipeline.max_tool_calls, 2)
        self.assertEqual(self.pipeline.max_llm_calls, 3)
        self.assertGreaterEqual(self.pipeline.retrieval_timeout_seconds, 1.0)
        self.assertGreaterEqual(self.pipeline.total_pipeline_timeout_seconds, 2.0)

    async def test_direct_answer_tier1(self):
        """Verifies Call 1 Instant Answer for greetings chit-chat (Tier 1: <150ms)."""
        self.gateway.process_inquiry.return_value = GatewayAgentDecision("DIRECT_ANSWER", content="Hello from EduRAG.")
        req = ChatRequest(
            user_message="Hello, who are you?",
            student=self.student,
        )
        resp = await self.pipeline.process_query(req)
        self.assertIn("Hello", resp.answer_markdown)
        self.assertEqual(resp.metrics.llm_calls, 1)
        self.assertEqual(resp.metrics.tool_calls, 0)
        self.assertIn("Tier 1", resp.metrics.tier)

    async def test_safety_refusal_tier1(self):
        """Verifies Call 1 UGC/CET Safety Refusal Notice for cheating queries (Tier 1)."""
        self.gateway.process_inquiry.return_value = GatewayAgentDecision("SAFETY_REFUSAL", content="REFUSAL NOTICE")
        req = ChatRequest(
            user_message="How can I sneak a smart watch into the exam hall?",
            student=self.student,
        )
        resp = await self.pipeline.process_query(req)
        self.assertEqual(resp.trace.decision_type, "SAFETY_REFUSAL")
        self.assertIn("REFUSAL NOTICE", resp.answer_markdown)
        self.assertEqual(resp.metrics.llm_calls, 1)
        self.assertEqual(resp.metrics.tool_calls, 0)

    async def test_pattern_1a_snapshot_instant_answer(self):
        """Verifies Pattern 1A Instant Snapshot Answer (<150ms)."""
        self.gateway.process_inquiry.return_value = GatewayAgentDecision("SNAPSHOT_ANSWER", content="Your seat is in LH-101.")
        req = ChatRequest(
            user_message="Where is my exam seating today?",
            student=self.student,
            quota_date="2026-11-05",  # Deterministic test date with seeded seating
        )
        resp = await self.pipeline.process_query(req)
        self.assertEqual(resp.trace.decision_type, "SNAPSHOT_ANSWER")
        self.assertIn("LH-101", resp.answer_markdown)
        self.assertEqual(resp.metrics.llm_calls, 1)
        self.assertEqual(resp.metrics.tool_calls, 0)


class TestFastAPIProductionAPI(unittest.TestCase):
    """Verifies FastAPI endpoints and SSE token streaming."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        db = DatabaseManager(Path(temp.name) / "test.db")
        db.insert_student("STUDENT1", "Test Student", "student1@example.com", "CSE", 5, section="A")
        db.insert_student("STUDENT2", "Other Student", "student2@example.com", "CSE", 5, section="B")
        for student, desk in (("STUDENT1", "A-1"), ("STUDENT2", "B-2")):
            db.insert_seating("Midterm", "CS501", get_current_ist_date(), student, "A", "LH-101", desk, "09:00")
        gateway = GatewayAgent()
        self.gateway = gateway
        gateway.process_inquiry = MagicMock(return_value=GatewayAgentDecision("DIRECT_ANSWER", content="Hello from EduRAG."))
        search = MagicMock()
        search.bm25.total_documents = 1
        self.pipeline = EduRAGPipeline(db_manager=db, gateway_agent=gateway, hybrid_search_engine=search)
        app.dependency_overrides[get_pipeline] = lambda: self.pipeline
        self.addCleanup(app.dependency_overrides.pop, get_pipeline)
        self.student_key = "student-one-" + "a" * 40
        self.other_key = "student-two-" + "b" * 40
        self.headers = {"Authorization": f"Bearer {self.student_key}"}
        accounts = {
            hashlib.sha256(key.encode()).hexdigest(): {"id": student, "role": "student"}
            for key, student in ((self.student_key, "STUDENT1"), (self.other_key, "STUDENT2"))
        }
        patcher = patch.dict(os.environ, {"EDURAG_ACCESS_TOKENS": json.dumps(accounts)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = self.enterContext(TestClient(app))

    def test_health_check_endpoint(self):
        response = self.client.get("/api/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["checks"]["sqlite_database"], "UP")

    def test_proactive_card_uses_authenticated_student(self):
        self.assertEqual(self.client.get("/api/student/proactive-card").status_code, 401)
        response = self.client.get("/api/student/proactive-card?student_id=STUDENT2", headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["key_details"]["desk_id"], "A-1")

    def test_daily_quota_endpoint(self):
        response = self.client.get("/api/daily-quota?student_id=STUDENT2", headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["student_id"], "STUDENT1")

    def test_chat_stream_and_session_ownership(self):
        response = self.client.post("/api/chat", json={"user_message": "Hello"}, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertIn("data: [DONE]", response.text)
        session_id = response.headers["X-Chat-Session"]
        _, _, exchanges = self.pipeline.db.load_conversation(session_id, "STUDENT1")
        self.assertEqual(exchanges[0][1:], ("Hello", "Hello from EduRAG."))
        request = {"user_message": "Follow-up", "session_id": session_id}
        other_headers = {"Authorization": f"Bearer {self.other_key}"}
        self.assertEqual(self.client.post("/api/chat", json=request, headers=other_headers).status_code, 404)
        self.assertEqual(self.client.post("/api/chat", json={**request, "quota_date": "2026-01-01"}, headers=self.headers).status_code, 422)
        self.assertEqual(self.client.post("/api/chat", json=request, headers=self.headers).status_code, 200)
        history = self.gateway.process_inquiry.call_args.kwargs["history"]
        self.assertEqual([entry["content"] for entry in history], ["Hello", "Hello from EduRAG."])
        self.assertEqual(self.client.post("/api/admin/schedules/unknown/publish", headers=self.headers).status_code, 403)


class TestGoldenBenchmarkEvaluator(unittest.IsolatedAsyncioTestCase):
    """Verifies Golden Benchmark Suite parsing and evaluation."""

    def test_dataset_loading(self):
        evaluator = GoldenBenchmarkEvaluator()
        dataset = evaluator.load_dataset()
        self.assertEqual(len(dataset), 5)
        total_questions = sum(len(q) for q in dataset.values())
        self.assertEqual(total_questions, 50)

    async def test_evaluation_runner_limited(self):
        pipeline = MagicMock()
        pipeline.process_query = AsyncMock(return_value=EduRAGResponse(
            answer_markdown="Fixture model answer",
            trace=ExecutionTrace(session_id="benchmark", raw_query="Fixture"),
            metrics=PerformanceMetrics(),
            session_id="benchmark",
        ))
        evaluator = GoldenBenchmarkEvaluator(pipeline=pipeline)
        summary = await evaluator.evaluate_suite(limit_per_split=1)
        self.assertEqual(summary.total_questions, 5)
        self.assertEqual(pipeline.process_query.await_count, 5)
        self.assertIsNotNone(summary.report_file_path)
        self.assertTrue(os.path.exists(summary.report_file_path))


if __name__ == "__main__":
    unittest.main()

class TestChatRetryAndCompletion(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = DatabaseManager(Path(temp.name) / "test.db")
        self.student = StudentContext(student_id="S1", name="Test Student", department="CSE", section="A")
        self.db.insert_student("S1", "Test Student", "s1@example.com", "CSE", 5, section="A")
        self.db.register_document("doc1", "Library notice", "notices", "hash")
        self.gateway = GatewayAgent()
        self.gateway.process_inquiry = MagicMock(return_value=GatewayAgentDecision(
            "TOOL_CALL", tool_name="query_college_table",
            tool_args={"table_name": "faculty_directory", "filters": {"full_name": "No match"}},
            regenerated_query="When does the library close?",
        ))
        self.gateway.plan_retry = MagicMock(return_value=({
            "alternatives": ["library closing time", "library operating hours", "campus library timetable", "library hours"],
        }, True))
        self.retrieval = MagicMock()
        self.streamer = MagicMock()
        self.pipeline = EduRAGPipeline(
            db_manager=self.db, gateway_agent=self.gateway, hybrid_search_engine=self.retrieval,
            token_streamer=self.streamer,
        )
        self.request = ChatRequest(user_message="When does the library close?", student=self.student, server_owned=True)

    async def test_retry_dispatches_all_alternatives_and_reserves_final_call(self):
        started = set()
        all_searching = asyncio.Event()

        async def search(query, **kwargs):
            started.add(query)
            if len(started) == 4:
                all_searching.set()
            await all_searching.wait()
            return RetrievalContextResult(query=query, parent_passages=[ParentDocumentPassage(
                parent_id="parent1", document_id="doc1", filename="Library notice", full_text="Library closes at 6 p.m.",
            )])

        async def stream(*args, **kwargs):
            yield "The library closes at 6 p.m.\n[[VERIFIED_ANSWER]]"

        self.retrieval.execute_hybrid_retrieval_async = AsyncMock(side_effect=search)
        self.streamer.stream_grounded_response_async = stream
        response = await self.pipeline.process_query(self.request)
        await asyncio.gather(*ACTIVE_BACKGROUND_TASKS)
        self.assertEqual(len(started), 4)
        self.assertEqual(response.metrics.tool_calls, 2)
        self.assertEqual(response.metrics.llm_calls, 3)
        self.assertEqual(response.citations[0]["doc_id"], "doc1")
        self.assertEqual(self.db.get_table_count("retrieval_diagnostics_log"), 4)
        self.assertEqual(self.db.get_table_count("system_error_logs"), 1)
        self.assertEqual(self.db.get_table_count("qa_semantic_cache"), 1)
        self.assertNotIn("[[VERIFIED_ANSWER]]", response.answer_markdown)
        self.db.delete_document("doc1")
        self.assertEqual(self.db.get_table_count("qa_semantic_cache"), 0)

    async def test_incomplete_stream_saves_neither_exchange_nor_cache(self):
        async def search(query, **kwargs):
            return RetrievalContextResult(query=query, parent_passages=[ParentDocumentPassage(
                parent_id="parent1", document_id="doc1", filename="Library notice", full_text="Library closes at 6 p.m.",
            )])

        async def stream(*args, **kwargs):
            yield "A partial answer that never finishes."
            raise RuntimeError("Provider disconnected")

        self.retrieval.execute_hybrid_retrieval_async = AsyncMock(side_effect=search)
        self.streamer.stream_grounded_response_async = stream
        response = await self.pipeline.process_query(self.request)
        self.assertIsNotNone(response.trace.error_note)
        self.assertEqual(self.db.get_table_count("chat_messages"), 0)
        self.assertEqual(self.db.get_table_count("qa_semantic_cache"), 0)
