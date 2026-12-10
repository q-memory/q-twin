"""GET /v1/health: what web's operator status reads."""
import sqlalchemy
from conftest import dev_settings
from fastapi.testclient import TestClient

import engine
from engine.app import create_app
from engine.db import make_engine, ping


def test_health_reports_the_engine(client, auth):
    answer = client.get("/v1/health", headers=auth)
    assert answer.status_code == 200
    assert answer.json() == {
        "api_version": "1",
        "engine_version": engine.__version__,
        "git_commit": "abc1234",
        "db": "ok",
        "workers_alive": 0,
        "queue_length": 0,
        "calibration_methods": ["ideal", "local_variance"],  # no calibration plug-in is installed here
    }


def test_health_answers_503_when_the_database_does_not_answer(auth):
    client = TestClient(create_app(dev_settings()))  # its database is never reachable
    answer = client.get("/v1/health", headers=auth)
    assert answer.status_code == 503
    assert answer.json() == {"error": {"code": "unavailable", "message": "The database is not answering"}}


def test_the_commit_is_unknown_in_a_plain_checkout(auth):
    app = create_app(dev_settings(QTWIN_GIT_COMMIT=""))
    app.state.db = sqlalchemy.create_engine("sqlite://")
    assert TestClient(app).get("/v1/health", headers=auth).json()["git_commit"] == "unknown"


def test_ping_is_true_on_a_real_database(database_url):
    assert ping(make_engine(database_url)) is True


def test_ping_is_false_when_nothing_answers():
    assert ping(make_engine(dev_settings().database_url)) is False


def test_health_lists_an_installed_calibration_plugin(client, auth, monkeypatch):
    from qmemory_sim import calibration

    monkeypatch.setattr(calibration, "available_methods", lambda: ["ideal", "local_variance", "company"])
    answer = client.get("/v1/health", headers=auth)
    assert answer.json()["calibration_methods"] == ["ideal", "local_variance", "company"]
