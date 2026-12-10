"""`_examples` is read-only through the ordinary calls (X-03, B§3.6, D-B-10).

Every read call answers for `tenant=_examples` as for any tenant: the projects, a project with its versions, a
version, the jobs, a job, the runs, a run and its files, usage, the archive, and the two example calls. Every write
call on `_examples`, the two deletes included, answers 400 "The example projects are read-only" and changes nothing:
no row of any table, no file under the data root. The calls are walked from the app itself, so a call added later
must be listed here. Needs PostgreSQL.
"""
import shutil
from pathlib import Path

import contract_tools
import pytest
import sqlalchemy as sa
from conftest import dev_settings
from fastapi.testclient import TestClient
from route_tools import operations
from test_runs import index, write_run

from engine import examples
from engine.app import create_app
from engine.db import metadata
from engine.storage import Storage
from qmemory_sim.packs import TEXT_FILES

A = "0b6f3d0e-5a51-4f0c-9d0e-3c1b2a4d5e6f"
EXAMPLES = "_examples"
MASTERS = Path(__file__).resolve().parent.parent / "fixtures" / "engine" / "examples"
NAME = "demo-mesh-6"
RUN = "2026-12-10T09-00_s2_demo-mesh-6_nominal"
READ_ONLY = "The example projects are read-only"
# The calls that name no tenant and read no workflow data.
NO_TENANT = {("GET", "/v1/health"), ("GET", "/v1/workers"), ("GET", "/v1/registry"), ("POST", "/v1/packs/validate")}


def texts(folder: Path) -> dict[str, str]:
    return {key: (folder / file).read_text(encoding="utf-8") for key, file in TEXT_FILES.items()}


@pytest.fixture
def storage(tmp_path):
    return Storage(tmp_path / "data")


@pytest.fixture
def client(database, database_url, auth, storage):
    app = create_app(dev_settings(QTWIN_ENGINE_DATABASE_URL=database_url, QTWIN_DATA=str(storage.root)))
    app.state.db = database
    return TestClient(app, headers=auth)


@pytest.fixture
def held(database, storage, tmp_path, client):
    """The examples loaded, their jobs queued, one example run indexed, and a workspace project beside them."""
    folder = tmp_path / "examples"
    for name in ("demo-mesh-16", NAME):
        shutil.copytree(MASTERS / name, folder / name)
    examples.load(database, folder)
    queued = examples.queue_runs(database)
    write_run(storage, RUN, NAME, EXAMPLES)
    index(database, storage, RUN, NAME, EXAMPLES)
    mine = client.post("/v1/projects", json={"tenant": A, "idempotency_key": "k-a", "name": "mine",
                                             "from": f"example:{NAME}"})
    assert mine.status_code == 201
    return {"files": texts(folder / NAME), "job": next(q.job_id for q in queued if q.project == NAME)}


def snapshot(db, storage) -> tuple:
    """Every row of every table, and every file and folder under the data root with its size."""
    with db.connect() as connection:
        tables = {table.name: sorted(map(repr, connection.execute(sa.select(table)).all()))
                  for table in metadata.sorted_tables}
    files = sorted((str(path.relative_to(storage.root)), path.is_dir(), path.lstat().st_size)
                   for path in storage.root.rglob("*")) if storage.root.exists() else []
    return tables, files


def reads(held) -> dict[tuple[str, str], tuple[str, dict]]:
    q = {"tenant": EXAMPLES}
    return {
        ("GET", "/v1/projects"): ("/v1/projects", q),
        ("GET", "/v1/projects/{project}"): (f"/v1/projects/{NAME}", q),
        ("GET", "/v1/projects/{project}/versions/{n}"): (f"/v1/projects/{NAME}/versions/1", q),
        ("GET", "/v1/jobs"): ("/v1/jobs", {**q, "project": NAME}),
        ("GET", "/v1/jobs/{job_id}"): (f"/v1/jobs/{held['job']}", q),
        ("GET", "/v1/runs"): ("/v1/runs", {**q, "project": NAME}),
        ("GET", "/v1/runs/{run_id}"): (f"/v1/runs/{RUN}", {**q, "project": NAME}),
        ("GET", "/v1/runs/{run_id}/files/{name}"): (f"/v1/runs/{RUN}/files/fig_error.svg", {**q, "project": NAME}),
        ("GET", "/v1/tenants/{tenant}/usage"): (f"/v1/tenants/{EXAMPLES}/usage", {}),
        ("GET", "/v1/tenants/{tenant}/projects/{project}/archive"): (
            f"/v1/tenants/{EXAMPLES}/projects/{NAME}/archive", {}),
        ("GET", "/v1/examples"): ("/v1/examples", {}),
        ("GET", "/v1/examples/{name}"): (f"/v1/examples/{NAME}", {}),
    }


def writes(held, tenant=EXAMPLES) -> dict[tuple[str, str], list[tuple[str, dict]]]:
    """Each write call, with the bodies to send it; `url` names an example project or job."""
    body = {"tenant": tenant}
    return {
        ("POST", "/v1/projects"): [
            ("/v1/projects", {**body, "idempotency_key": "k-w", "name": "new", "from": "blank"}),
            ("/v1/projects", {**body, "idempotency_key": "k-w", "name": "new", "from": f"example:{NAME}"})],
        ("PATCH", "/v1/projects/{project}"): [(f"/v1/projects/{NAME}", {**body, "name": "renamed"})],
        ("POST", "/v1/projects/{project}/versions"): [
            (f"/v1/projects/{NAME}/versions", {**body, "idempotency_key": "k-v", "files": held["files"]})],
        ("POST", "/v1/jobs"): [
            ("/v1/jobs", {**body, "project": NAME, "pack_version": 1, "idempotency_key": "k-j", "study": "S-1",
                          "corner": "all", "seeds": 5, "limits": {"run_max_s": 600}})],
        ("POST", "/v1/jobs/{job_id}/cancel"): [(f"/v1/jobs/{held['job']}/cancel", body)],
        ("DELETE", "/v1/tenants/{tenant}/projects/{project}"): [(f"/v1/tenants/{tenant}/projects/{NAME}", {})],
        ("DELETE", "/v1/tenants/{tenant}"): [(f"/v1/tenants/{tenant}", {})],
    }


def send(client, method, url, body):
    return client.request(method, url, json=body or None) if method != "GET" else client.get(url, params=body)


def test_every_call_is_walked(app, held):
    """A call added later must say what it does on `_examples`."""
    walked = set(reads(held)) | set(writes(held)) | NO_TENANT
    assert set(operations(app)) == walked


def test_every_read_call_answers_for_the_examples_tenant(client, held):
    for (method, path), (url, params) in reads(held).items():
        answer = client.get(url, params=params)
        assert answer.status_code == 200, f"{method} {path}: {answer.status_code} {answer.text[:200]}"
        contract_tools.check(method, path, answer)
    assert sorted(p["project_id"] for p in client.get("/v1/projects", params={"tenant": EXAMPLES}).json()) == [
        "demo-mesh-16", NAME]
    assert client.get(f"/v1/runs/{RUN}", params={"tenant": EXAMPLES, "project": NAME}).json()["report_md"]


def test_every_write_call_on_the_examples_tenant_answers_400_and_changes_nothing(client, database, storage, held):
    before = snapshot(database, storage)
    for (method, path), sent in writes(held).items():
        for url, body in sent:
            answer = send(client, method, url, body)
            assert answer.status_code == 400, f"{method} {path}: {answer.status_code} {answer.text[:200]}"
            assert answer.json()["error"] == {"code": "bad_request", "message": READ_ONLY}
            contract_tools.check(method, path, answer)
            assert snapshot(database, storage) == before, f"{method} {path} changed something"


def test_a_write_from_a_workspace_naming_an_example_answers_404_and_changes_nothing(client, database, storage, held):
    before = snapshot(database, storage)
    for (method, path), sent in writes(held, tenant=A).items():
        if path in ("/v1/projects", "/v1/tenants/{tenant}"):        # name no example: they write the workspace
            continue
        for url, body in sent:
            answer = send(client, method, url, body)
            assert answer.status_code == 404, f"{method} {path}: {answer.status_code} {answer.text[:200]}"
            assert snapshot(database, storage) == before, f"{method} {path} changed something"


def test_a_workspace_reads_no_example_as_its_own(client, held):
    for (method, path), (url, params) in reads(held).items():
        if "tenant" not in params or path == "/v1/projects":
            continue
        answer = client.get(url, params={**params, "tenant": A})
        if path in ("/v1/jobs", "/v1/runs"):
            assert answer.json() == [], f"{method} {path}"
        else:
            assert answer.status_code == 404, f"{method} {path}"
