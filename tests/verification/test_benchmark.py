"""Check all case rules, exact matching, and safe reporting without provider calls."""

import asyncio
from pathlib import Path

from src.evaluate import GoldenBenchmarkEvaluator, answer_sources, load_cases, matches


def test_all_cases_have_assertions_or_explain_fixture_gap():
    cases = [case for split in load_cases().values() for case in split]
    assert len(cases) == 50
    assert all(case.get("need") or case.get("gap") for case in cases)
    assert matches("{2026-11-22}", "22 November 2026")
    assert matches("{2026-11-22}", "November 22nd, 2026")
    assert not matches("{2026-11-22}", "November 12, 2026")
    assert matches("{14:00}.*?{17:00}", "2:00 p.m. to 5:00 PM")
    assert not matches("{14:00}.*?{17:00}", "2:00 AM to 5:00 AM")
    assert not matches("{09:30}", "9:30 PM")
    assert not matches("{14:00}", "14:00 PM")


def test_source_assertion_requires_structured_document_or_tabular_footer():
    known = {"DOC_ABCDEF01"}
    assert answer_sources("DOC_ABCDEF01", [{"title": "DOC_ABCDEF01"}], {}, known) == []
    assert answer_sources("", [{"doc_id": "DOC_ABCDEF02"}], {}, known) == []
    assert answer_sources("", [{"doc_id": "DOC_ABCDEF01"}], {}, known) == ["DOC_ABCDEF01"]
    trace = {"retrieval_tool_called": "query_college_table", "tool_args": {"table_name": "faculty_directory"}}
    assert answer_sources("Faculty Directory (Campus DB)", [], trace, known) == []
    assert answer_sources(
        "Room 111.\n\n**Official Sources:**\n- Faculty Directory (Campus DB)", [], trace, known,
    ) == ["sqlite/faculty_directory"]
    notice = "notice_01_corrigendum_cs501_rescheduled.txt"
    assert GoldenBenchmarkEvaluator._document_id(notice, {"NOTICE_SAMPLE_01": "Rescheduled exam"}) == "NOTICE_SAMPLE_01"
    assert GoldenBenchmarkEvaluator._document_id(notice, {"NOTICE_SAMPLE_02": "Rescheduled exam"}) is None


def test_full_suite_attempts_cases_reports_failures_and_omits_provider_data(tmp_path):
    from src.orchestration.contracts import EduRAGResponse, ExecutionTrace, PerformanceMetrics
    from src.storage.db import DatabaseManager

    secret = "edu_pw_NEVERRECORDTHISFIXTURESECRET"
    db = DatabaseManager(tmp_path / "benchmark.db")
    db.register_document(
        "DOC_AAAABBBB", "notice_01_corrigendum_cs501_rescheduled.txt",
        "notices", "fixture-hash-1",
    )
    db.register_document(
        "DOC_CCCCDDDD", "notes_os_paging_vs_segmentation.txt",
        "lecture_notes", "fixture-hash-2",
    )

    class OfflinePipeline:
        def __init__(self):
            self.db = db
            self.requests = []

        async def process_query(self, req):
            self.requests.append(req)
            query = req.user_message.lower()
            if query == "curfew timing":
                raise TimeoutError(secret)
            if query == "what is the final exam date for cs501?":
                answer = "The revised CS501 examination is on 22 November 2026, 2:00 PM to 5:00 PM."
                citations = [{"doc_id": "DOC_AAAABBBB", "drive_url": f"https://example.invalid/?secret={secret}"}]
            elif "pagin vs" in query:
                answer = "Paging uses fixed-size pages. Segmentation divides memory into variable-length segments."
                citations = [{"doc_id": "DOC_AAAABBBB"}]
            else:
                answer, citations = f"Campus exam room revised policy {secret}", []
            return EduRAGResponse(
                answer_markdown=answer, citations=citations, session_id=req.session_id,
                trace=ExecutionTrace(session_id=req.session_id, raw_query=secret),
                metrics=PerformanceMetrics(),
            )

    pipeline = OfflinePipeline()
    evaluator = GoldenBenchmarkEvaluator(pipeline=pipeline, report_dir=tmp_path)
    summary = asyncio.run(evaluator.evaluate_suite())
    by_id = {result.question_id: result for result in summary.results}
    assert len(pipeline.requests) == summary.total_questions == len(by_id) == 50
    first_turn = next(req for req in pipeline.requests if req.user_message.startswith("Who is teaching Database"))
    second_turn = next(req for req in pipeline.requests if req.user_message.startswith("Where is his cabin"))
    assert first_turn.server_owned and second_turn.server_owned
    assert first_turn.session_id == second_turn.session_id
    assert by_id["Q21"].passed
    assert by_id["Q21"].actual_sources == ["DOC_AAAABBBB"]
    assert by_id["Q12"].matched_facts and not by_id["Q12"].passed
    assert by_id["Q12"].verdict == "source ID mismatch"
    assert by_id["Q06"].fixture_gap
    assert "TimeoutError" in by_id["Q06"].verdict
    assert not by_id["Q05"].passed
    assert by_id["Q06"].latency_ms > 0
    report = Path(summary.report_file_path).read_text(encoding="utf-8")
    assert secret not in report
    assert "Attempted 50/50" in report

