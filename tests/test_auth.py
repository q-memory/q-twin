"""The service token: every /v1 call needs it, either of two is accepted, and it is never logged."""
import io

import sqlalchemy
from conftest import TOKEN, dev_settings
from fastapi import FastAPI
from fastapi.testclient import TestClient
from route_tools import fill, operations

from engine.app import create_app
from engine.log import configure_logging

UNAUTHORIZED = {"error": {"code": "unauthorized", "message": "Missing or wrong service token"}}


def test_no_token_answers_401(client):
    answer = client.get("/v1/health")
    assert answer.status_code == 401 and answer.json() == UNAUTHORIZED


def test_a_wrong_or_malformed_token_answers_the_same_401(client):
    for header in ("Bearer wrong-token", "Bearer", "Bearer ", f"Token {TOKEN}", TOKEN, f"bearer{TOKEN}"):
        answer = client.get("/v1/health", headers={"Authorization": header})
        assert answer.status_code == 401 and answer.json() == UNAUTHORIZED, header


def test_the_token_is_accepted(client, auth):
    assert client.get("/v1/health", headers=auth).status_code == 200


def test_the_next_token_is_accepted_as_well():
    app = create_app(dev_settings(QTWIN_ENGINE_TOKEN_NEXT="the-next-token"))
    app.state.db = sqlalchemy.create_engine("sqlite://")
    client = TestClient(app)
    for token in (TOKEN, "the-next-token"):
        assert client.get("/v1/health", headers={"Authorization": f"Bearer {token}"}).status_code == 200
    assert client.get("/v1/health", headers={"Authorization": "Bearer another"}).status_code == 401


def test_without_a_next_token_an_empty_token_is_not_accepted(client):
    assert client.get("/v1/health", headers={"Authorization": "Bearer "}).status_code == 401


def test_a_token_is_never_logged(client, auth):
    out = io.StringIO()
    configure_logging(stream=out)
    client.get("/v1/health", headers=auth)
    client.get("/v1/health", headers={"Authorization": "Bearer a-wrong-token"})
    assert TOKEN not in out.getvalue() and "a-wrong-token" not in out.getvalue()


def test_every_v1_call_needs_the_token(app, client):
    calls = operations(app)
    assert calls, "the app serves /v1"
    for method, path in calls:
        answer = client.request(method, fill(path))
        assert answer.status_code == 401 and answer.json() == UNAUTHORIZED, f"{method} {path}"


def test_a_route_added_to_v1_without_the_token_check_is_caught():
    planted = FastAPI()

    @planted.get("/v1/open")
    def open_route():
        return {}

    assert [TestClient(planted).request(m, fill(p)).status_code for m, p in operations(planted)] == [200]
