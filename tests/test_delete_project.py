"""DELETE /v1/tenants/{tenant}/projects/{project} (B§3.8): a project goes with its versions, jobs, runs and files.

Jobs are cancelled by state first: a queued job is cancelled, a running one is asked to stop (`cancel_requested`),
which the worker obeys (J-05). What a running job still needs stays, hidden, until the worker has stopped it and
calls `purge_project`. Needs PostgreSQL. The tests insert the rows the worker will write (J-04, J-07).
"""
from concurrent.futures import ThreadPoolExecutor

import contract_tools
import pytest
import sqlalchemy as sa
from conftest import dev_settings
from fastapi.testclient import TestClient
from test_runs import header

from engine.app import create_app
from engine.deletion import purge_project, purge_tenant
from engine.storage import Storage
from engine.tables import job, pack_version, project, run, usage_event

A = "0b6f3d0e-5a51-4f0c-9d0e-3c1b2a4d5e6f"
B = "7c2e9a41-1d3b-4e8f-a6c5-9b0d2f4e6a81"
EXAMPLES = "_examples"
PATH = "/v1/tenants/{tenant}/projects/{project}"
FILES = {name: f"{name}\n" for name in ("readme", "design", "pdk", "profile", "bench", "gates")}


def run_of(project_id: str) -> str:
    """A run id; one per tenant, so each project's run has its own."""
    return f"2026-12-01T10-00_s2_{project_id}_nominal"


@pytest.fixture
def storage(tmp_path):
    return Storage(tmp_path / "data")


@pytest.fixture
def client(database, database_url, auth, storage):
    app = create_app(dev_settings(QTWIN_ENGINE_DATABASE_URL=database_url, QTWIN_DATA=str(storage.root)))
    app.state.db = database
    return TestClient(app, headers=auth)


def delete(client, project_id, tenant=A):
    answer = client.delete(PATH.format(tenant=tenant, project=project_id))
    contract_tools.check("DELETE", PATH, answer)
    return answer


def count(db, table, *where) -> int:
    with db.connect() as connection:
        return connection.execute(sa.select(sa.func.count()).select_from(table).where(*where)).scalar()


def add_project(db, project_id, tenant=A, key=None):
    with db.begin() as connection:
        connection.execute(project.insert().values(id=project_id, tenant=tenant, name="chip", created_from="blank",
                                                   idempotency_key=key))
        connection.execute(pack_version.insert(), [{"project_id": project_id, "n": n, "files": FILES, "validate": {}}
                                                   for n in (1, 2)])


def add_job(db, job_id, project_id, state, tenant=A, n=1):
    with db.begin() as connection:
        connection.execute(job.insert().values(
            id=job_id, tenant=tenant, project=project_id, pack_version=n, idempotency_key=f"key-{job_id}",
            study="S-2", corner="nominal", seeds=5, limits={"run_max_s": 600}, state=state))
        connection.execute(usage_event.insert().values(tenant=tenant, project=project_id, job_id=job_id, run_s=1))


def add_run(db, storage, run_id, project_id, tenant=A):
    with db.begin() as connection:
        connection.execute(run.insert().values(tenant=tenant, run_id=run_id, project=project_id, study="S-2",
                                               corner="nominal", pack_version=1, bytes=4))
    folder = storage.run_dir(tenant, project_id, "s2", run_id)
    folder.mkdir(parents=True)
    (folder / "run.log").write_text("done\n")


def add_job_pack(storage, job_id):
    pack = storage.job_pack_dir(job_id)
    pack.mkdir(parents=True)
    (pack / "design.yaml").write_text("x\n")


def a_full_project(db, storage, project_id, tenant=A):
    """A project with two versions, a done job with its run and pack folder, a failed and a cancelled job."""
    add_project(db, project_id, tenant=tenant)
    for state in ("done", "failed", "cancelled"):
        add_job(db, f"{project_id}-{state}", project_id, state, tenant=tenant)
        add_job_pack(storage, f"{project_id}-{state}")
    add_run(db, storage, run_of(project_id), project_id, tenant=tenant)


def nothing_left(db, storage, project_id, tenant=A) -> bool:
    return (count(db, project, project.c.id == project_id) == 0
            and count(db, pack_version, pack_version.c.project_id == project_id) == 0
            and count(db, job, job.c.project == project_id) == 0
            and count(db, run, run.c.project == project_id) == 0
            and not storage.project_dir(tenant, project_id).exists())


def everything_kept(db, storage, project_id, tenant=A) -> bool:
    return (count(db, project, project.c.id == project_id, project.c.deleted.is_(None)) == 1
            and count(db, pack_version, pack_version.c.project_id == project_id) == 2
            and count(db, job, job.c.project == project_id) == 3
            and count(db, run, run.c.project == project_id) == 1
            and count(db, usage_event, usage_event.c.tenant == tenant, usage_event.c.project == project_id) == 3
            and (storage.run_dir(tenant, project_id, "s2", run_of(project_id)) / "run.log").is_file()
            and all(storage.job_pack_dir(f"{project_id}-{state}").is_dir()
                    for state in ("done", "failed", "cancelled")))


# ---------- the delete ----------

def test_a_project_goes_with_its_versions_jobs_runs_and_files(database, client, storage):
    a_full_project(database, storage, "p_a")
    answer = delete(client, "p_a")
    assert answer.status_code == 204 and answer.content == b""
    assert nothing_left(database, storage, "p_a")
    assert not (storage.root / "jobs" / "p_a-done").exists()
    assert client.get("/v1/projects/p_a", params={"tenant": A}).status_code == 404


def test_a_project_that_is_already_gone_answers_404(database, client, storage):
    a_full_project(database, storage, "p_a")
    assert delete(client, "p_a").status_code == 204
    again = delete(client, "p_a")
    assert again.status_code == 404 and again.json() == delete(client, "p_never-existed").json()


def test_two_deletes_at_once_remove_it_once(database, client, storage):
    a_full_project(database, storage, "p_a")
    with ThreadPoolExecutor(2) as pool:
        codes = sorted(pool.map(lambda _: delete(client, "p_a").status_code, range(2)))
    assert codes == [204, 404]
    assert nothing_left(database, storage, "p_a")


def test_the_key_it_was_created_with_is_free_again(client):
    body = {"tenant": A, "idempotency_key": "k-same", "name": "chip", "from": "blank"}
    first = client.post("/v1/projects", json=body).json()["project_id"]
    assert delete(client, first).status_code == 204
    again = client.post("/v1/projects", json=body)
    assert again.status_code == 201 and again.json()["project_id"] != first


def test_the_other_projects_of_the_tenant_are_kept(database, client, storage):
    a_full_project(database, storage, "p_a")
    a_full_project(database, storage, "p_keep")
    delete(client, "p_a")
    assert everything_kept(database, storage, "p_keep")


def test_usage_events_are_kept(database, client, storage):
    """B§3.8 names versions, jobs, runs and files; the run-time record is not among them."""
    a_full_project(database, storage, "p_a")
    delete(client, "p_a")
    assert count(database, usage_event, usage_event.c.project == "p_a") == 3


def with_headers(db, tenant=A):
    """Give the tenant's run rows the header a study writes, so a run list answers in the contract's shape."""
    with db.begin() as connection:
        for row in connection.execute(sa.select(run.c.run_id, run.c.project).where(run.c.tenant == tenant)).all():
            connection.execute(run.update().where(run.c.tenant == tenant, run.c.run_id == row.run_id)
                               .values(attributes=header(row.run_id, row.project)))


def answer_of(client, method, contract_path, url, **params):
    answer = client.request(method, url, params=params)
    contract_tools.check(method, contract_path, answer)
    return answer


def test_after_a_delete_no_call_shows_the_project(database, client, storage):
    """The reference case `test_delete_project`, over HTTP: the project, its runs, its files, its usage and its
    archive are gone from every call; the tenant's other project is still there; a second delete is 404."""
    a_full_project(database, storage, "p_a")
    a_full_project(database, storage, "p_keep")
    with_headers(database)
    gone = run_of("p_a")
    assert delete(client, "p_a").status_code == 204
    for contract_path, url, params in (
            ("/v1/projects/{project}", "/v1/projects/p_a", {"tenant": A}),
            ("/v1/runs/{run_id}", f"/v1/runs/{gone}", {"tenant": A, "project": "p_a"}),
            ("/v1/runs/{run_id}/files/{name}", f"/v1/runs/{gone}/files/run.log", {"tenant": A, "project": "p_a"}),
            ("/v1/tenants/{tenant}/projects/{project}/archive", f"/v1/tenants/{A}/projects/p_a/archive", {})):
        assert answer_of(client, "GET", contract_path, url, **params).status_code == 404, url
    listed = answer_of(client, "GET", "/v1/projects", "/v1/projects", tenant=A).json()
    assert [item["project_id"] for item in listed] == ["p_keep"]
    runs = answer_of(client, "GET", "/v1/runs", "/v1/runs", tenant=A).json()
    assert {item["project"] for item in runs} == {"p_keep"}
    usage = answer_of(client, "GET", "/v1/tenants/{tenant}/usage", f"/v1/tenants/{A}/usage").json()
    assert [item["project"] for item in usage["by_project"]] == ["p_keep"]
    archive = answer_of(client, "GET", "/v1/tenants/{tenant}/projects/{project}/archive",
                        f"/v1/tenants/{A}/projects/p_keep/archive")
    assert archive.status_code == 200
    assert delete(client, "p_a").status_code == 404


# ---------- jobs: cancelled by state ----------

def test_a_queued_job_is_cancelled_and_removed(database, client, storage):
    add_project(database, "p_a")
    add_job(database, "j-queued", "p_a", "queued")
    delete(client, "p_a")
    assert nothing_left(database, storage, "p_a")


def test_a_running_job_is_asked_to_stop_and_keeps_what_it_needs(database, client, storage):
    a_full_project(database, storage, "p_a")
    add_job(database, "j-running", "p_a", "running", n=2)
    add_job_pack(storage, "j-running")
    assert delete(client, "p_a").status_code == 204

    with database.connect() as connection:
        left = connection.execute(sa.select(job.c.id, job.c.state, job.c.cancel_requested)
                                  .where(job.c.project == "p_a")).all()
        versions = connection.execute(sa.select(pack_version.c.n).where(pack_version.c.project_id == "p_a")).all()
    assert [tuple(row) for row in left] == [("j-running", "running", True)]
    assert [row.n for row in versions] == [2]                       # the version it runs; version 1 is gone
    assert count(database, run, run.c.project == "p_a") == 0
    assert storage.job_pack_dir("j-running").is_dir()
    assert not (storage.root / "jobs" / "p_a-done").exists()
    # Gone for the user already: not found, not listed, not counted, and its key is free.
    assert client.get("/v1/projects/p_a", params={"tenant": A}).status_code == 404
    assert client.get("/v1/projects", params={"tenant": A}).json() == []
    assert client.get(f"/v1/tenants/{A}/usage").json()["by_project"] == []
    assert delete(client, "p_a").status_code == 404


def test_the_worker_removes_the_rest_once_the_job_has_stopped(database, client, storage):
    a_full_project(database, storage, "p_a")
    add_job(database, "j-running", "p_a", "running", n=2)
    add_job_pack(storage, "j-running")
    delete(client, "p_a")
    # Still running: purging again keeps what the job needs.
    assert purge_project(database, storage, A, "p_a") is False
    assert count(database, job, job.c.id == "j-running") == 1
    # The worker stops the job (J-05), then purges.
    with database.begin() as connection:
        connection.execute(job.update().where(job.c.id == "j-running").values(state="cancelled"))
    assert purge_project(database, storage, A, "p_a") is True
    assert nothing_left(database, storage, "p_a")
    assert not (storage.root / "jobs" / "j-running").exists()
    assert purge_project(database, storage, A, "p_a") is True


def test_the_workspace_purge_after_its_only_project_is_deleted_keeps_the_usage_events(database, client, storage):
    """D-B-9: the worker calls `purge_tenant` for a stopped job of a deleted project. When that project was the
    workspace's only one, the workspace was not deleted, so its usage events stay."""
    a_full_project(database, storage, "p_a")
    add_job(database, "j-running", "p_a", "running", n=2)
    add_job_pack(storage, "j-running")
    delete(client, "p_a")
    with database.begin() as connection:
        connection.execute(job.update().where(job.c.id == "j-running").values(state="cancelled"))
    assert purge_tenant(database, storage, A) is True
    assert nothing_left(database, storage, "p_a")
    assert count(database, project, project.c.tenant == A) == 0
    assert count(database, usage_event, usage_event.c.tenant == A) == 4


def test_purge_leaves_a_project_that_is_not_deleted_alone(database, storage):
    a_full_project(database, storage, "p_a")
    assert purge_project(database, storage, A, "p_a") is False
    assert everything_kept(database, storage, "p_a")


# ---------- files ----------

def test_a_link_inside_the_project_folder_is_removed_as_a_link(database, client, storage, tmp_path):
    a_full_project(database, storage, "p_a")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep")
    (storage.project_dir(A, "p_a") / "results" / "s9").symlink_to(outside)
    assert delete(client, "p_a").status_code == 204
    assert nothing_left(database, storage, "p_a")
    assert (outside / "keep.txt").read_text() == "keep"


def test_a_link_on_the_way_is_not_followed_and_the_rows_still_go(database, client, storage, tmp_path):
    a_full_project(database, storage, "p_a")
    workspace = storage.root / "tenants" / A
    moved = tmp_path / "moved"
    workspace.rename(moved)
    workspace.symlink_to(moved)
    assert delete(client, "p_a").status_code == 204
    assert count(database, project, project.c.id == "p_a") == 0
    assert (moved / "projects" / "p_a" / "results" / "s2" / run_of("p_a") / "run.log").is_file()


# ---------- the examples, and one workspace, one tenant ----------

def test_the_examples_are_read_only_and_nothing_is_removed(database, client, storage):
    a_full_project(database, storage, "mesh-6", tenant=EXAMPLES)
    answer = delete(client, "mesh-6", tenant=EXAMPLES)
    assert answer.status_code == 400 and answer.json()["error"]["code"] == "bad_request"
    assert everything_kept(database, storage, "mesh-6", tenant=EXAMPLES)


def test_another_tenants_project_answers_404_and_nothing_is_removed(database, client, storage):
    a_full_project(database, storage, "p_a", tenant=A)
    add_job(database, "j-a-queued", "p_a", "queued", tenant=A)
    add_job(database, "j-a-running", "p_a", "running", tenant=A)
    answer = delete(client, "p_a", tenant=B)
    assert answer.status_code == 404
    assert answer.json() == delete(client, "p_never-existed", tenant=B).json()
    with database.connect() as connection:
        states = dict(connection.execute(sa.select(job.c.id, job.c.state).where(job.c.project == "p_a")).all())
        asked = connection.execute(sa.select(sa.func.count()).select_from(job)
                                   .where(job.c.cancel_requested.is_(True))).scalar()
    assert states["j-a-queued"] == "queued" and states["j-a-running"] == "running" and asked == 0
    assert count(database, project, project.c.id == "p_a", project.c.deleted.is_(None)) == 1
    assert count(database, run, run.c.project == "p_a") == 1
    assert (storage.run_dir(A, "p_a", "s2", run_of("p_a")) / "run.log").is_file()


def test_deleting_a_project_never_touches_another_tenants_rows_or_files(database, client, storage):
    a_full_project(database, storage, "p_a", tenant=A)
    a_full_project(database, storage, "p_b", tenant=B)
    # A row of B that names A's project id: it is B's, and A's delete leaves it.
    with database.begin() as connection:
        connection.execute(run.insert().values(tenant=B, run_id="r-b-on-a", project="p_a", study="S-2",
                                               corner="nominal", pack_version=1, bytes=4))
    assert delete(client, "p_a", tenant=A).status_code == 204
    assert everything_kept(database, storage, "p_b", tenant=B)
    assert count(database, run, run.c.run_id == "r-b-on-a") == 1


def test_a_tenant_that_is_not_a_workspace_id_answers_400(client):
    answer = delete(client, "p_a", tenant="not-a-uuid")
    assert answer.status_code == 400 and answer.json()["error"]["code"] == "bad_request"


def test_the_tenant_id_is_read_in_lower_case(database, client, storage):
    a_full_project(database, storage, "p_a")
    assert delete(client, "p_a", tenant=A.upper()).status_code == 204
    assert nothing_left(database, storage, "p_a")
