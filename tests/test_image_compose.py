"""G-04: on a server there is no checkout. The reference compose file and a settings file, copied alone into an
empty folder with the image already loaded, must start the engine. A server override on top of it (the website's
deploy files) publishes the API's port on one address and sets the API's processes; the override here stands in
for it, on 127.0.0.1.

These tests run Docker and need the image: `make image`, then `make test-image`. Without `QTWIN_IMAGE_TESTS=1`
they are skipped, so `make check` and CI do not need Docker."""
from __future__ import annotations

import os
import secrets
import shutil
import socket
import subprocess
import time
import uuid
from pathlib import Path

import httpx2 as httpx  # the declared dev dependency (pyproject.toml), as the test client uses
import pytest

import engine

REPO = Path(__file__).resolve().parent.parent
VERSION = engine.__version__
IMAGE = f"q-twin-engine:{VERSION}"

pytestmark = pytest.mark.skipif(os.environ.get("QTWIN_IMAGE_TESTS") != "1",
                                reason="runs Docker with the loaded image: make image && make test-image")

OVERRIDE = """services:
  engine-api:
    ports: ["127.0.0.1:{port}:8000"]
    environment:
      QTWIN_API_PROCESSES: "2"
"""


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def server_folder(tmp_path_factory):
    """compose.yaml, a production settings file and an examples folder, nothing else; started, then removed."""
    if subprocess.run(["docker", "image", "inspect", IMAGE], capture_output=True, check=False).returncode != 0:
        pytest.fail(f"{IMAGE} is not loaded: run `make image` first")
    folder = tmp_path_factory.mktemp("server")
    shutil.copy(REPO / "compose.yaml", folder / "compose.yaml")
    shutil.copytree(REPO / "fixtures" / "engine" / "examples", folder / "examples")
    token, port = secrets.token_urlsafe(32), free_port()
    (folder / ".env").write_text("\n".join([
        "QTWIN_ENV=production", f"QTWIN_VERSION={VERSION}", f"QTWIN_ENGINE_TOKEN={token}",
        "POSTGRES_USER=qtwin", f"POSTGRES_PASSWORD={secrets.token_hex(16)}", "POSTGRES_DB=qtwin",
        f"QTWIN_DB_PASSWORD={secrets.token_hex(16)}",
        "QTWIN_EXAMPLES_DIR=./examples", "QTWIN_WORKER_SLOTS=1", "QTWIN_WORKER_CPUS=1", "QTWIN_WORKER_MEMORY=2g", ""]))
    (folder / "compose.server.yaml").write_text(OVERRIDE.format(port=port))
    project = f"g04test{uuid.uuid4().hex[:8]}"
    compose = ["docker", "compose", "-p", project, "--env-file", ".env", "-f", "compose.yaml",
               "-f", "compose.server.yaml"]
    yield folder, compose, token, port
    subprocess.run([*compose, "down", "-v"], cwd=folder, capture_output=True, check=False)


def run(folder: Path, *argv: str, timeout: int = 180) -> subprocess.CompletedProcess:
    return subprocess.run(list(argv), cwd=folder, capture_output=True, text=True, timeout=timeout, check=False)


def test_the_folder_holds_no_checkout(server_folder):
    folder, *_ = server_folder
    assert sorted(p.name for p in folder.iterdir()) == [".env", "compose.server.yaml", "compose.yaml", "examples"]


def test_config_works_without_the_source_tree(server_folder):
    folder, compose, *_ = server_folder
    answer = run(folder, *compose, "config", "--quiet")
    assert answer.returncode == 0, answer.stderr


def test_the_examples_folder_is_required(server_folder):
    folder, compose, *_ = server_folder
    env = {**os.environ, "QTWIN_EXAMPLES_DIR": ""}
    answer = subprocess.run([*compose, "config", "--quiet"], cwd=folder, env=env, capture_output=True, text=True,
                            check=False)
    assert answer.returncode != 0 and "QTWIN_EXAMPLES_DIR" in answer.stderr


def test_up_starts_the_engine_from_the_loaded_image(server_folder):
    folder, compose, token, port = server_folder
    answer = run(folder, *compose, "up", "-d", "--wait", "--no-build", timeout=300)
    assert answer.returncode == 0, answer.stdout + answer.stderr
    url = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 60
    while True:
        try:
            health = httpx.get(f"{url}/v1/health", headers={"Authorization": f"Bearer {token}"})
            if health.status_code == 200 and health.json()["workers_alive"] >= 1:
                break
        except httpx.TransportError:
            pass
        assert time.monotonic() < deadline, "no answer with a worker alive within 60 s"
        time.sleep(1)
    assert httpx.get(f"{url}/v1/health").status_code == 401
    assert httpx.get(f"{url}/docs").status_code == 404, "production serves no documentation pages"

    # the API runs two processes (the override), under uvicorn's one supervisor
    processes = run(folder, *compose, "top", "engine-api").stdout
    served = [line for line in processes.splitlines() if "spawn_main" in line]
    assert len(served) == 2, processes
    assert "python -m engine.serve" in processes

    loaded = run(folder, *compose, "exec", "-T", "engine-api", "python", "-m", "engine.examples", "load", "/examples")
    assert loaded.returncode == 0, loaded.stdout + loaded.stderr
    examples = httpx.get(f"{url}/v1/examples", headers={"Authorization": f"Bearer {token}"}).json()
    assert {e["name"] for e in examples} >= {"demo-mesh-6", "demo-mesh-16"}, examples


def test_the_engine_connects_as_its_own_role_and_not_as_the_superuser(server_folder):
    """G-09 (F8): run after `up`; the engine's role owns schema `engine` and has no superuser rights."""
    folder, compose, *_ = server_folder
    query = ("import os, sqlalchemy as sa; e = sa.create_engine(os.environ['QTWIN_ENGINE_DATABASE_URL']); "
             "c = e.connect(); print(c.execute(sa.text(\"select current_user, rolsuper, rolcreatedb, rolcreaterole, "
             "(select nspowner::regrole::text from pg_namespace where nspname = 'engine') "
             "from pg_roles where rolname = current_user\")).one())")
    answer = run(folder, *compose, "exec", "-T", "engine-api", "python", "-c", query)
    assert answer.returncode == 0, answer.stderr
    assert answer.stdout.strip() == "('qtwin_engine', False, False, False, 'qtwin_engine')", answer.stdout


# ----- G-06: each study in the kernel's Landlock sandbox, and a worker with no route out


def test_the_worker_has_the_sandbox_and_no_route_out(server_folder):
    """Run after `up`. The worker reaches the database (it is alive in health, above) and no outside address: its
    network is `internal`, so it has no route, and a connection fails at once."""
    folder, compose, *_ = server_folder
    abi = run(folder, *compose, "exec", "-T", "engine-worker", "python", "-c",
              "from engine import sandbox; print(sandbox.abi())")
    assert abi.returncode == 0 and int(abi.stdout) >= 4, abi.stdout + abi.stderr
    probe = ("import errno, socket\n"
             "try:\n    socket.create_connection(('192.0.2.1', 443), timeout=10)\n    print('connected')\n"
             "except OSError as error:\n    print(errno.errorcode.get(error.errno, error))\n")
    out = run(folder, *compose, "exec", "-T", "engine-worker", "python", "-c", probe)
    assert out.stdout.strip() == "ENETUNREACH", out.stdout + out.stderr


QUEUE_AND_WAIT = """
import os, sys, time, json, uuid
import sqlalchemy as sa
from engine.api.jobs import ID_PREFIX
from engine.tables import job
from engine.tenancy import EXAMPLES

db = sa.create_engine(os.environ["QTWIN_ENGINE_DATABASE_URL"])

def queue(project, study, **more):
    job_id = ID_PREFIX + uuid.uuid4().hex
    with db.begin() as c:
        c.execute(job.insert().values(id=job_id, tenant=EXAMPLES, project=project, pack_version=1, study=study,
                                      corner="nominal", seeds=1, limits={"run_max_s": 600},
                                      created=sa.func.clock_timestamp(), **more))
    return job_id

def wait(ids):
    end = time.monotonic() + 900
    while time.monotonic() < end:
        with db.connect() as c:
            rows = c.execute(sa.select(job.c.study, job.c.state, job.c.reason, job.c.log_tail)
                             .where(job.c.id.in_(ids)).order_by(job.c.created)).all()
        if all(r.state not in ("queued", "running") for r in rows):
            return [list(r) for r in rows]
        time.sleep(1)
    sys.exit("the jobs did not end within 900 s")

first = [queue("demo-mesh-6", s) for s in ("S-1", "S-2", "S-3", "S-4", "S-5", "S-7")]
first.append(queue("demo-mesh-16", "S-1"))
ended = wait(first)
ended += wait([queue("demo-mesh-6", "S-8", compare=[{"project": "demo-mesh-16", "version": 1}])])
print(json.dumps(ended))
"""


def test_every_built_study_runs_to_done_in_the_sandbox_inside_the_image(server_folder):
    """Run after `up` and the examples' load: S-1 to S-5 and S-7 on one example, S-1 on the other, then S-8
    comparing the two, each with one seed, through the worker of the image."""
    import json

    folder, compose, *_ = server_folder
    out = run(folder, *compose, "exec", "-T", "engine-api", "python", "-c", QUEUE_AND_WAIT, timeout=1000)
    assert out.returncode == 0, out.stdout + out.stderr
    ended = json.loads(out.stdout.strip().splitlines()[-1])
    assert [(study, state, reason) for study, state, reason, _ in ended] == [
        (study, "done", None) for study in ("S-1", "S-2", "S-3", "S-4", "S-5", "S-7", "S-1", "S-8")], ended
