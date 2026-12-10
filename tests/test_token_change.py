"""Changing the service token without downtime (W-04), the three steps of the README.

The engine reads its settings when it starts, so each step is a restart with new settings:
1. the current token only;
2. the current token and the next one, while web switches to the next;
3. the next one as the only token: the old one is refused.
"""
import sqlalchemy
from conftest import dev_settings
from fastapi.testclient import TestClient

from engine.app import create_app

OLD = "old-token-" + "o" * 32
NEW = "new-token-" + "n" * 32


def engine_with(**tokens) -> TestClient:
    app = create_app(dev_settings(**tokens))
    app.state.db = sqlalchemy.create_engine("sqlite://")  # a database that answers
    return TestClient(app)


def status(client: TestClient, token: str) -> int:
    return client.get("/v1/health", headers={"Authorization": f"Bearer {token}"}).status_code


def test_the_token_is_changed_in_three_steps_and_both_work_in_between():
    before = engine_with(QTWIN_ENGINE_TOKEN=OLD)
    assert (status(before, OLD), status(before, NEW)) == (200, 401)

    during = engine_with(QTWIN_ENGINE_TOKEN=OLD, QTWIN_ENGINE_TOKEN_NEXT=NEW)
    assert (status(during, OLD), status(during, NEW)) == (200, 200)

    after = engine_with(QTWIN_ENGINE_TOKEN=NEW, QTWIN_ENGINE_TOKEN_NEXT="")
    assert (status(after, OLD), status(after, NEW)) == (401, 200)
