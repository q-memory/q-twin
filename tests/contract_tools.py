"""Check an answer of the engine against contract/openapi.yaml."""
from pathlib import Path

import jsonschema
import yaml

CONTRACT = yaml.safe_load((Path(__file__).resolve().parent.parent / "contract" / "openapi.yaml").read_text())
METHODS = ("get", "post", "patch", "put", "delete")


def calls() -> set[tuple[str, str]]:
    """Every call of the contract as (METHOD, path)."""
    return {(m.upper(), path) for path, item in CONTRACT["paths"].items() for m in item if m in METHODS}


def schema_for(method: str, path: str, status: int) -> dict:
    """The schema of one answer. Every status the engine answers is listed on its call (W-01): one that is not
    fails, error statuses included."""
    responses = CONTRACT["paths"][path][method.lower()]["responses"]
    response = responses.get(str(status))
    assert response is not None, f"{method} {path} lists no {status} answer"
    if "$ref" in response:
        response = CONTRACT["components"]["responses"][response["$ref"].rsplit("/", 1)[-1]]
    return response["content"]["application/json"]["schema"]


def check(method: str, path: str, answer) -> None:
    """Fail when the answer's JSON does not match the contract's schema for its status. An answer the contract
    gives no content (a 204) must have an empty body; one it gives as bytes (a run file) must not be the error
    JSON."""
    response = CONTRACT["paths"][path][method.lower()]["responses"].get(str(answer.status_code))
    if response is not None and "$ref" not in response and "content" not in response:
        assert answer.content == b"", f"{method} {path} {answer.status_code} has a body, and the contract gives none"
        return
    if response is not None and "$ref" not in response and "application/json" not in response["content"]:
        assert not answer.headers.get("content-type", "").startswith("application/json"), (
            f"{method} {path} {answer.status_code} answered JSON, and the contract gives bytes")
        return
    schema = {**schema_for(method, path, answer.status_code), "components": CONTRACT["components"]}
    jsonschema.Draft202012Validator(schema).validate(answer.json())
