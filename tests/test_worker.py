"""The worker (J-04): slots, claim, heartbeat, the job's pack, the study's process, progress and the end of a job.

The studies here are `tests/tiny_study.py` (S-0, a real command line and a real run folder) and the stand-in
`tests/worker_study.py` (S-90 to S-99), chosen through the worker's `study_argv` seam. Needs PostgreSQL.
Every test stops its worker, which stops every study it started; the stand-in also ends by itself.
"""
import json
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import sqlalchemy as sa
from conftest import dev_settings

from engine import deletion, readers, run_index, worker_status
from engine.storage import Storage
from engine.tables import job, pack_version, project, run, usage_event, worker
from engine.worker import (
    SEED_BASE,
    Worker,
    memory_events_path,
    oom_kills,
    progress_fraction,
    seeds_arg,
    study_argv,
    study_module,
)
from qmemory_sim.packs import TEXT_FILES

REPO = Path(__file__).resolve().parent.parent
TESTS = REPO / "tests"
A = "0b6f3d0e-5a51-4f0c-9d0e-3c1b2a4d5e6f"
B = "7c2e9a41-1d3b-4e8f-a6c5-9b0d2f4e6a81"
GOOD = {key: (TESTS / "packs" / "tiny-mesh-4" / name).read_text() for key, name in TEXT_FILES.items()}
BROKEN = {**GOOD, "gates": "gates: [unclosed\n"}
STAND_IN = {"S-90": "pool", "S-91": "env", "S-92": "progress", "S-93": "wait", "S-94": "fail", "S-95": "killed", "S-96": "crash",
            "S-97": "partial", "S-98": "norun", "S-99": "corners"}
STUDIES = {"S-0": [sys.executable, str(TESTS / "tiny_study.py")],
           **{study: [sys.executable, str(TESTS / "worker_study.py"), "--mode", mode]
              for study, mode in STAND_IN.items()}}
START = datetime(2026, 12, 10, 9, 0, tzinfo=UTC)
WAIT = 20


@pytest.fixture
def storage(tmp_path):
    return Storage(tmp_path / "data")


@pytest.fixture
def db(database):
    add_project(database, A, "pa", "chip")
    add_project(database, B, "pb", "other")
    return database


@pytest.fixture
def memory_events(tmp_path):
    """A stand-in for the cgroup's `memory.events`, so a test sees only the out-of-memory kills it makes."""
    path = tmp_path / "memory.events"
    path.write_text("low 0\nhigh 0\nmax 0\noom 0\noom_kill 0\noom_group_kill 0\n")
    return path


@pytest.fixture
def workers(db, database_url, storage, memory_events):
    """Make workers on the test database; each is stopped after the test."""
    made = []

    def make(slots=1, cores=2, **options):
        settings = dev_settings(QTWIN_ENGINE_DATABASE_URL=database_url, QTWIN_DATA=str(storage.root),
                                QTWIN_WORKER_SLOTS=str(slots), QTWIN_WORKER_CORES=str(cores),
                                QTWIN_WORKER_HEARTBEAT_S="1", QTWIN_WORKER_LOST_S="2")
        options = {"study_argv": STUDIES.__getitem__, "host": "testhost", "pid": 4242, "poll_s": 0.05,
                   "progress_s": 0.05, "stop_grace_s": 1, "memory_events": memory_events, **options}
        made.append(Worker(settings, db, storage, **options))
        return made[-1]

    yield make
    for each in made:
        each.stop()


def add_project(db, tenant, project_id, name, files=GOOD, n=1):
    with db.begin() as connection:
        connection.execute(project.insert().values(id=project_id, tenant=tenant, name=name, created_from="blank",
                                                   current_version=n))
        connection.execute(pack_version.insert().values(project_id=project_id, n=n, files=files,
                                                        validate={"ok": True}))


def add_version(db, project_id, n, files):
    with db.begin() as connection:
        connection.execute(pack_version.insert().values(project_id=project_id, n=n, files=files,
                                                        validate={"ok": True}))


def add_job(db, job_id, tenant=A, project_id="pa", study="S-0", corner="nominal", seeds=3, version=1, offset=0,
            run_max_s=600, **more):
    with db.begin() as connection:
        connection.execute(job.insert().values(
            id=job_id, tenant=tenant, project=project_id, pack_version=version, study=study, corner=corner,
            seeds=seeds, limits={"run_max_s": run_max_s}, created=START + timedelta(seconds=offset), **more))


def job_of(db, job_id):
    with db.connect() as connection:
        return connection.execute(sa.select(job).where(job.c.id == job_id)).first()


def worker_rows(db) -> dict:
    with db.connect() as connection:
        return {row.id: row for row in connection.execute(sa.select(worker))}


def runs_of(db, tenant=A) -> dict:
    with db.connect() as connection:
        return {row.run_id: row for row in connection.execute(sa.select(run).where(run.c.tenant == tenant))}


def usage_of(db, job_id) -> list:
    with db.connect() as connection:
        return connection.execute(sa.select(usage_event).where(usage_event.c.job_id == job_id)).all()


def wait_for(check, what, timeout=WAIT):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        found = check()
        if found:
            return found
        time.sleep(0.05)
    pytest.fail(f"waited {timeout} s for {what}")


def in_background(target, *args) -> threading.Thread:
    thread = threading.Thread(target=target, args=args, daemon=True)
    thread.start()
    return thread


def release(storage, job_id):
    (storage.root / "jobs" / job_id / "release").write_text("")


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    try:  # a process that has ended but is not yet reaped is a zombie: not running
        return Path(f"/proc/{pid}/stat").read_text().split(") ", 1)[1][0] != "Z"
    except (FileNotFoundError, IndexError):
        return False


def printed(storage, job_id, text):
    """Wait until the study has printed ``text`` into the job's `run.log`: it has started, in its folder."""
    log = storage.root / "jobs" / job_id / "run.log"
    wait_for(lambda: log.exists() and text in log.read_text(), f"the study to print {text!r}")


def child_pids(storage, job_id) -> list[int]:
    found = storage.root / "jobs" / job_id / "pids.json"
    wait_for(found.exists, "the stand-in's process ids")
    return json.loads(found.read_text())


# ---------- small pieces ----------


def test_seeds_get_a_fixed_base_so_a_run_can_be_repeated():
    assert seeds_arg(7) == f"{SEED_BASE}:7" == "1000:7"


@pytest.mark.parametrize(("text", "fraction"), [("126 of 200 seeds", 0.63), ("3 of 4 seeds", 0.75), ("0 of 5", 0.0),
                                                ("5 of 5 chips", 1.0), ("9 of 4", 1.0), ("0 of 0", None),
                                                ("results.h5 is being written", None), ("", None), (None, None)])
def test_progress_text_becomes_a_fraction(text, fraction):
    assert progress_fraction(text) == fraction


def test_a_study_id_names_its_module_by_the_file_name_in_studies():
    assert study_argv("S-1") == [sys.executable, "-m", "studies.s1_drive"]
    assert study_argv("S-8") == [sys.executable, "-m", "studies.s8_compare"]
    for bad in ("S-", "S-x", "s2", "S-2; rm", "../S-2", "S-01", "S-99"):
        with pytest.raises(LookupError):
            study_argv(bad)


def test_the_study_s_module_is_found_without_importing_it(monkeypatch):
    for name in [name for name in sys.modules if name.startswith("studies.s")]:
        monkeypatch.delitem(sys.modules, name)
    assert study_module("S-1") == "studies.s1_drive"
    assert not [name for name in sys.modules if name.startswith("studies.s")]


@pytest.mark.parametrize("path", sorted((REPO / "studies").glob("s[0-9]*.py")), ids=lambda path: path.stem)
def test_every_study_module_is_found_by_its_own_study_id(path):
    found = re.search(r'^STUDY_ID = "(S-[0-9]+)"$', path.read_text(), re.MULTILINE)
    assert found, f"{path.name} has no STUDY_ID"
    assert path.stem.split("_")[0] == "s" + found[1][2:]
    assert study_module(found[1]) == f"studies.{path.stem}"


def test_a_study_number_is_matched_whole_and_only_once(tmp_path):
    for name in ("s1_drive.py", "s10_more.py", "s2.py", "s3_a.py", "s3_b.py", "_run.py", "s4_x.txt", "s5_x-y.py"):
        (tmp_path / name).write_text("")
    assert study_module("S-1", tmp_path) == "studies.s1_drive"
    assert study_module("S-10", tmp_path) == "studies.s10_more"
    assert study_module("S-2", tmp_path) == "studies.s2"
    for none_or_two in ("S-3", "S-4", "S-5", "S-6"):
        with pytest.raises(LookupError):
            study_module(none_or_two, tmp_path)


# ---------- slots, rows and heartbeat ----------


def test_one_row_per_slot_inserted_at_start_and_deleted_on_a_clean_stop(db, workers):
    w = workers(slots=3)
    assert w.ids == ["testhost-4242-1", "testhost-4242-2", "testhost-4242-3"]
    w.start()
    rows = worker_rows(db)
    assert sorted(rows) == w.ids
    assert all(row.state == "idle" and row.job_id is None and row.since is not None for row in rows.values())
    w.stop()
    assert worker_rows(db) == {}


def test_the_real_host_and_process_id_name_the_slots(db, workers):
    w = workers(slots=1, host=None, pid=None)
    assert w.ids == [f"{socket.gethostname()}-{os.getpid()}-1"]


def test_a_row_left_by_an_earlier_process_with_the_same_id_is_taken_over(db, workers):
    with db.begin() as connection:
        connection.execute(worker.insert().values(id="testhost-4242-1", state="busy", job_id="old"))
    w = workers()
    w.start()
    row = worker_rows(db)["testhost-4242-1"]
    assert row.state == "idle" and row.job_id is None


def test_the_rows_of_a_worker_that_ended_without_its_clean_stop_are_removed_once_it_counts_as_lost(db, workers):
    """BUG-B03: a release replaces the worker's container; when the old worker is killed instead of stopping
    cleanly, its rows stay. A live worker's sweep removes every row not heard from within QTWIN_WORKER_LOST_S
    (2 s here), the same test that makes it lost; the list then shows only the live worker's rows."""
    old = workers(slots=3, host="oldhost")
    old.register()                   # killed: no heartbeat, and no clean stop ever deletes its rows
    new = workers(slots=3, host="newhost")
    new.start()
    assert sorted(worker_rows(db)) == sorted(old.ids + new.ids)    # silent for less than the limit: kept
    wait_for(lambda: sorted(worker_rows(db)) == new.ids, "the killed worker's rows to be removed", timeout=10)
    with db.connect() as connection:
        assert [w["id"] for w in worker_status.listing(connection)] == new.ids
        assert worker_status.alive_count(connection, 2) == 3


def test_a_sweep_leaves_its_own_rows_and_a_worker_puts_back_rows_removed_while_it_was_silent(db, workers):
    """A worker that was paused past the limit may find its rows removed by another worker's sweep: its next
    heartbeat puts them back, idle, so a job it claims later is held by a live row and not swept as lost."""
    w = workers(slots=2)
    w.register()
    make_lost(db, "testhost-4242-1")
    make_lost(db, "testhost-4242-2")
    assert w.sweep() == []
    assert sorted(worker_rows(db)) == w.ids                         # its own rows are its own business
    workers(pid=4343).sweep()
    assert worker_rows(db) == {}                                     # another worker's sweep removed them
    w.beat()
    rows = worker_rows(db)
    assert sorted(rows) == w.ids
    assert all(row.state == "idle" and row.job_id is None for row in rows.values())
    with db.connect() as connection:
        assert worker_status.alive_count(connection, 2) == 2
    workers(pid=4444).beat()                                         # never registered: puts nothing in
    assert sorted(worker_rows(db)) == w.ids


def test_the_heartbeat_goes_on_while_a_study_runs(db, workers, storage):
    add_job(db, "j1", study="S-93")
    w = workers()
    w.start()
    child_pids(storage, "j1")
    first = worker_rows(db)["testhost-4242-1"].heartbeat
    later = wait_for(lambda: (row := worker_rows(db)["testhost-4242-1"]).heartbeat > first and row, "a heartbeat")
    assert later.state == "busy" and later.job_id == "j1"
    with db.connect() as connection:
        now = connection.execute(sa.select(sa.func.now())).scalar_one()
    assert now - later.heartbeat < timedelta(seconds=3)
    release(storage, "j1")
    wait_for(lambda: job_of(db, "j1").state == "done", "the job to end")


def test_a_slot_is_busy_with_its_job_then_idle(db, workers, storage):
    add_job(db, "j1", study="S-93")
    w = workers()
    w.register()
    idle_since = worker_rows(db)["testhost-4242-1"].since
    thread = in_background(w.run_once, 0)
    child_pids(storage, "j1")
    busy = worker_rows(db)["testhost-4242-1"]
    assert (busy.state, busy.job_id) == ("busy", "j1") and busy.since >= idle_since
    assert job_of(db, "j1").worker_id == "testhost-4242-1"
    release(storage, "j1")
    thread.join(WAIT)
    idle = worker_rows(db)["testhost-4242-1"]
    assert (idle.state, idle.job_id) == ("idle", None) and idle.since >= busy.since


def test_nothing_waiting_claims_nothing(db, workers):
    w = workers()
    w.register()
    assert w.run_once(0) is None
    assert worker_rows(db)["testhost-4242-1"].state == "idle"


def test_two_slots_run_two_jobs_at_once(db, workers, storage):
    add_job(db, "ja", tenant=A, project_id="pa", study="S-93", offset=0)
    add_job(db, "jb", tenant=B, project_id="pb", study="S-93", offset=1)
    w = workers(slots=2)
    w.start()
    child_pids(storage, "ja")
    child_pids(storage, "jb")
    rows = worker_rows(db)
    assert {row.job_id for row in rows.values()} == {"ja", "jb"}
    assert {job_of(db, "ja").worker_id, job_of(db, "jb").worker_id} == set(w.ids)
    release(storage, "ja")
    release(storage, "jb")
    wait_for(lambda: job_of(db, "ja").state == job_of(db, "jb").state == "done", "both jobs to end")


def test_one_slot_runs_one_job_at_a_time(db, workers, storage):
    add_job(db, "j1", study="S-93", offset=0)
    add_job(db, "j2", study="S-93", offset=1)
    w = workers(slots=1)
    w.start()
    child_pids(storage, "j1")
    time.sleep(0.3)
    assert job_of(db, "j2").state == "queued"
    release(storage, "j1")
    child_pids(storage, "j2")
    release(storage, "j2")
    wait_for(lambda: job_of(db, "j2").state == "done", "the second job to end")


# ---------- a job from queued to done ----------


def test_a_queued_job_runs_the_study_to_done(db, workers, storage):
    add_job(db, "j1", study="S-0", seeds=3)
    w = workers()
    w.register()
    assert w.run_once(0) == "j1"
    done = job_of(db, "j1")
    assert (done.state, done.reason, done.progress) == ("done", None, 1.0)
    assert done.worker_id == "testhost-4242-1"
    assert done.started is not None and done.finished >= done.started
    assert isinstance(done.run_s, int) and 0 <= done.run_s <= (done.finished - done.started).total_seconds() + 1
    [event] = usage_of(db, "j1")
    assert (event.tenant, event.project, event.run_s) == (A, "pa", done.run_s)
    [folder] = (storage.results_dir(A, "pa") / "s0").iterdir()
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d-\d\d_s0_chip_nominal", folder.name)
    assert {"results.h5", "report.md", "run.log"} <= {p.name for p in folder.iterdir()}
    # J-07: the run is indexed in the transaction that ends the job, and the job names it.
    assert done.run_id == folder.name
    [row] = runs_of(db).values()
    assert (row.run_id, row.project, row.job_id, row.study, row.corner, row.pack_version) == (
        folder.name, "pa", "j1", "S-0", "nominal", 1)
    assert row.bytes == sum(p.stat().st_size for p in folder.iterdir())
    assert row.attributes["verdict"] == row.verdict and row.attributes["state"] == "done"
    assert row.created == done.finished


def test_the_run_header_names_the_job_s_project_and_version(db, workers, storage):
    """C-11, J-10's task 1: every study gets `--project <project id>` and `--pack-version <n>`, and its run says so."""
    add_version(db, "pa", 2, GOOD)
    add_job(db, "j1", study="S-0", version=2)
    w = workers()
    w.register()
    w.run_once(0)
    done = job_of(db, "j1")
    assert done.state == "done"
    row = runs_of(db)[done.run_id]
    assert (row.attributes["project"], row.attributes["pack_version"], row.attributes["pack_name"]) == ("pa", 2, "chip")


def test_the_job_runs_on_a_copy_of_its_version_named_after_the_project(db, workers, storage):
    changed = {**GOOD, "readme": GOOD["readme"] + "\nVersion two.\n"}
    add_version(db, "pa", 2, changed)
    add_job(db, "j1", study="S-0", version=2)
    w = workers()
    w.register()
    w.run_once(0)
    pack = storage.job_pack_dir("j1") / "chip"
    assert sorted(p.name for p in pack.iterdir()) == sorted(TEXT_FILES.values())
    for key, name in TEXT_FILES.items():
        assert (pack / name).read_text() == changed[key]


def test_the_study_gets_the_command_line_a_small_environment_its_own_group_and_nice(db, workers, storage,
                                                                                    monkeypatch):
    for name, value in (("QTWIN_ENGINE_TOKEN", "the-token"), ("QTWIN_ENGINE_TOKEN_NEXT", "the-next"),
                        ("QTWIN_ENGINE_DATABASE_URL", "postgresql://" + "secret@" + "db/x"), ("SENTRY_DSN", "https://k@e/1"),
                        ("POSTGRES_PASSWORD", "pw"), ("SOME_CLOUD_SECRET", "s")):
        monkeypatch.setenv(name, value)
    add_version(db, "pa", 2, GOOD)
    add_job(db, "j1", study="S-91", corner="weak", seeds=7, version=2)
    w = workers(cores=3)
    w.register()
    w.run_once(0)
    assert job_of(db, "j1").state == "done"
    child = json.loads((storage.root / "jobs" / "j1" / "child.json").read_text())
    assert child["argv"][:2] == ["--mode", "env"]
    assert child["argv"][2:] == ["--pack-dir", str(storage.job_pack_dir("j1") / "chip"),
                                 "--results-root", str(storage.results_dir(A, "pa")),
                                 "--corner", "weak", "--seeds", "1000:7", "--workers", "3",
                                 "--run-id", job_of(db, "j1").run_id, "--project", "pa", "--pack-version", "2"]
    assert job_of(db, "j1").run_id.endswith("_s91_chip_weak")
    shown = json.dumps(child["env"])
    for secret in ("the-token", "the-next", "secret@db", "k@e", "SOME_CLOUD_SECRET", "POSTGRES", "DATABASE_URL"):
        assert secret not in shown
    assert set(child["env"]) <= {"PATH", "LANG", "LC_ALL", "TZ", "TMPDIR", "HOME", "PYTHONUNBUFFERED",
                                 "PYTHONDONTWRITEBYTECODE", "QTWIN_GIT_COMMIT", "MPLCONFIGDIR", "LC_CTYPE"}
    assert child["env"]["QTWIN_GIT_COMMIT"] == "abc1234"
    assert child["pgid"] == child["pid"] != os.getpgid(0)
    assert child["nice"] >= min(os.nice(0) + 10, 19)


def test_progress_is_read_from_the_partial_results_and_written_as_a_fraction(db, workers, storage):
    add_job(db, "j1", study="S-92")
    w = workers()
    w.register()
    thread = in_background(w.run_once, 0)
    wait_for(lambda: job_of(db, "j1").progress == 0.75, "progress 3 of 4")
    assert job_of(db, "j1").state == "running"
    release(storage, "j1")
    thread.join(WAIT)
    assert (job_of(db, "j1").state, job_of(db, "j1").progress) == ("done", 1.0)


def test_corner_all_is_one_job_and_one_run(db, workers, storage):
    """J-10: a job of corner `all` writes one run folder whose corner is `all`, indexed as one run."""
    add_job(db, "j1", study="S-0", corner="all")
    w = workers()
    w.register()
    w.run_once(0)
    finished = job_of(db, "j1")
    assert (finished.state, finished.progress) == ("done", 1.0)
    [folder] = (storage.results_dir(A, "pa") / "s0").iterdir()
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d-\d\d_s0_chip_all", folder.name) and finished.run_id == folder.name
    assert {"results.h5", "report.md", "run.log"} <= {p.name for p in folder.iterdir()}
    [row] = runs_of(db).values()
    assert (row.run_id, row.corner, row.job_id, row.attributes["corner"]) == (folder.name, "all", "j1", "all")


def test_corner_all_progress_counts_the_three_corners_in_one_file(db, workers, storage):
    """J-10: while the weak corner runs, the one results.h5 says how far the three corners are together."""
    add_job(db, "j1", study="S-99", corner="all")
    w = workers()
    w.register()
    thread = in_background(w.run_once, 0)
    # nominal done (2 of 2 seeds), weak at 1 of 2: 3 of 6 seeds
    wait_for(lambda: job_of(db, "j1").progress == 0.5, "progress 3 of 6 across the corners")
    assert job_of(db, "j1").state == "running"
    release(storage, "j1")
    thread.join(WAIT)
    finished = job_of(db, "j1")
    assert (finished.state, finished.progress) == ("done", 1.0)
    [folder] = (storage.results_dir(A, "pa") / "s99").iterdir()
    assert folder.name == finished.run_id and folder.name.endswith("_all")
    assert list(runs_of(db)) == [folder.name]


def test_the_run_index_hook_is_called_in_the_transaction_that_ends_the_job(db, workers, storage):
    seen = []

    def index_run(connection, claimed, run_dirs):
        seen.append((claimed.id, [d.name for d in run_dirs],
                     connection.execute(sa.select(job.c.state).where(job.c.id == claimed.id)).scalar_one()))
        return "the-run-id"

    add_job(db, "j1", study="S-0")
    w = workers(index_run=index_run)
    w.register()
    w.run_once(0)
    [(job_id, names, state)] = seen
    assert job_id == "j1" and len(names) == 1 and names[0].endswith("_s0_chip_nominal") and state == "running"
    assert (job_of(db, "j1").state, job_of(db, "j1").run_id) == ("done", "the-run-id")


# ---------- a job that fails ----------


def test_a_pack_that_does_not_load_fails_as_pack_invalid_and_no_study_starts(db, workers, storage):
    add_version(db, "pa", 2, BROKEN)
    add_job(db, "j1", study="S-91", version=2)
    w = workers()
    w.register()
    w.run_once(0)
    failed = job_of(db, "j1")
    assert (failed.state, failed.reason) == ("failed", "pack_invalid")
    assert "gates.yaml" in failed.log_tail
    assert failed.finished is not None and failed.run_s is not None
    assert not (storage.root / "jobs" / "j1" / "child.json").exists()
    assert not storage.results_dir(A, "pa").exists()
    assert len(usage_of(db, "j1")) == 1
    assert worker_rows(db)["testhost-4242-1"].state == "idle"


def test_a_study_that_exits_with_an_error_fails_as_study_error_with_the_last_lines(db, workers):
    add_job(db, "j1", study="S-94")
    w = workers()
    w.register()
    w.run_once(0)
    failed = job_of(db, "j1")
    assert (failed.state, failed.reason, failed.run_id) == ("failed", "study_error", None)
    lines = failed.log_tail.splitlines()
    assert lines[-1] == "the stand-in failed on purpose" and len(lines) == 20
    assert len(usage_of(db, "j1")) == 1


def test_an_unknown_study_fails_as_study_error(db, workers):
    add_job(db, "j1", study="S-77")
    w = workers(study_argv=study_argv_or_unknown)
    w.register()
    w.run_once(0)
    failed = job_of(db, "j1")
    assert (failed.state, failed.reason) == ("failed", "study_error") and "S-77" in failed.log_tail


def study_argv_or_unknown(study):
    if study not in STUDIES:
        raise LookupError(f"no study {study}")
    return STUDIES[study]


def same_minute(monkeypatch):
    """Every run id is chosen at one minute, as two runs that start in the same minute."""
    monkeypatch.setattr(run_index, "run_clock", lambda connection: START)


def test_two_runs_in_one_minute_get_two_run_ids(db, workers, storage, monkeypatch):
    same_minute(monkeypatch)
    add_job(db, "j1", study="S-0", offset=0)
    add_job(db, "j2", study="S-0", offset=1)
    w = workers()
    w.register()
    w.run_once(0)
    w.run_once(0)
    first, second = job_of(db, "j1"), job_of(db, "j2")
    assert (first.state, second.state) == ("done", "done")
    assert (first.run_id, second.run_id) == ("2026-12-10T09-00_s0_chip_nominal", "2026-12-10T09-00_s0_chip_nominal-2")
    assert results_of(storage, 0) == sorted([first.run_id, second.run_id])
    assert sorted(runs_of(db)) == sorted([first.run_id, second.run_id])


def test_a_run_id_is_unique_in_the_tenant_across_projects_of_one_name(db, workers, storage, monkeypatch):
    same_minute(monkeypatch)
    add_project(db, A, "pc", "chip")
    add_job(db, "j1", study="S-0", offset=0)
    add_job(db, "j2", project_id="pc", study="S-0", offset=1)
    add_job(db, "jb", tenant=B, project_id="pb", study="S-0", offset=2)
    w = workers()
    w.register()
    for _ in range(3):
        w.run_once(0)
    assert job_of(db, "j1").run_id == "2026-12-10T09-00_s0_chip_nominal"
    assert job_of(db, "j2").run_id == "2026-12-10T09-00_s0_chip_nominal-2"
    assert job_of(db, "jb").run_id == "2026-12-10T09-00_s0_other_nominal"


def test_a_folder_left_with_the_run_id_s_name_is_stepped_over(db, workers, storage, monkeypatch):
    same_minute(monkeypatch)
    left = storage.run_dir(A, "pa", "s0", "2026-12-10T09-00_s0_chip_nominal")
    left.mkdir(parents=True)
    add_job(db, "j1", study="S-0")
    w = workers()
    w.register()
    w.run_once(0)
    assert (job_of(db, "j1").state, job_of(db, "j1").run_id) == ("done", "2026-12-10T09-00_s0_chip_nominal-2")
    assert left.is_dir()


def test_the_run_id_is_on_the_job_while_it_runs(db, workers, storage, monkeypatch):
    same_minute(monkeypatch)
    add_job(db, "j1", study="S-92")
    w = workers()
    w.register()
    thread = in_background(w.run_once, 0)
    wait_for(lambda: job_of(db, "j1").progress == 0.75, "the study to write its run folder")
    assert job_of(db, "j1").run_id == "2026-12-10T09-00_s92_chip_nominal"
    assert runs_of(db) == {}                     # indexed only when done
    release(storage, "j1")
    thread.join(WAIT)
    assert list(runs_of(db)) == ["2026-12-10T09-00_s92_chip_nominal"]


def test_a_study_that_ends_well_without_its_run_fails_as_study_error(db, workers, storage):
    add_job(db, "j1", study="S-98")
    w = workers()
    w.register()
    w.run_once(0)
    failed = job_of(db, "j1")
    assert (failed.state, failed.reason, failed.run_id) == ("failed", "study_error", None)
    assert failed.log_tail.splitlines()[-1] == "The study ended without writing its run."
    assert runs_of(db) == {}


def test_a_failed_study_s_partial_run_folder_is_removed(db, workers, storage):
    add_job(db, "j1", study="S-97")
    w = workers()
    w.register()
    w.run_once(0)
    failed = job_of(db, "j1")
    assert (failed.state, failed.reason, failed.run_id) == ("failed", "study_error", None)
    assert "failed half way" in failed.log_tail
    assert results_of(storage, 97) == []
    assert runs_of(db) == {}
    assert (storage.root / "jobs" / "j1" / "run.log").is_file()


@pytest.mark.parametrize("hop", ["jobs", "results"])
def test_a_link_planted_after_the_check_is_not_followed_when_the_worker_makes_its_folders(db, workers, storage,
                                                                                          tmp_path, monkeypatch, hop):
    """F9: the worker makes the job folder and `results/<study>` one folder at a time with no link followed, so
    a link that appears between the path check and the making (the check is turned off here) leads nowhere."""
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    link = storage.root / "jobs" if hop == "jobs" else storage.project_dir(A, "pa") / "results"
    link.parent.mkdir(parents=True)
    os.symlink(elsewhere, link)
    monkeypatch.setattr(storage, "_checked", lambda path: path)
    add_job(db, "j1", study="S-0")
    w = workers()
    w.register()
    w.run_once(0)
    failed = job_of(db, "j1")
    assert failed.state == "failed" and failed.run_id is None
    assert list(elsewhere.iterdir()) == []


def test_the_index_rebuilt_from_the_files_matches_the_one_the_worker_wrote(db, workers, storage, monkeypatch):
    same_minute(monkeypatch)
    for n, (study, corner) in enumerate((("S-0", "nominal"), ("S-0", "nominal"), ("S-0", "all"), ("S-97", "best"))):
        add_job(db, f"j{n}", study=study, corner=corner, offset=n)
    w = workers()
    w.register()
    while w.run_once(0):
        pass
    written = {k: (v.job_id, v.study, v.corner, v.pack_version, v.bytes, v.created, v.attributes)
               for k, v in runs_of(db).items()}
    assert len(written) == 3                       # two nominal runs and one `all` run (J-10)
    with db.begin() as connection:
        connection.execute(run.delete())
    assert run_index.rebuild(db, storage, A) == sorted(written)
    assert {k: (v.job_id, v.study, v.corner, v.pack_version, v.bytes, v.created, v.attributes)
            for k, v in runs_of(db).items()} == written


# ---------- a study started with `--workers k` runs no more than k processes (B§10 "Worker") ----------


def group_in(folder: Path) -> list[tuple[int, int, str]]:
    """The running processes whose working folder is ``folder`` (a job's study and every process it started):
    ``(pid, process group, command line)``."""
    target = os.path.realpath(folder)
    found = []
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            if os.readlink(f"/proc/{name}/cwd") != target:
                continue
            fields = Path(f"/proc/{name}/stat").read_text().rsplit(") ", 1)[1].split()
            command = Path(f"/proc/{name}/cmdline").read_bytes().replace(b"\0", b" ").decode()
        except (OSError, IndexError):     # gone meanwhile
            continue
        if fields[0] != "Z":
            found.append((int(name), int(fields[2]), command))
    return found


def pool_kind(pid: int, group: int, command: str) -> str:
    """A process of a study's group: the study (the group's leader), the pool's resource tracker, or a pool
    process. A process caught between fork and exec still shows the study's command line; it is one the pool
    is starting, so it counts as a pool process."""
    if pid == group:
        return "study"
    return "tracker" if "resource_tracker" in command else "pool"


class GroupWatch:
    """Samples a job's processes every few milliseconds while it runs: the most of each kind seen at once."""

    def __init__(self, folder: Path):
        self.folder, self.most, self.groups, self.pids = folder, {"pool": 0, "tracker": 0, "study": 0}, set(), set()
        self._stop = threading.Event()
        self._thread = in_background(self._loop)

    def _loop(self):
        while not self._stop.is_set():
            members = group_in(self.folder)
            for kind in self.most:
                self.most[kind] = max(self.most[kind], sum(pool_kind(*m) == kind for m in members))
            self.groups |= {group for _, group, _ in members}
            self.pids |= {pid for pid, _, _ in members}
            time.sleep(0.005)

    def stop(self):
        self._stop.set()
        self._thread.join(WAIT)


@pytest.mark.parametrize("k", [1, 2, 3])
def test_a_study_started_with_workers_k_runs_no_more_than_k_processes(db, workers, storage, k):
    """The worker passes `--workers <QTWIN_WORKER_CORES>`; the studies' pool (`studies._chip.run_chips`) then runs
    at most k processes at once, each in the study's group. Six jobs, each holding its process for a while, so the
    pool is full while it is watched."""
    add_job(db, "j1", study="S-90", seeds=6)
    w = workers(cores=k)
    w.register()
    folder = storage.root / "jobs" / "j1"
    folder.mkdir(parents=True)
    watch = GroupWatch(folder)
    try:
        assert w.run_once(0) == "j1"
    finally:
        watch.stop()
    assert job_of(db, "j1").state == "done"
    pool = json.loads((folder / "pool.json").read_text())
    assert len(pool["ran"]) <= k                                # the jobs ran in no more than k processes
    assert pool["ran"] == ([pool["study"]] if k == 1 else pool["ran"])   # `--workers 1`: in the study's own
    assert watch.groups == {pool["study"]}                      # every process in the study's own group
    if k == 1:
        assert watch.most == {"pool": 0, "tracker": 0, "study": 1}
    else:
        assert watch.most["pool"] == k                          # the pool was full: k at once, never more
        assert watch.most["study"] == 1 and watch.most["tracker"] <= 1
    assert not any(alive(pid) for pid in watch.pids)            # and nothing is left once the job has ended
    assert group_in(folder) == []


def test_a_real_chip_study_with_workers_2_runs_no_more_than_2_processes(db, workers, storage):
    """S-3 on the 6-mode example, started by the worker as in production (`python -m studies.s3_hom`)."""
    files = {key: (TESTS / "packs" / "demo-mesh-6" / name).read_text() for key, name in TEXT_FILES.items()}
    add_project(db, A, "p6", "demo-mesh-6", files=files)
    add_job(db, "j1", project_id="p6", study="S-3", seeds=4)
    w = workers(cores=2, study_argv=lambda study: STUDIES.get(study) or study_argv(study))
    w.register()
    folder = storage.root / "jobs" / "j1"
    folder.mkdir(parents=True)
    watch = GroupWatch(folder)
    try:
        assert w.run_once(0) == "j1"
    finally:
        watch.stop()
    done = job_of(db, "j1")
    assert (done.state, done.reason) == ("done", None), done.log_tail
    assert done.run_id.endswith("_s3_demo-mesh-6_nominal") and done.run_id in runs_of(db)
    assert 1 <= watch.most["pool"] <= 2 and watch.most["study"] == 1 and len(watch.groups) == 1
    assert not any(alive(pid) for pid in watch.pids)
    assert group_in(folder) == []


# ---------- S-8: a job that compares packs (J-02's note for the worker) ----------

DEMO = {name: {key: (TESTS / "packs" / name / file).read_text() for key, file in TEXT_FILES.items()}
        for name in ("demo-mesh-6", "demo-mesh-16")}
#: S-8 as in production, with its command line written to `argv.json` in its working folder (the job's folder).
RECORD_S8 = [sys.executable, "-c",
             ("import json, runpy, sys; open('argv.json', 'w').write(json.dumps(sys.argv[1:])); sys.argv[0] = 's8'; "
              "runpy.run_module('studies.s8_compare', run_name='__main__')")]


def real_studies(study):
    return STUDIES.get(study) or study_argv(study)


def recording_s8(study):
    return RECORD_S8 if study == "S-8" else real_studies(study)


def s1_run_on(db, w, job_id, tenant, project_id, offset):
    """A finished S-1 run of the project, through the worker."""
    add_job(db, job_id, tenant=tenant, project_id=project_id, study="S-1", offset=offset)
    assert w.run_once(0) == job_id
    done = job_of(db, job_id)
    assert done.state == "done", done.log_tail
    return done.run_id


def two_designs(db, tenant=A):
    """Two projects of one tenant, each a demo pack: the job's own (`p6`) and the one it compares (`p16`)."""
    add_project(db, tenant, "p6", "demo-mesh-6", files=DEMO["demo-mesh-6"])
    add_project(db, tenant, "p16", "demo-mesh-16", files=DEMO["demo-mesh-16"])


def test_an_s8_job_compares_two_projects_of_its_tenant_end_to_end(db, workers, storage):
    two_designs(db)
    w = workers(study_argv=real_studies)
    w.register()
    own = s1_run_on(db, w, "j-s1-own", A, "p6", 0)
    other = s1_run_on(db, w, "j-s1-other", A, "p16", 1)
    add_job(db, "j8", project_id="p6", study="S-8", offset=2, compare=[{"project": "p16", "version": 1}])
    assert w.run_once(0) == "j8"
    done = job_of(db, "j8")
    assert (done.state, done.reason, done.progress) == ("done", None, 1.0), done.log_tail
    assert done.run_id.endswith("_s8_demo-mesh-6_nominal")
    row = runs_of(db)[done.run_id]
    assert (row.project, row.study, row.job_id, row.pack_version) == ("p6", "S-8", "j8", 1)
    assert row.attributes["project"] == "p6" and row.attributes["pack_versions"] == [1, 1]
    assert sorted(row.attributes["source_runs"]) == sorted([own, other])
    folder = storage.run_dir(A, "p6", "s8", done.run_id)
    compared = readers.read_run(storage, folder)["compare"]
    assert compared["packs"] == ["demo-mesh-6", "demo-mesh-16"]
    # each pack found its own S-1 run, in its own project's results
    assert all(isinstance(value, float) for value in compared["fibre_to_fibre_db"])
    assert (storage.job_pack_dir("j8") / "demo-mesh-6" / "design.yaml").is_file()
    assert (storage.job_packs_dir("j8", 0) / "demo-mesh-16" / "design.yaml").read_text() == \
        DEMO["demo-mesh-16"]["design"]
    assert len(usage_of(db, "j8")) == 1


def test_an_s8_job_gets_each_pack_with_its_own_runs_folder_and_version_own_pack_first(db, workers, storage):
    two_designs(db)
    add_version(db, "p16", 2, DEMO["demo-mesh-16"])
    # a second project of the same name: S-8 tells packs apart by name, release and version, so it is at version 2
    add_project(db, A, "p6b", "demo-mesh-6", files=DEMO["demo-mesh-6"], n=2)
    w = workers(study_argv=recording_s8)
    w.register()
    add_job(db, "j8", project_id="p6", study="S-8", corner="weak",
            compare=[{"project": "p16", "version": 2}, {"project": "p6b", "version": 2}])
    w.run_once(0)
    done = job_of(db, "j8")
    assert done.state == "done", done.log_tail
    argv = json.loads((storage.job_dir("j8") / "argv.json").read_text())
    assert argv == [
        "--pack-dir", str(storage.job_pack_dir("j8") / "demo-mesh-6"),
        "--runs-root", str(storage.results_dir(A, "p6")), "--pack-version", "1",
        "--pack-dir", str(storage.job_packs_dir("j8", 0) / "demo-mesh-16"),
        "--runs-root", str(storage.results_dir(A, "p16")), "--pack-version", "2",
        "--pack-dir", str(storage.job_packs_dir("j8", 1) / "demo-mesh-6"),
        "--runs-root", str(storage.results_dir(A, "p6b")), "--pack-version", "2",
        "--results-root", str(storage.results_dir(A, "p6")), "--corner", "weak",
        "--run-id", done.run_id, "--project", "p6"]


def test_an_s8_job_never_reads_another_tenant_s_runs(db, workers, storage):
    """Isolation: tenant B has a project of the same name with a finished S-1 run; A's comparison passes no folder
    of B's and reads none of B's runs."""
    two_designs(db)
    add_project(db, B, "pb16", "demo-mesh-16", files=DEMO["demo-mesh-16"])     # same name, other tenant
    w = workers(study_argv=recording_s8)
    w.register()
    theirs = s1_run_on(db, w, "j-b", B, "pb16", 0)
    add_job(db, "j8", project_id="p6", study="S-8", offset=1, compare=[{"project": "p16", "version": 1}])
    w.run_once(0)
    done = job_of(db, "j8")
    assert done.state == "done", done.log_tail
    argv = json.dumps(json.loads((storage.job_dir("j8") / "argv.json").read_text()))
    assert B not in argv and "pb16" not in argv
    row = runs_of(db)[done.run_id]
    assert theirs not in json.dumps(row.attributes)
    assert row.attributes["source_runs"] == ["—"]          # A's two projects have no runs yet
    compared = readers.read_run(storage, storage.run_dir(A, "p6", "s8", done.run_id))["compare"]
    assert compared["fibre_to_fibre_db"] == [None, None]                         # nothing read


@pytest.mark.parametrize("case", ["deleted", "another tenant's", "unknown version", "not a pack item"])
def test_an_s8_job_whose_compared_pack_is_gone_when_it_starts_fails_as_pack_invalid(db, workers, storage, case):
    """D-B-23 (7), placeholder `pack_invalid`: checked again at start, under the job's tenant, deleted rows left
    out. The line it leaves names no other tenant's data, and no study starts."""
    two_designs(db)
    add_project(db, B, "pb-hidden-x", "b-hidden-name", files=DEMO["demo-mesh-16"])
    item = {"deleted": {"project": "p16", "version": 1}, "another tenant's": {"project": "pb-hidden-x", "version": 1},
            "unknown version": {"project": "p16", "version": 7}, "not a pack item": "p16"}[case]
    add_job(db, "j8", project_id="p6", study="S-8", compare=[item])
    if case == "deleted":       # while the job waited
        with db.begin() as connection:
            connection.execute(project.update().where(project.c.id == "p16").values(deleted=sa.func.now()))
    w = workers(study_argv=recording_s8)
    w.register()
    assert w.run_once(0) == "j8"
    failed = job_of(db, "j8")
    assert (failed.state, failed.reason, failed.run_id) == ("failed", "pack_invalid", None)
    assert "compare.0" in failed.log_tail
    shown = failed.log_tail + (storage.job_log("j8")).read_text()
    for hidden in ("pb-hidden-x", "b-hidden-name", B, "p16", "demo-mesh-16"):
        assert hidden not in shown
    assert not (storage.job_dir("j8") / "argv.json").exists()        # no study started
    assert not storage.job_packs_dir("j8", 0).exists()
    assert not (storage.results_dir(A, "p6") / "s8").exists() or not list((storage.results_dir(A, "p6") / "s8").iterdir())
    assert len(usage_of(db, "j8")) == 1


def test_an_s8_job_whose_compared_pack_does_not_load_fails_as_pack_invalid(db, workers, storage):
    two_designs(db)
    add_version(db, "p16", 2, {**DEMO["demo-mesh-16"], "gates": "gates: [unclosed\n"})
    add_job(db, "j8", project_id="p6", study="S-8", compare=[{"project": "p16", "version": 2}])
    w = workers(study_argv=recording_s8)
    w.register()
    w.run_once(0)
    failed = job_of(db, "j8")
    assert (failed.state, failed.reason) == ("failed", "pack_invalid")
    assert "gates" in failed.log_tail
    assert not (storage.job_dir("j8") / "argv.json").exists()


# ---------- stopping, and jobs others have changed ----------


def test_a_clean_stop_stops_the_study_s_whole_group_and_ends_the_job_as_worker_lost(db, workers, storage):
    add_job(db, "j1", study="S-93")
    w = workers()
    w.start()
    pids = child_pids(storage, "j1")
    assert all(alive(pid) for pid in pids)
    w.stop()
    assert not any(alive(pid) for pid in pids)
    stopped = job_of(db, "j1")
    assert (stopped.state, stopped.reason) == ("failed", "worker_lost")
    assert "stopped" in stopped.log_tail
    assert worker_rows(db) == {}


def test_no_process_of_a_finished_job_is_left_running(db, workers, storage):
    add_job(db, "j1", study="S-93")
    w = workers()
    w.register()
    thread = in_background(w.run_once, 0)
    pids = child_pids(storage, "j1")
    # The study ends but leaves its helper behind (see worker_study.py): the worker ends the whole group.
    release(storage, "j1")
    thread.join(WAIT)
    assert job_of(db, "j1").state == "done"
    assert not any(alive(pid) for pid in pids)


@pytest.mark.parametrize("delete", ["project", "workspace"])
def test_a_job_whose_project_is_deleted_while_it_runs_ends_cancelled_and_is_purged(db, workers, storage, delete):
    add_project(db, A, "pa2", "kept")     # the workspace holds another project, which a project delete leaves
    add_job(db, "j1", study="S-92")
    w = workers()
    w.register()
    thread = in_background(w.run_once, 0)
    wait_for(lambda: job_of(db, "j1").progress == 0.75, "the study to run")
    if delete == "project":
        deletion.delete_project(db, storage, A, "pa")
    else:
        deletion.delete_tenant(db, storage, A)
    assert job_of(db, "j1").cancel_requested
    release(storage, "j1")
    thread.join(WAIT)
    assert job_of(db, "j1") is None
    with db.connect() as connection:
        assert connection.execute(sa.select(project).where(project.c.id == "pa")).first() is None
        assert connection.execute(sa.select(run).where(run.c.tenant == A)).first() is None
        left = connection.execute(sa.select(project.c.id).where(project.c.tenant == A)).scalars().all()
    assert not (storage.root / "jobs" / "j1").exists()
    assert not storage.project_dir(A, "pa").exists()
    assert worker_rows(db)["testhost-4242-1"].state == "idle"
    if delete == "project":
        assert left == ["pa2"]
        assert len(usage_of(db, "j1")) == 1     # D-B-9: a project delete keeps the run time used
    else:
        assert left == []
        assert not (storage.root / "tenants" / A).exists()
        assert usage_of(db, "j1") == []         # D-B-9: nothing of a deleted workspace is left, usage included


@pytest.mark.parametrize("delete", ["project", "workspace"])
def test_the_only_project_deleted_while_its_job_runs_keeps_the_usage_events_a_workspace_delete_does_not(
        db, workers, storage, delete):
    """D-B-9: the purge after the stop tells a deleted workspace from a workspace whose last project was deleted."""
    add_job(db, "j0", study="S-0", offset=0)
    add_job(db, "j1", study="S-92", offset=1)
    w = workers()
    w.register()
    assert w.run_once(0) == "j0"
    thread = in_background(w.run_once, 0)
    wait_for(lambda: job_of(db, "j1").progress == 0.75, "the study to run")
    if delete == "project":
        deletion.delete_project(db, storage, A, "pa")
    else:
        deletion.delete_tenant(db, storage, A)
    release(storage, "j1")
    thread.join(WAIT)
    assert job_of(db, "j1") is None
    with db.connect() as connection:
        assert connection.execute(sa.select(project.c.id).where(project.c.tenant == A)).first() is None
        events = connection.execute(sa.select(usage_event.c.job_id).where(usage_event.c.tenant == A)
                                    .order_by(usage_event.c.job_id)).scalars().all()
    assert events == (["j0", "j1"] if delete == "project" else [])
    assert len(usage_of(db, "j1") + usage_of(db, "j0")) == len(events)


def test_after_a_workspace_delete_no_usage_row_is_left_and_another_workspace_keeps_its_own(db, workers, storage):
    """The stopped job's usage event is written before the purge, so the purge removes it with the rest."""
    add_job(db, "ja", tenant=A, project_id="pa", study="S-0", offset=0)
    add_job(db, "jb", tenant=B, project_id="pb", study="S-0", offset=1)
    add_job(db, "ja2", tenant=A, project_id="pa", study="S-92", offset=2)
    w = workers()
    w.register()
    assert w.run_once(0) == "ja" and w.run_once(0) == "jb"
    thread = in_background(w.run_once, 0)
    wait_for(lambda: job_of(db, "ja2").progress == 0.75, "the study to run")
    deletion.delete_tenant(db, storage, A)
    release(storage, "ja2")
    thread.join(WAIT)
    with db.connect() as connection:
        tenants = connection.execute(sa.select(usage_event.c.tenant)).scalars().all()
    assert tenants == [B]


def test_a_job_another_party_has_ended_is_left_as_it_is(db, workers, storage):
    """J-05's lost-worker sweep may end a job first; the worker then writes nothing over it."""
    add_job(db, "j1", study="S-93")
    w = workers()
    w.register()
    thread = in_background(w.run_once, 0)
    child_pids(storage, "j1")
    with db.begin() as connection:
        connection.execute(job.update().where(job.c.id == "j1")
                           .values(state="failed", reason="worker_lost", finished=sa.func.now()))
    release(storage, "j1")
    thread.join(WAIT)
    assert (job_of(db, "j1").state, job_of(db, "j1").reason) == ("failed", "worker_lost")
    assert usage_of(db, "j1") == []
    assert worker_rows(db)["testhost-4242-1"].state == "idle"


# ---------- J-05: time limit, cancel, out of memory, lost worker ----------


def results_of(storage, study_n: int) -> list:
    folder = storage.results_dir(A, "pa") / f"s{study_n}"
    return sorted(p.name for p in folder.iterdir()) if folder.exists() else []


def test_a_run_over_its_time_limit_is_killed_with_its_whole_group_and_writes_no_run(db, workers, storage):
    add_job(db, "j1", study="S-92", run_max_s=1)
    w = workers()
    w.register()
    thread = in_background(w.run_once, 0)
    pids = child_pids(storage, "j1")
    thread.join(WAIT)
    assert not thread.is_alive()
    assert not any(alive(pid) for pid in pids)
    stopped = job_of(db, "j1")
    assert (stopped.state, stopped.reason, stopped.run_s, stopped.run_id) == ("failed", "time_limit", 1, None)
    assert stopped.log_tail.splitlines()[-1] == "The run was stopped at its time limit of 1 s."
    assert "stand-in progress starting" in stopped.log_tail
    [event] = usage_of(db, "j1")
    assert event.run_s == 1
    assert results_of(storage, 92) == []
    assert worker_rows(db)["testhost-4242-1"].state == "idle"


def test_a_run_within_its_time_limit_is_not_stopped(db, workers, storage):
    add_job(db, "j1", study="S-0", run_max_s=60)
    w = workers()
    w.register()
    w.run_once(0)
    assert job_of(db, "j1").state == "done"


def test_cancel_requested_kills_the_whole_group_and_ends_cancelled_with_no_run_folder(db, workers, storage):
    add_job(db, "j1", study="S-92")
    w = workers()
    w.register()
    thread = in_background(w.run_once, 0)
    pids = child_pids(storage, "j1")
    wait_for(lambda: job_of(db, "j1").progress == 0.75, "the study to write its run folder")
    assert len(results_of(storage, 92)) == 1
    with db.begin() as connection:
        connection.execute(job.update().where(job.c.id == "j1").values(cancel_requested=True))
    thread.join(WAIT)      # no release: the worker stops it
    assert not thread.is_alive()
    assert not any(alive(pid) for pid in pids)
    cancelled = job_of(db, "j1")
    assert (cancelled.state, cancelled.reason, cancelled.log_tail, cancelled.run_id) == ("cancelled", None, None, None)
    assert cancelled.finished is not None and cancelled.run_s is not None
    assert len(usage_of(db, "j1")) == 1
    assert results_of(storage, 92) == []        # a rebuilt index cannot show it
    assert (storage.root / "jobs" / "j1" / "run.log").is_file()
    assert worker_rows(db)["testhost-4242-1"].state == "idle"


def test_a_job_cancelled_as_its_study_ends_keeps_no_run_folder(db, workers, storage):
    """The cancel arrives after the study wrote its run but before the job ended: the run goes too."""
    def index_run(connection, claimed, run_dirs):
        raise AssertionError("a cancelled job is not indexed")

    add_job(db, "j1", study="S-0")
    w = workers(index_run=index_run)
    w.register()
    original = w._finish

    def finish_after_cancel(wid, claimed, outcome):
        with db.begin() as connection:
            connection.execute(job.update().where(job.c.id == claimed.id).values(cancel_requested=True))
        original(wid, claimed, outcome)

    w._finish = finish_after_cancel
    w.run_once(0)
    assert job_of(db, "j1").state == "cancelled"
    assert list((storage.results_dir(A, "pa") / "s0").iterdir()) == []


def test_a_study_killed_by_the_kernel_ends_as_memory(db, workers):
    add_job(db, "j1", study="S-95")
    w = workers()
    w.register()
    w.run_once(0)
    failed = job_of(db, "j1")
    assert (failed.state, failed.reason) == ("failed", "memory")
    lines = failed.log_tail.splitlines()
    assert lines[-1] == "The study was stopped by the system: it ran out of memory."
    assert lines[-2] == "line 29" and len(lines) == 20
    assert len(usage_of(db, "j1")) == 1


def test_a_study_that_fails_after_an_out_of_memory_kill_in_the_container_ends_as_memory(db, workers, storage,
                                                                                         memory_events):
    """The kernel may kill one of the study's pool processes; the study then exits with an error. The container's
    `memory.events` counts the kill."""
    add_job(db, "j1", study="S-96")
    w = workers()
    w.register()
    thread = in_background(w.run_once, 0)
    printed(storage, "j1", "abruptly")
    memory_events.write_text(memory_events.read_text().replace("oom_kill 0", "oom_kill 1"))
    release(storage, "j1")
    thread.join(WAIT)
    assert (job_of(db, "j1").state, job_of(db, "j1").reason) == ("failed", "memory")


def test_a_study_that_fails_with_no_out_of_memory_kill_is_a_study_error(db, workers, storage):
    add_job(db, "j1", study="S-96")
    w = workers()
    w.register()
    thread = in_background(w.run_once, 0)
    # `running` is written at the claim, before the job's folder exists: wait for the study itself (a release
    # written earlier has no folder to go to)
    printed(storage, "j1", "abruptly")
    release(storage, "j1")
    thread.join(WAIT)
    failed = job_of(db, "j1")
    assert (failed.state, failed.reason) == ("failed", "study_error")
    assert failed.log_tail.splitlines()[-1] == "a pool process ended abruptly"


@pytest.mark.parametrize(("text", "count"), [("low 0\noom 2\noom_kill 3\n", 3), ("oom_kill 0", 0), ("", None),
                                             ("oom_kill x\n", None)])
def test_the_out_of_memory_kills_are_read_from_memory_events(tmp_path, text, count):
    path = tmp_path / "memory.events"
    path.write_text(text)
    assert oom_kills(path) == count
    assert oom_kills(tmp_path / "missing") is None
    assert oom_kills(None) is None


def test_the_worker_finds_its_own_cgroup_s_memory_events():
    found = memory_events_path()
    if found is not None:
        assert found.name == "memory.events" and found.is_relative_to("/sys/fs/cgroup")


def make_lost(db, wid):
    """A worker that has not been heard from for an hour."""
    with db.begin() as connection:
        connection.execute(worker.update().where(worker.c.id == wid)
                           .values(heartbeat=sa.func.now() - timedelta(hours=1)))


def test_a_running_job_of_a_silent_worker_ends_as_worker_lost_and_its_processes_are_killed(db, workers, storage):
    add_job(db, "j1", study="S-92")
    lost = workers()                 # registered, but never starts its heartbeat
    lost.register()
    thread = in_background(lost.run_once, 0)
    pids = child_pids(storage, "j1")
    make_lost(db, "testhost-4242-1")
    other = workers(pid=4343)
    wait_for(lambda: results_of(storage, 92), "the study to write its run folder")
    assert job_of(db, "j1").run_id in results_of(storage, 92)
    assert other.sweep() == ["j1"]
    ended = job_of(db, "j1")
    assert (ended.state, ended.reason, ended.run_id) == ("failed", "worker_lost", None)
    assert results_of(storage, 92) == []           # J-07: the lost job's partial run folder goes
    assert "worker" in ended.log_tail and ended.finished is not None and ended.run_s is not None
    [event] = usage_of(db, "j1")
    assert event.run_s == ended.run_s
    wait_for(lambda: not any(alive(pid) for pid in pids), "the lost job's processes to be killed")
    thread.join(WAIT)
    assert not thread.is_alive()
    assert (job_of(db, "j1").state, job_of(db, "j1").reason) == ("failed", "worker_lost")   # left as the sweep ended it
    assert len(usage_of(db, "j1")) == 1
    assert other.sweep() == []
    # It is not run again.
    assert other.run_once(0) is None


def test_the_processes_a_lost_worker_left_on_this_host_are_killed(db, workers, storage):
    """A worker that died leaves its study running in the study's own group; the sweep finds it by its working
    folder, the job's folder, and kills its group."""
    add_job(db, "j1", study="S-93", state="running", worker_id="nohost-1-1", started=START)
    folder = storage.job_dir("j1")
    folder.mkdir(parents=True)
    left = subprocess.Popen([*STUDIES["S-93"], "--pack-dir", str(TESTS / "packs" / "tiny-mesh-4"),
                             "--results-root", str(storage.root / "elsewhere")], cwd=folder, process_group=0,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        pids = child_pids(storage, "j1")
        assert workers().sweep() == ["j1"]
        wait_for(lambda: not any(alive(pid) for pid in pids), "the left-behind processes to be killed")
        assert left.wait(WAIT) == -signal.SIGKILL
    finally:
        try:
            os.killpg(left.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        left.wait()


def test_a_running_job_whose_worker_row_is_not_busy_with_it_or_gone_is_swept(db, workers):
    w = workers()
    w.register()                                           # its row is idle
    add_job(db, "j-idle", study="S-93", state="running", worker_id="testhost-4242-1", started=START)
    add_job(db, "j-gone", study="S-93", state="running", worker_id="nohost-1-1", started=START, offset=1)
    add_job(db, "j-other", tenant=B, project_id="pb", study="S-93", state="running", worker_id="testhost-4242-1",
            started=START, offset=2)
    with db.begin() as connection:
        connection.execute(worker.update().where(worker.c.id == "testhost-4242-1")
                           .values(state="busy", job_id="j-other"))
    assert w.sweep() == ["j-gone", "j-idle"]
    assert {job_of(db, j).reason for j in ("j-idle", "j-gone")} == {"worker_lost"}
    assert job_of(db, "j-other").state == "running"


def test_a_job_running_under_a_live_busy_slot_is_not_swept(db, workers, storage):
    add_job(db, "j1", study="S-93")
    w = workers()
    w.start()
    child_pids(storage, "j1")
    assert w.sweep() == []
    assert workers(pid=4343).sweep() == []
    assert job_of(db, "j1").state == "running"
    release(storage, "j1")
    wait_for(lambda: job_of(db, "j1").state == "done", "the job to end")


def test_a_lost_job_with_cancel_requested_ends_cancelled(db, workers):
    add_job(db, "j1", study="S-93", state="running", worker_id="nohost-1-1", started=START, cancel_requested=True)
    assert workers().sweep() == ["j1"]
    assert (job_of(db, "j1").state, job_of(db, "j1").reason) == ("cancelled", None)


def test_a_lost_job_of_a_deleted_workspace_is_purged(db, workers, storage):
    add_job(db, "j1", study="S-93", state="running", worker_id="nohost-1-1", started=START)
    deletion.delete_tenant(db, storage, A)
    assert job_of(db, "j1") is not None
    assert workers().sweep() == ["j1"]
    assert job_of(db, "j1") is None
    with db.connect() as connection:
        assert connection.execute(sa.select(project).where(project.c.tenant == A)).first() is None
        assert connection.execute(sa.select(usage_event).where(usage_event.c.tenant == A)).first() is None


def test_a_starting_worker_sweeps_the_jobs_it_left_behind(db, workers):
    """A worker that died and starts again takes over its rows as idle, so its old running jobs are swept."""
    add_job(db, "j1", study="S-93", state="running", worker_id="testhost-4242-1", started=START)
    with db.begin() as connection:
        connection.execute(worker.insert().values(id="testhost-4242-1", state="busy", job_id="j1"))
    w = workers()
    w.start()
    wait_for(lambda: job_of(db, "j1").reason == "worker_lost", "the sweep at start")


def test_a_slot_whose_job_was_ended_elsewhere_stops_its_study(db, workers, storage):
    add_job(db, "j1", study="S-93")
    w = workers()
    w.register()
    thread = in_background(w.run_once, 0)
    pids = child_pids(storage, "j1")
    with db.begin() as connection:
        connection.execute(job.update().where(job.c.id == "j1")
                           .values(state="failed", reason="worker_lost", finished=sa.func.now()))
    thread.join(WAIT)      # no release: the slot sees the job is no longer its own
    assert not thread.is_alive()
    assert not any(alive(pid) for pid in pids)
    assert worker_rows(db)["testhost-4242-1"].state == "idle"


# ---------- the command ----------


def test_python_m_engine_worker_starts_its_slots_and_stops_cleanly_on_sigterm(db, database_url, storage):
    env = {"PATH": os.environ["PATH"], "QTWIN_ENGINE_DATABASE_URL": database_url, "QTWIN_ENGINE_TOKEN": "t",
           "QTWIN_DATA": str(storage.root), "QTWIN_WORKER_SLOTS": "2", "QTWIN_WORKER_HEARTBEAT_S": "1",
           "QTWIN_WORKER_LOST_S": "2"}
    process = subprocess.Popen([sys.executable, "-m", "engine.worker"], cwd=REPO, env=env,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        rows = wait_for(lambda: len(worker_rows(db)) == 2 and worker_rows(db), "two worker rows")
        assert sorted(rows) == [f"{socket.gethostname()}-{process.pid}-{slot}" for slot in (1, 2)]
        process.send_signal(signal.SIGTERM)
        assert process.wait(WAIT) == 0
        assert worker_rows(db) == {}
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
