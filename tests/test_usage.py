"""GET /v1/tenants/{tenant}/usage (B§3.8): runs, run time and storage of one tenant, read from the tables only.
The tests insert the rows the worker will write (J-04, J-07). They need PostgreSQL."""
import json
import os
from datetime import UTC, datetime

import contract_tools
import pytest
import sqlalchemy
from conftest import dev_settings
from fastapi.testclient import TestClient

from engine.app import create_app
from engine.tables import job, pack_version, project, run

A = "0b6f3d0e-5a51-4f0c-9d0e-3c1b2a4d5e6f"
B = "7c1d2e3f-4a5b-4c6d-8e9f-0a1b2c3d4e5f"
EXAMPLES = "_examples"
PATH = "/v1/tenants/{tenant}/usage"
NAMES = ("readme", "design", "pdk", "profile", "bench", "gates")


def at(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


def texts(mark: str = "") -> dict:
    # "µ" is two bytes in UTF-8: storage counts bytes, not characters.
    return {name: f"{name}: µ{mark}\n" for name in NAMES}


def text_bytes(files: dict) -> int:
    return sum(len(value.encode()) for value in files.values())


@pytest.fixture
def db(database):
    return database


@pytest.fixture
def http(db, auth):
    app = create_app(dev_settings())
    app.state.db = db
    client = TestClient(app)

    def get(tenant: str, **params):
        params = {("from" if key == "start" else key): value for key, value in params.items()}
        answer = client.get(PATH.format(tenant=tenant), params=params, headers=auth)
        contract_tools.check("GET", PATH, answer)
        return answer

    return get


def usage(http, tenant: str, **params) -> dict:
    answer = http(tenant, **params)
    assert answer.status_code == 200, answer.text
    return answer.json()


def add_project(db, project_id, tenant=A, created="2026-11-01T00:00:00", deleted=None):
    with db.begin() as connection:
        connection.execute(project.insert().values(id=project_id, tenant=tenant, name="chip", created_from="blank",
                                                   created=at(created), deleted=deleted and at(deleted)))


def add_version(db, project_id, n, files=None, form_state=None):
    with db.begin() as connection:
        connection.execute(pack_version.insert().values(project_id=project_id, n=n, files=files or texts(str(n)),
                                                        form_state=form_state, validate={"ok": True}))


def add_job(db, job_id, project_id, tenant=A, state="done", started=None, run_s=None, created="2026-11-01T00:00:00"):
    with db.begin() as connection:
        connection.execute(job.insert().values(
            id=job_id, tenant=tenant, project=project_id, pack_version=1, study="S-2", corner="nominal", seeds=5,
            limits={"run_max_s": 600}, state=state, created=at(created), started=started and at(started),
            run_s=run_s))


def add_run(db, run_id, project_id, nbytes, tenant=A):
    with db.begin() as connection:
        connection.execute(run.insert().values(tenant=tenant, run_id=run_id, project=project_id, study="S-2",
                                               corner="nominal", pack_version=1, bytes=nbytes))


# ---------- the answer ----------

def test_a_tenant_with_nothing_answers_zeros(http):
    assert usage(http, A) == {"runs": 0, "run_s": 0, "storage_bytes": 0, "by_project": []}


def test_a_project_with_no_version_is_listed_with_zeros(db, http):
    add_project(db, "p_a")
    assert usage(http, A) == {"runs": 0, "run_s": 0, "storage_bytes": 0,
                              "by_project": [{"project": "p_a", "runs": 0, "run_s": 0, "storage_bytes": 0}]}


def test_storage_is_the_versions_texts_and_form_state_plus_the_runs_bytes(db, http):
    add_project(db, "p_a")
    form_state = {"step": "µ"}
    add_version(db, "p_a", 1)
    add_version(db, "p_a", 2, form_state=form_state)
    add_job(db, "j1", "p_a", started="2026-12-01T10:00:00", run_s=40)
    add_run(db, "r1", "p_a", 1000)
    add_run(db, "r2", "p_a", 234)
    # The form state is measured as its JSON text, as PostgreSQL writes it.
    expected = (text_bytes(texts("1")) + text_bytes(texts("2"))
                + len(json.dumps(form_state, ensure_ascii=False).encode()) + 1000 + 234)
    answer = usage(http, A)
    assert answer["storage_bytes"] == expected
    assert answer["by_project"] == [{"project": "p_a", "runs": 1, "run_s": 40, "storage_bytes": expected}]


def test_the_totals_are_the_sums_of_the_projects_oldest_project_first(db, http):
    add_project(db, "p_new", created="2026-11-05T00:00:00")
    add_project(db, "p_old", created="2026-11-01T00:00:00")
    add_version(db, "p_new", 1)
    add_version(db, "p_old", 1)
    add_job(db, "j1", "p_new", started="2026-12-01T10:00:00", run_s=10)
    add_job(db, "j2", "p_old", started="2026-12-02T10:00:00", run_s=20)
    add_job(db, "j3", "p_old", started="2026-12-03T10:00:00", run_s=30)
    add_run(db, "r1", "p_old", 500)
    answer = usage(http, A)
    assert [row["project"] for row in answer["by_project"]] == ["p_old", "p_new"]
    old, new = answer["by_project"]
    assert (old["runs"], old["run_s"], new["runs"], new["run_s"]) == (2, 50, 1, 10)
    assert old["storage_bytes"] == text_bytes(texts("1")) + 500
    assert (answer["runs"], answer["run_s"]) == (3, 60)
    assert answer["storage_bytes"] == sum(row["storage_bytes"] for row in answer["by_project"])


def test_runs_count_jobs_that_started_and_a_queued_job_is_not_counted(db, http):
    add_project(db, "p_a")
    add_version(db, "p_a", 1)
    add_job(db, "queued", "p_a", state="queued")
    add_job(db, "cancelled-in-queue", "p_a", state="cancelled")
    add_job(db, "running", "p_a", state="running", started="2026-12-01T10:00:00")       # no run_s yet
    add_job(db, "failed", "p_a", state="failed", started="2026-12-01T11:00:00", run_s=600)
    add_job(db, "done", "p_a", state="done", started="2026-12-01T12:00:00", run_s=45)
    answer = usage(http, A)
    assert (answer["runs"], answer["run_s"]) == (3, 645)


# ---------- the dates ----------

@pytest.fixture
def dated(db):
    add_project(db, "p_a")
    add_version(db, "p_a", 1)
    add_run(db, "r1", "p_a", 100)
    # Created on one day, started on the next: the start counts.
    add_job(db, "before", "p_a", created="2026-11-30T23:00:00", started="2026-11-30T23:59:59", run_s=1)
    add_job(db, "first", "p_a", created="2026-11-30T23:30:00", started="2026-12-01T00:00:00", run_s=10)
    add_job(db, "last", "p_a", created="2026-12-10T10:00:00", started="2026-12-10T23:59:59", run_s=100)
    add_job(db, "after", "p_a", created="2026-12-10T23:59:00", started="2026-12-11T00:00:00", run_s=1000)
    return text_bytes(texts("1")) + 100


def test_from_and_to_are_utc_days_both_included(dated, http):
    answer = usage(http, A, start="2026-12-01", to="2026-12-10")
    assert (answer["runs"], answer["run_s"]) == (2, 110)
    assert answer["by_project"][0]["runs"] == 2


def test_one_day(dated, http):
    assert usage(http, A, start="2026-12-10", to="2026-12-10")["run_s"] == 100


def test_only_from_or_only_to(dated, http):
    assert usage(http, A, start="2026-12-01")["run_s"] == 1110
    assert usage(http, A, to="2026-11-30")["run_s"] == 1


def test_no_dates_is_all_time(dated, http):
    assert usage(http, A)["run_s"] == 1111


def test_storage_is_what_is_stored_now_whatever_the_dates(dated, http):
    assert usage(http, A, start="2030-01-01")["storage_bytes"] == dated
    assert usage(http, A, start="2030-01-01")["by_project"][0]["storage_bytes"] == dated
    assert usage(http, A, to="2000-01-01")["storage_bytes"] == dated


@pytest.mark.parametrize("params, path", [
    ({"start": "2026-13-01"}, "from"),
    ({"start": "yesterday"}, "from"),
    ({"start": "20261201"}, "from"),
    ({"start": "2026-12-01T00:00:00Z"}, "from"),
    ({"to": "2026-02-30"}, "to"),
    ({"start": ""}, "from"),
    ({"start": "2026-12-10", "to": "2026-12-01"}, "to"),
])
def test_a_bad_date_answers_400_with_details(http, params, path):
    answer = http(A, **params)
    assert answer.status_code == 400
    error = answer.json()["error"]
    assert error["code"] == "bad_request"
    assert [(d["file"], d["path"]) for d in error["details"]] == [("request", path)]
    assert error["message"] == error["details"][0]["message"]


# ---------- what is left out ----------

def test_a_deleted_project_counts_for_nothing(db, http):
    add_project(db, "p_live")
    add_version(db, "p_live", 1)
    add_project(db, "p_gone", deleted="2026-12-05T00:00:00")
    add_version(db, "p_gone", 1)
    add_job(db, "j_gone", "p_gone", started="2026-12-01T10:00:00", run_s=99)
    add_run(db, "r_gone", "p_gone", 5000)
    answer = usage(http, A)
    assert answer == {"runs": 0, "run_s": 0, "storage_bytes": text_bytes(texts("1")),
                      "by_project": [{"project": "p_live", "runs": 0, "run_s": 0,
                                      "storage_bytes": text_bytes(texts("1"))}]}


def test_a_tenant_never_sees_another_tenants_rows(db, http):
    """One workspace, one tenant: B's projects, versions, jobs and runs never reach A's numbers, nor do rows of B
    that name A's project."""
    add_project(db, "p_a", tenant=A)
    add_version(db, "p_a", 1)
    add_job(db, "ja", "p_a", tenant=A, started="2026-12-01T10:00:00", run_s=7)
    add_run(db, "ra", "p_a", 70, tenant=A)
    add_project(db, "p_b", tenant=B)
    add_version(db, "p_b", 1, files=texts("a much longer text of the other tenant"))
    add_job(db, "jb", "p_b", tenant=B, started="2026-12-01T10:00:00", run_s=500)
    add_run(db, "rb", "p_b", 90000, tenant=B)
    # Rows of B that point at A's project, and rows of A that point at B's: neither side counts them.
    add_job(db, "jb-on-a", "p_a", tenant=B, started="2026-12-01T10:00:00", run_s=3000)
    add_run(db, "rb-on-a", "p_a", 800000, tenant=B)
    add_job(db, "ja-on-b", "p_b", tenant=A, started="2026-12-01T10:00:00", run_s=40000)
    add_run(db, "ra-on-b", "p_b", 6000000, tenant=A)

    own_a = text_bytes(texts("1")) + 70
    assert usage(http, A) == {"runs": 1, "run_s": 7, "storage_bytes": own_a,
                              "by_project": [{"project": "p_a", "runs": 1, "run_s": 7, "storage_bytes": own_a}]}
    own_b = text_bytes(texts("a much longer text of the other tenant")) + 90000
    assert usage(http, B) == {"runs": 1, "run_s": 500, "storage_bytes": own_b,
                              "by_project": [{"project": "p_b", "runs": 1, "run_s": 500, "storage_bytes": own_b}]}


def test_examples_answers_as_any_tenant(db, http):
    add_project(db, "mesh-6", tenant=EXAMPLES)
    add_version(db, "mesh-6", 1)
    add_job(db, "jx", "mesh-6", tenant=EXAMPLES, started="2026-12-01T10:00:00", run_s=12)
    add_run(db, "rx", "mesh-6", 300, tenant=EXAMPLES)
    stored = text_bytes(texts("1")) + 300
    assert usage(http, EXAMPLES) == {"runs": 1, "run_s": 12, "storage_bytes": stored,
                                     "by_project": [{"project": "mesh-6", "runs": 1, "run_s": 12,
                                                     "storage_bytes": stored}]}
    assert usage(http, A)["by_project"] == []


def test_a_tenant_that_is_not_a_workspace_id_answers_400(http):
    answer = http("not-a-uuid")
    assert answer.status_code == 400
    assert answer.json()["error"]["code"] == "bad_request"


def test_the_tenant_id_is_read_in_lower_case(db, http):
    add_project(db, "p_a")
    assert usage(http, A.upper())["by_project"][0]["project"] == "p_a"


# ---------- fast on a large tenant ----------

def test_the_number_of_queries_does_not_grow_with_the_rows(db, http):
    """Web asks once a minute: the answer is a few aggregate queries, never one per project, version or run."""
    with db.begin() as connection:
        connection.execute(project.insert(), [{"id": f"p_{i}", "tenant": A, "name": "chip", "created_from": "blank"}
                                              for i in range(40)])
        connection.execute(pack_version.insert(), [{"project_id": f"p_{i}", "n": n, "files": texts(), "validate": {}}
                                                   for i in range(40) for n in (1, 2, 3)])
        connection.execute(run.insert(), [{"tenant": A, "run_id": f"r_{i}_{k}", "project": f"p_{i}", "study": "S-2",
                                           "corner": "nominal", "pack_version": 1, "bytes": 10}
                                          for i in range(40) for k in range(25)])
    statements = []

    def seen(connection, cursor, statement, *rest):
        statements.append(statement)

    sqlalchemy.event.listen(db, "before_cursor_execute", seen)
    try:
        answer = usage(http, A)
    finally:
        sqlalchemy.event.remove(db, "before_cursor_execute", seen)
    assert answer["storage_bytes"] == 40 * (3 * text_bytes(texts()) + 25 * 10)
    assert len(answer["by_project"]) == 40
    assert len(statements) <= 4


def test_usage_opens_no_file_on_a_tenant_with_many_runs(db, http, monkeypatch):
    """The bytes come from the `run` rows: with every way of reading the data root made to fail, a tenant with
    two thousand runs still answers, at once and right."""
    from engine import readers
    from engine.storage import Storage

    with db.begin() as connection:
        connection.execute(project.insert(), [{"id": f"p_{i}", "tenant": A, "name": "chip", "created_from": "blank"}
                                              for i in range(20)])
        connection.execute(run.insert(), [{"tenant": A, "run_id": f"r_{i}_{k}", "project": f"p_{i}", "study": "S-2",
                                           "corner": "nominal", "pack_version": 1, "bytes": 1000 + k}
                                          for i in range(20) for k in range(100)])

    def no_file(*args, **kwargs):
        raise AssertionError("usage read the data root")

    for owner, name in ((Storage, "entries"), (Storage, "tree_bytes"), (Storage, "open_file"), (readers, "_files"),
                        (readers, "read_header"), (readers, "run_bytes"), (os, "listdir"), (os, "scandir"),
                        (os, "walk")):
        monkeypatch.setattr(owner, name, no_file)
    answer = usage(http, A)
    assert answer["storage_bytes"] == 20 * sum(1000 + k for k in range(100))
    assert len(answer["by_project"]) == 20
