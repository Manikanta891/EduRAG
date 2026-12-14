"""Regression checks for live workbench execution and workspace authorization."""

import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from src.api.auth import require_admin
from src.api.dependencies import get_pipeline
from src.api.main import app
from src.api import dev_workbench as api
from src.config.settings import get_settings
from src.workbench.catalog import LESSONS
from src.workbench.fixtures import sample_file
from src.workbench.operations import OPERATIONS
from src.workbench.workspace import Workspace, write_json


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "gemini_api_key", None)
    monkeypatch.setattr(get_settings(), "groq_api_key", None)
    monkeypatch.setattr(api, "WORKSPACE_ROOT", tmp_path)
    monkeypatch.setattr(api, "_workspaces", {})
    path = tmp_path / uuid4().hex
    path.mkdir()
    write_json(path / "workspace.json", {"owner": "lab-admin", "id": path.name})
    instance = Workspace(path)
    api._workspaces[instance.id] = instance
    app.dependency_overrides[get_pipeline] = lambda: SimpleNamespace(db=instance.db)
    yield instance
    app.dependency_overrides.pop(get_pipeline, None)
    app.dependency_overrides.pop(require_admin, None)


def test_catalog_and_workspace_access(workspace):
    assert set(LESSONS) == set(OPERATIONS)
    with TestClient(app) as client:
        assert client.get("/api/dev2/catalog").json()["total"] == 40
        assert client.get(f"/api/dev2/workspaces/{workspace.id}").status_code == 401
        assert client.get("/api/dev2/source", params={"file": "src/storage/db.py"}).status_code == 401
        app.dependency_overrides[require_admin] = lambda: "other-admin"
        assert client.get(f"/api/dev2/workspaces/{workspace.id}").status_code == 404
        app.dependency_overrides[require_admin] = lambda: "lab-admin"
        assert client.get("/api/dev2/source", params={"file": ".env"}).status_code == 404
        assert client.get(f"/api/dev2/workspaces/{workspace.id}").status_code == 200


def test_real_local_operations_and_cleanup(workspace):
    cases = [
        ("extract", "policy.pdf", {}), ("extract", "policy.docx", {}),
        ("pages", "policy.pdf", {}), ("chunks", "policy.pdf", {}),
        ("pdf-fallback", "policy.pdf", {"force_fallback": True}),
        ("invalid-file", "corrupt.pdf", {}), ("invalid-file", "empty.txt", {}),
        ("invalid-file", "unsupported.exe", {}),
        ("storage", "policy.pdf", {"table": "document_catalog"}),
        ("sql-security", "policy.pdf", {"security_case": "injection"}),
        ("sql-security", "policy.pdf", {"security_case": "protected"}),
        ("sql-security", "policy.pdf", {"security_case": "write"}),
        ("sql-security", "policy.pdf", {"security_case": "multiple"}),
        ("quotas", "policy.pdf", {"attempts": 11}),
        ("answer-cache", "policy.pdf", {}), ("cache-lifecycle", "policy.pdf", {}),
        ("context", "policy.pdf", {}), ("identity", "policy.pdf", {}),
        ("snapshot", "policy.pdf", {}), ("bm25", "policy.pdf", {"query": "CS501 examination room"}),
        ("retrieval-fallback", "policy.pdf", {"query": "CS501 examination room"}),
        ("hybrid", "policy.pdf", {"query": "CS501 examination room"}),
        ("grader", "policy.pdf", {"score": 72}), ("grader", "policy.pdf", {"score": 40}),
        ("grader", "policy.pdf", {"score": 1}),
        ("sql-tool", "policy.pdf", {"table": "seating_arrangements", "filters": {"student_id": "LAB-CSE-B"}}),
        ("tabular", "faculty.xlsx", {}), ("tabular", "faculty.csv", {}),
        ("timetable", "timetable.pdf", {"heuristic": True}),
        ("publishing", "timetable.csv", {"publish_action": "preview"}),
        ("prompt", "policy.pdf", {}), ("citations", "policy.pdf", {}),
        ("index", "policy.pdf", {}), ("duplicate", "policy.pdf", {}),
        ("corrigendum", "correction.txt", {"create_correction": True}),
        ("telemetry", "policy.pdf", {}), ("lifecycle", "policy.pdf", {}),
        ("delete", "policy.pdf", {}),
    ]
    for topic, filename, options in cases:
        events = []
        result = workspace.run(topic, options, (filename, sample_file(filename)), lambda event, data: events.append(event))
        if topic == "tabular":
            # The current DualIndexer uses row IDs without source-document metadata.
            assert result["status"] == "failed"
            assert result["steps"][1]["checks"][-1]["label"] == "Serialized row chunks retain source document ownership"
        else:
            assert result["status"] in {"passed", "observed"}, (topic, result["steps"], result["error"])
        assert "result" in events
        assert (workspace.path / "runs" / f'{result["id"]}.json').exists()


def test_streaming_evidence_and_provider_availability(workspace):
    app.dependency_overrides[require_admin] = lambda: "lab-admin"
    with TestClient(app) as client:
        response = client.post(f"/api/dev2/workspaces/{workspace.id}/runs", data={
            "topic": "pdf-fallback", "options": json.dumps({"sample": "policy.pdf", "force_fallback": True}),
        })
        assert response.status_code == 200
        events = [
            (block.splitlines()[0].removeprefix("event: "), json.loads(block.splitlines()[1].removeprefix("data: ")))
            for block in response.text.strip().split("\n\n") if block.startswith("event:")
        ]
        result = next(payload for name, payload in events if name == "result")
        assert result["status"] == "passed"
        assert result["steps"][1]["data"]["metadata"]["engine"] == "pypdf_fallback"
        source = next(payload for name, payload in events if name == "input")
        assert client.get(source["url"]).content.startswith(b"%PDF")
        response = client.post(f"/api/dev2/workspaces/{workspace.id}/runs", data={
            "topic": "embedding-cache", "options": "{}",
        })
        assert '"status": "unavailable"' in response.text
        assert client.get(f"/api/dev2/workspaces/{workspace.id}/runs").json()
