"""After a restore: the run index against the restored `data/` (G-10).

A backup is a dump of the database and a copy of `data/`, taken one after the other while the engine works, so
they do not match exactly. The order to restore is: the database, then `data/`, then this command, then start the
engine. Starting it does the rest: the workers end a job the backup holds as running as `worker_lost`, and a
queued job runs.

    python -m engine.restore check     the index rows whose run folder is not in data/; changes nothing
    python -m engine.restore prune     removes those rows, one log line each

A row whose folder is gone would be listed and counted in usage, and read 404. A run folder that no row names
(a run made after the dump) is left alone: it is not indexed, listed or removed. `prune` refuses when the data
folder holds no run folder at all while the index names runs: that is a data volume that is not mounted, not a
backup.
"""
from __future__ import annotations

import argparse
import stat
import sys
from typing import NamedTuple

import sqlalchemy as sa
import structlog

from engine import run_index
from engine.config import ConfigError, load_settings
from engine.db import make_engine
from engine.errors import EngineError
from engine.log import configure_logging
from engine.scope import scoped
from engine.storage import Storage
from engine.tables import run

log = structlog.get_logger("engine.restore")


class RefusedError(Exception):
    """prune would remove every row of the index: the data folder is not the backup's."""


class MissingRun(NamedTuple):
    tenant: str
    project: str
    study: str
    run_id: str


def _tenants(connection: sa.Connection) -> list[str]:
    # Across tenants, as the worker's sweep: each tenant's rows are then read under its own scope.
    return sorted(connection.execute(sa.select(run.c.tenant).distinct()).scalars())


def missing(db: sa.Engine, storage: Storage) -> list[MissingRun]:
    """The index rows of every tenant whose run folder is not in `data/`, by tenant, project and run id."""
    found: list[MissingRun] = []
    with db.connect() as connection:
        for tenant in _tenants(connection):
            rows = connection.execute(scoped(
                sa.select(run.c.project, run.c.study, run.c.run_id), tenant, deleted=True)).all()
            listed: dict[str, dict] = {}
            for row in sorted(rows):
                try:
                    folder = storage.run_dir(tenant, row.project, run_index.study_folder(row.study), row.run_id)
                except (EngineError, LookupError):
                    found.append(MissingRun(tenant, row.project, row.study, row.run_id))
                    continue
                parent = str(folder.parent)
                if parent not in listed:
                    listed[parent] = storage.entries(folder.parent)
                entry = listed[parent].get(folder.name)
                if entry is None or not stat.S_ISDIR(entry.st_mode):
                    found.append(MissingRun(tenant, row.project, row.study, row.run_id))
    return found


def _any_run_folder(storage: Storage) -> bool:
    tenants = storage.root / "tenants"
    return tenants.is_dir() and any(path.is_dir() for path in tenants.glob("*/projects/*/results/*/*"))


def prune(db: sa.Engine, storage: Storage) -> list[MissingRun]:
    """Remove the index rows whose run folder is gone; the rows removed. One `run_folder_missing` line each."""
    gone = missing(db, storage)
    if not gone:
        return []
    if not _any_run_folder(storage):
        raise RefusedError(f"the data folder {storage.root} holds no run folder, and the index names "
                           f"{len(gone)} runs: is the data volume mounted? Nothing was removed")
    with db.begin() as connection:
        for each in gone:
            connection.execute(scoped(sa.delete(run).where(run.c.project == each.project,
                                                           run.c.run_id == each.run_id), each.tenant))
            log.warning("run_folder_missing", tenant=each.tenant, project=each.project, run_id=each.run_id)
    return gone


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m engine.restore", description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("check", "prune"))
    args = parser.parse_args(argv)
    try:
        settings = load_settings(token=False)
    except ConfigError as error:
        print(error, file=sys.stderr)
        return 2
    configure_logging()
    db, storage = make_engine(settings.database_url), Storage.from_settings(settings)
    try:
        if args.command == "check":
            found = missing(db, storage)
            for each in found:
                print(f"missing  {each.tenant}  {each.project}  {each.run_id}")
            print(f"{len(found)} index rows name a run folder that is not in {storage.root}" if found
                  else "Nothing to prune: every indexed run has its folder")
            return 1 if found else 0
        try:
            gone = prune(db, storage)
        except RefusedError as error:
            print(error, file=sys.stderr)
            return 2
        for each in gone:
            print(f"removed  {each.tenant}  {each.project}  {each.run_id}")
        print(f"{len(gone)} index rows removed" if gone else "Nothing to prune: every indexed run has its folder")
        return 0
    finally:
        db.dispose()


if __name__ == "__main__":
    sys.exit(main())
