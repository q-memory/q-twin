"""The app: one error shape, docs only in development, a request id on every answer."""
import io
import json
from pathlib import Path

import structlog
import yaml
from conftest import dev_settings
from fastapi import Query
from fastapi.testclient import TestClient

from engine.app import create_app
from engine.errors import EngineError
from engine.log import configure_logging

CONTRACT = Path(__file__).resolve().parent.parent / "contract" / "openapi.yaml"


def test_an_unknown_path_answers_404_in_the_error_shape(client):
    answer = client.get("/nowhere")
    assert answer.status_code == 404
    assert answer.json() == {"error": {"code": "not_found", "message": "Not found"}}


def test_the_docs_pages_are_served_in_development(client):
    assert client.get("/openapi.json").status_code == 200
    assert client.get("/docs").status_code == 200


def test_the_root_sends_the_browser_to_the_docs_in_development(client):
    answer = client.get("/", follow_redirects=False)
    assert answer.status_code == 307
    assert answer.headers["location"] == "/docs"


def test_the_docs_pages_show_the_published_contract(client):
    contract = yaml.safe_load(CONTRACT.read_text())
    served = client.get("/openapi.json").json()
    assert served["info"] == contract["info"]
    assert served["paths"] == contract["paths"]
    assert served["components"] == contract["components"]
    # "Try it out" calls the engine that serves the page, not the address the contract names for web
    assert served["servers"] == [{"url": "http://testserver"}]
    for page in ("/docs", "/redoc"):
        answer = client.get(page)
        assert answer.status_code == 200
        assert "/openapi.json" in answer.text


def test_the_docs_pages_are_off_in_production(tmp_path):
    settings = dev_settings(QTWIN_ENV="production", QTWIN_ENGINE_TOKEN="t" * 32, QTWIN_DATA=str(tmp_path))
    client = TestClient(create_app(settings))
    assert [client.get(p).status_code for p in ("/", "/openapi.json", "/docs", "/redoc")] == [404] * 4


def test_an_engine_error_becomes_the_error_body(app, client):
    @app.get("/_test/conflict")
    def conflict():
        raise EngineError(409, "finished", "the job has already finished")

    answer = client.get("/_test/conflict")
    assert answer.status_code == 409
    assert answer.json() == {"error": {"code": "finished", "message": "the job has already finished"}}


def test_an_engine_error_carries_its_details(app, client):
    problem = {"file": "profile.yaml", "path": "heater.p_pi", "message": "status missing"}

    @app.get("/_test/invalid")
    def invalid():
        raise EngineError(422, "pack_invalid", "the pack does not load", [problem])

    assert client.get("/_test/invalid").json()["error"]["details"] == [problem]


def test_a_request_that_does_not_validate_answers_400_in_plain_words(app, client):
    @app.get("/_test/seeds")
    def seeds(seeds: int = Query(ge=1)):
        return {"seeds": seeds}

    answer = client.get("/_test/seeds", params={"seeds": 0})
    assert answer.status_code == 400
    error = answer.json()["error"]
    assert error["code"] == "bad_request"
    assert error["message"].startswith("seeds: ")
    assert error["details"] == [{"file": "request", "path": "seeds", "message": error["message"].removeprefix("seeds: ")}]


def test_an_unhandled_error_answers_500_without_its_text(app, client):
    @app.get("/_test/boom")
    def boom():
        raise RuntimeError("the database password is hunter2")

    answer = client.get("/_test/boom")
    assert answer.status_code == 500
    assert answer.json() == {"error": {"code": "internal", "message": "Internal error"}}
    assert "hunter2" not in answer.text


def test_a_request_id_that_is_sent_comes_back(client):
    assert client.get("/nowhere", headers={"X-Request-ID": "web.42_a-b"}).headers["X-Request-ID"] == "web.42_a-b"


def test_a_request_id_is_made_when_none_is_sent(client):
    first, second = (client.get("/nowhere").headers["X-Request-ID"] for _ in range(2))
    assert first and second and first != second


def test_a_request_id_that_is_too_long_or_has_other_characters_is_replaced(client):
    for bad in ("x" * 65, "has space", "semi;colon", ""):
        got = client.get("/nowhere", headers={"X-Request-ID": bad}).headers["X-Request-ID"]
        assert got != bad and 1 <= len(got) <= 64


def test_the_request_id_is_on_an_unhandled_error_too(app, client):
    @app.get("/_test/boom")
    def boom():
        raise RuntimeError("boom")

    assert client.get("/_test/boom", headers={"X-Request-ID": "r-500"}).headers["X-Request-ID"] == "r-500"


def test_the_request_id_is_in_the_log_lines_of_its_request(app, client):
    out = io.StringIO()
    configure_logging(stream=out)

    @app.get("/_test/log")
    def log():
        structlog.get_logger().info("probe")
        return {}

    client.get("/_test/log", headers={"X-Request-ID": "r-1"})
    client.get("/_test/log", headers={"X-Request-ID": "r-2"})
    assert [json.loads(line)["request_id"] for line in out.getvalue().splitlines()] == ["r-1", "r-2"]
