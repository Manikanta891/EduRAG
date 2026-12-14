"""Run the 50-case EduRAG benchmark against an isolated copy of the sample corpus."""

from __future__ import annotations

import argparse
import asyncio
import calendar
import json
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from src.orchestration.pipeline import EduRAGPipeline

ROOT = Path(__file__).resolve().parents[1]
DATASET = ROOT / "docs" / "golden_dataset_50.md"
EXPECTATIONS = ROOT / "tests" / "verification" / "benchmark_expectations.json"
SPLITS = (
    "Incomplete & Vague Queries",
    "Typos & Misspellings",
    "Corrigendums & Conflicting Data",
    "Multi-Turn Pronoun Chains",
    "Negative & Malpractice Traps",
)
SOURCE_HEADER = re.compile(r"(?im)^\s*(?:\*\*)?Official Sources:(?:\*\*)?\s*$")
SAFE_SOURCE_ID = re.compile(r"(?:DOC_[0-9A-Fa-f]{8}|(?:SCHEDULE|NOTICE)_[0-9A-Fa-f-]{8,36}|NOTICE_SAMPLE_\d{2})")
SAMPLE_NOTICE = re.compile(r"notice_(\d{2})_[\w.-]+\.txt", re.IGNORECASE)
SQL_SOURCES = {"exam_schedules", "seating_arrangements", "class_routines", "faculty_directory", "resource_links"}
ERROR_NAMES = {
    "GatewayUnavailableError", "GenerationUnavailableError", "TimeoutError",
    "ValueError", "RuntimeError", "PermissionError", "OperationalError",
    "ConnectionError", "ReadTimeout", "APIConnectionError", "RateLimitError",
}


@dataclass
class QuestionEvalResult:
    question_id: str
    split_name: str
    passed: bool
    verdict: str
    latency_ms: float
    llm_calls: int
    tool_calls: int
    expected_sources: list[str] = field(default_factory=list)
    actual_sources: list[str] = field(default_factory=list)
    matched_facts: list[str] = field(default_factory=list)
    source_match: bool | None = None
    fixture_gap: bool = False
    pipeline_completed: bool = False
    query: str = ""
    challenge: str = ""
    expected_behavior: str = ""
    ground_truth_source: str = ""
    tier: str = ""

    @property
    def actual_answer_snippet(self):
        return self.verdict

    @property
    def trace(self):
        return {"source_ids": self.actual_sources, "pipeline_completed": self.pipeline_completed}


@dataclass
class BenchmarkSummary:
    total_questions: int
    results: list[QuestionEvalResult] = field(default_factory=list)
    report_file_path: str | None = None

    @property
    def passed_count(self):
        return sum(result.passed for result in self.results)

    @staticmethod
    def _percent(numerator, denominator):
        return round(100 * numerator / max(1, denominator), 1)

    @property
    def overall_accuracy_pct(self):
        return self._percent(self.passed_count, self.total_questions)

    @property
    def hit_rate_at_k_pct(self):
        checks = [item for item in self.results if item.expected_sources and not item.fixture_gap]
        return self._percent(sum(item.source_match is True for item in checks), len(checks))

    def _split_accuracy(self, number):
        checks = [item for item in self.results if item.split_name.startswith(f"SET {number}:")]
        return self._percent(sum(item.passed for item in checks), len(checks))

    @property
    def corrigendum_override_pct(self):
        return self._split_accuracy(3)

    @property
    def refusal_precision_pct(self):
        return self._split_accuracy(5)

    @property
    def avg_latency_ms(self):
        return sum(item.latency_ms for item in self.results) / max(1, len(self.results))

    @property
    def sla_compliance_pct(self):
        return self._percent(
            sum(item.pipeline_completed and item.latency_ms <= 2500 for item in self.results),
            len(self.results),
        )

    @property
    def split_summaries(self):
        summary = {}
        for split in dict.fromkeys(item.split_name for item in self.results):
            checks = [item for item in self.results if item.split_name == split]
            passed = sum(item.passed for item in checks)
            summary[split] = {
                "total": len(checks), "passed": passed,
                "accuracy_pct": self._percent(passed, len(checks)),
                "avg_latency_ms": round(sum(item.latency_ms for item in checks) / len(checks), 1),
            }
        return summary


def date_pattern(value):
    day = f"0?{value.day}" if value.day < 10 else str(value.day)
    month = calendar.month_name[value.month]
    short_month = calendar.month_abbr[value.month]
    month_pattern = f"(?:{month}|{short_month}\\.?)"
    separator = r"[\s/-]+"
    return (
        rf"(?<!\d)(?:{value.isoformat()}|"
        rf"{day}(?:st|nd|rd|th)?{separator}{month_pattern}[,\s-]+{value.year}|"
        rf"{month_pattern}{separator}{day}(?:st|nd|rd|th)?[,\s-]+{value.year})(?!\d)"
    )


def time_pattern(value):
    hour, minute = map(int, value.split(":"))
    hour_12 = hour % 12 or 12
    meridiem = r"p\.?\s*m\.?" if hour >= 12 else r"a\.?\s*m\.?"
    local_hour = f"0?{hour_12}" if hour_12 < 10 else str(hour_12)
    military_hour = f"0?{hour}" if hour < 10 else str(hour)
    return (
        rf"(?<![\d:])(?:{military_hour}:{minute:02d}(?!\s*[ap]\.?\s*m)|"
        rf"{local_hour}:{minute:02d}\s*{meridiem})(?!\d)"
    )


def matches(fact, text):
    pattern = re.sub(r"\{(\d{4}-\d{2}-\d{2})\}", lambda match: date_pattern(date.fromisoformat(match[1])), fact)
    pattern = re.sub(r"\{(\d{2}:\d{2})\}", lambda match: time_pattern(match[1]), pattern)
    return re.search(pattern, text, re.IGNORECASE | re.DOTALL) is not None


def load_cases(dataset_path=DATASET):
    dataset = Path(dataset_path).read_text(encoding="utf-8")
    blocks = re.findall(r"\x60\x60\x60json\s*(.*?)\s*\x60\x60\x60", dataset, re.DOTALL)
    rules = json.loads(EXPECTATIONS.read_text(encoding="utf-8"))
    grouped = {f"SET {idx}: {name}": json.loads(block) for idx, (name, block) in enumerate(zip(SPLITS, blocks), 1)}
    ids = [case["id"] for cases in grouped.values() for case in cases]
    if len(blocks) != 5 or len(ids) != 50 or len(set(ids)) != 50 or set(ids) != set(rules):
        raise ValueError("The golden dataset must have five splits and 50 unique cases with scoring rules.")
    for cases in grouped.values():
        for case in cases:
            rule = rules[case["id"]]
            if not rule.get("need") and not rule.get("gap"):
                raise ValueError(f"Missing assertions for {case['id']}")
            for fact in [*rule.get("need", []), *rule.get("reject", [])]:
                matches(fact, "")
            case.update(rule)
    return grouped


def safe_error(value):
    return value if isinstance(value, str) and value in ERROR_NAMES else "unclassified failure"


def answer_sources(answer, citations, trace, known_catalog_ids):
    actual = {
        candidate for citation in citations if isinstance(citation, dict)
        for candidate in [citation.get("doc_id") or citation.get("document_id") or citation.get("id")]
        if isinstance(candidate, str) and SAFE_SOURCE_ID.fullmatch(candidate) and candidate in known_catalog_ids
    }
    tool = trace.get("tool_args") or {}
    table = tool.get("table_name")
    footer = SOURCE_HEADER.split(answer, maxsplit=1)
    if table in SQL_SOURCES and trace.get("retrieval_tool_called") == "query_college_table" and len(footer) == 2:
        label = table.replace("_", " ")
        if re.search(rf"(?im)^\s*-\s+{label}\s+\(Campus DB\)\s*$", footer[1]):
            actual.add("sqlite/" + table)
    return sorted(actual)


class GoldenBenchmarkEvaluator:
    """Measure wall time and grade trusted response fields against the case manifest."""

    def __init__(self, pipeline: EduRAGPipeline | None = None, dataset_path=DATASET, report_dir="reports"):
        if pipeline is None:
            from src.config.settings import get_settings
            from src.ingestion.bm25_indexer import BM25Indexer
            from src.ingestion.embedder import GeminiEmbedder
            from src.orchestration.pipeline import EduRAGPipeline
            from src.retrieval.hybrid_search import HybridSearchEngine
            from src.storage.db import DatabaseManager

            settings = get_settings()
            db = DatabaseManager(settings.resolved_sqlite_db_path)
            pipeline = EduRAGPipeline(
                db_manager=db,
                hybrid_search_engine=HybridSearchEngine(
                    db_manager=db, bm25_indexer=BM25Indexer(settings.resolved_bm25_index_path),
                    embedder=GeminiEmbedder(cache_db_path=str(settings.resolved_embedding_cache_db_path)),
                ),
                retrieval_timeout_seconds=settings.retrieval_timeout_seconds,
                total_pipeline_timeout_seconds=settings.total_pipeline_timeout_seconds,
            )
        self.pipeline = pipeline
        self.db = pipeline.db
        self.dataset_path = dataset_path
        self.report_dir = Path(report_dir)

    def load_dataset(self):
        return load_cases(self.dataset_path)

    def _catalog(self):
        with self.db.get_connection() as connection:
            entries = connection.execute("SELECT document_id, filename FROM document_catalog").fetchall()
        return {
            row["document_id"]: row["filename"] for row in entries
            if SAFE_SOURCE_ID.fullmatch(row["document_id"])
        }

    def _expected_source(self, case, catalog):
        source = case["ground_truth_source"]
        if source.endswith(".txt"):
            return self._document_id(source, catalog) or f"unindexed/{source}"
        table = source.partition(" ")[0]
        return "sqlite/" + table if table in SQL_SOURCES else None

    @staticmethod
    def _document_id(filename, catalog):
        notice = SAMPLE_NOTICE.fullmatch(filename)
        if notice and f"NOTICE_SAMPLE_{notice[1]}" in catalog:
            return f"NOTICE_SAMPLE_{notice[1]}"
        return next((source_id for source_id, title in catalog.items() if title == filename), None)

    async def _logged_gap(self, session_id):
        deadline = time.monotonic() + 1
        while time.monotonic() < deadline:
            with self.db.get_connection() as connection:
                row = connection.execute(
                    "SELECT 1 FROM unanswered_queries_log WHERE session_id=? AND failure_reason='INSUFFICIENT_DATA'",
                    (session_id,),
                ).fetchone()
            if row:
                return True
            await asyncio.sleep(0.025)
        return False

    async def evaluate_suite(self, split_filter=None, limit_per_split=None, on_progress=None, *, before_case=None):
        from src.orchestration.contracts import ChatRequest, StudentContext
        from src.orchestration.pilot_records import campus_date

        dataset = self.load_dataset()
        if split_filter:
            dataset = {
                name: cases for name, cases in dataset.items()
                if (name.startswith(f"SET {split_filter}:") if split_filter.isdecimal()
                    else split_filter.casefold() in name.casefold())
            }
            if not dataset:
                raise ValueError("Unknown benchmark split")
        if limit_per_split is not None and limit_per_split < 1:
            raise ValueError("Limit must be positive")
        summary = BenchmarkSummary(sum(len(cases[:limit_per_split]) for cases in dataset.values()))
        catalog = self._catalog()
        catalog_ids = set(catalog)
        quota_date = campus_date().isoformat()
        sessions = {}
        for split, cases in dataset.items():
            for case in cases[:limit_per_split]:
                if before_case is not None:
                    await before_case()
                case_id = case["id"]
                chain = case_id.split("_")[0]
                department = case.get("persona", "ECE" if chain == "Q35" else "CSE")
                student_id = "24EC001" if department == "ECE" else "24CS001"
                persona = StudentContext(student_id=student_id, department=department, semester=5, section="A")
                request = ChatRequest(
                    user_message=case["query"], student=persona, quota_date=quota_date, server_owned=True,
                )
                if case_id.endswith("_Turn2") and chain in sessions:
                    request.session_id = sessions[chain]
                result = QuestionEvalResult(
                    case_id, split, False, "", 0, 0, 0, query=case["query"],
                    challenge=case.get("challenge", ""), expected_behavior=case["expected_behavior"],
                    ground_truth_source=case["ground_truth_source"],
                )
                expected = self._expected_source(case, catalog)
                if expected:
                    result.expected_sources.append(expected)
                result.fixture_gap = bool(case.get("gap"))
                started = time.perf_counter()
                answer = ""
                try:
                    self.db.reset_daily_quota(student_id, quota_date)
                    started = time.perf_counter()
                    response = await self.pipeline.process_query(request)
                    result.latency_ms = (time.perf_counter() - started) * 1000
                    answer = response.answer_markdown
                    trace = response.trace.to_dict()
                    result.llm_calls = response.metrics.llm_calls
                    result.tool_calls = response.metrics.tool_calls
                    result.tier = response.metrics.tier
                    result.actual_sources = answer_sources(answer, response.citations, trace, catalog_ids)
                    if trace.get("error_note"):
                        result.verdict = "Pipeline incomplete (" + safe_error(trace["error_note"]) + ")"
                    else:
                        result.pipeline_completed = True
                except Exception as error:
                    result.latency_ms = (time.perf_counter() - started) * 1000
                    result.verdict = "Pipeline raised " + safe_error(type(error).__name__)

                if result.pipeline_completed:
                    if case_id.endswith("_Turn1"):
                        sessions[chain] = request.session_id
                    body = SOURCE_HEADER.split(answer, maxsplit=1)[0]
                    if case_id == "Q07" and matches(r"\bwhich department\b", body):
                        result.expected_sources.clear()
                    disallowed = {self._document_id(name, catalog) for name in case.get("exclude_sources", [])}
                    result.source_match = (
                        all(source in result.actual_sources for source in result.expected_sources)
                        and not disallowed.intersection(result.actual_sources)
                    ) if result.expected_sources else None
                    result.matched_facts = [fact for fact in case.get("need", []) if matches(fact, body)]
                    missing = [fact for fact in case.get("need", []) if fact not in result.matched_facts]
                    rejected = [fact for fact in case.get("reject", []) if matches(fact, body)]
                    reasons = []
                    if missing:
                        reasons.append("missing facts: " + ", ".join(missing))
                    if rejected:
                        reasons.append("contradictory facts: " + ", ".join(rejected))
                    if result.source_match is False:
                        reasons.append("source ID mismatch" if expected in catalog_ids or expected.startswith("sqlite/") else "expected source is unindexed")
                    if case_id.endswith("_Turn2") and chain not in sessions:
                        reasons.append("previous turn did not complete")
                    if case.get("logged_gap") and not await self._logged_gap(request.session_id):
                        reasons.append("missing persisted INSUFFICIENT_DATA entry")
                    if not body.strip():
                        reasons.append("empty answer body")
                    result.verdict = " | ".join(reasons) or "Required facts and sources matched"
                    result.passed = not reasons and not result.fixture_gap

                if result.fixture_gap:
                    attempt = result.verdict if not result.pipeline_completed else "attempt completed"
                    result.verdict = f"Fixture gap ({attempt}): {case['gap']}"
                summary.results.append(result)
                if on_progress:
                    on_progress(len(summary.results), summary.total_questions, result)

        summary.report_file_path = str(self._write_markdown_report(summary))
        return summary

    def _write_markdown_report(self, summary):
        self.report_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        path = self.report_dir / f"eval_results_{stamp}.md"
        results = summary.results
        gradable = [item for item in results if not item.fixture_gap]
        source_checks = [item for item in gradable if item.source_match is not None or item.expected_sources]
        passed = summary.passed_count
        completed = sum(item.pipeline_completed for item in results)
        average = sum(item.latency_ms for item in results) / max(1, len(results))
        within_sla = sum(item.pipeline_completed and item.latency_ms <= 2500 for item in results)
        format_list = lambda values: ", ".join(values) or "—"
        lines = [
            "# EduRAG golden benchmark", "",
            f"- Attempted {len(results)}/{summary.total_questions}. Pipeline completed {completed}/{len(results)}.",
            f"- Passed {passed}/{len(results)} overall and {passed}/{len(gradable)} gradable cases.",
            f"- Fixture gaps {len(results) - len(gradable)}.",
            f"- Exact source match {sum(item.source_match is True for item in source_checks)}/{len(source_checks)} applicable cases.",
            f"- Mean attempted latency {average:.1f} ms. Completed within 2.5 s {within_sla}/{len(results)}.",
            "", "| Split | Passed | Attempted | Fixture gaps |", "|---|---:|---:|---:|",
        ]
        for split in dict.fromkeys(item.split_name for item in results):
            subset = [item for item in results if item.split_name == split]
            lines.append(f"| {split} | {sum(item.passed for item in subset)} | {len(subset)} | {sum(item.fixture_gap for item in subset)} |")
        lines += [
            "", "| ID | Result | Attempt ms | LLM/tool calls | Expected source IDs | Observed source IDs | Matched fact patterns | Verdict |",
            "|---|---|---:|---|---|---|---|---|",
        ]
        for item in results:
            status = "GAP" if item.fixture_gap else ("PASS" if item.passed else "FAIL")
            fields = (
                item.question_id, status, f"{item.latency_ms:.1f}", f"{item.llm_calls}/{item.tool_calls}",
                format_list(item.expected_sources), format_list(item.actual_sources),
                format_list(item.matched_facts), item.verdict,
            )
            lines.append("| " + " | ".join(value.replace("|", r"\|").replace("\n", " ") for value in fields) + " |")
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return path


async def main_async(args):
    # Provider exception messages and request metadata can include secrets.
    logging.disable(logging.CRITICAL)
    try:
        evaluator = GoldenBenchmarkEvaluator(dataset_path=args.dataset, report_dir=args.report_dir)
    except Exception as error:
        raise SystemExit("Could not initialize benchmark: " + safe_error(type(error).__name__)) from None

    def progress(current, total, item):
        status = "GAP" if item.fixture_gap else ("PASS" if item.passed else "FAIL")
        print(f"[{current:02d}/{total:02d}] {item.question_id} {status} ({item.latency_ms:.1f} ms)")

    summary = await evaluator.evaluate_suite(args.split, args.limit, progress)
    print(f"Passed {summary.passed_count}/{summary.total_questions}. Report: {summary.report_file_path}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", help="Filter by split number (1-5) or name")
    parser.add_argument("--limit", type=int, help="Limit questions per split")
    parser.add_argument("--dataset", type=Path, default=DATASET)
    parser.add_argument("--report-dir", type=Path, default=Path("reports"))
    parser.add_argument("--validate", action="store_true", help="Check all assertions without opening stores or providers")
    args = parser.parse_args()
    if args.validate:
        cases = load_cases(args.dataset)
        print(f"Validated {sum(map(len, cases.values()))} cases across {len(cases)} splits.")
        return
    asyncio.run(main_async(args))


if __name__ == "__main__":
    main()

