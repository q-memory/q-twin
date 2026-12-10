"""The tenant: a workspace id (a UUID) or the reserved `_examples`; every data route must take one."""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from route_tools import fill, operations

from engine import errors
from engine.errors import EngineError
from engine.tenancy import EXAMPLES, TenantPath, TenantQuery, valid_tenant

WORKSPACE = "0b6f3d0e-5a51-4f0c-9d0e-3c1b2a4d5e6f"
DATA_PARAMETERS = ("{project}", "{job_id}", "{run_id}")
NOT_A_TENANT = "not-a-tenant"


def calls_without_a_tenant(app: FastAPI, headers: dict | None = None) -> list[str]:
    """The calls that name a project, a job or a run and do not refuse a tenant that is not one.

    Each is sent a bad tenant in the query, the path and the body. A call that checks its tenant answers
    400 and names the tenant; one that does not is listed here.
    """
    client = TestClient(app)
    missing = []
    for method, path in operations(app):
        if not any(parameter in path for parameter in DATA_PARAMETERS):
            continue
        body = {"json": {"tenant": NOT_A_TENANT}} if method in ("POST", "PATCH", "PUT") else {}
        answer = client.request(method, fill(path, tenant=NOT_A_TENANT), params={"tenant": NOT_A_TENANT},
                                headers=headers, **body)
        if not (answer.status_code == 400 and "tenant" in answer.json()["error"]["message"]):
            missing.append(f"{method} {path}")
    return missing


def test_a_workspace_id_and_the_examples_tenant_are_valid():
    assert valid_tenant(WORKSPACE) == WORKSPACE
    assert valid_tenant(EXAMPLES) == "_examples"


def test_a_workspace_id_is_kept_in_lower_case():
    assert valid_tenant(WORKSPACE.upper()) == WORKSPACE


@pytest.mark.parametrize("bad", ["", "abc", "../" + WORKSPACE, WORKSPACE + "/x", "{" + WORKSPACE + "}",
                                 WORKSPACE.replace("-", ""), "_EXAMPLES", "_other", " " + WORKSPACE])
def test_anything_else_is_a_bad_request(bad):
    with pytest.raises(EngineError) as caught:
        valid_tenant(bad)
    assert (caught.value.status, caught.value.code) == (400, "bad_request")


def test_a_route_reads_the_tenant_from_the_query(app, client):
    @app.get("/_test/projects")
    def projects(tenant: TenantQuery):
        return {"tenant": tenant}

    assert client.get("/_test/projects", params={"tenant": WORKSPACE.upper()}).json() == {"tenant": WORKSPACE}
    refused = client.get("/_test/projects", params={"tenant": "someone"})
    assert refused.status_code == 400 and refused.json()["error"]["code"] == "bad_request"
    assert client.get("/_test/projects").status_code == 400


def test_a_route_reads_the_tenant_from_the_path(app, client):
    @app.get("/_test/tenants/{tenant}/usage")
    def usage(tenant: TenantPath):
        return {"tenant": tenant}

    assert client.get(f"/_test/tenants/{WORKSPACE}/usage").json() == {"tenant": WORKSPACE}
    assert client.get("/_test/tenants/someone/usage").status_code == 400


def test_a_data_route_without_a_tenant_is_reported():
    planted = FastAPI()
    errors.install(planted)

    @planted.get("/v1/projects/{project}")
    def unsafe(project: str):
        return {}

    @planted.get("/v1/jobs/{job_id}")
    def safe(job_id: str, tenant: TenantQuery):
        return {}

    @planted.delete("/v1/tenants/{tenant}/projects/{project}")
    def safe_too(project: str, tenant: TenantPath):
        return {}

    assert calls_without_a_tenant(planted) == ["GET /v1/projects/{project}"]


def test_every_data_route_of_the_engine_takes_a_tenant(app, auth):
    assert calls_without_a_tenant(app, auth) == []
