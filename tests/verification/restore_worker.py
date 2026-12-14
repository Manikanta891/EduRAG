"""Close native Chroma handles between rehearsal phases by starting a fresh process."""

import json
import os
import sqlite3
import sys
from pathlib import Path


DOCUMENT_ID = "VERIFY_RESTORE"
CONTENT = "The verification observatory opens after the restoration drill on Wednesday."


class LocalEmbedder:
    def embed_documents(self, texts, **kwargs):
        return [[1.0, 0.0, 0.0] for _ in texts]

    def embed_query(self, text):
        return [1.0, 0.0, 0.0]


def main():
    mode, root_path = sys.argv[1:]
    root = Path(root_path).resolve()
    if root.is_relative_to(Path(__file__).resolve().parents[2] / "data"):
        raise SystemExit("Use a disposable data directory")
    chroma = root / ("chroma_db" if mode == "baseline" else "chroma")
    db_path = root / "edurag.db"
    os.environ.update(
        SQLITE_DB_PATH=str(db_path),
        CHROMA_DB_PATH=str(chroma),
        BM25_INDEX_PATH=str(root / "bm25.joblib"),
        EMBEDDING_CACHE_DB_PATH=str(root / "cache.db"),
        GROQ_API_KEY="",
        GEMINI_API_KEY="",
        GOOGLE_API_KEY="",
        ANONYMIZED_TELEMETRY="False",
    )

    import chromadb

    if mode == "baseline":
        with sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True) as conn:
            integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        client = chromadb.PersistentClient(path=str(chroma))
        count = sum(
            client.get_collection(collection.name, embedding_function=None).count()
            for collection in client.list_collections()
        )
        print(json.dumps({"integrity": integrity, "chroma_count": count}))
        return

    from src.ingestion.bm25_indexer import BM25Indexer
    from src.ingestion.pipeline import DocumentIngestionPipeline
    from src.storage.db import DatabaseManager

    db = DatabaseManager(db_path)
    bm25 = BM25Indexer(root / "bm25.joblib")
    if mode != "seed":
        assert bm25.load()
    if mode == "seed":
        pipeline = DocumentIngestionPipeline(
            db_manager=db, embedder=LocalEmbedder(), bm25_indexer=bm25,
        )
        item = pipeline.ingest_document(
            CONTENT.encode(), "restoration-drill.txt", warm_cache=False,
            stage_document_id=DOCUMENT_ID,
        )
        assert item.chroma_vectors_added and item.bm25_documents_indexed
        for number, decoy in enumerate(("Library membership borrowing.", "Fees accounts registration.")):
            pipeline.ingest_document(decoy.encode(), f"other-{number}.txt", warm_cache=False)
        with db.get_connection() as conn:
            conn.execute(
                "UPDATE document_catalog SET is_active=1 WHERE document_id=?",
                (DOCUMENT_ID,),
            )
        print("{}")
        return

    collection = chromadb.PersistentClient(path=str(chroma)).get_collection(
        "edurag_college_knowledge", embedding_function=None,
    )
    if mode == "mutate":
        collection.delete(where={"document_id": DOCUMENT_ID})
        assert bm25.delete_by_document_id(DOCUMENT_ID)
        bm25.save()
        with db.get_connection() as conn:
            conn.execute(
                "UPDATE document_catalog SET is_active=0 WHERE document_id=?",
                (DOCUMENT_ID,),
            )
        print("{}")
        return

    with db.get_connection() as conn:
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        violations = conn.execute("PRAGMA foreign_key_check").fetchall()
    dense = collection.query(
        query_embeddings=[[1.0, 0.0, 0.0]], n_results=1,
        where={"document_id": DOCUMENT_ID},
    )
    sparse = bm25.search("verification observatory", top_k=1)
    print(json.dumps({
        "integrity": integrity,
        "foreign_key_violations": [tuple(row) for row in violations],
        "catalog_active": db.get_document(DOCUMENT_ID)["is_active"],
        "chroma_top": dense["ids"][0],
        "bm25_top": [hit["chunk_id"] for hit in sparse],
    }))


if __name__ == "__main__":
    main()

