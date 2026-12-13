"""G-01: the API in more than one process. `python -m engine.serve` checks the settings, then serves with
QTWIN_API_PROCESSES processes. Nothing a request needs is kept in one process's memory: idempotency keys, the queue
and the workers are in the database, so two processes answer as one."""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

import contract_tools
import httpx2 as httpx  # the declared dev dependency (pyproject.toml), as the test client uses
import pytest
import sqlalchemy as sa
import test_contract_step2 as step2
from conftest import TOKEN

from engine.serve import uvicorn_options
from engine.tables import job, worker

REPO = Path(__file__).resolve().parent.parent


def test_the_options_come_from_the_checked_settings(monkeypatch):
    monkeypatch.setenv("QTWIN_ENGINE_DATABASE_URL", "postgresql+psycopg://qtwin:qtwin@localhost:1/qtwin")
    monkeypatch.setenv("QTWIN_ENGINE_TOKEN", TOKEN)
    monkeypatch.setenv("QTWIN_API_PROCESSES", "3")
    options = uvicorn_options(["--host", "127.0.0.1", "--port", "8123"])
    assert options == {"app": "engine.app:create_app", "factory": True, "host": "127.0.0.1", "port": 8123,
                       "workers": 3}


def test_the_defaults_are_those_of_the_image(monkeypatch):
    monkeypatch.setenv("QTWIN_ENGINE_DATABASE_URL", "postgresql+psycopg://qtwin:qtwin@localhost:1/qtwin")
    monkeypatch.setenv("QTWIN_ENGINE_TOKEN", TOKEN)
    monkeypatch.delenv("QTWIN_API_PROCESSES", raising=False)
    options = uvicorn_options([])
    assert (options["host"], options["port"], options["workers"]) == ("0.0.0.0", 8000, 1)


def test_settings_that_are_not_safe_stop_it_before_it_serves(monkeypatch):
    monkeypatch.setenv("QTWIN_ENGINE_DATABASE_URL", "postgresql+psycopg://qtwin:qtwin@localhost:1/qtwin")
    monkeypatch.setenv("QTWIN_ENGINE_TOKEN", TOKEN)
    monkeypatch.setenv("QTWIN_API_PROCESSES", "0")
    with pytest.raises(SystemExit) as stopped:
        uvicorn_options([])
    assert "QTWIN_API_PROCESSES" in str(stopped.value)


# ----- the exit test: two processes on the test database


class Checked(httpx.Client):
    """Over HTTP to the running server: checks every answer against the contract, records (method, path, status)."""

    def __init__(self, base_url: str):
        super().__init__(base_url=base_url, headers={"Authorization": f"Bearer {TOKEN}"}, timeout=30)
        self.seen: set[tuple[str, str, int]] = set()

    def send(self, request, **kw):
        answer = super().send(request, **kw)
        path = step2.template(request.method, request.url.path)
        contract_tools.check(request.method, path, answer)
        self.seen.add((request.method, path, answer.status_code))
        return answer


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def child_pids(pid: int) -> list[int]:
    found = []
    for entry in os.listdir("/proc"):
        if entry.isdigit():
            try:
                stat = Path(f"/proc/{entry}/stat").read_text()
            except OSError:
                continue
            if int(stat[stat.rindex(")") + 2:].split()[1]) == pid:
                found.append(int(entry))
    return found


@pytest.fixture
def two_processes(database, database_url, tmp_path):
    port = free_port()
    env = {**os.environ, "QTWIN_ENV": "development", "QTWIN_ENGINE_DATABASE_URL": database_url,
           "QTWIN_ENGINE_TOKEN": TOKEN, "QTWIN_DATA": str(tmp_path), "QTWIN_API_PROCESSES": "2"}
    server = subprocess.Popen([sys.executable, "-m", "engine.serve", "--host", "127.0.0.1", "--port", str(port)],
                              cwd=REPO, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    url = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 30
    while True:
        try:
            if httpx.get(f"{url}/v1/health", headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 200:
                break
        except httpx.TransportError:
            pass
        if server.poll() is not None or time.monotonic() > deadline:
            server.kill()
            pytest.fail("the server did not start:\n" + server.communicate()[0][-3000:])
        time.sleep(0.2)
    yield server, url
    server.terminate()
    try:
        server.wait(timeout=15)
    except subprocess.TimeoutExpired:
        server.kill()


def test_two_processes_answer_as_one(two_processes, database):
    server, url = two_processes
    assert len(child_pids(server.pid)) >= 2, "uvicorn did not start two processes"
    with database.begin() as connection:
        now = datetime.now(UTC)
        connection.execute(worker.insert().values(id="w-g01", state="idle", heartbeat=now, since=now))

    api = Checked(url)
    step2.test_a_walk_through_step_2_answers_as_the_contract_says(api)
    project = api.get("/v1/projects", params={"tenant": step2.A}).json()[0]["project_id"]
    job_body = {"tenant": step2.A, "project": project, "pack_version": 1, "idempotency_key": "k-g01", "study": "S-1",
                "corner": "nominal", "seeds": 20, "options": {}, "limits": {"run_max_s": 600}}

    requests = [("POST", "/v1/jobs", job_body)] * 2
    requests += [("GET", "/v1/health", None), ("GET", "/v1/registry", None)] * 12
    requests += [("GET", f"/v1/projects/{project}", None)] * 12 + [("GET", "/v1/jobs", None)] * 12

    def send(item):
        method, path, body = item
        params = {} if path in ("/v1/health", "/v1/registry") or method == "POST" else {"tenant": step2.A}
        with Checked(url) as client:
            return path, client.request(method, path, json=body, params=params)

    with ThreadPoolExecutor(len(requests)) as pool:
        answers = list(pool.map(send, requests))

    assert len(answers) == 50
    assert all(a.status_code in (200, 201) for _, a in answers), [(p, a.status_code) for p, a in answers]
    made = [a.json()["job_id"] for p, a in answers if p == "/v1/jobs" and a.request.method == "POST"]
    assert len(made) == 2 and made[0] == made[1]
    with database.connect() as connection:
        assert connection.execute(sa.select(sa.func.count()).select_from(job)).scalar_one() == 1
    health = [a.json() for p, a in answers if p == "/v1/health"]
    assert {h["workers_alive"] for h in health} == {1}, health
    assert len({a.json()["name"] for p, a in answers if p.startswith("/v1/projects/")}) == 1
