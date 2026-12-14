"""Admin-authorized developer experiments, streamed from isolated real stores."""

import json
import mimetypes
import queue
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, File, Form, HTTPException, Response, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from src.api.auth import require_admin
from src.config.settings import get_settings
from src.workbench.catalog import GROUPS, LESSONS, ROOT, SOURCE_FILES
from src.workbench.fixtures import SAMPLES, sample_file
from src.workbench.workspace import Workspace, plain, write_json
from src.ingestion.dual_indexer import EXPECTED_TABLE_COLUMNS

router = APIRouter(prefix="/api/dev2", tags=["Developer workbench"])
WORKSPACE_ROOT = ROOT / ".pilot" / "dev2"
_workspaces = {}
_registry_lock = threading.Lock()
_workers = ThreadPoolExecutor(max_workers=4, thread_name_prefix="dev2")
MAX_FILE_BYTES = 10 * 1024 * 1024


class ExperimentOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sample: str = "policy.pdf"
    student: str = Field(default="LAB-CSE-A", max_length=80)
    query: str = Field(default="What is the attendance requirement?", max_length=8000)
    text: str = Field(default="CS501 Operating Systems examination in LH-204.", max_length=20000)
    table: str = Field(default="faculty_directory", max_length=80)
    filters: dict = Field(default_factory=dict, max_length=30)
    target_table: str = Field(default="faculty_directory", max_length=80)
    mapping: dict[str, str] = Field(default_factory=dict, max_length=50)
    document: str | None = Field(default=None, max_length=100)
    department: str = Field(default="CSE", max_length=30)
    semester: int = Field(default=5, ge=1, le=8)
    section: str = Field(default="A", max_length=80)
    dense: bool = False
    commit: bool = False
    heuristic: bool = False
    force_fallback: bool = True
    create_correction: bool = False
    allow_llm: bool = False
    score: float = Field(default=72, ge=0, le=100, allow_inf_nan=False)
    attempts: int = Field(default=11, ge=1, le=30)
    turns: int = Field(default=12, ge=1, le=40)
    security_case: str = Field(default="allowed", max_length=30)
    schedule_kind: str = Field(default="class_routines", max_length=40)
    publish_action: str = Field(default="preview", max_length=30)
    version: str | None = Field(default=None, max_length=100)
    benchmark_ids: str = Field(default="Q01,Q11,Q41", max_length=2000)


def get_workspace(identifier, owner):
    try:
        normalized = UUID(identifier).hex
    except ValueError:
        raise HTTPException(404, "Workspace not found.")
    path = WORKSPACE_ROOT / normalized
    metadata = path / "workspace.json"
    if not metadata.exists() or json.loads(metadata.read_text(encoding="utf-8"))["owner"] != owner:
        raise HTTPException(404, "Workspace not found.")
    with _registry_lock:
        if normalized not in _workspaces:
            _workspaces[normalized] = Workspace(path)
        return _workspaces[normalized]


@router.get("/catalog")
def catalog(response: Response):
    response.headers["Cache-Control"] = "no-store"
    settings = get_settings()
    return {
        "groups": GROUPS, "total": len(LESSONS),
        "samples": [{"name": name, "description": description} for name, description in SAMPLES.items()],
        "providers": {"Gemini": bool(settings.gemini_api_key), "Groq": bool(settings.groq_api_key)},
        "table_fields": {name: list(columns) for name, columns in EXPECTED_TABLE_COLUMNS.items()},
    }


@router.get("/samples/{name}")
def download_sample(name: str, inline: bool = False):
    if name not in SAMPLES:
        raise HTTPException(404, "Sample not found.")
    return Response(sample_file(name), media_type=mimetypes.guess_type(name)[0] or "application/octet-stream",
                    headers={"Content-Disposition": f'{"inline" if inline else "attachment"}; filename="{name}"',
                             "X-Content-Type-Options": "nosniff"})


@router.get("/source")
def source(file: str, admin=Depends(require_admin)):
    if file not in SOURCE_FILES:
        raise HTTPException(404, "Source not found.")
    return {"path": file, "content": (ROOT / file).read_text(encoding="utf-8")}


@router.post("/workspaces", status_code=201)
def create_workspace(admin=Depends(require_admin)):
    identifier = uuid4().hex
    path = WORKSPACE_ROOT / identifier
    path.mkdir(parents=True)
    write_json(path / "workspace.json", {"owner": admin, "id": identifier})
    return get_workspace(identifier, admin).summary()


@router.get("/workspaces/{identifier}")
def workspace_summary(identifier: str, admin=Depends(require_admin)):
    workspace = get_workspace(identifier, admin)
    if not workspace.lock.acquire(blocking=False):
        raise HTTPException(409, "This workspace is running an experiment.")
    try:
        return workspace.summary()
    finally:
        workspace.lock.release()


@router.get("/workspaces/{identifier}/runs")
def list_runs(identifier: str, admin=Depends(require_admin)):
    workspace = get_workspace(identifier, admin)
    directory = workspace.path / "runs"
    if not directory.exists():
        return []
    results = []
    for path in sorted(directory.glob("*.json"), key=lambda item: item.stat().st_mtime, reverse=True)[:100]:
        item = json.loads(path.read_text(encoding="utf-8"))
        results.append({key: item[key] for key in ("id", "topic", "status", "created_at", "duration_ms")})
    return results


@router.get("/workspaces/{identifier}/runs/{run_id}")
def read_run(identifier: str, run_id: UUID, admin=Depends(require_admin)):
    workspace = get_workspace(identifier, admin)
    path = workspace.path / "runs" / f"{run_id.hex}.json"
    if not path.exists():
        raise HTTPException(404, "Run not found.")
    return json.loads(path.read_text(encoding="utf-8"))


@router.get("/workspaces/{identifier}/files/{fingerprint}")
def read_file(identifier: str, fingerprint: str, admin=Depends(require_admin)):
    workspace = get_workspace(identifier, admin)
    if not re.fullmatch(r"[a-f0-9]{64}", fingerprint):
        raise HTTPException(404, "File not found.")
    matches = list((workspace.path / "uploads").glob(f"{fingerprint}.*"))
    if not matches:
        raise HTTPException(404, "File not found.")
    file = matches[0]
    media = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
    return FileResponse(file, media_type=media, headers={
        "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "sandbox",
    })


@router.post("/workspaces/{identifier}/runs")
def run_experiment(
    identifier: str, topic: str = Form(...), options: str = Form("{}"),
    file: UploadFile | None = File(default=None), admin=Depends(require_admin),
):
    if topic not in LESSONS:
        raise HTTPException(422, "Choose an experiment from the catalog.")
    if len(options) > 30000:
        raise HTTPException(422, "Experiment settings are too large.")
    try:
        parsed = ExperimentOptions.model_validate_json(options).model_dump()
    except ValidationError:
        raise HTTPException(422, "Check the experiment settings and JSON fields.")
    workspace = get_workspace(identifier, admin)
    needs_upload = "upload" in LESSONS[topic]["inputs"] and not (topic == "publishing" and parsed["publish_action"] != "preview")
    if file is not None and needs_upload:
        contents = file.file.read(MAX_FILE_BYTES + 1)
        filename = (file.filename or "upload.bin").replace("\\", "/").split("/")[-1][:180]
    elif needs_upload:
        filename = parsed.get("sample") or LESSONS[topic]["sample"]
        if filename not in SAMPLES:
            raise HTTPException(422, "Choose an existing sample file.")
        contents = sample_file(filename)
    else:
        filename, contents = "", b""
    if len(contents) > MAX_FILE_BYTES:
        raise HTTPException(413, "Use a file smaller than 10 MB.")
    if not workspace.lock.acquire(blocking=False):
        raise HTTPException(409, "Wait for the active experiment to finish in this workspace.")
    events = queue.Queue()
    def emit(name, data):
        events.put((name, plain(data)))
    def execute():
        from src.ingestion.parsers import compute_file_hash
        try:
            fingerprint = compute_file_hash(contents)
            if filename:
                directory = workspace.path / "uploads"
                directory.mkdir(exist_ok=True)
                suffix = Path(filename).suffix.lower()
                suffix = suffix if re.fullmatch(r"\.[a-z0-9]{1,10}", suffix) else ".bin"
                path = directory / f"{fingerprint}{suffix}"
                if not path.exists():
                    path.write_bytes(contents)
                emit("input", {
                    "filename": filename, "bytes": len(contents), "sha256": fingerprint,
                    "url": f"/api/dev2/workspaces/{workspace.id}/files/{fingerprint}",
                })
            workspace.run(topic, parsed, (filename, contents), emit)
        except Exception:
            emit("failure", {"message": "The experiment could not finish. Refresh this workspace to inspect its stored state."})
        finally:
            workspace.lock.release()
            events.put(None)
    try:
        _workers.submit(execute)
    except Exception:
        workspace.lock.release()
        raise
    def stream():
        while True:
            try:
                event = events.get(timeout=12)
            except queue.Empty:
                yield ": heartbeat\n\n"
                continue
            if event is None:
                break
            name, data = event
            yield f"event: {name}\ndata: {json.dumps(data, ensure_ascii=False, allow_nan=False)}\n\n"
    return StreamingResponse(stream(), media_type="text/event-stream", headers={
        "Cache-Control": "no-store", "X-Accel-Buffering": "no",
    })
