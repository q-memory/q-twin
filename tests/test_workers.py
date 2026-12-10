"""GET /v1/workers and the worker numbers in GET /v1/health: read from the `worker` and `job` tables.
The tests that insert rows need PostgreSQL."""
from datetime import UTC, datetime, timedelta, timezone

import contract_tools
import pytest
import sqlalchemy
from conftest import dev_settings
from fastapi.testclient import TestClient

from engine.app import create_app
from engine.tables import job, pack_version, project, worker
from engine.worker_status import utc_text

A = "0b6f3d0e-5a51-4f0c-9d0e-3c1b2a4d5e6f"
FILES = {name: "" for name in ("readme", "design", "pdk", "profile", "bench", "gates")}


def client_on(db, **settings) -> TestClient:
    app = create_app(dev_settings(**settings))
    app.state.db = db
    return TestClient(app)


@pytest.fixture
def db(database):
    with database.begin() as connection:
        connection.execute(project.insert().values(id="chip-a", tenant=A, name="chip", created_from="blank"))
        connection.execute(pack_version.insert().values(project_id="chip-a", n=1, files=FILES, validate={"ok": True}))
    return database


def add_worker(db, worker_id, state="idle", job_id=None, silent_s=0, since=None):
    """A worker row whose last heartbeat was `silent_s` seconds ago by the database's clock."""
    heartbeat = sqlalchemy.func.now() - sqlalchemy.literal(timedelta(seconds=silent_s), sqlalchemy.Interval)
    values = {"id": worker_id, "state": state, "job_id": job_id, "heartbeat": heartbeat}
    if since is not None:
        values["since"] = since
    with db.begin() as connection:
        connection.execute(worker.insert().values(**values))


def add_job(db, job_id, state="queued", **more):
    with db.begin() as connection:
        connection.execute(job.insert().values(id=job_id, tenant=A, project="chip-a", pack_version=1, study="S-2",
                                               corner="nominal", seeds=5, limits={"run_max_s": 600}, state=state,
                                               **more))


def health(db, **settings) -> dict:
    answer = client_on(db, **settings).get("/v1/health", headers={"Authorization": "Bearer dev-only-token"})
    assert answer.status_code == 200, answer.text
    contract_tools.check("GET", "/v1/health", answer)
    return answer.json()


def workers(db, auth) -> list[dict]:
    answer = client_on(db).get("/v1/workers", headers=auth)
    assert answer.status_code == 200, answer.text
    contract_tools.check("GET", "/v1/workers", answer)
    return answer.json()


# GET /v1/workers.

def test_no_worker_is_an_empty_list(db, auth):
    assert workers(db, auth) == []


def test_each_worker_is_listed_with_its_state_job_and_since(db, auth):
    add_job(db, "job-1", state="running", worker_id="w-b")
    since = datetime(2026, 12, 10, 9, 30, tzinfo=UTC)
    add_worker(db, "w-b", state="busy", job_id="job-1", since=since)
    add_worker(db, "w-a", since=since - timedelta(hours=1))
    assert workers(db, auth) == [
        {"id": "w-a", "state": "idle", "job_id": None, "since": "2026-12-10T08:30:00+00:00"},
        {"id": "w-b", "state": "busy", "job_id": "job-1", "since": "2026-12-10T09:30:00+00:00"},
    ]


def test_a_silent_worker_is_still_listed(db, auth):
    """The list is the table; whether a worker is alive is health's count."""
    add_worker(db, "w-gone", silent_s=3600)
    assert [w["id"] for w in workers(db, auth)] == ["w-gone"]


def test_the_list_names_no_tenant_and_no_project(db, auth):
    add_job(db, "job-1", state="running", worker_id="w-1")
    add_worker(db, "w-1", state="busy", job_id="job-1")
    answer = client_on(db).get("/v1/workers", headers=auth)
    assert A not in answer.text and "chip-a" not in answer.text
    assert set(answer.json()[0]) == {"id", "state", "job_id", "since"}


def test_workers_need_the_token(client):
    answer = client.get("/v1/workers")
    assert answer.status_code == 401
    contract_tools.check("GET", "/v1/workers", answer)


def test_workers_answer_503_when_the_database_does_not_answer(auth):
    answer = TestClient(create_app(dev_settings())).get("/v1/workers", headers=auth)  # never reachable
    assert answer.status_code == 503
    assert answer.json() == {"error": {"code": "unavailable", "message": "The database is not answering"}}
    contract_tools.check("GET", "/v1/workers", answer)


def test_a_time_is_written_in_utc_with_its_zone():
    two_hours_east = timezone(timedelta(hours=2))
    assert utc_text(datetime(2026, 12, 10, 11, 30, tzinfo=two_hours_east)) == "2026-12-10T09:30:00+00:00"


# GET /v1/health: workers_alive.

def test_no_worker_means_none_alive(db):
    assert health(db)["workers_alive"] == 0


def test_a_worker_with_a_fresh_heartbeat_is_alive_and_a_silent_one_is_not(db):
    add_worker(db, "w-now")
    add_worker(db, "w-recent", state="busy", silent_s=25)
    add_worker(db, "w-silent", silent_s=61)        # past the default timeout of 60 seconds
    add_worker(db, "w-long-gone", silent_s=3600)
    assert health(db)["workers_alive"] == 2


def test_the_timeout_comes_from_the_settings(db):
    add_worker(db, "w-now")
    add_worker(db, "w-silent", silent_s=90)
    assert health(db)["workers_alive"] == 1
    assert health(db, QTWIN_WORKER_LOST_S="120")["workers_alive"] == 2
    assert health(db, QTWIN_WORKER_HEARTBEAT_S="2", QTWIN_WORKER_LOST_S="5")["workers_alive"] == 1


# GET /v1/health: queue_length.

def test_an_empty_queue_has_length_zero(db):
    assert health(db)["queue_length"] == 0


def test_the_queue_counts_waiting_jobs_only(db):
    add_job(db, "q1")
    add_job(db, "q2")
    add_job(db, "q-cancel", cancel_requested=True)   # never claimed, so it does not wait
    add_job(db, "r1", state="running", worker_id="w-1")
    add_job(db, "d1", state="done")
    add_job(db, "f1", state="failed", reason="study_error")
    add_job(db, "c1", state="cancelled")
    assert health(db)["queue_length"] == 2


# GET /v1/health on a database that answers but was never migrated.

def test_health_answers_503_when_the_tables_are_missing(empty_database, auth):
    answer = client_on(empty_database).get("/v1/health", headers=auth)
    assert answer.status_code == 503
    assert answer.json()["error"]["code"] == "unavailable"
    contract_tools.check("GET", "/v1/health", answer)
