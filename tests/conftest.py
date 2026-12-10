"""Shared fixtures. The database tests need PostgreSQL: they run when QTWIN_TEST_DATABASE_URL is set
(`make db` starts one locally, and CI has one) and are skipped otherwise."""
import os
from pathlib import Path

import pytest
import sqlalchemy
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient

from engine.app import create_app
from engine.config import load_settings
from engine.db import SCHEMA, make_engine, ping

REPO = Path(__file__).resolve().parent.parent
TOKEN = "dev-only-token"
# Nothing listens on port 1, so this database is never reachable.
NO_DATABASE = "postgresql+psycopg://qtwin:qtwin@localhost:1/qtwin"


def dev_settings(**changes):
    env = {"QTWIN_ENGINE_DATABASE_URL": NO_DATABASE, "QTWIN_ENGINE_TOKEN": TOKEN, "QTWIN_GIT_COMMIT": "abc1234"}
    env.update(changes)
    return load_settings(env)


@pytest.fixture
def app():
    """The engine with a database stand-in that answers, so tests that are not about the database can run."""
    app = create_app(dev_settings())
    app.state.db = sqlalchemy.create_engine("sqlite://")
    return app


@pytest.fixture
def client(app):
    return TestClient(app)


@pytest.fixture
def auth():
    return {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def database_url():
    url = os.environ.get("QTWIN_TEST_DATABASE_URL")
    if not url:
        pytest.skip("needs PostgreSQL: set QTWIN_TEST_DATABASE_URL (make db starts one)")
    if not ping(make_engine(url)):
        pytest.fail("PostgreSQL is not answering at QTWIN_TEST_DATABASE_URL: start it with `make db`")
    return url


@pytest.fixture
def empty_database(database_url, monkeypatch):
    """The test database with no schema `engine`; the migrations read its URL from the environment."""
    monkeypatch.setenv("QTWIN_ENGINE_DATABASE_URL", database_url)
    db = make_engine(database_url)
    with db.begin() as connection:
        connection.execute(sqlalchemy.text(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE"))
    return db


@pytest.fixture
def database(empty_database):
    """The test database migrated to the latest migration, with no rows."""
    command.upgrade(Config(str(REPO / "alembic.ini")), "head")
    return empty_database
