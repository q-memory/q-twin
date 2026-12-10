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
    """The schema of one answer. An error status the call does not list uses the contract's Error answer."""
    responses = CONTRACT["paths"][path][method.lower()]["responses"]
    response = responses.get(str(status))
    if response is None:
        assert status >= 400, f"{method} {path} lists no {status} answer"
        response = CONTRACT["components"]["responses"]["Error"]
    if "$ref" in response:
        response = CONTRACT["components"]["responses"][response["$ref"].rsplit("/", 1)[-1]]
    return response["content"]["application/json"]["schema"]


def check(method: str, path: str, answer) -> None:
    """Fail when the answer's JSON does not match the contract's schema for its status."""
    schema = {**schema_for(method, path, answer.status_code), "components": CONTRACT["components"]}
    jsonschema.Draft202012Validator(schema).validate(answer.json())
