"""Offline services for independent pytest cases and the browser suite."""

from contextlib import contextmanager
import os
from pathlib import Path
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
from types import SimpleNamespace

import httpx
import pytest

from tests.verification.pilot_server import PERSONAS

ROOT = Path(__file__).resolve().parents[2]
CSRF = {"X-EduRAG-CSRF": "1"}


def loopback_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@contextmanager
def process(command, endpoint, log, *, cwd, env, expected_status=200):
    with log.open("wb") as output:
        proc = subprocess.Popen(
            command, cwd=cwd, env=env, stdout=output, stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
        try:
            deadline = time.monotonic() + 40
            while time.monotonic() < deadline and proc.poll() is None:
                try:
                    if httpx.get(endpoint, timeout=2, trust_env=False).status_code == expected_status:
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(0.1)
            else:
                pytest.fail(f"Service did not start. See {log}.\n" + log.read_text(encoding="utf-8", errors="replace")[-2500:])
            yield
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)


@pytest.fixture
def pilot(tmp_path):
    api = loopback_port()
    vite = loopback_port()
    while api == vite:
        vite = loopback_port()
    api_url = f"http://127.0.0.1:{api}"
    web_url = f"http://127.0.0.1:{vite}"
    passwords = {user: "edu_pw_" + secrets.token_urlsafe(24) for user in PERSONAS}
    env = {**os.environ, "EDURAG_API_TARGET": api_url, "EDURAG_DEV_ORIGINS": web_url}
    env.update({f"EDURAG_TEST_PASSWORD_{index}": passwords[user] for index, user in enumerate(PERSONAS)})
    with process(
        [sys.executable, "-m", "tests.verification.pilot_server", str(tmp_path), str(api)],
        f"{api_url}/", tmp_path / "api.log", cwd=ROOT, env=env,
    ):
        yield SimpleNamespace(
            api=api_url, web=web_url, web_port=vite, env=env, tmp=tmp_path,
            passwords=passwords, db=tmp_path / "pilot.db",
        )


@pytest.fixture
def web(pilot):
    vite = ROOT / "frontend" / "node_modules" / "vite" / "bin" / "vite.js"
    if not vite.exists():
        pytest.fail("Install the frontend dependencies before running the browser acceptance suite.")
    with process(
        [shutil.which("node") or "node", str(vite), "--host", "127.0.0.1",
         "--port", str(pilot.web_port), "--strictPort"],
        pilot.web + "/api/auth/me", pilot.tmp / "vite.log", cwd=ROOT / "frontend",
        env=pilot.env, expected_status=401,
    ):
        yield pilot.web


def login(client, pilot, username):
    response = client.post(
        "/api/auth/login", headers=CSRF,
        json={"username": username, "password": pilot.passwords[username]},
    )
    assert response.status_code == 200, response.text
    return response


def expire_sessions(pilot, username):
    with sqlite3.connect(pilot.db) as connection:
        assert connection.execute(
            "UPDATE pilot_sessions SET expires_at=0 WHERE username=?", (username,),
        ).rowcount > 0

