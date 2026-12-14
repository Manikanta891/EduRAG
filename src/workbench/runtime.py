"""End-to-end pipeline, evaluation, and task lifecycle diagnostics."""

import asyncio
from dataclasses import asdict

from src.config.settings import get_settings
from src.orchestration.contracts import PilotEvent
from src.workbench.queries import request_for
from src.workbench.workspace import Unavailable, await_result


async def drain_current_tasks():
    from src.orchestration.lifecycle import ACTIVE_BACKGROUND_TASKS
    loop = asyncio.get_running_loop()
    tasks = [task for task in tuple(ACTIVE_BACKGROUND_TASKS) if task.get_loop() is loop]
    results = await asyncio.gather(*tasks, return_exceptions=True)
    return {
        "completed": len(tasks),
        "errors": [type(item).__name__ for item in results if isinstance(item, BaseException)],
    }


def limits():
    settings = get_settings()
    return {
        "max_llm_calls": settings.max_llm_call_budget, "max_tool_calls": settings.max_tool_call_budget,
        "retrieval_timeout_seconds": settings.retrieval_timeout_seconds,
        "total_pipeline_timeout_seconds": settings.total_pipeline_timeout_seconds,
        "daily_student_quota": settings.daily_student_quota,
        "groq_model": settings.groq_model, "embedding_model": settings.gemini_embedding_model,
        "embedding_dimensions": settings.embedding_dimensions,
    }


def chat(workspace, trace, options, upload):
    request = request_for(workspace, options)
    trace.run(0, lambda: {"request": request.model_dump(), "limits": limits()})
    async def stream():
        if not get_settings().groq_api_key and request.user_message.strip():
            raise Unavailable("Configure Groq to run the complete query pipeline.")
        pipeline = workspace.pipeline()
        metrics, execution = {}, {}
        fragments, events = [], []
        async for item in pipeline.process_query_stream(request, _metrics_out=metrics, _trace_out=execution):
            if isinstance(item, PilotEvent):
                event = {"name": item.name, "data": item.data}
                events.append(event)
                trace.emit("pipeline_event", event)
            else:
                fragments.append(item)
                trace.emit("token", {"text": item})
        background = await drain_current_tasks()
        client = getattr(pipeline.token_streamer, "_async_client", None)
        if client is not None:
            await client.close()
        return {
            "answer": "".join(fragments), "events": events, "metrics": metrics.get("metrics"),
            "trace": execution.get("trace"), "session_id": request.session_id, "background_tasks": background,
        }
    response = trace.run(1, lambda: await_result(stream()))
    metrics, execution = response["metrics"], response["trace"]
    trace.run(2, lambda: {
        **response, "limits": limits(),
        "logs": workspace.db.get_table_rows("query_performance_logs", limit=20),
    })
    trace.check(2, "The pipeline completed without an error note", execution is not None and execution.error_note is None)
    trace.check(2, "Observed LLM calls respect the configured limit", metrics.llm_calls <= get_settings().max_llm_call_budget)
    trace.check(2, "Observed tool calls respect the configured limit", metrics.tool_calls <= get_settings().max_tool_call_budget)
    trace.check(2, "Tracked background tasks reported no errors", not response["background_tasks"]["errors"])


def telemetry(workspace, trace, options, upload):
    tables = [table for table in workspace.db.get_all_tables() if "log" in table or "audit" in table]
    counts = workspace.summary()["counts"]
    trace.run(0, lambda: {"tables": [{"table": table, "count": counts[table]} for table in tables]})
    table = options.get("table")
    if table not in tables:
        table = tables[0]
    trace.run(1, lambda: {"table": table, "rows": workspace.table_rows(table, limit=100)})
    trace.run(2, lambda: {"limits": limits(), "workspace": workspace.summary(),
                         "recorded_events": {table: workspace.table_rows(table, limit=20) for table in tables}})


def benchmark(workspace, trace, options, upload):
    from src.evaluate import GoldenBenchmarkEvaluator
    evaluator = GoldenBenchmarkEvaluator(workspace.pipeline(), report_dir=str(workspace.path / "benchmark"))
    dataset = evaluator.load_dataset()
    requested = {item.strip() for item in options.get("benchmark_ids", "Q01,Q11,Q41").split(",") if item.strip()}
    selected = {name: [case for case in cases if not requested or case["id"] in requested] for name, cases in dataset.items()}
    selected = {name: cases for name, cases in selected.items() if cases}
    if not selected:
        raise ValueError("Enter question IDs from the golden dataset, or leave the field empty to run every case.")
    # The evaluator uses server-owned identities; register its actual personas
    # in this isolated workspace before it claims their chat sessions.
    for identifier, department in (("24CS001", "CSE"), ("24EC001", "ECE")):
        if workspace.db.get_student(identifier) is None:
            workspace.db.insert_student(identifier, f"Benchmark · {department}",
                                        f"{identifier.lower()}@example.edu", department, 5, section="A")
    trace.run(0, lambda: {"dataset": dataset, "selected_ids": [case["id"] for cases in selected.values() for case in cases],
                         "corpus": "Current workspace documents. Missing expected sources are reported by the evaluator.",
                         "personas": ["24CS001", "24EC001"]})
    evaluator.load_dataset = lambda: selected
    async def evaluate():
        if not get_settings().groq_api_key:
            raise Unavailable("Configure Groq to execute the selected golden questions.")
        summary = await evaluator.evaluate_suite(on_progress=lambda current, total, result: trace.emit(
            "benchmark_case", {"current": current, "total": total, "result": asdict(result)}))
        await drain_current_tasks()
        client = getattr(evaluator.pipeline.token_streamer, "_async_client", None)
        if client is not None:
            await client.close()
        return summary
    summary = trace.run(1, lambda: await_result(evaluate()))
    trace.run(2, lambda: {
        "rows": [asdict(item) for item in summary.results], "passed": summary.passed_count,
        "total": summary.total_questions, "accuracy": summary.overall_accuracy_pct,
        "hit_rate_at_k": summary.hit_rate_at_k_pct, "refusal_precision": summary.refusal_precision_pct,
        "corrigendum_accuracy": summary.corrigendum_override_pct, "average_latency_ms": summary.avg_latency_ms,
    })
    trace.check(2, "Every selected case passes its expected facts and sources", summary.passed_count == summary.total_questions)


def lifecycle(workspace, trace, options, upload):
    from src.orchestration.lifecycle import ACTIVE_BACKGROUND_TASKS, track_background_task
    trace.run(0, lambda: {"active_before": len(ACTIVE_BACKGROUND_TASKS), "test": "Track one successful and one failing diagnostic task."})
    async def exercise():
        async def successful():
            await asyncio.sleep(0)
            return "Diagnostic task completed."
        async def failing():
            await asyncio.sleep(0)
            raise ValueError("Intentional diagnostic task failure.")
        success = track_background_task(successful(), name="dev2-success")
        failure = track_background_task(failing(), name="dev2-failure")
        registered = success in ACTIVE_BACKGROUND_TASKS and failure in ACTIVE_BACKGROUND_TASKS
        results = await asyncio.gather(success, failure, return_exceptions=True)
        await asyncio.sleep(0)
        return {
            "both_registered": registered, "success_done": success.done(), "failure_done": failure.done(),
            "successful_result": str(results[0]), "intentional_failure": type(results[1]).__name__,
            "both_removed": success not in ACTIVE_BACKGROUND_TASKS and failure not in ACTIVE_BACKGROUND_TASKS,
        }
    result = trace.run(1, lambda: await_result(exercise()))
    trace.run(2, lambda: result)
    trace.check(2, "Both diagnostic tasks were tracked", result["both_registered"])
    trace.check(2, "Completion and error both remove tasks from the registry", result["both_removed"])
