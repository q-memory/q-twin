"""DELETE /v1/tenants/{tenant} (B§3.8): a workspace goes with every row and every file of it; safe to repeat.

Jobs are cancelled by state first, as for one project (U-03): a queued job is cancelled, a running one is asked to
stop (`cancel_requested`). What a running job still needs stays, hidden, until the worker has stopped it and calls
`purge_tenant`. Needs PostgreSQL. The tests insert the rows the worker will write (J-04, J-07).
"""
from concurrent.futures import ThreadPoolExecutor

import contract_tools
import pytest
import sqlalchemy as sa
from conftest import dev_settings
from fastapi.testclient import TestClient
from test_delete_project import (
    EXAMPLES,
    A,
    B,
    a_full_project,
    add_job,
    add_job_pack,
    add_project,
    answer_of,
    count,
    everything_kept,
    run_of,
    with_headers,
)

from engine.app import create_app
from engine.deletion import purge_tenant
from engine.storage import Storage
from engine.tables import job, pack_version, project, run, usage_event

PATH = "/v1/tenants/{tenant}"
NEVER = "3d4c5b6a-7f8e-4a9b-8c7d-6e5f4a3b2c1d"


@pytest.fixture
def storage(tmp_path):
    return Storage(tmp_path / "data")


@pytest.fixture
def client(database, database_url, auth, storage):
    app = create_app(dev_settings(QTWIN_ENGINE_DATABASE_URL=database_url, QTWIN_DATA=str(storage.root)))
    app.state.db = database
    return TestClient(app, headers=auth)


def delete(client, tenant=A):
    answer = client.delete(PATH.format(tenant=tenant))
    contract_tools.check("DELETE", PATH, answer)
    return answer


def rows_of(db, tenant) -> int:
    """Every row the tenant holds, its usage events included (D-B-9: they go with the workspace)."""
    with db.connect() as connection:
        owned = sa.select(project.c.id).where(project.c.tenant == tenant)
        return sum(connection.execute(sa.select(sa.func.count()).select_from(table).where(where)).scalar()
                   for table, where in ((project, project.c.tenant == tenant),
                                        (pack_version, pack_version.c.project_id.in_(owned)),
                                        (job, job.c.tenant == tenant),
                                        (run, run.c.tenant == tenant),
                                        (usage_event, usage_event.c.tenant == tenant)))


def nothing_left(db, storage, tenant=A) -> bool:
    return rows_of(db, tenant) == 0 and not (storage.root / "tenants" / tenant).exists()


def a_workspace(db, storage, tenant, *project_ids):
    for project_id in project_ids:
        a_full_project(db, storage, project_id, tenant=tenant)


def job_folders(storage, *project_ids) -> list:
    return [storage.root / "jobs" / f"{project_id}-{state}" for project_id in project_ids
            for state in ("done", "failed", "cancelled")]


# ---------- the delete ----------

def test_a_workspace_goes_with_every_row_and_every_file(database, client, storage):
    a_workspace(database, storage, A, "p_a1", "p_a2")
    answer = delete(client)
    assert answer.status_code == 204 and answer.content == b""
    assert nothing_left(database, storage)
    assert not any(folder.exists() for folder in job_folders(storage, "p_a1", "p_a2"))
    assert client.get("/v1/projects", params={"tenant": A}).json() == []


def test_it_is_safe_to_repeat(database, client, storage):
    a_workspace(database, storage, A, "p_a1")
    assert delete(client).status_code == 204
    again = delete(client)
    assert again.status_code == 204 and again.content == b""
    assert nothing_left(database, storage)


def test_a_workspace_that_never_held_anything_answers_204(client):
    answer = delete(client, NEVER)
    assert answer.status_code == 204 and answer.content == b""


def test_a_project_deleted_before_goes_too(database, client, storage):
    a_workspace(database, storage, A, "p_a1", "p_a2")
    assert client.delete(f"/v1/tenants/{A}/projects/p_a1").status_code == 204
    assert delete(client).status_code == 204
    assert nothing_left(database, storage)


def test_a_run_row_or_a_folder_of_no_project_goes_too(database, client, storage):
    """The run index can be rebuilt from the folders, so a run row may name a project that has no row."""
    with database.begin() as connection:
        connection.execute(run.insert().values(tenant=A, run_id="r-lost", project="p_lost", study="S-2",
                                               corner="nominal", pack_version=1, bytes=4))
    folder = storage.run_dir(A, "p_lost", "s2", run_of("p_lost"))
    folder.mkdir(parents=True)
    (folder / "run.log").write_text("done\n")
    assert delete(client).status_code == 204
    assert nothing_left(database, storage)


def test_usage_events_go_with_the_workspace(database, client, storage):
    """D-B-9 (founder): an account delete removes everything, the run-time record included (ACC-07)."""
    a_workspace(database, storage, A, "p_a1")
    delete(client)
    assert count(database, usage_event, usage_event.c.tenant == A) == 0


def test_two_deletes_at_once_both_answer_204(database, client, storage):
    a_workspace(database, storage, A, "p_a1", "p_a2")
    with ThreadPoolExecutor(2) as pool:
        codes = list(pool.map(lambda _: delete(client).status_code, range(2)))
    assert codes == [204, 204]
    assert nothing_left(database, storage)


def test_after_a_workspace_delete_no_call_shows_anything_of_it(database, client, storage):
    """The reference case `test_delete_tenant`, over HTTP: every list of the workspace is empty, its usage is zeros,
    its archives are 404; the other workspace's project, runs and archive are all still there."""
    a_workspace(database, storage, A, "p_a1", "p_a2")
    a_workspace(database, storage, B, "p_b1")
    with_headers(database, A)
    with_headers(database, B)
    assert delete(client, A).status_code == 204
    assert answer_of(client, "GET", "/v1/projects", "/v1/projects", tenant=A).json() == []
    assert answer_of(client, "GET", "/v1/runs", "/v1/runs", tenant=A).json() == []
    usage = answer_of(client, "GET", "/v1/tenants/{tenant}/usage", f"/v1/tenants/{A}/usage").json()
    assert usage == {"runs": 0, "run_s": 0, "storage_bytes": 0, "by_project": []}
    for project_id in ("p_a1", "p_a2"):
        assert answer_of(client, "GET", "/v1/tenants/{tenant}/projects/{project}/archive",
                         f"/v1/tenants/{A}/projects/{project_id}/archive").status_code == 404
    assert [p["project_id"] for p in answer_of(client, "GET", "/v1/projects", "/v1/projects", tenant=B).json()] \
        == ["p_b1"]
    assert [r["run_id"] for r in answer_of(client, "GET", "/v1/runs", "/v1/runs", tenant=B).json()] \
        == [run_of("p_b1")]
    assert answer_of(client, "GET", "/v1/tenants/{tenant}/projects/{project}/archive",
                     f"/v1/tenants/{B}/projects/p_b1/archive").status_code == 200
    assert delete(client, A).status_code == 204
    assert delete(client, NEVER).status_code == 204


# ---------- jobs: cancelled by state ----------

def test_a_queued_job_is_cancelled_and_removed(database, client, storage):
    add_project(database, "p_a1")
    add_job(database, "j-queued", "p_a1", "queued")
    delete(client)
    assert nothing_left(database, storage)


def test_a_running_job_is_asked_to_stop_and_keeps_what_it_needs(database, client, storage):
    a_workspace(database, storage, A, "p_a1", "p_a2")
    add_job(database, "j-running", "p_a1", "running", n=2)
    add_job_pack(storage, "j-running")
    assert delete(client).status_code == 204

    with database.connect() as connection:
        left = connection.execute(sa.select(job.c.id, job.c.state, job.c.cancel_requested)
                                  .where(job.c.tenant == A)).all()
        versions = connection.execute(sa.select(pack_version.c.project_id, pack_version.c.n)).all()
    assert [tuple(row) for row in left] == [("j-running", "running", True)]
    assert [tuple(row) for row in versions] == [("p_a1", 2)]
    assert count(database, project, project.c.tenant == A) == 1
    assert count(database, run, run.c.tenant == A) == 0
    assert storage.job_pack_dir("j-running").is_dir()
    assert not any(folder.exists() for folder in job_folders(storage, "p_a1", "p_a2"))
    assert not storage.project_dir(A, "p_a2").exists()
    # Gone for the user already, and a second delete still answers 204 and keeps what the job needs.
    assert client.get("/v1/projects", params={"tenant": A}).json() == []
    assert client.get(f"/v1/tenants/{A}/usage").json()["by_project"] == []
    assert delete(client).status_code == 204
    assert count(database, job, job.c.id == "j-running") == 1


def test_the_worker_removes_the_rest_once_the_job_has_stopped(database, client, storage):
    a_workspace(database, storage, A, "p_a1")
    add_job(database, "j-running", "p_a1", "running", n=2)
    add_job_pack(storage, "j-running")
    delete(client)
    # Still running: purging keeps what the job needs.
    assert purge_tenant(database, storage, A) is False
    assert count(database, job, job.c.id == "j-running") == 1
    assert (storage.root / "tenants" / A).is_dir()
    # The worker stops the job (J-05), then purges.
    with database.begin() as connection:
        connection.execute(job.update().where(job.c.id == "j-running").values(state="cancelled"))
    assert purge_tenant(database, storage, A) is True
    assert nothing_left(database, storage)
    assert not (storage.root / "jobs" / "j-running").exists()
    assert purge_tenant(database, storage, A) is True


def test_the_workspace_delete_is_remembered_on_every_project_row_until_the_purge(database, client, storage):
    """The mark lives in the database, so a worker that starts again still purges the usage events (D-B-9)."""
    a_workspace(database, storage, A, "p_a1")
    add_project(database, "p_a2")
    add_job(database, "j-a2", "p_a2", "running")
    assert client.delete(f"/v1/tenants/{A}/projects/p_a2").status_code == 204   # kept, deleted, for its job
    add_job(database, "j-running", "p_a1", "running", n=2)
    delete(client)
    with database.connect() as connection:
        marks = connection.execute(sa.select(project.c.workspace_deleted).where(project.c.tenant == A)).all()
    assert len(marks) == 2 and all(mark.workspace_deleted is not None for mark in marks)
    assert count(database, usage_event, usage_event.c.tenant == A) > 0
    with database.begin() as connection:
        connection.execute(job.update().where(job.c.id == "j-running").values(state="cancelled"))
    assert purge_tenant(database, storage, A) is False                          # j-a2 still runs
    assert count(database, usage_event, usage_event.c.tenant == A) > 0
    with database.begin() as connection:
        connection.execute(job.update().where(job.c.id == "j-a2").values(state="cancelled"))
    assert purge_tenant(database, storage, A) is True
    assert nothing_left(database, storage)


def test_a_project_delete_marks_no_workspace(database, client, storage):
    a_workspace(database, storage, A, "p_a1")
    add_job(database, "j-running", "p_a1", "running", n=2)
    assert client.delete(f"/v1/tenants/{A}/projects/p_a1").status_code == 204
    with database.connect() as connection:
        assert connection.execute(sa.select(project.c.workspace_deleted)).scalar_one() is None


def test_purge_leaves_a_workspace_with_a_live_project_alone(database, storage):
    a_workspace(database, storage, A, "p_a1")
    assert purge_tenant(database, storage, A) is False
    assert everything_kept(database, storage, "p_a1")


def test_purge_never_touches_the_examples(database, storage):
    a_full_project(database, storage, "mesh-6", tenant=EXAMPLES)
    assert purge_tenant(database, storage, EXAMPLES) is False
    assert everything_kept(database, storage, "mesh-6", tenant=EXAMPLES)


# ---------- files ----------

def test_a_link_inside_the_workspace_is_removed_as_a_link(database, client, storage, tmp_path):
    a_workspace(database, storage, A, "p_a1")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep")
    (storage.root / "tenants" / A / "projects" / "p_link").symlink_to(outside)
    assert delete(client).status_code == 204
    assert nothing_left(database, storage)
    assert (outside / "keep.txt").read_text() == "keep"


def test_a_linked_workspace_folder_is_not_followed_and_the_rows_still_go(database, client, storage, tmp_path):
    a_workspace(database, storage, A, "p_a1")
    workspace = storage.root / "tenants" / A
    moved = tmp_path / "moved"
    workspace.rename(moved)
    workspace.symlink_to(moved)
    assert delete(client).status_code == 204
    assert nothing_left(database, storage)
    assert (moved / "projects" / "p_a1" / "results" / "s2" / run_of("p_a1") / "run.log").is_file()


# ---------- the examples, and one workspace, one tenant ----------

def test_the_examples_are_read_only_and_nothing_is_removed(database, client, storage):
    """D-B-10, built as (a) for now: 400, the same rule as every other write."""
    a_full_project(database, storage, "mesh-6", tenant=EXAMPLES)
    answer = delete(client, EXAMPLES)
    assert answer.status_code == 400 and answer.json()["error"]["code"] == "bad_request"
    assert everything_kept(database, storage, "mesh-6", tenant=EXAMPLES)


def test_deleting_a_workspace_never_touches_another_tenants_rows_or_files(database, client, storage):
    a_workspace(database, storage, A, "p_a1", "p_a2")
    a_workspace(database, storage, B, "p_b1", "p_b2")
    add_job(database, "j-b-queued", "p_b1", "queued", tenant=B)
    add_job(database, "j-b-running", "p_b1", "running", tenant=B)
    a_full_project(database, storage, "mesh-6", tenant=EXAMPLES)
    # Rows of B that name A's project ids: they are B's, and A's delete leaves them.
    with database.begin() as connection:
        connection.execute(run.insert().values(tenant=B, run_id="r-b-on-a", project="p_a1", study="S-2",
                                               corner="nominal", pack_version=1, bytes=4))
    assert delete(client, A).status_code == 204
    assert nothing_left(database, storage, A)

    assert everything_kept(database, storage, "p_b2", tenant=B)
    assert everything_kept(database, storage, "mesh-6", tenant=EXAMPLES)
    with database.connect() as connection:
        states = dict(connection.execute(sa.select(job.c.id, job.c.state).where(job.c.project == "p_b1")).all())
        asked = connection.execute(sa.select(sa.func.count()).select_from(job)
                                   .where(job.c.cancel_requested.is_(True))).scalar()
    assert states["j-b-queued"] == "queued" and states["j-b-running"] == "running" and asked == 0
    assert count(database, project, project.c.id == "p_b1", project.c.deleted.is_(None)) == 1
    assert count(database, pack_version, pack_version.c.project_id == "p_b1") == 2
    assert count(database, run, run.c.run_id == "r-b-on-a") == 1
    assert (storage.run_dir(B, "p_b1", "s2", run_of("p_b1")) / "run.log").is_file()
    assert all(folder.is_dir() for folder in job_folders(storage, "p_b1", "p_b2"))
    assert count(database, usage_event, usage_event.c.tenant == B) == 8


def test_deleting_an_empty_workspace_leaves_the_others_alone(database, client, storage):
    a_workspace(database, storage, A, "p_a1")
    assert delete(client, NEVER).status_code == 204
    assert everything_kept(database, storage, "p_a1")


def test_a_tenant_that_is_not_a_workspace_id_answers_400(database, client, storage):
    a_workspace(database, storage, A, "p_a1")
    answer = delete(client, "not-a-uuid")
    assert answer.status_code == 400 and answer.json()["error"]["code"] == "bad_request"
    assert everything_kept(database, storage, "p_a1")


def test_the_tenant_id_is_read_in_lower_case(database, client, storage):
    a_workspace(database, storage, A, "p_a1")
    assert delete(client, A.upper()).status_code == 204
    assert nothing_left(database, storage)
