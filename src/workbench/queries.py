"""Identity, context, retrieval, and generation experiments."""

import asyncio
from uuid import NAMESPACE_URL, uuid4, uuid5
from unittest.mock import patch

from src.config.settings import get_settings
from src.config.model_budget import fits_prompt
from src.generation.prompts import extract_citations_from_markdown, format_bottom_citations, render_grounded_prompt
from src.orchestration.contracts import ChatRequest, StudentContext
from src.preprocessing.agent import GatewayAgent
from src.preprocessing.gateway import prefetch_daily_snapshot
from src.retrieval.access import visible_document
from src.retrieval.grader import HybridRetrievalGrader
from src.retrieval.tabular_tool import execute_tabular_query
from src.storage.security import get_readonly_connection
from src.workbench.workspace import Unavailable, await_result


def query_text(options):
    return options.get("query", "What is the attendance requirement?").strip()


def request_for(workspace, options):
    profile = workspace.profile(options)
    student = StudentContext(
        student_id=profile["student_id"], name=profile["full_name"], department=profile["department"],
        semester=profile["current_semester"], section=profile["section"],
    )
    return ChatRequest(
        user_message=query_text(options), student=student,
        session_id=str(uuid5(NAMESPACE_URL, f"dev2:{workspace.id}:{student.student_id}")), server_owned=True,
    )


def identity(workspace, trace, options, upload):
    profile = trace.run(0, lambda: workspace.profile(options))
    documents = workspace.db.get_all_documents(limit=200)
    trace.run(1, lambda: {"profile": profile, "rows": [
        {"document_id": document["document_id"], "filename": document["filename"],
         "department": document["department"], "section": document["section"],
         "visible": visible_document(document, profile)} for document in documents
    ]})
    trace.run(2, lambda: {"rows": [
        {"student_id": student["student_id"], "department": student["department"], "section": student["section"],
         "visible_documents": [doc["filename"] for doc in documents if visible_document(doc, student)]}
        for student in workspace.db.get_all_students()
    ]})


def snapshot(workspace, trace, options, upload):
    profile = trace.run(0, lambda: workspace.profile(options))
    trace.run(1, lambda: prefetch_daily_snapshot(workspace.db, profile["student_id"]))
    result = trace.run(2, lambda: await_result(workspace.pipeline().get_proactive_card(profile["student_id"])))
    trace.check(2, "The proactive card completed without a model request", result.card_type is not None)


def context(workspace, trace, options, upload):
    from src.orchestration.conversation import load_context
    request = request_for(workspace, options)
    # Keep context probes separate from the real interactive chat history.
    request.session_id = str(uuid5(NAMESPACE_URL, f"dev2-context:{workspace.id}:{request.student.student_id}"))
    def save():
        workspace.db.claim_chat_session(request.session_id, request.student.student_id)
        for turn in range(int(options.get("turns", 12))):
            workspace.db.save_chat_exchange(
                request.session_id, request.student.student_id,
                f"Context fixture turn {turn + 1}: Where is the CS501 class?",
                f"Fixture response {turn + 1}: inspect the official timetable for LH-204.", [], {"exchange_id": uuid4().hex},
            )
        return {"session_id": request.session_id, "stored": workspace.db.load_conversation(request.session_id, request.student.student_id)}
    trace.run(0, save)
    conversation = trace.run(1, lambda: load_context(workspace.db, request))
    messages = conversation.messages()
    trace.run(2, lambda: {"messages": messages, "rolling_summary": conversation.summary,
                         "retained_exchanges": len(conversation.exchanges),
                         "fits_prompt": fits_prompt(messages), "fixture_conversation": True})
    trace.check(2, "Assembled messages fit the production prompt budget", fits_prompt(messages))


def gateway(workspace, trace, options, upload):
    profile = workspace.profile(options)
    snapshot = prefetch_daily_snapshot(workspace.db, profile["student_id"])
    agent = GatewayAgent()
    question = query_text(options)
    trace.run(0, lambda: {"profile": profile, "snapshot": snapshot, "system_prompt": agent.build_system_prompt(profile, snapshot), "query": question})
    def call():
        if not get_settings().groq_api_key:
            raise Unavailable("Configure the Groq provider to observe a real gateway decision.")
        return agent.process_inquiry(profile, question, snapshot=snapshot)
    decision = trace.run(1, call)
    trace.run(2, lambda: {"decision": decision.to_dict(),
                         "review": "Inspect whether the actual decision and tool arguments follow the student request and access policy."})


def bm25(workspace, trace, options, upload):
    from src.ingestion.bm25_indexer import BM25Indexer, academic_tokenizer
    question = query_text(options)
    trace.run(0, lambda: {"query": question, "tokens": sorted(academic_tokenizer(question))})
    results = trace.run(1, lambda: {"candidates": workspace.bm25.search(question, top_k=15),
                                  "indexed_chunks": workspace.bm25.documents[:100], "total_entries": workspace.bm25.total_documents})
    def reload():
        workspace.bm25.save()
        reloaded = BM25Indexer(workspace.bm25.index_path)
        reloaded.load()
        return {"candidates": reloaded.search(question, top_k=15), "entries": reloaded.total_documents}
    disk = trace.run(2, reload)
    trace.check(2, "RAM and disk produce identical ranked results", results["candidates"] == disk["candidates"])


def retrieval(workspace, trace, options, upload):
    engine = workspace.engine()
    profile = workspace.profile(options)
    question = query_text(options)
    if trace.topic == "dense-search":
        def vector():
            if not workspace.embedder._configured:
                raise Unavailable("Configure Gemini, then index a document with dense indexing enabled.")
            if workspace.collection.count() == 0:
                raise Unavailable("This workspace has no document vectors yet. Run Make a document searchable with dense indexing enabled.")
            result = workspace.embedder.embed_query(question)
            return {"query": question, "dimensions": len(result), "vector": result[:64]}
        trace.run(0, vector)
        allowed = engine._visible_document_ids(profile)
        candidates = trace.run(1, lambda: engine.search_chroma(question, document_ids=allowed))
        from src.retrieval.hybrid_search import fuse_ranks
        trace.run(2, lambda: {"parents": engine.resolve_parent_chunks(fuse_ranks(candidates, []))})
        return
    forced = trace.topic == "retrieval-fallback"
    trace.run(0, lambda: {"query": question, "profile": profile, "dense_provider_configured": workspace.embedder._configured,
                         "fault_injection": "This engine instance raises a dense-search error." if forced else None})
    def search():
        if forced:
            with patch.object(engine, "search_chroma", side_effect=RuntimeError("Workbench injected dense-search failure.")):
                return await_result(engine.execute_hybrid_retrieval_async(question, student_scope=profile, allow_llm=bool(options.get("allow_llm", False))))
        return await_result(engine.execute_hybrid_retrieval_async(question, student_scope=profile, allow_llm=bool(options.get("allow_llm", False))))
    result = trace.run(1, search)
    trace.run(2, lambda: {
        "grader": result.grader_result, "parents": result.parent_passages, "suppressed": result.suppressed_passages,
        "dense_candidates": len(result.dense_candidates), "sparse_candidates": len(result.sparse_candidates),
        "fused_candidates": result.fused_candidates,
    })
    if forced:
        trace.check(2, "Sparse results survive the injected dense failure", len(result.sparse_candidates) > 0 and not result.dense_candidates)


def grader(workspace, trace, options, upload):
    score = float(options.get("score", 72))
    trace.run(0, lambda: {"controlled_score": score, "thresholds": {"auto_pass": 68, "borderline": 60}, "input_type": "User-selected test score"})
    passages = workspace.parents(workspace.select_document(options)["document_id"])
    result = trace.run(1, lambda: HybridRetrievalGrader().grade(
        query=query_text(options), confidence_score=score / 100, passages=passages, allow_llm=bool(options.get("allow_llm", False))))
    trace.run(2, lambda: result.model_dump())
    if score >= 68:
        trace.check(2, "High-confidence input follows the automatic pass path", result.pass_grade and not result.llm_called)
    elif score < 60:
        trace.check(2, "Low-confidence input is rejected", not result.pass_grade)


def sql_tool(workspace, trace, options, upload):
    profile = workspace.profile(options)
    arguments = {"table_name": options.get("table", "faculty_directory"), "filters": options.get("filters", {}), "limit": 20}
    trace.run(0, lambda: {"arguments": arguments, "student_scope": profile})
    def execute():
        conn = get_readonly_connection(workspace.db.db_path)
        try:
            return execute_tabular_query(conn, arguments, student_scope=profile)
        finally:
            conn.close()
    result = trace.run(1, execute)
    trace.run(2, lambda: {"rows": result.data, "error_type": result.error_type, "error_message": result.error_message,
                         "fallback_suggested": result.fallback_suggested, "row_count": result.row_count})
    trace.check(2, "The tool respects its 20-row output limit", result.row_count <= 20)


def grounded_input(workspace, options):
    profile = workspace.profile(options)
    document = workspace.select_document(options)
    parents = workspace.parents(document["document_id"])
    passages = [{**parent, **document, "full_text": parent["full_text"]} for parent in parents]
    prompt = render_grounded_prompt(profile, query_text(options), passages)
    return document, passages, prompt


def prompt(workspace, trace, options, upload):
    document, passages, rendered = grounded_input(workspace, options)
    trace.run(0, lambda: {"document": document, "parents": passages})
    trace.run(1, lambda: {"prompt": rendered, "characters": len(rendered)})
    trace.run(2, lambda: {"fits_prompt": fits_prompt([{"role": "system", "content": rendered}]),
                         "verified_context_marker": "<verified_campus_context>" in rendered,
                         "user_input_marker": "<untrusted_user_input>" in rendered})
    trace.check(2, "Trusted context and user-input sections are present",
                "<verified_campus_context>" in rendered and "<untrusted_user_input>" in rendered)


def citations(workspace, trace, options, upload):
    document = trace.run(0, lambda: workspace.select_document(options))
    rendered = trace.run(1, lambda: {"markdown": format_bottom_citations([document])})
    parsed = trace.run(2, lambda: {"citations": extract_citations_from_markdown(rendered["markdown"])})
    trace.check(2, "Formatted source round-trips through the citation parser", len(parsed["citations"]) == 1)


def generate(workspace, trace, options, upload):
    from src.generation.streamer import StreamMetrics, TokenStreamer
    document, parents, rendered = grounded_input(workspace, options)
    trace.run(0, lambda: {"document": document, "parents": parents, "prompt": rendered})
    metrics = StreamMetrics()
    async def stream():
        if not get_settings().groq_api_key:
            raise Unavailable("Configure Groq to stream a real grounded answer.")
        fragments = []
        streamer = TokenStreamer()
        try:
            async for text in streamer.stream_grounded_response_async([{"role": "user", "content": rendered}], metrics):
                fragments.append(text)
                trace.emit("token", {"text": text})
        finally:
            client = getattr(streamer, "_async_client", None)
            if client is not None:
                await client.close()
        return {"answer": "".join(fragments), "metrics": metrics.to_dict()}
    result = trace.run(1, lambda: await_result(stream()))
    trace.run(2, lambda: {"answer": result["answer"], "citations": extract_citations_from_markdown(result["answer"]), "metrics": result["metrics"]})
    trace.check(2, "The provider completed its response", metrics.token_count > 0)


def warm_cache(workspace, trace, options, upload):
    from src.ingestion.notice_publishing import NoticePublisher
    document = trace.run(0, lambda: workspace.select_document(options))
    def warm():
        if not get_settings().groq_api_key:
            raise Unavailable("Configure Groq to generate source-supported cache entries.")
        return {"warmed": NoticePublisher(workspace.db, embedder=workspace.embedder, bm25=workspace.bm25,
                                          collection=workspace.collection).warm(document["document_id"])}
    trace.run(1, warm)
    trace.run(2, lambda: {"rows": workspace.db.get_table_rows("qa_semantic_cache")})
