"""Read a finished or running run folder, as the studies wrote it (BACKEND §3.5, §6).

Every function takes the `Storage` and a run folder that `Storage.run_dir` built; none joins a name of its own
under the data root. Every file is opened through `Storage.open_file`, which follows no link. A run folder is
`tenants/<tenant>/projects/<project>/results/<study>/<run_id>/` and holds some of:

    results.h5   root attributes: the run header of B§3.5 (run_id, project, corner, pack_version, pack_date,
                 adapter, pdk_version, seeds, git_commit, evidence_label, rung, created, wall_time, verdict,
                 summary, source_id, source_version, source_commit, calibration_method; while running, state
                 and progress). Groups:
                 /gates/<n>       one gate row each, in the order of their names: gate, corner, predicted,
                                  threshold, verdict, status
                 /summary         line, status, spark; the subgroup /summary/chart holds the chart's attributes
                 /compare         S-8 only
    report.md    the study's report text
    results.csv, fig_*.svg, run.log

An attribute is returned as written: the engine computes no verdict when it reads. An empty HDF5 attribute and a
NaN read as null, so the answer is plain JSON. A group reads as a dict of its attributes and its subgroups.

State, as the spec words it: without `state`, a reader infers it: no `results.h5` is failed, no `report.md` is
running; otherwise the run is done.
"""
from __future__ import annotations

import math
import re
import stat
from datetime import datetime
from pathlib import Path
from typing import Any, BinaryIO

from engine.errors import EngineError
from engine.storage import RUN_FILE, Storage

RUN_ID = re.compile(
    r"(?P<date>\d{4}-\d{2}-\d{2})T(?P<hh>\d{2})-(?P<mm>\d{2})_s(?P<n>\d+)_(?P<name>.+)"
    r"_(?P<corner>nominal|weak|best|all)(?:-(?P<again>\d+))?"
)
STATES = ("done", "running", "failed")
CONTENT_TYPES = {".svg": "image/svg+xml", ".csv": "text/csv", ".h5": "application/x-hdf5", ".log": "text/plain"}
BEING_WRITTEN = "results.h5 is being written"
LOG_TAIL_BYTES = 64 * 1024


def not_found() -> EngineError:
    return EngineError(404, "not_found", "Not found")


# --------------------------------------------------------------------------- run ids


def parse_run_id(run_id: str) -> dict[str, Any] | None:
    """`2026-11-02T14-21_s2_<name>_nominal`, with `-2`, `-3` … for a second run in the same minute, or None."""
    m = RUN_ID.fullmatch(run_id)
    if not m:
        return None
    return {
        "study": f"S-{int(m['n'])}",
        "folder": f"s{int(m['n'])}",
        "name": m["name"],
        "corner": m["corner"],
        "started": datetime.strptime(f"{m['date']} {m['hh']}:{m['mm']}", "%Y-%m-%d %H:%M"),
        "again": int(m["again"] or 1),
    }


def find_run(storage: Storage, tenant: str, project: str, run_id: str) -> Path:
    """The run folder of a run id in one project of one tenant, as storage builds it; 404 when there is none."""
    parsed = parse_run_id(run_id)
    if parsed is None:
        raise not_found()
    folder = storage.run_dir(tenant, project, parsed["folder"], run_id)
    if not _is_folder(storage, folder):
        raise not_found()
    return folder


def scan_runs(storage: Storage, tenant: str, project: str, study: str | None = None,
              corner: str | None = None) -> list[dict[str, Any]]:
    """The headers of a project's runs, newest first; `study` (`S-2`) and `corner` filter them.

    A folder whose name is not a run id, a link and a plain file are skipped.
    """
    runs = []
    for folder_name, entry in storage.entries(storage.results_dir(tenant, project)).items():
        if not stat.S_ISDIR(entry.st_mode) or not _is_study_folder(folder_name):
            continue
        for run_id, run_entry in storage.entries(storage.results_dir(tenant, project, folder_name)).items():
            parsed = parse_run_id(run_id)
            if parsed is None or parsed["folder"] != folder_name or not stat.S_ISDIR(run_entry.st_mode):
                continue
            if (study and parsed["study"] != study) or (corner and parsed["corner"] != corner):
                continue
            head = read_header(storage, storage.run_dir(tenant, project, folder_name, run_id))
            runs.append(((parsed["started"], parsed["again"], run_id), head))
    return [head for _, head in sorted(runs, key=lambda r: r[0], reverse=True)]


# --------------------------------------------------------------------------- one run


def read_header(storage: Storage, run_dir: Path) -> dict[str, Any]:
    """The run header: the root attributes as written, with `state`.

    `run_id` and `project` come from the folder, whatever the file says; `study` and `corner` from the run id
    when the study did not write them.
    """
    return _read(storage, run_dir)[0]


def read_run(storage: Storage, run_dir: Path) -> dict[str, Any]:
    """`{attributes, gates, summary, compare, files, report_md}`, the shape of `GET /v1/runs/{run_id}`.

    A gate row without `corner` takes the run's. `summary` is `{}` and `compare` null when the study wrote none.
    """
    head, gates, summary, compare, names = _read(storage, run_dir)
    for gate in gates:
        if "corner" in head:
            gate.setdefault("corner", head["corner"])
    report = ""
    if "report.md" in names:
        with storage.open_file(run_dir / "report.md") as f:
            report = f.read().decode("utf-8", errors="replace")
    return {
        "attributes": head,
        "gates": gates,
        "summary": summary or {},
        "compare": compare,
        "files": list_files(storage, run_dir),
        "report_md": report,
    }


def read_progress(storage: Storage, run_dir: Path) -> str | None:
    """`progress` from a run's `results.h5` while the study writes it; None when there is none to read yet."""
    names = _files(storage, run_dir)
    if "results.h5" not in names:
        return None
    try:
        root = _read_h5(storage, run_dir / "results.h5")[0]
    except OSError:
        return None
    progress = root.get("progress")
    return None if progress is None else str(progress)


def finished(storage: Storage, run_dir: Path) -> bool:
    """Whether the study finished writing the run: both `results.h5` and `report.md` are there (J-05, J-07)."""
    return {"results.h5", "report.md"} <= set(_files(storage, run_dir))


def run_bytes(storage: Storage, run_dir: Path) -> int:
    """The run folder's total size: every regular file in it and below it, links not counted (`run.bytes`)."""
    storage.run_parts(run_dir)
    return storage.tree_bytes(run_dir)


def list_files(storage: Storage, run_dir: Path) -> list[dict[str, Any]]:
    """The run's files of the contract's pattern, as `{name, bytes, type}`, by name. A link is never listed."""
    return [{"name": name, "bytes": size, "type": content_type(name)}
            for name, size in sorted(_files(storage, run_dir).items()) if RUN_FILE.fullmatch(name)]


def open_file(storage: Storage, run_dir: Path, name: str) -> BinaryIO:
    """One run file for streaming. A name outside the contract's pattern, or a file that is not there, is 404."""
    path = storage.run_file(run_dir, name)
    try:
        return storage.open_file(path)
    except FileNotFoundError:
        raise not_found() from None


def open_report(storage: Storage, run_dir: Path) -> BinaryIO | None:
    """The run's `report.md` for streaming (U-02, the archive), or None when it has none. A link is never
    followed: one listed as a link is left out, and one planted after listing is `UnsafePath`."""
    if "report.md" not in _files(storage, run_dir):
        return None
    try:
        return storage.open_file(run_dir / "report.md")
    except FileNotFoundError:
        return None


def content_type(name: str) -> str:
    return CONTENT_TYPES.get(Path(name).suffix, "application/octet-stream")


def log_tail(storage: Storage, run_dir: Path, lines: int = 20) -> str:
    """The last lines of `run.log`, read from its end; "" when there is no log."""
    if "run.log" not in _files(storage, run_dir):
        return ""
    with storage.open_file(storage.run_file(run_dir, "run.log")) as f:
        size = f.seek(0, 2)
        f.seek(max(0, size - LOG_TAIL_BYTES))
        text = f.read().decode("utf-8", errors="replace")
    return "\n".join(text.splitlines()[-lines:])


# --------------------------------------------------------------------------- reading


def _read(storage: Storage, run_dir: Path):
    ids = storage.run_parts(run_dir)
    names = _files(storage, run_dir)
    root: dict[str, Any] = {}
    gates: list[dict[str, Any]] = []
    summary = compare = None
    if "results.h5" in names:
        try:
            root, gates, summary, compare = _read_h5(storage, run_dir / "results.h5")
        except OSError:
            root = {"state": "running", "progress": BEING_WRITTEN}
    head = dict(root)
    head["run_id"], head["project"] = ids.run_id, ids.project
    parsed = parse_run_id(ids.run_id)
    if parsed:
        head.setdefault("study", parsed["study"])
        head.setdefault("corner", parsed["corner"])
    head["state"] = _state(names, root)
    return head, gates, summary, compare, names


def _state(names: dict[str, int], root: dict[str, Any]) -> str:
    if root.get("state") in STATES:
        return root["state"]
    if "results.h5" not in names:
        return "failed"
    return "done" if "report.md" in names else "running"


def _files(storage: Storage, run_dir: Path) -> dict[str, int]:
    """The regular files of a run folder with their sizes; links and folders are left out."""
    storage.run_parts(run_dir)
    return {name: entry.st_size for name, entry in storage.entries(run_dir).items() if stat.S_ISREG(entry.st_mode)}


def _read_h5(storage: Storage, path: Path):
    import h5py

    with storage.open_file(path) as handle, h5py.File(handle, "r") as f:
        root = _attrs(f)
        gates = [_group(f["gates"][k]) for k in sorted(f["gates"])] if "gates" in f else []
        summary = _group(f["summary"]) if "summary" in f else None
        compare = _group(f["compare"]) if "compare" in f else None
    return root, gates, summary, compare


def _group(group: Any) -> dict[str, Any]:
    out = _attrs(group)
    for name, item in group.items():
        if hasattr(item, "attrs") and hasattr(item, "items"):
            out[name] = _group(item)
    return out


def _attrs(obj: Any) -> dict[str, Any]:
    return {k: _decode(v) for k, v in obj.attrs.items()}


def _decode(value: Any) -> Any:
    import h5py

    if isinstance(value, h5py.Empty):
        return None
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    if hasattr(value, "tolist"):
        value = value.tolist()
    if isinstance(value, (list, tuple)):
        return [_decode(x) for x in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _is_folder(storage: Storage, run_dir: Path) -> bool:
    entry = storage.entries(run_dir.parent).get(run_dir.name)
    return entry is not None and stat.S_ISDIR(entry.st_mode)


def _is_study_folder(name: str) -> bool:
    return re.fullmatch(r"s\d+", name) is not None
