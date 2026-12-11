"""W-01: the published contract itself. Each call is named by web's client method, lists the token's 401, and
lists every error status with the one Error shape; the answers are checked by the step tests through
`contract_tools.check`, which fails on a status a call does not list."""
from __future__ import annotations

import re
from types import MappingProxyType

import contract_tools
import jsonschema
import pytest

CONTRACT = contract_tools.CONTRACT
REPO = __import__("pathlib").Path(__file__).resolve().parent.parent
#: Web's client method of each call (the reference fake engine's method names).
METHOD_NAMES = {
    ("GET", "/v1/health"): "health",
    ("GET", "/v1/workers"): "workers",
    ("GET", "/v1/registry"): "registry",
    ("GET", "/v1/sources"): "sources",
    ("GET", "/v1/sources/{id}/versions/{version}"): "source_version",
    ("GET", "/v1/projects"): "list_projects",
    ("POST", "/v1/projects"): "create_project",
    ("GET", "/v1/projects/{project}"): "get_project",
    ("PATCH", "/v1/projects/{project}"): "rename_project",
    ("GET", "/v1/projects/{project}/versions/{n}"): "get_version",
    ("POST", "/v1/projects/{project}/versions"): "save_version",
    ("POST", "/v1/packs/validate"): "validate",
    ("POST", "/v1/jobs"): "create_job",
    ("GET", "/v1/jobs"): "list_jobs",
    ("GET", "/v1/jobs/{job_id}"): "get_job",
    ("POST", "/v1/jobs/{job_id}/cancel"): "cancel_job",
    ("GET", "/v1/runs"): "list_runs",
    ("GET", "/v1/runs/{run_id}"): "get_run",
    ("GET", "/v1/runs/{run_id}/files/{name}"): "run_file",
    ("GET", "/v1/examples"): "examples",
    ("GET", "/v1/examples/{name}"): "example",
    ("GET", "/v1/tenants/{tenant}/usage"): "usage",
    ("GET", "/v1/tenants/{tenant}/projects/{project}/archive"): "archive",
    ("DELETE", "/v1/tenants/{tenant}/projects/{project}"): "delete_project",
    ("DELETE", "/v1/tenants/{tenant}"): "delete_tenant",
}
CALLS = sorted(METHOD_NAMES)


def operation(method: str, path: str) -> dict:
    return CONTRACT["paths"][path][method.lower()]


def params(method: str, path: str) -> list[str]:
    """The names of a call's parameters, its path's and its own."""
    found = CONTRACT["paths"][path].get("parameters", []) + operation(method, path).get("parameters", [])
    named = [CONTRACT["components"]["parameters"][p["$ref"].rsplit("/", 1)[-1]] if "$ref" in p else p for p in found]
    return [p["name"] for p in named]


def test_the_version_is_1_3_0():
    """1.2.0 (G-07): the 413 answer, `TooLarge`, on every call that takes a body. 1.3.0 (BUG-B01, BUG-B02): a study's
    optional `estimate` in `Validate`; a report's `### Step by step` sub-section."""
    assert CONTRACT["info"]["version"] == "1.3.0"


def test_a_study_s_estimate_is_optional_and_holds_two_numbers():
    entry = CONTRACT["components"]["schemas"]["Validate"]["properties"]["studies"]["additionalProperties"]
    assert entry["required"] == ["ready", "missing"]
    estimate = entry["properties"]["estimate"]
    assert estimate["required"] == ["fixed_s", "per_seed_s"] and estimate["additionalProperties"] is False
    assert "1.3.0" in (REPO / "contract" / "CHANGES.md").read_text()


@pytest.mark.parametrize("call", CALLS)
def test_every_call_that_takes_a_body_lists_the_413(call):
    takes_a_body = "requestBody" in operation(*call)
    assert ("413" in operation(*call)["responses"]) == takes_a_body, call
    if takes_a_body:
        assert operation(*call)["responses"]["413"] == {"$ref": "#/components/responses/TooLarge"}


def test_every_call_is_named_by_webs_client_method():
    assert contract_tools.calls() == set(METHOD_NAMES)
    assert {call: operation(*call).get("operationId") for call in CALLS} == METHOD_NAMES


@pytest.mark.parametrize("call", CALLS)
def test_every_call_lists_the_tokens_401(call):
    assert "401" in operation(*call)["responses"]


@pytest.mark.parametrize("call", CALLS)
def test_every_error_status_has_the_error_shape(call):
    error = {"$ref": "#/components/schemas/Error"}
    for status, response in operation(*call)["responses"].items():
        if int(status) >= 400:
            name = response["$ref"].rsplit("/", 1)[-1]
            assert CONTRACT["components"]["responses"][name]["content"]["application/json"]["schema"] == error


@pytest.mark.parametrize("call", [c for c in CALLS if "tenant" in params(*c) or c[0] in ("POST", "PATCH", "DELETE")
                                  and c[1] != "/v1/packs/validate"])
def test_every_call_that_takes_a_tenant_lists_the_400(call):
    assert "400" in operation(*call)["responses"]


@pytest.mark.parametrize("call", [c for c in CALLS if set(re.findall(r"\{(\w+)\}", c[1])) - {"tenant"}])
def test_every_call_that_names_an_id_lists_the_404(call):
    """A tenant alone is not looked up: an unknown workspace has empty lists, zero usage, nothing to delete."""
    assert "404" in operation(*call)["responses"]


def test_a_run_files_name_is_not_a_schema_pattern():
    """A name outside the form answers 404; a pattern would make a generic validator answer 400."""
    [name] = [p for p in CONTRACT["paths"]["/v1/runs/{run_id}/files/{name}"]["parameters"] if p.get("name") == "name"]
    assert "pattern" not in name["schema"]


def test_every_schema_is_valid_and_every_ref_resolves():
    for name, schema in CONTRACT["components"]["schemas"].items():
        jsonschema.Draft202012Validator.check_schema({**schema, "$comment": name})

    def refs(node):
        if isinstance(node, dict):
            if "$ref" in node:
                yield node["$ref"]
            for value in node.values():
                yield from refs(value)
        elif isinstance(node, list):
            for value in node:
                yield from refs(value)

    for ref in set(refs(CONTRACT)):
        _, section, kind, name = ref.split("/")
        assert name in CONTRACT[section][kind], ref


def test_a_status_the_call_does_not_list_is_caught():
    class Teapot:
        status_code = 418
        content = b"{}"
        headers = MappingProxyType({})

        def json(self):
            return {"error": {"code": "teapot", "message": "no"}}

    with pytest.raises(AssertionError, match="lists no 418"):
        contract_tools.check("GET", "/v1/health", Teapot())
