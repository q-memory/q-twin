"""G-06 (the review's F4): each study runs inside the kernel's Landlock sandbox (`engine.sandbox`).

A study is started as the worker starts it (`engine.worker.study_command`): `nice`, then the launcher, then the
study's own command. Inside, it writes only in its job folder and its own study's results folder, reads only those,
the code it runs and the compared projects' results an S-8 job names, opens no TCP connection and binds no TCP port,
and cannot signal a process outside its sandbox. What it starts is held the same way.

The tests that need the sandbox are skipped, with the reason, on a kernel without Landlock, so a run there says
what it did not check. The tests of the worker's choice (`use_sandbox`) run everywhere.
"""
from __future__ import annotations

import ctypes
import os
import socket
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

import pytest
import sqlalchemy as sa
from conftest import dev_settings

from engine import sandbox, worker
from engine.config import ConfigError, load_settings
from engine.storage import Storage
from engine.tables import job, pack_version, project
from qmemory_sim.packs import TEXT_FILES

REPO = Path(__file__).resolve().parent.parent
TESTS = REPO / "tests"
A = "0b6f3d0e-5a51-4f0c-9d0e-3c1b2a4d5e6f"
B = "7c2e9a41-1d3b-4e8f-a6c5-9b0d2f4e6a81"
ABI = sandbox.abi()
landlock = pytest.mark.skipif(ABI < 1, reason="this kernel has no Landlock: the sandbox was not checked here")
network_rules = pytest.mark.skipif(ABI < 4, reason=f"Landlock ABI {ABI} has no TCP rules (from ABI 4)")
scopes = pytest.mark.skipif(ABI < 6, reason=f"Landlock ABI {ABI} has no signal scope (from ABI 6)")
PR_GET_NO_NEW_PRIVS = 39
NOWHERE = "postgresql+psycopg://x@localhost:1/x"   # a database never reached


class Layout:
    """A data root with a job of tenant A's project `pa` (study S-1), another project of A and a project of B."""

    def __init__(self, root: Path):
        self.storage = Storage(root / "data")
        s = self.storage
        self.home = s.make_folders(s.job_dir("j_1"))
        self.results = s.make_folders(s.results_dir(A, "pa", "s1"))
        self.own_other_study = s.make_folders(s.results_dir(A, "pa", "s3"))
        self.sibling = s.make_folders(s.results_dir(A, "pb", "s1"))
        self.other_tenant = s.make_folders(s.results_dir(B, "px", "s1"))
        for folder in (self.own_other_study, self.sibling, self.other_tenant):
            (folder / "secret.txt").write_text("not yours\n", encoding="utf-8")
        self.outside = root / "outside"
        self.outside.mkdir()


@pytest.fixture
def layout(tmp_path):
    return Layout(tmp_path)


def as_a_study(code: str, layout: Layout, *, read=(), timeout=60) -> subprocess.CompletedProcess:
    """Run `code` the way the worker starts a study: its command, its environment, its group, its job folder."""
    argv = worker.study_command([sys.executable, "-c", code], [], write=[layout.home, layout.results],
                                read=list(read))
    settings = dev_settings()
    return subprocess.run(argv, cwd=layout.home, env=worker.child_env(settings, layout.home), process_group=0,
                          capture_output=True, text=True, timeout=timeout, check=False)


def outcome(code: str, layout: Layout, **options) -> str:
    """The study's one printed line: `ok`, or the name of the error its action raised."""
    wrapped = ("import sys\ntry:\n" + "".join(f"    {line}\n" for line in code.splitlines())
               + "    print('ok')\nexcept Exception as error:\n    print(type(error).__name__)\n")
    done = as_a_study(wrapped, layout, **options)
    assert done.returncode == 0, done.stdout + done.stderr
    return done.stdout.strip().splitlines()[-1]


# ---------- the launcher


def test_the_numbers_are_the_kernel_s():
    """linux/landlock.h and Documentation/userspace-api/landlock.rst; the tests below prove they work."""
    assert (sandbox.SYS_CREATE_RULESET, sandbox.SYS_ADD_RULE, sandbox.SYS_RESTRICT_SELF) == (444, 445, 446)
    assert sandbox.FS_EXECUTE == 1 and sandbox.FS_TRUNCATE == 1 << 14 and sandbox.FS_IOCTL_DEV == 1 << 15
    assert sandbox.handled_fs(1) == (1 << 13) - 1
    assert sandbox.handled_fs(2) == (1 << 14) - 1
    assert sandbox.handled_fs(4) == (1 << 15) - 1
    assert sandbox.handled_fs(5) == sandbox.handled_fs(8) == (1 << 16) - 1
    assert (sandbox.NET_BIND_TCP, sandbox.NET_CONNECT_TCP) == (1, 2)
    assert (sandbox.SCOPE_ABSTRACT_UNIX_SOCKET, sandbox.SCOPE_SIGNAL) == (1, 2)
    assert ctypes.sizeof(sandbox.PathBeneath) == 12


def test_the_launcher_is_put_after_nice_and_before_the_study():
    argv = worker.study_command(["python", "-m", "studies.s1_drive"], ["--seeds", "1000:2"],
                                write=[Path("/data/jobs/j_1")], read=[Path("/data/x")])
    assert argv[:3] == ["nice", "-n", str(worker.NICE)]
    end = argv.index("--")
    assert argv[3:7] == [sys.executable, "-I", "-m", "engine.sandbox"]
    assert argv[end + 1:] == ["python", "-m", "studies.s1_drive", "--seeds", "1000:2"]
    assert ["--write", "/data/jobs/j_1"] == argv[argv.index("--write"):argv.index("--write") + 2]
    assert ["--read", "/data/x"] == argv[argv.index("--read"):argv.index("--read") + 2]
    without = worker.study_command(["python", "-m", "s"], ["--a"], write=[Path("/w")], sandbox_on=False)
    assert without == ["nice", "-n", str(worker.NICE), "python", "-m", "s", "--a"]


def test_a_stand_in_study_s_own_file_is_readable_and_nothing_else_of_its_folder():
    argv = worker.study_command([sys.executable, str(TESTS / "worker_study.py"), "--mode", "env"], [],
                                write=[Path("/w")])
    assert ["--read", str(TESTS / "worker_study.py")] == argv[argv.index("--read"):argv.index("--read") + 2]
    assert str(TESTS) not in argv[:argv.index("--")]


@landlock
def test_the_launcher_refuses_a_write_folder_that_is_not_there_and_runs_nothing(tmp_path):
    marker = tmp_path / "ran"
    done = subprocess.run([sys.executable, "-m", "engine.sandbox", "--write", str(tmp_path / "missing"), "--",
                           sys.executable, "-c", f"open({str(marker)!r}, 'w')"],
                          capture_output=True, text=True, timeout=60, check=False)
    assert done.returncode != 0 and "missing" in done.stderr
    assert not marker.exists()


@landlock
def test_the_study_cannot_gain_privileges(layout):
    code = ("import ctypes\n"
            f"assert ctypes.CDLL(None).prctl({PR_GET_NO_NEW_PRIVS}, 0, 0, 0, 0) == 1, 'privileges'")
    assert outcome(code, layout) == "ok"


# ---------- files


@landlock
def test_a_study_writes_in_its_job_folder_and_its_study_s_results_folder(layout):
    code = (f"open({str(layout.home / 'a.txt')!r}, 'w').write('x')\n"
            f"import pathlib; pathlib.Path({str(layout.results / 'run' / 'sub')!r}).mkdir(parents=True)\n"
            f"open({str(layout.results / 'run' / 'sub' / 'b.txt')!r}, 'w').write('y')\n"
            f"import os; os.rename({str(layout.results / 'run' / 'sub' / 'b.txt')!r}, "
            f"{str(layout.results / 'run' / 'c.txt')!r})")
    assert outcome(code, layout) == "ok"
    assert (layout.results / "run" / "c.txt").read_text() == "y"


@landlock
@pytest.mark.parametrize("where", ["outside", "own_other_study", "sibling", "other_tenant", "tmp"])
def test_a_study_cannot_write_outside_its_two_folders(layout, where):
    folder = Path("/tmp") if where == "tmp" else getattr(layout, where)
    target = folder / f"g06-{os.getpid()}-written.txt"
    assert outcome(f"open({str(target)!r}, 'w').write('x')", layout) == "PermissionError"
    assert not target.exists()


@landlock
@pytest.mark.parametrize("where", ["own_other_study", "sibling", "other_tenant"])
def test_a_study_cannot_read_another_project_of_its_tenant_nor_another_tenant(layout, where):
    target = getattr(layout, where) / "secret.txt"
    assert outcome(f"print(open({str(target)!r}).read())", layout) == "PermissionError"
    assert outcome(f"import os; os.listdir({str(target.parent)!r})", layout) == "PermissionError"


@landlock
def test_a_study_cannot_list_the_data_folder(layout):
    for folder in (layout.storage.root, layout.storage.root / "tenants", layout.storage.root / "jobs"):
        assert outcome(f"import os; os.listdir({str(folder)!r})", layout) == "PermissionError", folder


@landlock
def test_a_folder_given_to_read_is_read_and_not_written(layout):
    """S-8 reads the results of the projects it compares, of its own tenant."""
    readable = (f"print(open({str(layout.sibling / 'secret.txt')!r}).read())")
    assert outcome(readable, layout, read=[layout.sibling]) == "ok"
    written = f"open({str(layout.sibling / 'new.txt')!r}, 'w')"
    assert outcome(written, layout, read=[layout.sibling]) == "PermissionError"


@landlock
def test_a_study_cannot_make_a_link_in_its_folders(layout):
    """A link in a results folder could point the engine at another tenant's file: the study makes none."""
    code = f"import os; os.symlink({str(layout.other_tenant / 'secret.txt')!r}, {str(layout.results / 'l')!r})"
    assert outcome(code, layout) == "PermissionError"


@landlock
def test_a_process_the_study_starts_is_as_restricted(layout):
    inner = f"open({str(layout.sibling / 'secret.txt')!r}).read()"
    code = ("import subprocess, sys\n"
            f"done = subprocess.run([sys.executable, '-c', {inner!r}], capture_output=True, text=True)\n"
            "assert done.returncode != 0 and 'PermissionError' in done.stderr, done.stderr")
    assert outcome(code, layout) == "ok"


# ---------- network and signals


@landlock
@network_rules
def test_a_study_cannot_open_a_tcp_connection_to_this_host(layout):
    with socket.create_server(("127.0.0.1", 0)) as listener:
        port = listener.getsockname()[1]
        code = f"import socket; socket.create_connection(('127.0.0.1', {port}), timeout=5)"
        assert outcome(code, layout) == "PermissionError"
        # the same code outside the sandbox connects: the refusal is the sandbox's
        done = subprocess.run([sys.executable, "-c", code], capture_output=True, timeout=30, check=False)
        assert done.returncode == 0, done.stderr


@landlock
@network_rules
def test_a_study_cannot_reach_the_database_port(layout):
    url = urlsplit(os.environ.get("QTWIN_TEST_DATABASE_URL", "postgresql://x@localhost:5432/x"))
    port = url.port or 5432
    code = f"import socket; socket.create_connection(('127.0.0.1', {port}), timeout=5)"
    assert outcome(code, layout) == "PermissionError"


@landlock
@network_rules
def test_a_study_cannot_listen_on_a_tcp_port(layout):
    assert outcome("import socket; socket.create_server(('127.0.0.1', 0))", layout) == "PermissionError"


@landlock
@network_rules
def test_a_process_the_study_starts_cannot_connect_either(layout):
    with socket.create_server(("127.0.0.1", 0)) as listener:
        inner = f"import socket; socket.create_connection(('127.0.0.1', {listener.getsockname()[1]}), timeout=5)"
        code = ("import subprocess, sys\n"
                f"done = subprocess.run([sys.executable, '-c', {inner!r}], capture_output=True, text=True)\n"
                "assert done.returncode != 0 and 'PermissionError' in done.stderr, done.stderr")
        assert outcome(code, layout) == "ok"


@landlock
@scopes
def test_a_study_cannot_signal_a_process_outside_its_sandbox(layout):
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        assert outcome(f"import os, signal; os.kill({other.pid}, signal.SIGTERM)", layout) == "PermissionError"
        assert other.poll() is None
    finally:
        other.kill()
        other.wait()


@landlock
@scopes
def test_a_study_still_signals_its_own_processes(layout):
    code = ("import subprocess, sys, signal\n"
            "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
            "p.send_signal(signal.SIGTERM)\n"
            "assert p.wait(30) == -signal.SIGTERM")
    assert outcome(code, layout) == "ok"


# ---------- the worker's choice (QTWIN_SANDBOX)


def test_the_worker_uses_the_sandbox_when_the_kernel_has_it(monkeypatch):
    monkeypatch.setattr(sandbox, "abi", lambda: 7)
    assert worker.use_sandbox(dev_settings()) is True
    assert worker.use_sandbox(load_settings({"QTWIN_ENGINE_DATABASE_URL": NOWHERE, "QTWIN_ENV": "production",
                                             "QTWIN_DATA": "/"}, token=False)) is True


@pytest.mark.parametrize("found", [0, 3])
def test_production_refuses_to_run_studies_without_a_full_sandbox(monkeypatch, tmp_path, found):
    monkeypatch.setattr(sandbox, "abi", lambda: found)
    settings = load_settings({"QTWIN_ENGINE_DATABASE_URL": NOWHERE, "QTWIN_ENV": "production",
                              "QTWIN_DATA": str(tmp_path)}, token=False)
    with pytest.raises(ConfigError, match="Landlock"):
        worker.use_sandbox(settings)


@pytest.mark.parametrize("found", [0, 3])
def test_the_worker_command_stops_in_production_without_a_full_sandbox(monkeypatch, tmp_path, capsys, found):
    monkeypatch.setattr(sandbox, "abi", lambda: found)
    monkeypatch.setattr(worker, "refuse_inspection", lambda: True)
    # structlog would keep capsys's stream, which is closed after this test, for every later log line
    monkeypatch.setattr(worker, "configure_logging", lambda: None)
    for name, value in {"QTWIN_ENV": "production", "QTWIN_DATA": str(tmp_path),
                        "QTWIN_ENGINE_DATABASE_URL": NOWHERE}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("QTWIN_SANDBOX", raising=False)
    made = []
    monkeypatch.setattr(worker, "make_engine", lambda url: made.append(url))
    assert worker.main([]) == 2
    assert "Landlock" in capsys.readouterr().err
    assert made == [], "the worker stops before it opens the database"


def test_development_without_landlock_warns_once_and_runs_studies_without_it(monkeypatch):
    monkeypatch.setattr(sandbox, "abi", lambda: 0)
    warned = []
    monkeypatch.setattr(worker.log, "warning", lambda event, **kw: warned.append(event))
    assert worker.use_sandbox(dev_settings()) is False
    assert warned == ["sandbox_missing"]


def test_development_with_an_old_landlock_keeps_the_file_rules_and_warns(monkeypatch):
    monkeypatch.setattr(sandbox, "abi", lambda: 3)
    warned = []
    monkeypatch.setattr(worker.log, "warning", lambda event, **kw: warned.append(event))
    assert worker.use_sandbox(dev_settings()) is True
    assert warned == ["sandbox_partial"]


def test_off_in_development_warns_once_and_runs_studies_without_it(monkeypatch):
    monkeypatch.setattr(sandbox, "abi", lambda: 7)
    warned = []
    monkeypatch.setattr(worker.log, "warning", lambda event, **kw: warned.append(event))
    assert worker.use_sandbox(dev_settings(QTWIN_SANDBOX="off")) is False
    assert warned == ["sandbox_off"]


def test_the_worker_decides_once_when_it_is_made(monkeypatch):
    calls = []
    monkeypatch.setattr(worker, "use_sandbox", lambda settings: calls.append(1) or False)
    w = worker.Worker(dev_settings(), db=None, storage=Storage("/nonexistent-g06"))
    assert w.sandbox is False and calls == [1]
    assert worker.Worker(dev_settings(), db=None, storage=Storage("/x"), sandbox=True).sandbox is True
    assert calls == [1]


# ---------- every built study runs to done under the sandbox, through the worker


GOOD = {key: (TESTS / "packs" / "demo-mesh-6" / name).read_text() for key, name in TEXT_FILES.items()}
OTHER = {key: (TESTS / "packs" / "demo-mesh-16" / name).read_text() for key, name in TEXT_FILES.items()}
START = datetime(2026, 12, 11, 9, 0, tzinfo=UTC)


@pytest.fixture
def db(database):
    with database.begin() as connection:
        for tenant, project_id, name, files in ((A, "p6", "demo-mesh-6", GOOD), (A, "p16", "demo-mesh-16", OTHER)):
            connection.execute(project.insert().values(id=project_id, tenant=tenant, name=name,
                                                       created_from="blank", current_version=1))
            connection.execute(pack_version.insert().values(project_id=project_id, n=1, files=files,
                                                            validate={"ok": True}))
    return database


@pytest.fixture
def sandboxed_worker(db, database_url, tmp_path):
    settings = dev_settings(QTWIN_ENGINE_DATABASE_URL=database_url, QTWIN_DATA=str(tmp_path / "data"),
                            QTWIN_WORKER_CORES="2", QTWIN_WORKER_HEARTBEAT_S="1", QTWIN_WORKER_LOST_S="2")
    w = worker.Worker(settings, db, Storage(tmp_path / "data"), host="g06", pid=606, poll_s=0.05, progress_s=0.2,
                      memory_events=None)
    assert w.sandbox is True
    w.register()
    yield w
    w.stop()


def run_job(db, w, job_id, study, project_id="p6", offset=0, **more):
    with db.begin() as connection:
        connection.execute(job.insert().values(
            id=job_id, tenant=A, project=project_id, pack_version=1, study=study, corner="nominal", seeds=2,
            limits={"run_max_s": 600}, created=START + timedelta(seconds=offset), **more))
    assert w.run_once(0) == job_id
    with db.connect() as connection:
        done = connection.execute(sa.select(job).where(job.c.id == job_id)).first()
    assert (done.state, done.reason) == ("done", None), done.log_tail
    return done


@landlock
@pytest.mark.parametrize("study", ["S-1", "S-2", "S-3", "S-4", "S-5", "S-7"])
def test_every_built_study_runs_to_done_in_the_sandbox(db, sandboxed_worker, study):
    run_job(db, sandboxed_worker, "j-" + study.lower(), study)


@landlock
def test_s8_compares_two_projects_of_its_tenant_in_the_sandbox(db, sandboxed_worker):
    run_job(db, sandboxed_worker, "j-own", "S-1", "p6", 0)
    run_job(db, sandboxed_worker, "j-other", "S-1", "p16", 1)
    run_job(db, sandboxed_worker, "j-s8", "S-8", "p6", 2, compare=[{"project": "p16", "version": 1}])
