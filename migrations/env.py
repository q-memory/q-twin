"""Alembic environment: the engine's schema and its own history, kept inside that schema."""
import os

import sqlalchemy
from alembic import context

import engine.tables  # noqa: F401  (puts the tables on the metadata, for `alembic revision --autogenerate`)
from engine.db import SCHEMA, metadata


def run() -> None:
    url = os.environ.get("QTWIN_ENGINE_DATABASE_URL", "").strip()
    if not url:
        raise SystemExit("QTWIN_ENGINE_DATABASE_URL must be set to migrate the engine's database")
    with sqlalchemy.create_engine(url).connect() as connection:
        # The version table lives in the schema, so the schema must exist before the first migration.
        connection.execute(sqlalchemy.text(f"CREATE SCHEMA IF NOT EXISTS {SCHEMA}"))
        connection.commit()
        context.configure(connection=connection, target_metadata=metadata, version_table_schema=SCHEMA,
                          include_schemas=True)
        with context.begin_transaction():
            context.run_migrations()


run()
