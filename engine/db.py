"""The engine's database: PostgreSQL, schema `engine`, with its own migration history (migrations/)."""
from __future__ import annotations

import sqlalchemy
from sqlalchemy.exc import SQLAlchemyError

SCHEMA = "engine"
metadata = sqlalchemy.MetaData(schema=SCHEMA)


def make_engine(url: str) -> sqlalchemy.Engine:
    return sqlalchemy.create_engine(url, pool_pre_ping=True)


def ping(db: sqlalchemy.Engine) -> bool:
    """Whether the database answers a one-row query."""
    try:
        with db.connect() as connection:
            connection.execute(sqlalchemy.text("SELECT 1"))
        return True
    except SQLAlchemyError:
        return False
