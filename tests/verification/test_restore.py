"""Rehearse a cold three-store backup and restore entirely in disposable directories."""

import hashlib
import json
import shutil
import sqlite3
import subprocess
import sys

import pytest


def manifest(root):
    return {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in root.rglob("*") if path.is_file()
    }


def sqlite_backup(source, target):
    with sqlite3.connect(source.as_uri() + "?mode=ro", uri=True) as reader:
        with sqlite3.connect(target) as writer:
            reader.backup(writer)


def inspect_store(mode, root):
    result = subprocess.run(
        [sys.executable, "-m", "tests.verification.restore_worker", mode, str(root)],
        check=True, capture_output=True, text=True, timeout=45,
    )
    return json.loads(result.stdout)


def test_backup_restore_three_stores(tmp_path):
    working = tmp_path / "working"
    backup = tmp_path / "backup"
    restored = tmp_path / "restored"
    inspect_store("seed", working)
    expected = inspect_store("probe", working)
    assert expected["integrity"] == "ok"
    assert expected["foreign_key_violations"] == []
    assert expected["chroma_top"] == expected["bm25_top"] != []
    assert expected["catalog_active"] == 1

    # The worker has exited, so SQLite, Chroma and BM25 describe the same state.
    backup.mkdir()
    sqlite_backup(working / "edurag.db", backup / "edurag.db")
    shutil.copytree(working / "chroma", backup / "chroma")
    shutil.copy2(working / "bm25.joblib", backup / "bm25.joblib")
    before = manifest(backup)

    inspect_store("mutate", working)
    damaged = inspect_store("probe", working)
    assert damaged["catalog_active"] == 0
    assert damaged["chroma_top"] == damaged["bm25_top"] == []

    shutil.copytree(backup, restored)
    assert manifest(restored) == before
    assert inspect_store("probe", restored) == expected
    assert manifest(backup) == before


def test_existing_baseline_can_be_inspected_from_copy(tmp_path):
    from pathlib import Path

    baseline = Path(__file__).resolve().parents[2] / "data" / "snapshots" / "baseline"
    if not (baseline / "edurag.db").exists():
        pytest.skip("Archived SQLite/Chroma baseline is unavailable")
    before = manifest(baseline)
    copies = tmp_path / "baseline-copy"
    shutil.copytree(baseline, copies)
    result = inspect_store("baseline", copies)
    assert result["integrity"] == "ok"
    assert result["chroma_count"] > 0
    assert manifest(baseline) == before

