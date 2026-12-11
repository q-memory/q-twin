"""The worker (B§4, B§4.1): `python -m engine.worker` runs the queued jobs, one per slot.

Slots
    `QTWIN_WORKER_SLOTS` slots run in one process, each a thread that runs one job at a time. Each slot has a row
    in `worker`, id `<host>-<pid>-<slot>` (slots from 1), inserted at start and deleted on a clean stop; a
    worker that ends without its clean stop (killed, or its container replaced) leaves its rows, which another
    worker's sweep deletes once they count as lost (below). A slot is `busy` with its job's id from the claim to
    the end of the job, and `idle` with no job otherwise; `since` is set to the database's `now()` at each change.

Heartbeat
    One more thread writes `heartbeat = now()` (the database's clock) on every slot's row each
    `QTWIN_WORKER_HEARTBEAT_S`, and puts back, `idle`, a row of its own that is missing (another worker's sweep
    deleted it while this one was silent). It does nothing else, and a study runs in its own process, so a study
    cannot hold it up. A worker that stops writing it is lost once `QTWIN_WORKER_LOST_S` has passed
    (`engine.worker_status`).

A job
    1. `claim` (J-03) in a transaction of its own, committed at once with the slot's row set `busy`; `claim`
       writes `running`, `started` and the worker id.
    2. The version's six files are written to `data/jobs/<job_id>/pack/<project name>/`: a study given
       `--pack-dir` takes the pack's name from the folder, and the run id carries it (spec §10.3).
    3. The loader reads that folder; a pack that does not load ends the job as `failed`, `pack_invalid`, and no
       study starts. An S-8 job (J-02) also checks each `job.compare` item again, under the job's tenant with
       deleted projects left out: one gone since the job was queued ends it `failed`, `pack_invalid` (D-B-23 (7),
       a placeholder), with a line that names only the item's place (`compare.<i>`). Each is written to
       `jobs/<job_id>/packs/<i>/<project name>/` and loaded the same way.
    4. The run id is chosen and written on the job (J-07, `engine.run_index.reserve`): unique within the tenant,
       so two runs in one minute never collide, and the job's run folders are known before the study starts.
    5. The study starts as `nice -n 10 <the sandbox's launcher> <study_argv(study)> --pack-dir … --results-root …
       --corner … --seeds <base>:<count> --workers <QTWIN_WORKER_CORES> --run-id <run id> --project <project id>
       --pack-version <n>` (the run header's `project` and `pack_version`, C-11), in its own process group, in
       the job's folder, with a small environment of fixed values: no token, no database URL, nothing of the
       worker's own; the worker itself is not dumpable (`refuse_inspection`), so the study cannot read the
       worker's environment through `/proc` either. Its output goes to `data/jobs/<job_id>/run.log`. S-8 gets each pack with its own project's
       results as its runs folder, the job's own first: `--pack-dir <own> --runs-root <results of the job's
       project> --pack-version <n>`, the same for each compared pack in order, then `--results-root <results of
       the job's project> --corner … --run-id … --project …`; no other tenant's folder can be named.
       The launcher (`study_command`, G-06) puts the study in the kernel's Landlock sandbox (`engine.sandbox`): it
       writes only in the job's folder and in its own study's results folder (`results/s<N>/`); S-8 also reads its
       own project's results and those of the projects it compares; it opens no TCP connection. `QTWIN_SANDBOX`
       and the kernel decide whether the sandbox is used (`use_sandbox`): in production a worker without it does
       not start.
    6. While it runs, `progress` is read from the partial `results.h5` of its run folder ("N of M" → N/M; a
       run with its `report.md` counts 1) and written when it changes. `corner: all` is one run too (J-10): its
       `results.h5` counts the three corners together.
    7. While it runs, the slot also stops it (J-05), with SIGKILL to its whole process group:
       - at `limits.run_max_s` after it started: `failed`, `time_limit`, `run_s` is the limit, `log_tail` ends
         with a line saying so (also added to `run.log`), and its run folders are removed: no run is written;
       - when the job has `cancel_requested`: `cancelled`, and its run folders are removed, so an index rebuilt
         from the files never shows them;
       - when the job is no longer `running` under this slot (the sweep below ended it): left as it is.
    8. When it ends, the job's process group is ended too, so nothing it started is left running. In one
       transaction: `done` (exit 0, with every run folder finished: `results.h5` and `report.md`); `failed`,
       `memory` when the kernel killed it (the study ended by a SIGKILL the worker did not send, or the cgroup's
       `memory.events` counted an `oom_kill` while it ran and it failed); else `failed`, `study_error` (also an
       exit 0 that left no finished run); with the last lines of `run.log` in `log_tail`; `run_s` and `finished`
       from the database's clock; one `usage_event`; for `done`, the run index (J-07, `index_run`), which sets
       the job's `run_id`; the slot `idle`. A job that does not end `done` loses its `run_id` and its run
       folders, so an index rebuilt from the files never shows it. A job that has `cancel_requested` by then ends
       `cancelled`; if its project or workspace was deleted meanwhile, `deletion.purge_tenant` removes what was
       kept for it.
    Every job that was claimed gets one `usage_event`, whatever its end. A job someone else has ended meanwhile
    (the sweep) is left as it is.

Lost workers (J-05)
    Each worker sweeps at start and then every `QTWIN_WORKER_HEARTBEAT_S`: a `running` job is lost when no live
    worker row (`engine.worker_status.alive`, `QTWIN_WORKER_LOST_S`) is `busy` with it: its worker is silent, gone,
    or idle or busy with another job (a worker that started again under the same id, or an end that failed). It
    ends `failed`, `worker_lost` (`cancelled` when a cancel was asked), with one `usage_event`, and is not run
    again. Processes on this host whose working folder is the job's folder are killed with their group, its run
    folders are removed, and a deleted project's or workspace's rows are purged. Then the rows of the other
    workers that are lost are deleted, so the operator's list shows the workers that are alive and those silent
    for less than `QTWIN_WORKER_LOST_S`.

Stopping
    SIGTERM or SIGINT stops the worker cleanly: no slot claims again; a running study's group gets SIGTERM, then
    SIGKILL after a grace period, and its job ends `failed`, `worker_lost` (the engine's fault, which web does not
    count against the user); then the rows are deleted.

The study is chosen through `study_argv`, a function from a study id to the start of its command line: `S-N`
runs `python -m studies.sN_<name>`, the one module of the `studies` package whose file name starts `sN_`
(`study_module`; S-1 is `studies.s1_drive`). Tests point it at a stand-in study.
"""
from __future__ import annotations

import ctypes
import functools
import importlib.util
import os
import re
import signal
import socket
import stat
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import sqlalchemy as sa
import structlog
from sqlalchemy.dialects.postgresql import insert as pg_insert

from engine import deletion, readers, run_index, sandbox, worker_status
from engine.config import ConfigError, Settings, load_settings
from engine.db import make_engine
from engine.errors import EngineError
from engine.log import configure_logging, init_error_reports
from engine.queue import claim
from engine.run_index import study_folder
from engine.scope import scoped
from engine.storage import Storage
from engine.tables import job, pack_version, project, usage_event, worker
from qmemory_sim.packs import TEXT_FILES, PackLoadError, load_pack

#: `--seeds` is `<base>:<count>`; the base is fixed, so the same job run again gives the same chips.
SEED_BASE = 1000
NICE = 10
POLL_S = 2.0          # an idle slot asks the queue again after this long
PROGRESS_S = 2.0      # a busy slot reads the study's progress this often
STOP_GRACE_S = 10.0   # on a clean stop, SIGTERM to a study's group, then SIGKILL after this long
LOG_TAIL_LINES = 20
#: The child's whole environment, beside HOME (its job folder) and QTWIN_GIT_COMMIT (from the settings).
CHILD_ENV = {"PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8", "PYTHONUNBUFFERED": "1",
             "PYTHONDONTWRITEBYTECODE": "1"}
STOPPED = "The worker stopped while this job ran, so it did not finish."
ENGINE_FAULT = "The engine could not run this job."
LOST = "The worker running this job stopped answering, so the job did not finish."
TIME_LIMIT = "The run was stopped at its time limit of {limit} s."
OUT_OF_MEMORY = "The study was stopped by the system: it ran out of memory."
NO_RUN = "The study ended without writing its run."
#: An S-8 job's compared pack that is not there when the job starts (D-B-23 (7)): named by its place only.
COMPARED_GONE = ("compare.{i}: this project or version is no longer there (deleted while the job waited), so the "
                 "comparison did not run.")
#: The one study that compares packs: it gets each pack with its own runs folder (J-02).
COMPARING_STUDY = "S-8"
CGROUP_ROOT = Path("/sys/fs/cgroup")
PR_SET_DUMPABLE = 4   # Linux prctl(2)
_FIND = object()      # `memory_events` not given: the worker's own cgroup's file

_PROGRESS = re.compile(r"(\d+)\s+of\s+(\d+)")
_RUN_S = sa.cast(sa.func.greatest(0, sa.func.round(sa.extract("epoch", sa.func.now() - job.c.started))), sa.Integer)

log = structlog.get_logger("engine.worker")

StudyArgv = Callable[[str], Sequence[str]]
IndexRun = Callable[[sa.Connection, sa.Row, list[Path]], "str | None"]


def study_argv(study: str) -> list[str]:
    """The start of a study's command line: `S-N` → `python -m studies.sN_<name>`. A `LookupError` for an id
    that is not of that form or names no installed study."""
    return [sys.executable, "-m", study_module(study)]


def study_module(study: str, folder: Path | None = None) -> str:
    """`S-N` → the module of the one file `sN_<name>.py` (or `sN.py`) in the `studies` package, found by its
    name: nothing of the study is imported into the worker. Each such file says `STUDY_ID = "S-N"` (a test
    holds them to it). `folder` replaces the package's folder, for tests."""
    prefix = study_folder(study)
    if folder is None:
        spec = importlib.util.find_spec("studies")     # a top-level package: found, not imported
        if spec is None or not spec.submodule_search_locations:
            raise LookupError("the studies are not installed")
        folder = Path(next(iter(spec.submodule_search_locations)))
    names = sorted(path.stem for path in folder.glob(f"{prefix}*.py")
                   if path.is_file() and re.fullmatch(rf"{prefix}(_[A-Za-z0-9_]+)?", path.stem))
    if len(names) != 1:
        raise LookupError(f"no study {study!r}" if not names else f"study {study!r} is {' and '.join(names)}")
    return f"studies.{names[0]}"


def seeds_arg(count: int) -> str:
    """A job's seed count as the study's `base:count`."""
    return f"{SEED_BASE}:{count}"


def progress_fraction(text: str | None) -> float | None:
    """A study's progress text ("126 of 200 seeds") as a number from 0 to 1; None when it says no count."""
    found = _PROGRESS.search(text or "")
    if not found or int(found[2]) == 0:
        return None
    return min(1.0, int(found[1]) / int(found[2]))


def memory_events_path() -> Path | None:
    """The `memory.events` file of the cgroup this process runs in (cgroup v2), or None. In the worker's
    container that is the container's own, whose `oom_kill` counts the kernel's out-of-memory kills in it."""
    try:
        lines = Path("/proc/self/cgroup").read_text().splitlines()
    except OSError:
        return None
    for line in lines:
        if line.startswith("0::"):
            path = CGROUP_ROOT / line[3:].strip().lstrip("/") / "memory.events"
            return path if path.is_file() else None
    return None


def oom_kills(path: Path | None) -> int | None:
    """The `oom_kill` count of a `memory.events` file, or None when there is none to read."""
    if path is None:
        return None
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return None
    for line in lines:
        name, _, value = line.partition(" ")
        if name == "oom_kill":
            return int(value) if value.strip().isdigit() else None
    return None


def kill_left_behind(folder: Path) -> int:
    """SIGKILL the process group of every process on this host whose working folder is `folder` or below it: a
    study a lost worker left running (its job's folder is its working folder). The caller's own group is never
    signalled. The number of groups signalled."""
    target = os.path.realpath(folder)
    own = os.getpgid(0)
    groups = set()
    try:
        pids = [int(name) for name in os.listdir("/proc") if name.isdigit()]
    except OSError:
        return 0
    for pid in pids:
        try:
            cwd = os.readlink(f"/proc/{pid}/cwd")
            group = os.getpgid(pid)
        except OSError:          # gone meanwhile, or another user's
            continue
        if (cwd == target or cwd.startswith(target + os.sep)) and group != own:
            groups.add(group)
    for group in groups:
        _signal_group(group, signal.SIGKILL)
    return len(groups)


def refuse_inspection() -> bool:
    """Make this process not dumpable (Linux `prctl(PR_SET_DUMPABLE, 0)`), so no process of the same user, a study
    among them, can read its `/proc/<pid>/environ` (the database URL), its memory or its open files (W-06). A study is
    started with `execve`, which makes it dumpable again; it is not hidden from the worker. True when done, False on a
    system without the call."""
    try:
        prctl = ctypes.CDLL(None, use_errno=True).prctl
    except (OSError, AttributeError):
        return False
    return prctl(PR_SET_DUMPABLE, 0, 0, 0, 0) == 0


def child_env(settings: Settings, home: Path) -> dict[str, str]:
    """The study's whole environment: fixed values, no token, no database URL, nothing of the worker's own."""
    env = {**CHILD_ENV, "HOME": str(home)}
    if settings.git_commit != "unknown":   # unknown: a study in a source checkout asks git itself
        env["QTWIN_GIT_COMMIT"] = settings.git_commit
    return env


def use_sandbox(settings: Settings) -> bool:
    """Whether studies run in the sandbox, decided once when the worker starts. `QTWIN_SANDBOX=on` (the default):
    yes, when the kernel has Landlock; in production a kernel without it, or with an ABI too old to refuse TCP,
    stops the worker (`ConfigError`, which says why); in development it is one warning, and the study runs with
    what the kernel has. `off` (development only, `engine.config`): no, with one warning."""
    if settings.sandbox == "off":
        log.warning("sandbox_off", detail="QTWIN_SANDBOX=off: studies run without the sandbox (development only)")
        return False
    found = sandbox.abi()
    why = sandbox.missing(found)
    if why is None:
        return True
    if settings.production:
        raise ConfigError(f"QTWIN_SANDBOX=on needs Landlock ABI {sandbox.MIN_ABI} or later: {why}. The worker does "
                          "not start: no study runs outside the sandbox in production")
    if found < 1:
        log.warning("sandbox_missing", detail=f"studies run without the sandbox: {why}")
        return False
    log.warning("sandbox_partial", detail=f"studies run in the sandbox without its TCP rules: {why}")
    return True


#: A finished job whose time is this many times over or under its estimate writes one log line (BUG-B01).
ESTIMATE_OFF = 2.0


def note_estimate(job_id: str, study: str, estimate_s: float | None, run_s: int | None) -> None:
    """One `estimate_off` warning when a finished job's time is more than `ESTIMATE_OFF` times over or under the
    estimate it was queued with (`job.estimate_s`); nothing without one. A job stopped at its time limit counts with
    the limit as its time, which is then the least it needed. The constants are refitted from these lines."""
    if not estimate_s or run_s is None:
        return
    if run_s > ESTIMATE_OFF * estimate_s or run_s < estimate_s / ESTIMATE_OFF:
        log.warning("estimate_off", job=job_id, study=study, estimate_s=estimate_s, run_s=run_s)


def study_command(head: Sequence[str], args: Sequence[str], *, write: Sequence[Path], read: Sequence[Path] = (),
                  sandbox_on: bool = True) -> list[str]:
    """A study's whole command: `nice -n 10`, then the sandbox's launcher (when `sandbox_on`) with the folders the
    study may write and the paths it may read, then the study (`head`, from `study_argv`) and its arguments. A file
    `head` names (a stand-in study's script, in tests) is added to what it may read; nothing else of its folder."""
    argv = ["nice", "-n", str(NICE)]
    if sandbox_on:
        program = [Path(part) for part in head[1:] if os.path.isabs(part) and os.path.isfile(part)]
        argv += sandbox.launcher(write=write, read=[*program, *read])
    return [*argv, *head, *args]


@dataclass
class Outcome:
    state: str
    reason: str | None = None
    log_tail: str | None = None
    runs: list[Path] = field(default_factory=list)
    run_s: int | None = None          # None: from `started` to now, by the database's clock


class _Ended:
    """Why `_watch` stopped a study before it ended by itself."""
    STOPPED = "stopped"           # the worker is stopping
    TIME_LIMIT = "time_limit"
    CANCEL = "cancel"
    GONE = "gone"                 # the job is no longer running under this slot


class Worker:
    """The slots of one worker process. `start` and `stop` for the service; `register` and `run_once` run one
    job in the caller's thread."""

    def __init__(self, settings: Settings, db: sa.Engine, storage: Storage | None = None, *,
                 study_argv: StudyArgv = study_argv, index_run: IndexRun | None = None, host: str | None = None,
                 pid: int | None = None, poll_s: float = POLL_S, progress_s: float = PROGRESS_S,
                 stop_grace_s: float = STOP_GRACE_S, memory_events: Path | None | object = _FIND,
                 sandbox: bool | None = None):
        self.settings = settings
        # Studies in the sandbox (G-06): decided once, here, unless the caller already did (`main`).
        self.sandbox = use_sandbox(settings) if sandbox is None else sandbox
        self.db = db
        self.storage = storage or Storage.from_settings(settings)
        self.study_argv = study_argv
        # The run index (J-07): called in the transaction that ends a job `done`, with its run folders; returns the
        # job's run id. Tests give their own.
        self.index_run = index_run or functools.partial(run_index.index_run, self.storage)
        self.poll_s, self.progress_s, self.stop_grace_s = poll_s, progress_s, stop_grace_s
        self.memory_events = memory_events_path() if memory_events is _FIND else memory_events
        host = host or socket.gethostname()
        pid = os.getpid() if pid is None else pid
        self.ids = [f"{host}-{pid}-{slot}" for slot in range(1, settings.worker_slots + 1)]
        self._stopping = threading.Event()
        self._beat_stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._beat_thread: threading.Thread | None = None
        self._registered = False
        self._lock = threading.Lock()
        self._active: dict[str, subprocess.Popen] = {}        # job id → its study, while it runs

    # ---------- the service

    def register(self) -> None:
        """Insert one `idle` row per slot; a row left with the same id by an earlier process is taken over."""
        rows = [{"id": wid, "state": "idle", "job_id": None} for wid in self.ids]
        statement = pg_insert(worker).values(rows)
        with self.db.begin() as connection:
            connection.execute(statement.on_conflict_do_update(
                index_elements=[worker.c.id],
                set_={"state": "idle", "job_id": None, "since": sa.func.now(), "heartbeat": sa.func.now()}))
        self._registered = True

    def start(self) -> None:
        """Register, then start the heartbeat, the sweep of lost jobs and one thread per slot."""
        self.register()
        self._beat_thread = threading.Thread(target=self._heartbeat_loop, name="heartbeat", daemon=True)
        self._threads = [threading.Thread(target=self._sweep_loop, name="sweep", daemon=True)]
        self._threads += [threading.Thread(target=self._slot_loop, args=(slot,), name=wid, daemon=True)
                          for slot, wid in enumerate(self.ids)]
        for thread in [self._beat_thread, *self._threads]:
            thread.start()
        log.info("worker_started", workers=self.ids)

    def stop(self) -> None:
        """Stop cleanly: claim nothing more, stop running studies (their jobs end `worker_lost`), delete the rows.
        Safe to call twice, and on a worker that never started."""
        self._stopping.set()
        for thread in self._threads:
            thread.join()
        with self._lock:
            running = list(self._active.values())
        for process in running:                  # a job run by `run_once` in a caller's thread
            try:
                process.wait(self.stop_grace_s + 2 * self.progress_s + 5)
            except subprocess.TimeoutExpired:
                _signal_group(process.pid, signal.SIGKILL)
        self._beat_stop.set()
        if self._beat_thread is not None:
            self._beat_thread.join()
            self._beat_thread = None
        self._threads = []
        if self._registered:
            with self.db.begin() as connection:
                connection.execute(worker.delete().where(worker.c.id.in_(self.ids)))
            self._registered = False
            log.info("worker_stopped", workers=self.ids)

    def beat(self) -> None:
        """One heartbeat on every slot's row, by the database's clock. A row that another worker's sweep removed
        while this one was silent past the limit (paused, or the database unreachable) is put back, `idle`: a job
        it then claims is held by a live row, as any other."""
        with self.db.begin() as connection:
            beaten = connection.execute(worker.update().where(worker.c.id.in_(self.ids))
                                        .values(heartbeat=sa.func.now())).rowcount
            if self._registered and beaten < len(self.ids):
                connection.execute(pg_insert(worker).values([{"id": wid, "state": "idle", "job_id": None}
                                                             for wid in self.ids]).on_conflict_do_nothing())
                log.warning("worker_rows_restored", workers=self.ids)

    def _heartbeat_loop(self) -> None:
        while not self._beat_stop.wait(self.settings.worker_heartbeat_s):
            try:
                self.beat()
            except Exception:  # a missed beat is logged; the next one tries again
                log.exception("heartbeat_failed")

    def _sweep_loop(self) -> None:
        while True:
            try:
                self.sweep()
            except Exception:  # logged; the next sweep tries again
                log.exception("sweep_failed")
            if self._stopping.wait(self.settings.worker_heartbeat_s):
                return

    def sweep(self) -> list[str]:
        """End every `running` job that no live worker row is `busy` with (J-05): `failed`, `worker_lost`, or
        `cancelled` when a cancel was asked; one `usage_event` each. Then kill what such a job left running on this
        host, remove its run folders (J-07), and purge a deleted project's or workspace's rows. Last, delete the
        rows of the other workers that are not alive (killed, or their container replaced, without the clean stop
        that deletes them): a lost worker's row holds no job by the test above, so only the list changes. The ended
        job ids, in order."""
        held = sa.exists().where(worker.c.id == job.c.worker_id, worker.c.state == "busy",
                                 worker.c.job_id == job.c.id, worker_status.alive(self.settings.worker_lost_s))
        with self.db.begin() as connection:
            # Across tenants, as `claim`: each row is then changed under its own tenant.
            lost = connection.execute(
                sa.select(job.c.id, job.c.tenant, job.c.project, job.c.cancel_requested, job.c.study, job.c.corner,
                          job.c.run_id)
                .where(job.c.state == "running", ~held).order_by(job.c.id)
                .with_for_update(of=job, skip_locked=True)).all()
            purge = set()
            for row in lost:
                values = ({"state": "cancelled", "reason": None, "log_tail": None} if row.cancel_requested else
                          {"state": "failed", "reason": "worker_lost", "log_tail": LOST})
                ended = connection.execute(scoped(
                    job.update().where(job.c.id == row.id)
                    .values(**values, finished=sa.func.now(), run_s=_RUN_S, run_id=None), row.tenant)
                    .returning(job.c.run_s)).one()
                connection.execute(usage_event.insert().values(tenant=row.tenant, project=row.project,
                                                               job_id=row.id, run_s=ended.run_s))
                log.warning("job_lost", job=row.id, state=values["state"], run_s=ended.run_s)
                kept = connection.execute(scoped(sa.select(project.c.deleted).where(project.c.id == row.project),
                                                 row.tenant, deleted=True)).first()
                if kept is None or kept.deleted is not None:
                    purge.add(row.tenant)
        for row in lost:
            try:
                kill_left_behind(self.storage.job_dir(row.id))
            except (EngineError, OSError) as error:
                log.error("processes_not_checked", job=row.id, error=type(error).__name__)
            if row.run_id is not None:
                self._remove_runs(row.id, lambda row=row: run_index.run_folders(
                    self.storage, row.tenant, row.project, row.study, row.run_id, row.corner))
        for tenant in sorted(purge):
            deletion.purge_tenant(self.db, self.storage, tenant)
        with self.db.begin() as connection:
            gone = connection.execute(worker.delete().where(~worker_status.alive(self.settings.worker_lost_s),
                                                            worker.c.id.not_in(self.ids))
                                      .returning(worker.c.id)).scalars().all()
        if gone:
            log.info("worker_rows_removed", workers=sorted(gone))
        return [row.id for row in lost]

    def _slot_loop(self, slot: int) -> None:
        while not self._stopping.is_set():
            try:
                ran = self.run_once(slot)
            except Exception:  # the slot keeps going; the job, if any, was ended by run_once
                log.exception("slot_failed", worker=self.ids[slot])
                ran = None
            if ran is None:
                self._stopping.wait(self.poll_s)

    # ---------- one job

    def run_once(self, slot: int) -> str | None:
        """Claim the next job for this slot and run it to its end. The job's id, or None when none waits."""
        wid = self.ids[slot]
        if self._stopping.is_set():
            return None
        with self.db.begin() as connection:
            claimed = claim(connection, wid)
            if claimed is None:
                return None
            connection.execute(worker.update().where(worker.c.id == wid)
                               .values(state="busy", job_id=claimed.id, since=sa.func.now()))
        log.info("job_started", job=claimed.id, tenant=claimed.tenant, project=claimed.project, worker=wid)
        try:
            outcome = self._run(claimed)
        except Exception:  # the engine's own fault ends the job, never the slot
            log.exception("job_not_run", job=claimed.id)
            outcome = Outcome("failed", "worker_lost", ENGINE_FAULT)
        finally:
            with self._lock:
                self._active.pop(claimed.id, None)
        try:
            self._finish(wid, claimed, outcome)
        except Exception:
            # The slot must not stay `busy` with a job it no longer runs; the sweep then ends that job.
            try:
                with self.db.begin() as connection:
                    connection.execute(worker.update().where(worker.c.id == wid, worker.c.job_id == claimed.id)
                                       .values(state="idle", job_id=None, since=sa.func.now()))
            except Exception:
                log.exception("slot_not_idle", worker=wid)
            raise
        return claimed.id

    def _run(self, claimed: sa.Row) -> Outcome:
        storage = self.storage
        with self.db.connect() as connection:
            found = connection.execute(scoped(
                sa.select(pack_version.c.files, project.c.name, job.c.cancel_requested)
                .select_from(job.join(project, project.c.id == job.c.project)
                             .join(pack_version, sa.and_(pack_version.c.project_id == job.c.project,
                                                         pack_version.c.n == job.c.pack_version)))
                .where(job.c.id == claimed.id), claimed.tenant, deleted=True)).first()
        if found is None or found.cancel_requested:
            return Outcome("cancelled")            # its project went between the claim and now

        job_dir = storage.make_folders(storage.job_dir(claimed.id))      # no link followed (F9)
        try:
            head = list(self.study_argv(claimed.study))
            folder = study_folder(claimed.study)
        except LookupError:
            text = f"No study {claimed.study} is installed on this engine."
            storage.write_file(storage.job_log(claimed.id), (text + "\n").encode())
            return Outcome("failed", "study_error", text)

        pack_dir = storage.write_job_pack(claimed.id, found.name, _pack_files(found.files))
        refused = _load_error(pack_dir)
        if refused is not None:
            return self._pack_invalid(claimed.id, refused)
        results = storage.results_dir(claimed.tenant, claimed.project)
        compared = []
        if claimed.study == COMPARING_STUDY:
            compared = self._compared(claimed)
            if isinstance(compared, str):
                return self._pack_invalid(claimed.id, compared)

        storage.make_folders(storage.results_dir(claimed.tenant, claimed.project, folder))
        with self.db.begin() as connection:
            run_id = run_index.reserve(connection, storage, claimed, found.name)
        if run_id is None:
            return Outcome("failed", "worker_lost", LOST)     # ended elsewhere meanwhile; `_finish` leaves it
        run_dirs = run_index.run_folders(storage, claimed.tenant, claimed.project, claimed.study, run_id,
                                         claimed.corner)
        limit = _run_max_s(claimed.limits)
        oom_before = oom_kills(self.memory_events)
        # The study writes its job's folder and its own study's results folder, and reads its project's results
        # (a study opens that folder to make its run folder below it without following a link): nothing else (G-06).
        write = [job_dir, storage.results_dir(claimed.tenant, claimed.project, folder)]
        read = [results]
        if claimed.study == COMPARING_STUDY:
            # Own pack first, then each compared pack in the job's order; each reads only its own project's runs.
            packs = [(pack_dir, results, claimed.pack_version), *compared]
            args = []
            for folder_of_pack, runs_root, version in packs:
                args += ["--pack-dir", str(folder_of_pack), "--runs-root", str(runs_root),
                         "--pack-version", str(version)]
                read += [runs_root] if runs_root != results else []
            args += ["--results-root", str(results), "--corner", claimed.corner, "--run-id", run_id,
                     "--project", claimed.project]
        else:
            args = ["--pack-dir", str(pack_dir), "--results-root", str(results), "--corner", claimed.corner,
                    "--seeds", seeds_arg(claimed.seeds), "--workers", str(self.settings.worker_cores),
                    "--run-id", run_id, "--project", claimed.project, "--pack-version", str(claimed.pack_version)]
        argv = study_command(head, args, write=write, read=read, sandbox_on=self.sandbox)
        with storage.create_file(storage.job_log(claimed.id)) as output:
            process = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
                                       cwd=job_dir, env=child_env(self.settings, job_dir), process_group=0)
        deadline = None if limit is None else time.monotonic() + limit
        with self._lock:
            self._active[claimed.id] = process
        try:
            ended = self._watch(process, claimed, run_dirs, deadline)
        finally:
            if process.poll() is None:
                self._stop_group(process)
            _signal_group(process.pid, signal.SIGKILL)    # what the study left running in its group
        runs = self._existing(run_dirs)
        if ended == _Ended.STOPPED:
            return Outcome("failed", "worker_lost", STOPPED, runs)
        if ended == _Ended.GONE:
            return Outcome("failed", "worker_lost", LOST, runs)    # `_finish` leaves the job as it was ended
        if ended == _Ended.CANCEL:
            return Outcome("cancelled", runs=runs)
        if ended == _Ended.TIME_LIMIT:
            return Outcome("failed", "time_limit", self._note(claimed.id, TIME_LIMIT.format(limit=limit)), runs,
                           run_s=limit)
        if process.returncode == 0:
            if len(runs) < len(run_dirs) or not all(readers.finished(storage, run_dir) for run_dir in runs):
                return Outcome("failed", "study_error", self._note(claimed.id, NO_RUN), runs)
            self._copy_log(claimed.id, runs)
            return Outcome("done", runs=runs)
        oom_after = oom_kills(self.memory_events)
        if process.returncode == -signal.SIGKILL or (oom_before is not None and oom_after is not None
                                                      and oom_after > oom_before):
            return Outcome("failed", "memory", self._note(claimed.id, OUT_OF_MEMORY), runs)
        return Outcome("failed", "study_error", self._log_tail(claimed.id), runs)

    def _compared(self, claimed: sa.Row) -> list[tuple[Path, Path, int]] | str:
        """The packs an S-8 job compares beside its own, checked again now under the job's tenant (one may have
        been deleted while the job waited), each written to its own folder and loaded: `(pack folder, the runs
        folder of its project, its version)` in the job's order. Else the reason the job ends `pack_invalid`
        (D-B-23 (7), a placeholder), which names only the item's place in `compare`: nothing of another
        tenant's."""
        items = claimed.compare if isinstance(claimed.compare, list) else []
        found = []
        with self.db.connect() as connection:
            for i, item in enumerate(items):
                project_id = item.get("project") if isinstance(item, dict) else None
                version = item.get("version") if isinstance(item, dict) else None
                row = None
                if isinstance(project_id, str) and isinstance(version, int) and not isinstance(version, bool):
                    row = connection.execute(scoped(
                        sa.select(pack_version.c.files, project.c.name)
                        .select_from(project.join(pack_version, pack_version.c.project_id == project.c.id))
                        .where(project.c.id == project_id, pack_version.c.n == version),
                        claimed.tenant)).first()
                if row is None:
                    return COMPARED_GONE.format(i=i)
                found.append((i, project_id, version, row))
        packs = []
        for i, project_id, version, row in found:
            folder = self.storage.write_compared_pack(claimed.id, i, row.name, _pack_files(row.files))
            refused = _load_error(folder)
            if refused is not None:
                return f"compare.{i}: this pack does not load.\n{refused}"
            packs.append((folder, self.storage.results_dir(claimed.tenant, project_id), version))
        return packs

    def _pack_invalid(self, job_id: str, text: str) -> Outcome:
        """End the job `failed`, `pack_invalid`, before any study starts; the reason is its `run.log`."""
        self.storage.write_file(self.storage.job_log(job_id), (text + "\n").encode())
        return Outcome("failed", "pack_invalid", _last_lines(text))

    def _watch(self, process: subprocess.Popen, claimed: sa.Row, run_dirs: list[Path],
               deadline: float | None) -> str | None:
        """Wait for the study, writing its progress as it changes. None when it ended by itself; else why the
        worker stopped it (`_Ended`): its whole group is killed before this returns."""
        last = None
        while True:
            wait_s = self.progress_s if deadline is None else max(0.0, min(self.progress_s,
                                                                           deadline - time.monotonic()))
            try:
                process.wait(wait_s)
                return None
            except subprocess.TimeoutExpired:
                pass
            if self._stopping.is_set():
                self._stop_group(process)
                return _Ended.STOPPED
            if deadline is not None and time.monotonic() >= deadline:
                self._kill_group(process)
                return _Ended.TIME_LIMIT
            try:
                with self.db.connect() as connection:
                    held = connection.execute(scoped(
                        sa.select(job.c.state, job.c.worker_id, job.c.cancel_requested)
                        .where(job.c.id == claimed.id), claimed.tenant, deleted=True)).first()
            except sa.exc.SQLAlchemyError:   # the database did not answer: the study goes on; the sweep decides
                log.warning("job_not_read", job=claimed.id)
                continue
            if held is None or held.state != "running" or held.worker_id != claimed.worker_id:
                self._kill_group(process)
                return _Ended.GONE
            if held.cancel_requested:
                self._kill_group(process)
                return _Ended.CANCEL
            try:
                fraction = self._progress(run_dirs)
            except (EngineError, OSError, RuntimeError, KeyError, ValueError):
                fraction = None     # a file the study is still writing (h5py raises any of these): read it later
            if fraction is not None and fraction != last:
                try:
                    with self.db.begin() as connection:
                        connection.execute(scoped(job.update().where(job.c.id == claimed.id,
                                                                     job.c.state == "running")
                                                  .values(progress=fraction), claimed.tenant))
                except sa.exc.SQLAlchemyError:
                    log.warning("progress_not_written", job=claimed.id)
                    continue
                last = fraction

    def _progress(self, run_dirs: list[Path]) -> float | None:
        """The job's progress from its run folders (one, `corner: all` included); None before the study has made
        any."""
        runs = self._existing(run_dirs)
        if not runs:
            return None
        done = []
        for run_dir in runs:
            if "report.md" in self.storage.entries(run_dir):
                done.append(1.0)
            else:
                done.append(progress_fraction(readers.read_progress(self.storage, run_dir)) or 0.0)
        return min(1.0, sum(done) / len(run_dirs))

    def _existing(self, run_dirs: list[Path]) -> list[Path]:
        """The job's run folders the study has made so far: the folders its run id names (J-07), never links."""
        found = []
        for run_dir in run_dirs:
            entry = self.storage.entries(run_dir.parent).get(run_dir.name)
            if entry is not None and stat.S_ISDIR(entry.st_mode):
                found.append(run_dir)
        return found

    def _kill_group(self, process: subprocess.Popen) -> None:
        _signal_group(process.pid, signal.SIGKILL)
        process.wait()

    def _note(self, job_id: str, text: str) -> str:
        """Add a line to the job's `run.log` and return the log's last lines, that line last."""
        try:
            self.storage.append_file(self.storage.job_log(job_id), (text + "\n").encode())
        except (EngineError, OSError) as error:
            log.error("run_log_not_written", job=job_id, error=type(error).__name__)
            return text
        return self._log_tail(job_id) or text

    def _stop_group(self, process: subprocess.Popen) -> None:
        _signal_group(process.pid, signal.SIGTERM)
        try:
            process.wait(self.stop_grace_s)
        except subprocess.TimeoutExpired:
            pass
        _signal_group(process.pid, signal.SIGKILL)
        process.wait()

    def _log_tail(self, job_id: str) -> str:
        try:
            with self.storage.open_file(self.storage.job_log(job_id)) as f:
                size = f.seek(0, os.SEEK_END)
                f.seek(max(0, size - readers.LOG_TAIL_BYTES))
                return _last_lines(f.read().decode("utf-8", errors="replace"))
        except (EngineError, OSError):
            return ""

    def _copy_log(self, job_id: str, runs: list[Path]) -> None:
        """`run.log` into each run folder, where the run's files are listed (J-08)."""
        try:
            with self.storage.open_file(self.storage.job_log(job_id)) as f:
                data = f.read()
            for run_dir in runs:
                self.storage.write_file(self.storage.run_file(run_dir, "run.log"), data)
        except (EngineError, OSError) as error:
            log.error("run_log_not_copied", job=job_id, error=type(error).__name__)

    def _finish(self, wid: str, claimed: sa.Row, outcome: Outcome) -> None:
        """End the job as the outcome says, in one transaction with its usage event, the run index and the
        slot's row; then purge what a deleted project kept for it."""
        discard = False
        with self.db.begin() as connection:
            held = connection.execute(scoped(
                sa.select(job.c.state, job.c.worker_id, job.c.cancel_requested).where(job.c.id == claimed.id)
                .with_for_update(), claimed.tenant)).first()
            if held is not None and held.state == "running" and held.worker_id == wid:
                values = {"state": outcome.state, "reason": outcome.reason, "log_tail": outcome.log_tail,
                          "finished": sa.func.now(), "run_s": _RUN_S if outcome.run_s is None else outcome.run_s}
                if held.cancel_requested:
                    values.update(state="cancelled", reason=None, log_tail=None)
                if values["state"] == "done":
                    values.update(progress=1.0, run_id=self.index_run(connection, claimed, outcome.runs))
                else:
                    values["run_id"] = None
                ended = connection.execute(scoped(job.update().where(job.c.id == claimed.id).values(**values),
                                                  claimed.tenant).returning(job.c.state, job.c.run_s)).one()
                connection.execute(usage_event.insert().values(tenant=claimed.tenant, project=claimed.project,
                                                               job_id=claimed.id, run_s=ended.run_s))
                log.info("job_ended", job=claimed.id, state=ended.state, reason=values["reason"],
                         run_s=ended.run_s)
                if ended.state == "done" or values["reason"] == "time_limit":
                    note_estimate(claimed.id, claimed.study, getattr(claimed, "estimate_s", None), ended.run_s)
                # A job that is not `done` writes no run (cancelled, stopped at its time limit, failed): its
                # folders go, so an index rebuilt from the files never shows them.
                discard = ended.state != "done"
            else:
                log.info("job_ended_elsewhere", job=claimed.id)
                discard = held is None or held.state != "done"
            connection.execute(worker.update().where(worker.c.id == wid)
                               .values(state="idle", job_id=None, since=sa.func.now()))
            kept = connection.execute(scoped(sa.select(project.c.deleted).where(project.c.id == claimed.project),
                                             claimed.tenant, deleted=True)).first()
        if discard:
            self._remove_runs(claimed.id, lambda: outcome.runs)
        if kept is None or kept.deleted is not None:
            deletion.purge_tenant(self.db, self.storage, claimed.tenant)

    def _remove_runs(self, job_id: str, run_dirs: Callable[[], list[Path]]) -> None:
        """Remove a job's run folders, which hold no run; a failure is logged with ids only."""
        try:
            for run_dir in run_dirs():
                self.storage.remove_run(run_dir)
        except (EngineError, OSError, LookupError) as error:
            log.error("run_not_removed", job=job_id, error=type(error).__name__)


def _pack_files(stored: dict) -> dict[str, str]:
    """A stored version's files by their file names."""
    return {TEXT_FILES[key]: text for key, text in stored.items() if key in TEXT_FILES}


def _load_error(folder: Path) -> str | None:
    """Why the pack in `folder` does not load, or None when it does."""
    try:
        load_pack(folder.parent, folder.name)
    except PackLoadError as error:
        return "\n".join(str(each) for each in error.errors) or str(error)
    return None


def _run_max_s(limits: object) -> int | None:
    """A job's `limits.run_max_s` in whole seconds, or None when it gives none (the API requires one)."""
    value = limits.get("run_max_s") if isinstance(limits, dict) else None
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 1 else None


def _signal_group(pgid: int, sig: int) -> None:
    try:
        os.killpg(pgid, sig)
    except (ProcessLookupError, PermissionError):
        pass


def _last_lines(text: str) -> str:
    return "\n".join(text.splitlines()[-LOG_TAIL_LINES:])


def main(argv: Sequence[str] | None = None) -> int:
    """`python -m engine.worker`: run the slots until SIGTERM or SIGINT, then stop cleanly."""
    refuse_inspection()      # first: the environment holds the database URL
    configure_logging()
    try:
        settings = load_settings(token=False)   # the worker answers no request
        in_sandbox = use_sandbox(settings)      # production without the sandbox stops here (G-06)
    except ConfigError as error:
        print(error, file=sys.stderr)
        return 2
    init_error_reports(settings)
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    service = Worker(settings, make_engine(settings.database_url), sandbox=in_sandbox)
    service.start()
    try:
        while not stop.wait(1):
            pass
    finally:
        service.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
