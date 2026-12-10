"""The engine's database: PostgreSQL, schema `engine`, with its own migration history (migrations/)."""
from __future__ import annotations

import sqlalchemy
from sqlalchemy.exc import DBAPIError, SQLAlchemyError
from sqlalchemy.exc import TimeoutError as PoolTimeout

SCHEMA = "engine"
metadata = sqlalchemy.MetaData(schema=SCHEMA)

#: SQLSTATEs of a server that is going or not there yet: the admin shut it down, it crashed, it is starting.
_NOT_ANSWERING = {"57P01", "57P02", "57P03"}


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


def unanswered(error: BaseException) -> bool:
    """Whether a database error means the database does not answer (a 503), not that a query failed (a 500): no
    connection in the pool in time, a connection lost, or a PostgreSQL error with no SQLSTATE (the server never
    answered), of class 08 (connection exception), or of a server stopping or starting."""
    if isinstance(error, PoolTimeout):
        return True
    if not isinstance(error, DBAPIError):
        return False
    if error.connection_invalidated:
        return True
    if not hasattr(error.orig, "sqlstate"):       # not the PostgreSQL driver's error (the SQLite stand-in's)
        return False
    state = error.orig.sqlstate
    return state is None or state.startswith("08") or state in _NOT_ANSWERING
