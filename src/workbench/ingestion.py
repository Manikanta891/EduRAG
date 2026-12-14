"""Experiments that execute the existing parsers and ingestion lifecycle."""

from pathlib import Path
from unittest.mock import patch

import pandas as pd

from src.ingestion.chunker import HierarchicalChunker
from src.ingestion.dual_indexer import DualIndexer
from src.ingestion.parsers import CSVExcelNormalizer, DocxParser, PDFParser, TextParser, VisionOCRParser, compute_file_hash
from src.ingestion.schedule_publishing import SchedulePublisher
from src.workbench.workspace import Unavailable


def parse(upload, *, force_fallback=False, vision=False):
    filename, contents = upload
    suffix = Path(filename).suffix.lower()
    if vision or suffix in {".png", ".jpg", ".jpeg"}:
        document = VisionOCRParser().parse(contents, filename)
    elif suffix == ".pdf":
        parser = PDFParser()
        if force_fallback:
            with patch.object(parser, "_parse_with_pdfplumber", side_effect=RuntimeError("Workbench fault injection: primary parser disabled for this instance.")):
                document = parser.parse(contents, filename)
        else:
            document = parser.parse(contents, filename)
        if not document.full_text.strip():
            document = VisionOCRParser().parse(contents, filename)
    elif suffix == ".docx":
        document = DocxParser().parse(contents, filename)
    elif suffix in {".txt", ".md"}:
        document = TextParser().parse(contents, filename)
    else:
        raise ValueError("Choose a PDF, DOCX, text, Markdown, JPEG, or PNG. Spreadsheets have their own lesson.")
    if document.metadata.get("engine") == "vision_unavailable":
        raise Unavailable("Vision OCR returned no transcription. Check the configured Gemini vision service and retry.")
    if not document.full_text.strip():
        raise ValueError("The parser produced no readable source content.")
    return document


def document_data(document):
    return {
        "filename": document.filename, "file_type": document.file_type, "sha256": document.file_hash,
        "total_pages": document.total_pages, "characters": document.total_chars, "metadata": document.metadata,
        "page_semantics": "Physical PDF pages" if document.file_type == "pdf" else "Logical parser pages; compare with the original layout.",
        "pages": [{
            "page_number": page.page_number, "text": page.text[:30000], "characters": page.char_count,
            "tables": page.tables, "bounding_boxes": [box.to_dict() for box in page.bounding_boxes[:3000]],
            "total_bounding_boxes": len(page.bounding_boxes),
        } for page in document.pages[:100]],
        "preview_limit": 100,
    }


def extract(workspace, trace, options, upload):
    topic = trace.topic
    trace.run(0, lambda: {
        "filename": upload[0], "bytes": len(upload[1]), "sha256": compute_file_hash(upload[1]),
        "fault_injection": bool(options.get("force_fallback")) if topic == "pdf-fallback" else False,
    })
    document = None
    def extract_now():
        nonlocal document
        document = parse(upload, force_fallback=topic == "pdf-fallback" and options.get("force_fallback", True), vision=topic == "vision")
        return document_data(document)
    trace.run(1, extract_now)
    if topic in {"pages", "chunks"}:
        parents = HierarchicalChunker().chunk_document(document)
        trace.run(2, lambda: {"parents": [parent.to_dict() for parent in parents], "parent_count": len(parents),
                              "child_count": sum(len(parent.child_chunks) for parent in parents)})
        trace.check(2, "Every child links to its actual parent", all(
            child.parent_id == parent.parent_id for parent in parents for child in parent.child_chunks))
        trace.check(2, "Chunk page references stay within parsed pages", all(
            1 <= (parent.page_number or 0) <= document.total_pages for parent in parents))
        trace.check(2, "Every child stays at or below 400 characters", all(
            child.char_count <= 400 for parent in parents for child in parent.child_chunks))
    else:
        trace.run(2, lambda: {
            **document_data(document), "fallback_reason": document.metadata.get("plumber_fallback_reason"),
            "review": "Compare the source and extracted content. These checks establish structure, not transcription accuracy.",
        })
        trace.check(2, "Readable content was extracted", document.total_chars > 0)
        if topic == "pdf-fallback" and options.get("force_fallback", True):
            trace.check(2, "The pypdf fallback actually ran", document.metadata.get("engine") == "pypdf_fallback")


def invalid_file(workspace, trace, options, upload):
    before = trace.run(0, workspace.summary)
    def attempt():
        from src.ingestion.notice_publishing import NoticePublisher
        try:
            identifier = NoticePublisher(
                workspace.db, embedder=workspace.embedder, bm25=workspace.bm25, collection=workspace.collection,
            ).publish(upload[1], upload[0], "ALL", None, "", admin="dev2")
        except Exception as error:
            return {"accepted": False, "error_type": type(error).__name__,
                    "reason": str(error) if isinstance(error, ValueError) else "The backend could not finish this upload."}
        return {"accepted": True, "document_id": identifier}
    attempt_result = trace.run(1, attempt)
    after = trace.run(2, workspace.summary)
    trace.check(1, "This invalid fixture is rejected", not attempt_result["accepted"])
    trace.check(2, "Catalog and parent counts match the starting state",
                all(before["counts"][key] == after["counts"][key] for key in ("document_catalog", "document_parent_chunks")))
    trace.check(2, "Search index counts match the starting state",
                before["vectors"] == after["vectors"] and before["bm25_entries"] == after["bm25_entries"])


def index_document(workspace, trace, options, upload):
    document = parse(upload)
    trace.run(0, lambda: document_data(document))
    dense = bool(options.get("dense", False))
    def ingest():
        existing = workspace.db.get_document_by_hash(document.file_hash)
        upgrade_dense = dense and existing is not None and workspace.linked_counts(existing["document_id"])["vectors"] == 0
        return workspace.ingestion.ingest_document(
            upload[1], upload[0], department=options.get("department", "ALL"), category="notices",
            dense=dense, warm_cache=False, force_reindex=upgrade_dense,
            drive_view_url=f"/api/dev2/workspaces/{workspace.id}/files/{document.file_hash}",
        )
    result = trace.run(1, ingest)
    trace.run(2, lambda: {
        "document_id": result.document_id, "dense_requested": dense,
        "parents": workspace.parents(result.document_id), "counts": workspace.linked_counts(result.document_id),
        "bm25_entries": [item for item in workspace.bm25.documents if item.get("metadata", {}).get("document_id") == result.document_id],
        "vectors": workspace.collection.get(where={"document_id": result.document_id}, include=["documents", "metadatas"]),
    })
    trace.check(2, "The catalog contains the ingested document", workspace.db.get_document(result.document_id) is not None)
    trace.check(2, "The lexical index has document-linked entries", workspace.linked_counts(result.document_id)["bm25"] > 0)
    if dense:
        trace.check(2, "Dense indexing produced stored document vectors", workspace.linked_counts(result.document_id)["vectors"] > 0)


def duplicate(workspace, trace, options, upload):
    parse(upload)
    dense = bool(options.get("dense", False))
    first = trace.run(0, lambda: workspace.ingestion.ingest_document(upload[1], upload[0], dense=dense, warm_cache=False))
    counts = workspace.linked_counts(first.document_id)
    second = trace.run(1, lambda: workspace.ingestion.ingest_document(upload[1], "renamed-" + upload[0], dense=dense, warm_cache=False))
    after = trace.run(2, lambda: {"before": counts, "after": workspace.linked_counts(first.document_id)})
    trace.check(1, "The second upload is identified as a duplicate", second.is_duplicate)
    trace.check(2, "Duplicate upload leaves linked record counts unchanged", after["before"] == after["after"])


def delete_document(workspace, trace, options, upload):
    document = workspace.select_document(options)
    identifier = document["document_id"]
    trace.run(0, lambda: {"document": document, "counts": workspace.linked_counts(identifier)})
    removed = trace.run(1, lambda: {"deleted": workspace.ingestion.delete_document(identifier)})
    def inspect():
        disk_index = type(workspace.bm25)(workspace.bm25.index_path)
        disk_index.load()
        return {"counts": workspace.linked_counts(identifier),
                "persisted_bm25": sum(item.get("metadata", {}).get("document_id") == identifier for item in disk_index.documents)}
    after = trace.run(2, inspect)
    trace.check(1, "The deletion method reports a removed source", removed["deleted"])
    trace.check(2, "Every document-linked store is empty", all(value == 0 for value in after["counts"].values()))
    trace.check(2, "The disk BM25 index also excludes the document", after["persisted_bm25"] == 0)


def timetable(workspace, trace, options, upload):
    from src.ingestion.timetable_parser import TimetableParser
    parser = TimetableParser()
    if options.get("heuristic", False):
        parser.groq_api_key = parser.gemini_api_key = None
    tables = trace.run(0, lambda: parser.stage1_extract_grid(upload[1]))
    slots = trace.run(1, lambda: parser.stage2_unroll_slots(
        tables, options.get("department", "CSE"), int(options.get("semester", 5)), options.get("section", "A")))
    validated = trace.run(2, lambda: parser.stage3_validate_slots(slots))
    preview = trace.run(3, lambda: parser.stage4_generate_preview_payload(validated, tables, upload[0]))
    trace.check(0, "At least one timetable grid was extracted", len(tables) > 0)
    trace.check(3, "At least one teaching slot was extracted", preview["total_slots"] > 0)
    trace.check(3, "Every extracted slot passes validation", preview["invalid_slots_count"] == 0 and preview["total_slots"] > 0)


def tabular(workspace, trace, options, upload):
    frame, mapping, fingerprint = CSVExcelNormalizer.parse_file(upload[1], upload[0])
    frame = frame.astype(object).where(pd.notna(frame), None)
    trace.run(0, lambda: {"mapping": mapping, "sha256": fingerprint, "rows": frame.to_dict("records"), "columns": list(frame.columns)})
    target = options.get("target_table", "faculty_directory")
    if target not in {"faculty_directory", "class_routines", "exam_schedules", "seating_arrangements"}:
        raise ValueError("Choose a supported relational table.")
    explicit = options.get("mapping", {})
    if len(set(explicit.values())) != len(explicit):
        raise ValueError("Map each source column to a different target field.")
    mapped = frame.rename(columns=explicit)
    indexer = DualIndexer(
        workspace.db, workspace.embedder, workspace.bm25, chroma_path=str(workspace.path / "chroma"),
        collection_name="dev2_knowledge",
    )
    chunks, metadata, identifiers = indexer._serialize_rows_to_chunks(target, mapped)
    trace.run(1, lambda: {
        "table": target, "mapping": explicit, "rows": mapped.to_dict("records"),
        "chunks": [{"chunk_id": identifier, "text": text, "metadata": meta} for identifier, text, meta in zip(identifiers, chunks, metadata)],
        "source_linkage": {
            "document_linked_chunks": sum(bool(item.get("document_id")) for item in metadata),
            "total_chunks": len(metadata),
            "review": "Source ownership is required to follow a file into deletion and scoped document retrieval.",
        },
    })
    trace.check(1, "Serialized row chunks retain source document ownership",
                bool(metadata) and all(item.get("document_id") for item in metadata))
    def commit():
        if not options.get("commit", False):
            return {"mode": "Preview", "message": "Enable Commit both indexes to write these rows to the test stores."}
        result = indexer.dual_index_csv(frame, target, column_mapping=explicit)
        return {
            "mode": "Committed", "result": result.to_dict(), "rows": workspace.db.get_table_rows(target),
            "vectors": workspace.collection.get(ids=identifiers, include=["documents", "metadatas"]),
            "bm25_entries": [entry for entry in workspace.bm25.documents if entry["chunk_id"] in identifiers],
        }
    result = trace.run(2, commit)
    if result["mode"] == "Committed":
        trace.check(2, "Each input row has a dense entry", len(result["vectors"]["ids"]) == len(frame))
        trace.check(2, "Each input row has a lexical entry", len(result["bm25_entries"]) == len(frame))


def publishing(workspace, trace, options, upload):
    publisher = SchedulePublisher(workspace.db, embedder=workspace.embedder, bm25=workspace.bm25, collection=workspace.collection)
    action = options.get("publish_action", "preview")
    kind = options.get("schedule_kind", "class_routines")
    if kind not in {"class_routines", "exam_schedules", "seating_arrangements"}:
        raise ValueError("Choose a supported schedule type.")
    if action == "preview":
        draft = trace.run(0, lambda: publisher.prepare(
            upload[1], upload[0], kind, options.get("department", "CSE"), int(options.get("semester", 5)),
            options.get("section", "A"), "dev2", mapping=options.get("mapping", {})))
        trace.run(1, lambda: {"draft": draft, "action": "Review this draft, then choose Publish and its version."})
    else:
        version = options.get("version")
        if not version:
            raise ValueError("Select a prepared schedule version.")
        trace.run(0, lambda: publisher.get(version))
        if action == "remove":
            trace.run(1, lambda: publisher.prepare_scope_removal(version, "dev2"))
        elif action in {"publish", "restore"}:
            trace.run(1, lambda: publisher.publish(version, "dev2", restore=action == "restore"))
        else:
            raise ValueError("Choose preview, publish, restore, or remove.")
    snapshot = trace.run(2, lambda: {"versions": publisher.list_versions(), "rows": workspace.db.get_table_rows(kind)})
    if action == "preview":
        trace.check(2, "The prepared version is saved as a draft", any(
            item["version_id"] == draft["version_id"] and item["state"] == "draft" for item in snapshot["versions"]))
    elif action in {"publish", "restore"}:
        trace.check(2, "The selected version is published", any(
            item["version_id"] == options["version"] and item["state"] == "published" for item in snapshot["versions"]))


def corrigendum(workspace, trace, options, upload):
    from src.retrieval.corrigendum_lineage import CorrigendumLineageResolver
    from src.retrieval.contracts import ParentDocumentPassage
    predecessor = workspace.select_document(options)
    def versions():
        if options.get("create_correction", False):
            parse(upload)
            result = workspace.ingestion.ingest_document(
                upload[1], upload[0], category="notices", department=predecessor["department"],
                supersedes_doc_id=predecessor["document_id"], is_corrigendum=True, dense=False, warm_cache=False,
                drive_view_url=f"/api/dev2/workspaces/{workspace.id}/files/{compute_file_hash(upload[1])}",
            )
            return {"created": result.to_dict(), "documents": workspace.db.get_all_documents(limit=200)}
        return {"documents": workspace.db.get_all_documents(limit=200)}
    version_result = trace.run(0, versions)
    passages = []
    for document in workspace.db.get_all_documents(limit=200):
        for parent in workspace.parents(document["document_id"]):
            passages.append(ParentDocumentPassage(
                parent_id=parent["parent_id"], document_id=document["document_id"], full_text=parent["full_text"],
                filename=document["filename"], is_corrigendum=bool(document["is_corrigendum"]),
                supersedes_doc_id=document["supersedes_doc_id"], is_latest_corrigendum=bool(document["is_latest_corrigendum"]),
            ))
    def resolve():
        with workspace.db.get_connection() as conn:
            return CorrigendumLineageResolver().resolve_lineage(passages, db_conn=conn)
    result = trace.run(1, resolve)
    trace.run(2, lambda: {"authoritative": result.authoritative_passages, "suppressed": result.suppressed_passages,
                         "documents": workspace.db.get_all_documents(limit=200)})
    if options.get("create_correction", False):
        created = version_result["created"]["document_id"]
        trace.check(2, "The selected amendment is authoritative for its predecessor", any(
            item.is_corrigendum and item.document_id == created and item.supersedes_doc_id == predecessor["document_id"]
            for item in result.authoritative_passages))
