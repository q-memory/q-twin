"""GET /v1/registry (K-03): the studies, adapters, keys and calibration methods web's builder reads."""
import contract_tools
from conftest import dev_settings
from fastapi.testclient import TestClient

from engine.app import create_app
from studies import registry


def test_the_registry_is_the_registrys_answer(client, auth):
    answer = client.get("/v1/registry", headers=auth)
    assert answer.status_code == 200
    assert answer.json() == registry.answer()
    contract_tools.check("GET", "/v1/registry", answer)


def test_the_registry_takes_no_tenant_and_reads_no_database(auth):
    client = TestClient(create_app(dev_settings()))  # its database is never reachable
    answer = client.get("/v1/registry", headers=auth)
    assert answer.status_code == 200 and answer.json()["schema_version"] == "2.0"


def test_the_registry_needs_the_token(client):
    answer = client.get("/v1/registry")
    assert answer.status_code == 401
    contract_tools.check("GET", "/v1/registry", answer)


def test_the_only_adapter_is_generic_specs_and_no_foundry_kit(client, auth):
    adapters = client.get("/v1/registry", headers=auth).json()["adapters"]
    assert adapters == [{"name": "generic_specs", "kind": "builtin", "available": True}]


def test_s6_is_listed_as_not_available(client, auth):
    studies = {s["id"]: s for s in client.get("/v1/registry", headers=auth).json()["studies"]}
    assert list(studies) == [f"S-{n}" for n in range(1, 9)]
    assert studies["S-6"]["available"] is False
    assert all(s["available"] for i, s in studies.items() if i != "S-6")
    assert all(s["corners"] == ["nominal", "weak", "best"] for s in studies.values())


def test_the_methods_without_their_plugin_are_listed_unavailable(client, auth):
    methods = {m["name"]: m["available"] for m in client.get("/v1/registry", headers=auth).json()["calibration_methods"]}
    assert methods["ideal"] is True and methods["local_variance"] is True
    assert methods["company"] is False
