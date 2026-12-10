"""The engine against its contract: answers match their schema, and no call is outside it."""
import contract_tools
import jsonschema
import pytest
from conftest import dev_settings
from fastapi.testclient import TestClient
from route_tools import operations

from engine.app import create_app

# The calls of the contract that the engine does not serve yet. A call leaves this list in the task that
# builds it; from phase W on the list is empty, except the two sources calls (after launch).
NOT_BUILT = contract_tools.calls() - {("GET", "/v1/health"), ("GET", "/v1/workers")}
NOT_BUILT -= {("GET", "/v1/projects"), ("POST", "/v1/projects"), ("GET", "/v1/projects/{project}"),
              ("PATCH", "/v1/projects/{project}")}
NOT_BUILT -= {("GET", "/v1/tenants/{tenant}/usage"), ("DELETE", "/v1/tenants/{tenant}/projects/{project}"),
              ("DELETE", "/v1/tenants/{tenant}"), ("GET", "/v1/tenants/{tenant}/projects/{project}/archive")}
NOT_BUILT -= {("GET", "/v1/runs"), ("GET", "/v1/runs/{run_id}"), ("GET", "/v1/runs/{run_id}/files/{name}")}
NOT_BUILT -= {("GET", "/v1/registry")}
NOT_BUILT -= {("POST", "/v1/packs/validate"), ("GET", "/v1/projects/{project}/versions/{n}"),
              ("POST", "/v1/projects/{project}/versions")}
NOT_BUILT -= {("POST", "/v1/jobs"), ("GET", "/v1/jobs"), ("GET", "/v1/jobs/{job_id}"),
              ("POST", "/v1/jobs/{job_id}/cancel")}
NOT_BUILT -= {("GET", "/v1/examples"), ("GET", "/v1/examples/{name}")}


def served(app) -> set[tuple[str, str]]:
    return set(operations(app))


def test_the_contract_has_25_calls():
    assert len(contract_tools.calls()) == 25


def test_the_engine_serves_no_call_outside_the_contract(app):
    assert served(app) - contract_tools.calls() == set()


def test_the_calls_not_built_yet_are_exactly_the_listed_ones(app):
    assert contract_tools.calls() - served(app) == NOT_BUILT


def test_health_matches_the_contract(client, auth):
    contract_tools.check("GET", "/v1/health", client.get("/v1/health", headers=auth))


def test_the_error_answers_match_the_contract(client, auth):
    contract_tools.check("GET", "/v1/health", client.get("/v1/health"))  # 401
    down = TestClient(create_app(dev_settings()))
    contract_tools.check("GET", "/v1/health", down.get("/v1/health", headers=auth))  # 503


def test_workers_match_the_contract(client, auth):
    contract_tools.check("GET", "/v1/workers", client.get("/v1/workers", headers=auth))
    contract_tools.check("GET", "/v1/workers", client.get("/v1/workers"))  # 401


def test_the_registry_matches_the_contract(client, auth):
    contract_tools.check("GET", "/v1/registry", client.get("/v1/registry", headers=auth))
    contract_tools.check("GET", "/v1/registry", client.get("/v1/registry"))  # 401


def test_validate_matches_the_contract(client, auth):
    blank = dict.fromkeys(("readme", "design", "pdk", "profile", "bench", "gates"), "")
    contract_tools.check("POST", "/v1/packs/validate", client.post("/v1/packs/validate", json={"files": blank},
                                                                   headers=auth))            # 200, ok false
    contract_tools.check("POST", "/v1/packs/validate", client.post("/v1/packs/validate", json={"files": {}},
                                                                   headers=auth))            # 400
    contract_tools.check("POST", "/v1/packs/validate", client.post("/v1/packs/validate", json={"files": blank}))


def test_an_answer_that_breaks_the_contract_is_caught():
    class Broken:
        status_code = 200

        def json(self):
            return {"api_version": "1"}

    with pytest.raises(jsonschema.ValidationError):
        contract_tools.check("GET", "/v1/health", Broken())
