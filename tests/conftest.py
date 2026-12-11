"""Shared fixtures. The database tests need PostgreSQL: they run when QTWIN_TEST_DATABASE_URL is set
(`make db` starts one locally, and CI has one) and are skipped otherwise."""
import os
import time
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
# Every connection this test process opens carries this name (libpq reads PGAPPNAME), so a test can count the
# connections it left open (G-11). A subprocess the tests start inherits it.
APP_NAME = f"qtwin-tests-{os.getpid()}"
os.environ["PGAPPNAME"] = APP_NAME
# Nothing listens on port 1, so this database is never reachable.
NO_DATABASE = "postgresql+psycopg://qtwin:qtwin@localhost:1/qtwin"


def dev_settings(**changes):
    env = {"QTWIN_ENGINE_DATABASE_URL": NO_DATABASE, "QTWIN_ENGINE_TOKEN": TOKEN, "QTWIN_GIT_COMMIT": "abc1234"}
    env.update(changes)
    return load_settings(env)


def standin_database() -> sqlalchemy.Engine:
    """A database that answers: SQLite in memory with empty `engine.job` and `engine.worker`, the tables health
    counts. One connection, shared by the test client's threads."""
    db = sqlalchemy.create_engine("sqlite://", poolclass=sqlalchemy.pool.StaticPool,
                                  connect_args={"check_same_thread": False})
    with db.connect() as connection:
        connection.exec_driver_sql(f"ATTACH DATABASE ':memory:' AS {SCHEMA}")
        connection.exec_driver_sql(f"CREATE TABLE {SCHEMA}.job (state TEXT, cancel_requested BOOLEAN)")
        connection.exec_driver_sql(f"CREATE TABLE {SCHEMA}.worker "
                                   "(id TEXT, state TEXT, job_id TEXT, heartbeat TIMESTAMP, since TIMESTAMP)")
        connection.commit()
    return db


@pytest.fixture
def app():
    """The engine with a database stand-in that answers, so tests that are not about the database can run."""
    app = create_app(dev_settings())
    app.state.db = standin_database()
    return app


@pytest.fixture
def client(app):
    return TestClient(app)


@pytest.fixture
def auth():
    return {"Authorization": f"Bearer {TOKEN}"}


def open_connections(url: str) -> list[str]:
    """This process's connections to the test database, but the one that asks: their state and last query."""
    probe = sqlalchemy.create_engine(url, poolclass=sqlalchemy.pool.NullPool)
    try:
        with probe.connect() as connection:
            rows = connection.execute(sqlalchemy.text(
                "SELECT state, left(query, 80) FROM pg_stat_activity "
                "WHERE application_name = :name AND pid <> pg_backend_pid()"), {"name": APP_NAME}).all()
    finally:
        probe.dispose()
    return [f"{state}: {query}" for state, query in rows]


@pytest.fixture(autouse=True)
def close_every_pool(request, monkeypatch):
    """G-11. Every connection pool made during a test, by a fixture, by `create_app` or by the test itself, is
    closed after it; until then the database's connections ran out at about the 440th test. A database test that
    still holds a connection after that (one it opened and never closed) fails here."""
    made: list[sqlalchemy.Engine] = []
    real = sqlalchemy.create_engine

    def tracked(*args, **kwargs):
        made.append(real(*args, **kwargs))
        return made[-1]

    monkeypatch.setattr(sqlalchemy, "create_engine", tracked)
    yield
    for each in made:
        each.dispose()
    url = os.environ.get("QTWIN_TEST_DATABASE_URL")
    if url and "database_url" in request.fixturenames:
        deadline = time.monotonic() + 2
        while (left := open_connections(url)) and time.monotonic() < deadline:
            time.sleep(0.05)        # a closed connection leaves pg_stat_activity a moment later
        assert not left, f"the test left {len(left)} database connections open: {left}"


@pytest.fixture(scope="session")
def checked_database_url() -> str | None:
    """The test database's URL, checked once for the whole run; None when it is not set."""
    url = os.environ.get("QTWIN_TEST_DATABASE_URL")
    if url:
        probe = make_engine(url)
        answering = ping(probe)
        probe.dispose()
        if not answering:
            pytest.fail("PostgreSQL is not answering at QTWIN_TEST_DATABASE_URL: start it with `make db`")
    return url


@pytest.fixture
def database_url(checked_database_url):
    if not checked_database_url:
        pytest.skip("needs PostgreSQL: set QTWIN_TEST_DATABASE_URL (make db starts one)")
    return checked_database_url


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
