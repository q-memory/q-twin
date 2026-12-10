"""The database base: schema `engine` with its own migration history. Needs PostgreSQL."""
from pathlib import Path

import pytest
import sqlalchemy
from alembic import command
from alembic.config import Config

from engine.db import SCHEMA, make_engine

REPO = Path(__file__).resolve().parent.parent


@pytest.fixture
def empty_database(database_url, monkeypatch):
    monkeypatch.setenv("QTWIN_ENGINE_DATABASE_URL", database_url)
    db = make_engine(database_url)
    with db.begin() as connection:
        connection.execute(sqlalchemy.text(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE"))
    return db


def tables(db, schema):
    return set(sqlalchemy.inspect(db).get_table_names(schema=schema))


def test_migrating_creates_the_schema_with_its_own_history(empty_database):
    command.upgrade(Config(str(REPO / "alembic.ini")), "head")
    assert SCHEMA in sqlalchemy.inspect(empty_database).get_schema_names()
    assert "alembic_version" in tables(empty_database, SCHEMA)
    assert "alembic_version" not in tables(empty_database, "public")


def test_migrating_twice_changes_nothing(empty_database):
    config = Config(str(REPO / "alembic.ini"))
    command.upgrade(config, "head")
    command.upgrade(config, "head")
    with empty_database.connect() as connection:
        versions = connection.execute(sqlalchemy.text(f"SELECT version_num FROM {SCHEMA}.alembic_version")).all()
    assert len(versions) == 1
