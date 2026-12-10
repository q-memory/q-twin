"""A database that does not answer is a 503 `unavailable` on every call that needs it (B§3: "503 not ready").

Every call the app serves is walked, so a call added later must be listed here. Health and workers keep their own
503; the registry and validate read no database and still answer. A database that answers but fails a query is not
"not answering": that stays a 500 `internal`. Needs no PostgreSQL: nothing listens at the app's database address.
"""
from pathlib import Path

import contract_tools
import psycopg
import pytest
import sqlalchemy as sa
from conftest import dev_settings
from fastapi.testclient import TestClient
from route_tools import fill, operations

from engine.app import create_app
from engine.db import unanswered
from qmemory_sim.packs import TEXT_FILES

A = "0b6f3d0e-5a51-4f0c-9d0e-3c1b2a4d5e6f"
PACK = Path(__file__).resolve().parent / "packs" / "demo-mesh-6"
UNAVAILABLE = {"error": {"code": "unavailable", "message": "The database is not answering"}}
# The calls that read no database: they answer as usual with it down.
NO_DATABASE = {("GET", "/v1/registry"): 200, ("POST", "/v1/packs/validate"): 200}


def files() -> dict[str, str]:
    return {key: (PACK / name).read_text(encoding="utf-8") for key, name in TEXT_FILES.items()}


def requests() -> dict[tuple[str, str], dict]:
    """A request each call would accept, up to the point where it reads the database."""
    tenant = {"tenant": A}
    project = {"tenant": A, "project": "p_x"}
    job = {"tenant": A, "project": "p_x", "pack_version": 1, "idempotency_key": "k", "study": "S-1",
           "corner": "nominal", "seeds": 1, "options": {}, "limits": {"run_max_s": 60}}
    return {
        ("GET", "/v1/health"): {},
        ("GET", "/v1/workers"): {},
        ("GET", "/v1/registry"): {},
        ("POST", "/v1/packs/validate"): {"json": {"files": files()}},
        ("GET", "/v1/projects"): {"params": tenant},
        ("POST", "/v1/projects"): {"json": {**tenant, "idempotency_key": "k", "name": "mesh", "from": "blank"}},
        ("GET", "/v1/projects/{project}"): {"params": tenant},
        ("PATCH", "/v1/projects/{project}"): {"json": {**tenant, "name": "mesh"}},
        ("GET", "/v1/projects/{project}/versions/{n}"): {"params": tenant},
        ("POST", "/v1/projects/{project}/versions"): {"json": {**tenant, "idempotency_key": "k", "files": files()}},
        ("GET", "/v1/jobs"): {"params": tenant},
        ("POST", "/v1/jobs"): {"json": job},
        ("GET", "/v1/jobs/{job_id}"): {"params": tenant},
        ("POST", "/v1/jobs/{job_id}/cancel"): {"json": tenant},
        ("GET", "/v1/runs"): {"params": tenant},
        ("GET", "/v1/runs/{run_id}"): {"params": project},
        ("GET", "/v1/runs/{run_id}/files/{name}"): {"params": project},
        ("GET", "/v1/examples"): {},
        ("GET", "/v1/examples/{name}"): {},
        ("GET", "/v1/tenants/{tenant}/usage"): {},
        ("GET", "/v1/tenants/{tenant}/projects/{project}/archive"): {},
        ("DELETE", "/v1/tenants/{tenant}/projects/{project}"): {},
        ("DELETE", "/v1/tenants/{tenant}"): {},
    }


@pytest.fixture
def down(auth):
    return TestClient(create_app(dev_settings()), headers=auth)    # nothing listens at its database address


def test_every_call_is_listed_here(down):
    assert set(operations(down.app)) == set(requests())


@pytest.mark.parametrize(("method", "path"), sorted(requests()))
def test_a_database_that_does_not_answer_is_a_503_on_every_call_that_needs_it(down, method, path):
    url = fill(path, project="p_x", n="1", job_id="j_x", run_id="r_x", name="results.csv", tenant=A)
    answer = down.request(method, url, **requests()[(method, path)])
    contract_tools.check(method, path, answer)
    expected = NO_DATABASE.get((method, path), 503)
    assert answer.status_code == expected, answer.text
    if expected == 503:
        assert answer.json() == UNAVAILABLE


def test_a_database_that_answers_but_fails_is_still_a_500(client, auth):
    # The stand-in database answers but has no project table: a fault of the engine, not an outage.
    answer = client.get("/v1/projects", params={"tenant": A}, headers=auth)
    assert answer.status_code == 500
    assert answer.json() == {"error": {"code": "internal", "message": "Internal error"}}


def _wrapped(error: Exception) -> sa.exc.DBAPIError:
    return sa.exc.OperationalError("SELECT 1", {}, error)


@pytest.mark.parametrize(("error", "expected"), [
    (_wrapped(psycopg.OperationalError("connection refused")), True),          # no server: no SQLSTATE
    (_wrapped(psycopg.errors.ConnectionFailure()), True),                       # class 08
    (_wrapped(psycopg.errors.AdminShutdown()), True),                           # 57P01, the server stopping
    (_wrapped(psycopg.errors.CannotConnectNow()), True),                        # 57P03, the server starting
    (sa.exc.TimeoutError("no connection in the pool in time"), True),
    (_wrapped(psycopg.errors.QueryCanceled()), False),                          # a statement timeout: a fault
    (sa.exc.ProgrammingError("SELECT 1", {}, psycopg.errors.UndefinedTable()), False),
    (_wrapped(Exception("sqlite: no such table")), False),                     # not a server's answer
])
def test_which_database_errors_mean_it_does_not_answer(error, expected):
    assert unanswered(error) is expected
