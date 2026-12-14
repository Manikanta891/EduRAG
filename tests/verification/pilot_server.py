"""Start the real FastAPI app with fixture-only models and disposable stores."""

import asyncio
import json
import os
import sys
from pathlib import Path

STUDENT_A = "26CS901"
STUDENT_B = "26CS902"
ADMIN = "pilot-admin"
PERSONAS = {
    STUDENT_A: ("Asha Test", "student", "A"),
    STUDENT_B: ("Bina Test", "student", "B"),
    ADMIN: ("Verification Admin", "admin", None),
}
DATE = "2026-11-18"
PARTIAL = "This campus reply stopped before the official answer could finish."


def create_app(root):
    os.environ.update(
        SQLITE_DB_PATH=str(root / "pilot.db"),
        CHROMA_DB_PATH=str(root / "chroma"),
        EMBEDDING_CACHE_DB_PATH=str(root / "cache.db"),
        BM25_INDEX_PATH=str(root / "bm25.joblib"),
        EDURAG_PILOT_DATE=DATE,
        EDURAG_ACCESS_TOKENS="{}",
        GROQ_API_KEY="",
        GEMINI_API_KEY="",
        GOOGLE_API_KEY="",
        ANONYMIZED_TELEMETRY="False",
    )

    import chromadb
    from src.api import main
    from src.generation.cache_manager import SemanticCacheManager
    from src.generation.streamer import GenerationUnavailableError
    from src.ingestion.bm25_indexer import BM25Indexer
    from src.orchestration.pipeline import EduRAGPipeline
    from src.preprocessing.agent import GatewayAgentDecision
    from src.retrieval.contracts import ParentDocumentPassage, RetrievalContextResult
    from src.storage.db import DatabaseManager
    from src.storage.pilot import hash_password

    class Embedder:
        def embed_documents(self, texts, **kwargs):
            if any("FAIL_INDEX" in text for text in texts):
                raise RuntimeError("Injected vector indexing failure")
            return [[1.0, 0.0, 0.0] for _ in texts]

        def embed_query(self, _query):
            return [1.0, 0.0, 0.0]

    class Search:
        embedder = Embedder()
        bm25 = BM25Indexer(root / "bm25.joblib")
        collection = chromadb.PersistentClient(path=str(root / "chroma")).get_or_create_collection(
            "edurag_college_knowledge", embedding_function=None,
        )

        async def execute_hybrid_retrieval_async(self, query, **kwargs):
            record = db.get_document("DOC_FA11BACC")
            return RetrievalContextResult(query=query, parent_passages=[ParentDocumentPassage(
                parent_id="fixture-parent", document_id=record["document_id"],
                filename=record["filename"], full_text="The library desk opens at 10 AM.",
                drive_view_url=record["drive_view_url"],
            )])

    class Gateway:
        def build_system_prompt(self, _profile, _snapshot):
            return "Return the fixture retrieval route."

        def _init_groq_if_needed(self):
            return None

        def process_inquiry(self, _profile, question, **kwargs):
            if "seat" in question.casefold() or "classes" in question.casefold():
                return GatewayAgentDecision(
                    "SNAPSHOT_ANSWER", content="Check your verified campus records below.",
                )
            return GatewayAgentDecision(
                "TOOL_CALL", tool_name="search_campus_knowledge",
                regenerated_query=question,
            )

        def plan_retry(self, *args):
            return {}, False

    class Streamer:
        async def stream_grounded_response_async(self, messages, metrics):
            question = messages[-1]["content"].casefold()
            if "where is my exam seat" in question:
                scoped = json.loads(messages[0]["content"].splitlines()[-1])["records"]
                if scoped["seats"]:
                    seat = scoped["seats"][0]
                    yield f"Your exam seat is {seat['desk_id']} in {seat['hall_room_number']}."
                else:
                    yield "The scoped records contain no assigned seat."
                return
            if "interrupted" in question:
                yield PARTIAL + " " * 35
                raise GenerationUnavailableError("Fixture interrupted after the first tokens")
            if "long verification" in question or "follow-up verification" in question:
                label = "Follow-up answer" if "follow-up" in question else "Initial answer"
                for number in range(1, 31):
                    yield f"\n\n{label} paragraph {number}. The official library desk opens at 10 AM."
                    await asyncio.sleep(0.02)
            else:
                yield "The official library desk opens at 10 AM."
            yield "[[VERIFIED_ANSWER]]"

    db = DatabaseManager(root / "pilot.db")
    passwords = {user: os.environ[f"EDURAG_TEST_PASSWORD_{index}"] for index, user in enumerate(PERSONAS)}
    for username, (name, role, section) in PERSONAS.items():
        if role == "student":
            db.insert_student(username, name, f"{username}@example.invalid", "CSE", 1, section=section)
        with db.get_connection() as conn:
            conn.execute(
                "INSERT INTO pilot_accounts (username, role, name, password_hash) VALUES (?, ?, ?, ?)",
                (username, role, name, hash_password(passwords[username])),
            )

    db.register_document(
        "DOC_FA11BACC", "Verification library notice", "notices", "verification-content",
        drive_view_url="https://example.invalid/campus/library-notice",
    )
    # Fail inside the seat transaction, after the publisher deletes the old rows.
    with db.get_connection() as conn:
        conn.execute("""
            CREATE TRIGGER fail_verification_seat BEFORE INSERT ON seating_arrangements
            WHEN NEW.desk_id = 'FAIL_COMMIT'
            BEGIN SELECT RAISE(ABORT, 'Injected test seat insert failure'); END
        """)

    pipeline = EduRAGPipeline(
        db_manager=db, gateway_agent=Gateway(), hybrid_search_engine=Search(),
        token_streamer=Streamer(), cache_manager=SemanticCacheManager(db),
        total_pipeline_timeout_seconds=4,
    )
    main.app.dependency_overrides[main.get_pipeline] = lambda: pipeline
    return main.app


if __name__ == "__main__":
    import uvicorn

    data, port = sys.argv[1:]
    uvicorn.run(create_app(Path(data).resolve()), host="127.0.0.1", port=int(port), log_level="warning", access_log=False)

