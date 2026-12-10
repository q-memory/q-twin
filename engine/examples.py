"""The example projects, for the operator (B§3.6, B§6, X-01, X-02).

    python -m engine.examples load <folder>     each pack in <folder> becomes (or updates) an example project
    python -m engine.examples run               queue every ready study of each example at each corner

`load` reads the example packs of a folder on the server named on the command line; there is no default folder, so
nothing is read from the repository unless it is named. Each sub-folder is one pack: its six files (`README.md`,
`design.yaml`, `pdk.yaml`, `profile.yaml`, `bench.yaml`, `gates.yaml`) become a project of the reserved tenant
`_examples` whose `project_id` and name are the folder's name (a project name: lower-case letters, digits and `-`,
at most 64, so it never equals a user's `p_…` id). The texts go through `validate_files`, the one check a save
takes: a pack with errors, a missing or unreadable file, or a name that is not one is refused with its error list
and nothing of it is stored; the other packs are still loaded. A pack whose texts equal its example's newest version
adds nothing; any change adds version n+1 (`projects.add_version`, the save's own code), with no key and no
`form_state`. Hidden folders and plain files are not packs. Nothing is ever removed: an example whose folder is gone
stays.

`run` queues, as `job` rows the worker claims like any other, each study the newest version's stored `validate`
says is ready, at each corner (nominal, weak, best). `POST /v1/jobs` refuses `_examples` (it is read-only to
requests), so the rows are written here, with no key and no first position. S-8 is left out (it compares a
workspace's own packs, D-B-5) and S-6 is not available (D-B-4). A study and corner of a version that already has a
job queued or running is not queued again. The jobs are queued in the order printed (example, study, corner), one
line each, the job id first.

Settings (the database) come from `engine.config`, as for the service and the worker.
"""
from __future__ import annotations

import argparse
import sys
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert

from engine.api.jobs import COMPARING_STUDY
from engine.api.jobs import ID_PREFIX as JOB_PREFIX
from engine.api.packs import validate_files
from engine.api.projects import NAME, add_version, lock_project
from engine.config import ConfigError, load_settings
from engine.db import make_engine
from engine.errors import EngineError
from engine.scope import scoped
from engine.tables import job, pack_version, project
from engine.tenancy import EXAMPLES
from qmemory_sim.packs import TEXT_FILES
from studies import registry

#: The corners each study is queued at: one job each, so each corner has its own run, as web's example dashboard
#: reads them (the latest run per study and corner) and `GET /v1/runs?corner=` filters them.
CORNERS = ("nominal", "weak", "best")
#: The studies never queued for an example: S-8 compares packs of one workspace (D-B-5).
SKIPPED = (COMPARING_STUDY,)
#: The seeds and the time limit of each example job unless the command line says otherwise: the Free plan's
#: seeds, and the longest limit web sends (S-5 is the heaviest study), B§4.1.
SEEDS = 20
RUN_MAX_S = 3600
WAITING = ("queued", "running")


@dataclass(frozen=True)
class Loaded:
    """What `load` did with one pack: `saved` (as `version`), `unchanged` (its newest is `version`) or `refused`."""

    name: str
    outcome: str
    version: int | None = None
    errors: list[dict[str, str]] = field(default_factory=list)
    warnings: list[dict[str, str]] = field(default_factory=list)


@dataclass(frozen=True)
class Queued:
    job_id: str
    project: str
    version: int
    study: str
    corner: str


# ---------- load


def _problem(file: str, path: str, message: str) -> dict[str, str]:
    return {"file": file, "path": path, "message": message}


def pack_folders(folder: Path) -> list[Path]:
    """The pack folders in `folder`, by name: every sub-folder whose name does not start with a dot."""
    return sorted(p for p in folder.iterdir() if p.is_dir() and not p.name.startswith("."))


def read_pack(pack: Path) -> tuple[dict[str, str], list[dict[str, str]]]:
    """The six texts of a pack folder, and a problem for each file that is missing or is not UTF-8 text."""
    files: dict[str, str] = {}
    problems = []
    for key, name in TEXT_FILES.items():
        try:
            files[key] = (pack / name).read_bytes().decode("utf-8")
        except FileNotFoundError:
            problems.append(_problem(name, "", "is missing; a pack has six files"))
        except UnicodeDecodeError:
            problems.append(_problem(name, "", "is not UTF-8 text"))
        except OSError as error:
            problems.append(_problem(name, "", f"cannot be read ({error.strerror or type(error).__name__})"))
    return files, problems


def load_pack(db: sa.Engine, name: str, files: dict[str, str]) -> Loaded:
    """Validate one pack's texts and save them as the example `name`'s next version when they changed."""
    if not NAME.fullmatch(name):
        return Loaded(name, "refused", errors=[_problem("", "name", "an example's name is 1 to 64 lower-case "
                                                        "letters, digits or '-', starting with a letter or digit")])
    try:
        answer = validate_files(files)
    except EngineError as error:                     # not six texts, or one over 256 kB
        return Loaded(name, "refused", errors=list(error.details or [_problem("", "", error.message)]))
    if not answer["ok"]:
        return Loaded(name, "refused", errors=answer["errors"], warnings=answer["warnings"])
    with db.begin() as connection:
        connection.execute(insert(project).values(id=name, tenant=EXAMPLES, name=name, created_from=f"example:{name}")
                           .on_conflict_do_nothing(index_elements=[project.c.id]))
        try:
            held = lock_project(connection, EXAMPLES, name)
        except EngineError:      # the id is held by a row that is not a live example (a deleted one)
            return Loaded(name, "refused", errors=[_problem("", "name", "the name is held by a deleted project")])
        newest = connection.execute(scoped(
            sa.select(pack_version.c.files).select_from(project.join(pack_version))
            .where(project.c.id == name, pack_version.c.n == held.current_version), EXAMPLES)).scalar()
        if newest == files:
            return Loaded(name, "unchanged", held.current_version, warnings=answer["warnings"])
        n = add_version(connection, EXAMPLES, name, files, answer)
    return Loaded(name, "saved", n, warnings=answer["warnings"])


def load(db: sa.Engine, folder: Path) -> list[Loaded]:
    """Load every pack of `folder`, by name; one refused pack does not stop the others."""
    loaded = []
    for pack in pack_folders(Path(folder)):
        files, problems = read_pack(pack)
        loaded.append(Loaded(pack.name, "refused", errors=problems) if problems else load_pack(db, pack.name, files))
    return loaded


# ---------- run


def _newest_versions() -> sa.Select:
    current = sa.and_(pack_version.c.project_id == project.c.id, pack_version.c.n == project.c.current_version)
    return (sa.select(project.c.id, pack_version.c.n, pack_version.c.validate)
            .select_from(project.join(pack_version, current)).order_by(project.c.id))


def _ready(validate: dict[str, Any]) -> list[str]:
    """The studies to queue for a version: available, ready by its stored `validate`, and not skipped."""
    stored = validate.get("studies") or {}
    return [study.id for study in registry.STUDIES
            if study.available and study.id not in SKIPPED and (stored.get(study.id) or {}).get("ready")]


def queue_runs(db: sa.Engine, *, seeds: int = SEEDS, run_max_s: int = RUN_MAX_S) -> list[Queued]:
    """Queue each ready study of each example's newest version at each corner; the jobs queued, in order."""
    queued: list[Queued] = []
    with db.begin() as connection:
        # The examples are held `FOR SHARE`, as a job request holds its project, while their jobs are written.
        newest = connection.execute(scoped(_newest_versions().with_for_update(read=True, of=project),
                                           EXAMPLES)).all()
        for version in newest:
            waiting = {(row.study, row.corner) for row in connection.execute(scoped(
                sa.select(job.c.study, job.c.corner).where(job.c.project == version.id,
                                                           job.c.pack_version == version.n,
                                                           job.c.state.in_(WAITING)), EXAMPLES))}
            for study in _ready(version.validate):
                for corner in CORNERS:
                    if (study, corner) in waiting:
                        continue
                    job_id = JOB_PREFIX + uuid.uuid4().hex
                    connection.execute(job.insert().values(
                        id=job_id, tenant=EXAMPLES, project=version.id, pack_version=version.n, study=study,
                        corner=corner, seeds=seeds, limits={"run_max_s": run_max_s},
                        created=sa.func.clock_timestamp()))     # `now()` is one time for the whole transaction
                    queued.append(Queued(job_id, version.id, version.n, study, corner))
    return queued


# ---------- the command line


def _whole(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be a whole number of at least 1")
    return number


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m engine.examples", description="The example projects.")
    commands = parser.add_subparsers(dest="command", required=True)
    loading = commands.add_parser("load", help="load (or update) the example packs of a folder")
    loading.add_argument("folder", type=Path, help="a folder with one sub-folder per example pack")
    running = commands.add_parser("run", help="queue every ready study of each example at each corner")
    running.add_argument("--seeds", type=_whole, default=SEEDS)
    running.add_argument("--run-max-s", type=_whole, default=RUN_MAX_S)
    return parser


def _problem_line(problem: dict[str, str]) -> str:
    return "  " + ": ".join(part for part in (problem["file"], problem["path"], problem["message"]) if part)


def _report(loaded: list[Loaded]) -> int:
    for item in loaded:
        if item.outcome == "refused":
            print(f"{item.name}: refused", file=sys.stderr)
            for problem in item.errors:
                print(_problem_line(problem), file=sys.stderr)
            continue
        print(f"{item.name}: version {item.version} saved" if item.outcome == "saved"
              else f"{item.name}: unchanged, version {item.version}")
        for problem in item.warnings:
            print("  warning:" + _problem_line(problem)[1:])
    return 1 if any(item.outcome == "refused" for item in loaded) else 0


def main(argv: Sequence[str] | None = None) -> int:
    """0 when every pack loaded (or the jobs were queued), 1 when a pack was refused, 2 when nothing could start."""
    args = _parser().parse_args(argv)
    if args.command == "load" and not args.folder.is_dir():
        print(f"{args.folder} is not a folder", file=sys.stderr)
        return 2
    if args.command == "load" and not pack_folders(args.folder):
        print(f"{args.folder} holds no example pack: one sub-folder per pack", file=sys.stderr)
        return 2
    try:
        settings = load_settings(token=False)
    except ConfigError as error:
        print(error, file=sys.stderr)
        return 2
    db = make_engine(settings.database_url)
    try:
        if args.command == "load":
            return _report(load(db, args.folder))
        for item in queue_runs(db, seeds=args.seeds, run_max_s=args.run_max_s):
            print(f"{item.job_id}\t{item.project}\tv{item.version}\t{item.study}\t{item.corner}")
        return 0
    finally:
        db.dispose()


if __name__ == "__main__":
    sys.exit(main())
