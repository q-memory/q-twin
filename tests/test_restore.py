"""G-10: the engine started from a backup. The backup is a `pg_dump` of the database and a copy of `data/`, taken
in the same hour while the engine works (`DEPLOYMENT.md` §11), so the two do not match exactly:

| in the backup                                        | after the restore                                         |
|------------------------------------------------------|-----------------------------------------------------------|
| a job that was running                               | ends `failed`, `worker_lost`: not counted against the user (its unfinished run folders are removed, J-07) |
| a job that was queued                                | runs                                                      |
| a run in the index whose folder is not in the copy   | `python -m engine.restore prune` removes its index row, with one log line; then it is not listed and reads 404 |
| a run folder the index does not know                 | left alone: not indexed, not listed, not removed          |
| usage                                                | counts what is there: the runs left in the index          |

The order to restore: the database, then `data/`, then `python -m engine.restore prune`, then start the engine.
Needs PostgreSQL and `pg_dump` (on the PATH, or in the test database's container).
"""
from __future__ import annotations

import shutil
import subprocess
import threading
import time

import pytest
import sqlalchemy as sa
from conftest import TOKEN, dev_settings
from fastapi.testclient import TestClient
from sqlalchemy.engine import make_url
from structlog.testing import capture_logs
from test_runs import write_run
from test_worker import GOOD, STUDIES, A, add_job, add_project, child_pids, job_of, release

from engine import restore
from engine.app import create_app
from engine.db import make_engine
from engine.storage import Storage
from engine.tables import run
from engine.worker import Worker

CONTAINER = "qtwin-test-db"
ORPHAN = "2026-12-10T10-00_s2_chip_nominal"


def pg_tool(name: str) -> list[str]:
    if shutil.which(name):
        return [name]
    found = subprocess.run(["docker", "exec", CONTAINER, name, "--version"], capture_output=True, check=False)
    if found.returncode == 0:
        return ["docker", "exec", "-i", CONTAINER, name]
    pytest.skip(f"needs {name}: on the PATH, or in the container {CONTAINER}")


def settings_for(url: str, root, **more):
    return dev_settings(QTWIN_ENGINE_DATABASE_URL=url, QTWIN_DATA=str(root), QTWIN_WORKER_SLOTS="1",
                        QTWIN_WORKER_CORES="1", QTWIN_WORKER_HEARTBEAT_S="1", QTWIN_WORKER_LOST_S="2", **more)


def a_worker(url, db, storage, **options) -> Worker:
    options = {"study_argv": STUDIES.__getitem__, "host": "testhost", "pid": 4242, "poll_s": 0.05,
               "progress_s": 0.05, "stop_grace_s": 1, **options}
    return Worker(settings_for(url, storage.root), db, storage, **options)


def runs_listed(client) -> list[str]:
    answer = client.get("/v1/runs", params={"tenant": A, "project": "pa"})
    assert answer.status_code == 200, answer.text
    return sorted(h["run_id"] for h in answer.json())


@pytest.fixture
def restored(database, database_url, tmp_path):
    """The live engine at work, its backup, and the backup restored into a second database and data folder."""
    live = Storage(tmp_path / "live")
    add_project(database, A, "pa", "chip")
    worker = a_worker(database_url, database, live)
    try:
        for job_id in ("j-kept", "j-lost-files"):               # two runs that end done and are indexed
            add_job(database, job_id, study="S-0")
            assert worker.run_once(0) == job_id
            assert job_of(database, job_id).state == "done"
        add_job(database, "j-running", study="S-93", offset=10)   # holds its slot until released
        add_job(database, "j-queued", study="S-0", offset=20)
        holder = threading.Thread(target=worker.run_once, args=(0,), daemon=True)
        holder.start()
        child_pids(live, "j-running")             # the study runs
        assert job_of(database, "j-running").state == "running"

        # The backup: the database first, then data/, in the same hour.
        dump = subprocess.run([*pg_tool("pg_dump"), "-Fc", "-U", make_url(database_url).username,
                               "-d", make_url(database_url).database], capture_output=True, check=True).stdout
        backup = tmp_path / "backup"
        shutil.copytree(live.root, backup)
        with database.connect() as connection:
            lost_files = connection.execute(sa.select(run.c.run_id).where(run.c.job_id == "j-lost-files")).scalar_one()
        shutil.rmtree(Storage(backup).run_dir(A, "pa", "s0", lost_files))   # its folder is not in the copy
        write_run(Storage(backup), ORPHAN)       # a run made after the dump: files, and no row
    finally:
        release(live, "j-running")
        worker.stop()

    url = make_url(database_url)
    name = f"{url.database}_restore"
    admin = sa.create_engine(url, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(sa.text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        connection.execute(sa.text(f'CREATE DATABASE "{name}"'))
    restored_url = url.set(database=name).render_as_string(hide_password=False)
    subprocess.run([*pg_tool("pg_restore"), "-U", url.username, "-d", name, "--no-owner"], input=dump,
                   capture_output=True, check=True)
    db = make_engine(restored_url)
    yield {"db": db, "url": restored_url, "storage": Storage(backup), "lost_files": lost_files}
    db.dispose()
    with admin.connect() as connection:
        connection.execute(sa.text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
    admin.dispose()


def test_the_engine_starts_from_a_backup(restored):
    db, url, storage, lost_files = restored["db"], restored["url"], restored["storage"], restored["lost_files"]
    with db.connect() as connection:
        kept = connection.execute(sa.select(run.c.run_id).where(run.c.job_id == "j-kept")).scalar_one()
    running = job_of(db, "j-running")
    assert running.state == "running" and running.run_id, "the backup holds the job as running"

    # Step 3 of the order: the index rows whose folder is not in the copy are removed, one log line each.
    with capture_logs() as logs:
        gone = restore.prune(db, storage)
    assert [(m.tenant, m.project, m.run_id) for m in gone] == [(A, "pa", lost_files)]
    missing_lines = [line for line in logs if line["event"] == "run_folder_missing"]
    assert len(missing_lines) == 1 and missing_lines[0]["run_id"] == lost_files
    assert restore.prune(db, storage) == [], "a second prune finds nothing"

    # Step 4: the engine starts. The running job's worker is not alive any more; the queued job runs.
    time.sleep(2.2)                              # the backup's worker rows fall silent (QTWIN_WORKER_LOST_S=2)
    worker = a_worker(url, db, storage, pid=5151)       # a new server's worker
    try:
        assert "j-running" in worker.sweep()
        lost = job_of(db, "j-running")
        assert (lost.state, lost.reason) == ("failed", "worker_lost")
        assert worker.run_once(0) == "j-queued"
        assert job_of(db, "j-queued").state == "done"
    finally:
        worker.stop()
    new_run = job_of(db, "j-queued").run_id

    client = TestClient(create_app(settings_for(url, storage.root)), headers={"Authorization": f"Bearer {TOKEN}"})
    client.app.state.db = db
    assert runs_listed(client) == sorted([kept, new_run])
    assert client.get(f"/v1/runs/{lost_files}", params={"tenant": A, "project": "pa"}).status_code == 404
    assert client.get(f"/v1/runs/{kept}", params={"tenant": A, "project": "pa"}).status_code == 200

    # The folder the index does not know is left alone.
    orphan = storage.run_dir(A, "pa", "s2", ORPHAN)
    assert orphan.is_dir() and ORPHAN not in runs_listed(client)

    # Usage counts what is there: the versions and the runs left in the index.
    usage = client.get(f"/v1/tenants/{A}/usage").json()
    run_bytes = sum(storage.tree_bytes(storage.run_dir(A, "pa", "s0", r)) for r in (kept, new_run))
    version_bytes = sum(len(text.encode()) for text in GOOD.values())
    assert usage["storage_bytes"] == version_bytes + run_bytes


def test_check_lists_and_changes_nothing(restored):
    db, storage, lost_files = restored["db"], restored["storage"], restored["lost_files"]
    found = restore.missing(db, storage)
    assert [m.run_id for m in found] == [lost_files]
    assert restore.missing(db, storage) == found, "check removed nothing"


def test_prune_refuses_a_data_folder_that_holds_no_run(restored, tmp_path):
    """A data volume that is not mounted looks like every run gone: prune refuses rather than empty the index."""
    db = restored["db"]
    empty = Storage(tmp_path / "not-mounted")
    empty.root.mkdir()
    with pytest.raises(restore.RefusedError, match="no run folder"):
        restore.prune(db, empty)
    with db.connect() as connection:
        assert connection.execute(sa.select(sa.func.count()).select_from(run)).scalar_one() == 2


def test_the_command_line(restored, monkeypatch, capsys):
    storage, lost_files = restored["storage"], restored["lost_files"]
    monkeypatch.setenv("QTWIN_ENGINE_DATABASE_URL", restored["url"])
    monkeypatch.setenv("QTWIN_DATA", str(storage.root))
    monkeypatch.setenv("QTWIN_ENGINE_TOKEN", TOKEN)
    assert restore.main(["check"]) == 1                  # something to prune: a non-zero exit, nothing changed
    assert lost_files in capsys.readouterr().out
    assert restore.main(["prune"]) == 0
    assert lost_files in capsys.readouterr().out
    assert restore.main(["check"]) == 0
    assert "nothing" in capsys.readouterr().out.lower()
