"""What every study shares: the command line, the run folder, ``results.h5`` and pack lookups.

The command line. Every study names one pack in one of two ways::

    python -m studies.sN --pack-dir <folder> --results-root <folder> --corner … --seeds … --workers …
    python -m studies.sN --design <name> [--designs <folder>] [--results <folder>] …

``--pack-dir`` is a folder that holds the six pack files; it may be anywhere. ``--design`` is a
pack name under ``--designs`` (default ``designs/`` beside the code). ``--results-root`` and
``--results`` are two names of one argument: the folder a run is written under, as
``<results>/s<N>/<run_id>/`` (default ``results/`` beside the code). ``--run-id`` names that folder (the
engine's worker chooses it, J-07); without it the run id is made from the minute the run starts, the study, the
pack and the corner, as before.

``--corner all`` is one run whose corner is ``all`` (J-10, :func:`run_all`): each corner runs as before, in a
folder of its own inside the run's folder, and the three are then joined into the one run.

The run folder holds ``results.h5`` (root attributes, a ``gates`` group with one subgroup per gate
row, an optional ``summary`` group), ``report.md`` and the study's own files. :func:`root_attrs`
writes the attributes every study shares.

The exit codes. A study ends with 0 when every run was written, and otherwise without a traceback
and with the reason on standard error: ``EXIT_USAGE`` for a command line it refuses (argparse's own
code), ``EXIT_PDK`` when the adapter cannot run here, ``EXIT_PACK`` when the pack does not load
(each load error listed), ``EXIT_INPUT`` when the pack lacks a value the study needs, and
``EXIT_NOT_AVAILABLE`` for a study that is not built yet.
"""

from __future__ import annotations

import argparse
import math
import numbers
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from qmemory_sim import pdk as pdk_mod
from qmemory_sim.calibration import Choice
from qmemory_sim.labels import EvidenceLabel, Verdict, parse_label, worst_label
from qmemory_sim.packs import Gate, Leaf, Pack, PackLoadError
from qmemory_sim.pdk import AdapterUnavailable, PdkAdapter, PdkValue

REPO = Path(__file__).resolve().parent.parent

#: The corners of a run; ``--corner all`` runs each of them.
CORNERS: tuple[str, ...] = ("nominal", "weak", "best")
ALL = "all"
#: Set when the code is built into an image, which has no ``git``.
GIT_COMMIT_ENV = "QTWIN_GIT_COMMIT"
NO_COMMIT = "—"

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_PDK = 3
EXIT_PACK = 4
EXIT_INPUT = 5
EXIT_NOT_AVAILABLE = 6


class MissingInput(KeyError):
    """The pack has no value for a key the study needs, and no adapter gives one."""

    def __str__(self) -> str:
        return str(self.args[0]) if self.args else ""

_NUM = re.compile(r"[-+]?\d+(?:\.\d+)?")


def number(value: Any) -> float:
    """A pack value as one number: ``0.1``, ``"≤ 0.05"`` → 0.05, ``"< 20"`` → 20. A range is refused."""
    if isinstance(value, (int, float)):
        return float(value)
    found = _NUM.findall(str(value))
    if len(found) != 1:
        raise ValueError(f"expected one number, got {value!r}")
    return float(found[0])


def git_commit() -> str:
    """The code's commit: ``QTWIN_GIT_COMMIT`` when set, else ``git`` in a source checkout, else ``—``.

    ``git`` runs only when a ``.git`` sits beside the code; an installed copy or an image has none.
    """
    commit = os.environ.get(GIT_COMMIT_ENV, "").strip()
    if commit:
        return commit
    if not (REPO / ".git").exists():
        return NO_COMMIT
    try:
        out = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=REPO, capture_output=True, text=True,
                             check=True)
        dirty = subprocess.run(["git", "status", "--porcelain"], cwd=REPO, capture_output=True, text=True,
                               check=False).stdout.strip()
        return out.stdout.strip() + ("+dirty" if dirty else "")
    except (OSError, subprocess.CalledProcessError):
        return NO_COMMIT


# --------------------------------------------------------------------------- the command line


def add_pdk_arg(parser: argparse.ArgumentParser) -> None:
    """``--pdk``: an adapter name, or ``pack`` for the adapter the pack's ``pdk.yaml`` names."""
    parser.add_argument(
        "--pdk", default=None, choices=[*pdk_mod.adapter_names(), pdk_mod.PACK],
        help=f"PDK adapter for this run; `pack` means the pack's own `adapter`. There is no built-in "
             f"default adapter: the first that is set of --pdk, env {pdk_mod.ENV_VAR}, the pack's `run_pdk` "
             f"and the pack's `adapter` (pdk.yaml) is used",
    )


def study_parser(study_id: str, title: str, *, seeds: str | None = None,
                 seeds_help: str = "base:count (one virtual chip per seed)",
                 workers: int = 4, corner_all: bool = True) -> argparse.ArgumentParser:
    """The arguments every study takes. A study adds its own and calls :func:`parse_study_args`.

    Every study accepts ``--seeds`` and ``--workers``, so one command line starts any of them;
    a deterministic study ignores both. ``corner_all=False`` refuses ``--corner all``.
    """
    parser = argparse.ArgumentParser(prog=f"studies.{study_id}", description=f"{study_id} {title}")
    which = parser.add_mutually_exclusive_group(required=True)
    which.add_argument("--pack-dir", type=Path, default=None, help="a folder that holds the six pack files")
    which.add_argument("--design", default=None, help="a pack name under --designs")
    parser.add_argument("--designs", type=Path, default=None,
                        help="the folder of packs that --design names (default: designs/ beside the code)")
    parser.add_argument("--results-root", "--results", dest="results", type=Path, default=None,
                        help="the folder a run is written under, as <folder>/s<N>/<run id>/ "
                             "(default: results/ beside the code)")
    parser.add_argument("--corner", default="nominal", choices=[*CORNERS, ALL] if corner_all else list(CORNERS))
    parser.add_argument("--seeds", default=seeds, help=seeds_help)
    parser.add_argument("--workers", type=int, default=workers, help="processes this run may use")
    add_pdk_arg(parser)
    add_run_id_arg(parser)
    add_run_args(parser)
    return parser


#: A run id the engine gives: one safe path segment (letters, digits, '.', '_', '-'; never '.' or with '..').
_SAFE_RUN_ID = re.compile(r"[A-Za-z0-9._-]{1,128}")
#: A run id for ``--corner all``: it ends with the corner ``all``, and maybe a second run's ``-N``.
_ALL_RUN_ID = re.compile(r"(?P<head>.+)_all(?P<again>-[0-9]+)?")
#: The run id given with ``--run-id`` (see :func:`use_run_id`), which :func:`run_dir` uses; None without one.
_RUN_ID: str | None = None


def add_run_id_arg(parser: argparse.ArgumentParser) -> None:
    """``--run-id``: the name of the run folder, chosen by the engine's worker. A study with its own parser adds
    it with this and calls :func:`use_run_id` after parsing."""
    parser.add_argument("--run-id", default=None,
                        help="the run folder's name, <results>/s<N>/<run id>/ (default: made from the minute the "
                             "run starts, the study, the pack and the corner); with --corner all it ends in _all")


def use_run_id(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    """Check ``--run-id`` and keep it for :func:`run_dir`; a parse without one forgets an earlier one."""
    global _RUN_ID
    run_id = getattr(args, "run_id", None)
    if run_id is not None:
        if not _SAFE_RUN_ID.fullmatch(run_id) or run_id == "." or ".." in run_id:
            parser.error(f"--run-id {run_id!r}: letters, digits, '.', '_' or '-', at most 128, never '..'")
        if getattr(args, "corner", None) == ALL and not _ALL_RUN_ID.fullmatch(run_id):
            parser.error(f"--run-id {run_id!r}: with --corner all the run id ends in _all (or _all-N)")
    _RUN_ID = run_id


def parse_study_args(parser: argparse.ArgumentParser, argv: Sequence[str] | None = None) -> argparse.Namespace:
    """Parse, then set ``pack_root`` and ``pack_name`` (what ``load_pack`` takes) and ``results``.

    ``--pack-dir <folder>`` loads as ``load_pack(<folder>.parent, <folder>.name)``, so the pack's
    name is the folder's name.
    """
    args = parser.parse_args(argv)
    if args.pack_dir is not None:
        if args.designs is not None:
            parser.error("--designs goes with --design; --pack-dir names the pack folder itself")
        folder = args.pack_dir.resolve()
        if not folder.is_dir():
            parser.error(f"--pack-dir {args.pack_dir}: not a folder")
        args.pack_root, args.pack_name = folder.parent, folder.name
    else:
        args.pack_root, args.pack_name = args.designs or REPO / "designs", args.design
    if args.results is None:
        args.results = REPO / "results"
    use_run_id(parser, args)
    return args


#: The pack version a run records when no ``--pack-version`` is given: a run from the command line, outside a
#: project, counts as the pack's first version (a placeholder; the worker always names the version).
DEFAULT_PACK_VERSION = 1


def pack_version_arg(text: str) -> int:
    """``--pack-version``: a whole number from 1."""
    try:
        n = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r}: a whole number from 1") from None
    if n < 1:
        raise argparse.ArgumentTypeError(f"{text!r}: a whole number from 1")
    return n


def add_run_args(parser: argparse.ArgumentParser, *, per_pack: bool = False) -> None:
    """``--project`` and ``--pack-version``, the run header's ``project`` and ``pack_version`` (B§3.5), which the
    engine's worker gives; without them a run names its pack as the project and records version 1.
    ``per_pack`` takes one ``--pack-version`` per pack, in the order of the packs (S-8)."""
    parser.add_argument("--project", default=None,
                        help="the project the run belongs to, written as the run's `project` (default: the pack's name)")
    if per_pack:
        parser.add_argument("--pack-version", type=pack_version_arg, action="append", default=None,
                            help="the project version of one pack, in the order of the packs; one per pack or none "
                                 f"(default: {DEFAULT_PACK_VERSION})")
    else:
        parser.add_argument("--pack-version", type=pack_version_arg, default=None,
                            help=f"the project version of the pack, written as the run's `pack_version` "
                                 f"(default: {DEFAULT_PACK_VERSION})")


@dataclass(frozen=True)
class RunMeta:
    """What the run header takes from the command line rather than the pack: the project and its version."""

    project: str | None = None
    pack_version: int | None = None

    @classmethod
    def of(cls, args: argparse.Namespace) -> RunMeta:
        return cls(getattr(args, "project", None), getattr(args, "pack_version", None))


def corners_of(args: argparse.Namespace) -> list[str]:
    """The corners to run: all three for ``--corner all``, else the one named."""
    return list(CORNERS) if args.corner == ALL else [args.corner]


def pack_refused(exc: PackLoadError, err=None) -> int:
    """Print every load error of a pack that does not load; :data:`EXIT_PACK`."""
    err = err or sys.stderr
    print(f"The pack {exc.pack} does not load ({len(exc.errors)} error{'s' * (len(exc.errors) != 1)}):", file=err)
    for e in exc.errors:
        print(f"  {e}", file=err)
    return EXIT_PACK


def run_corners(args: argparse.Namespace, run_one: Callable[[str], Path], study_id: str) -> int:
    """Run ``run_one`` at the corner of ``args`` (``--corner all``: :func:`run_all`, one run of the three corners),
    print the run folder, and end with an exit code.

    A pack that does not load, an adapter that cannot run and a missing input end the study with
    their own exit code and the reason on standard error, never a traceback.
    """
    try:
        d = run_all(run_one) if args.corner == ALL else run_one(args.corner)
    except PackLoadError as exc:
        return pack_refused(exc)
    except AdapterUnavailable as exc:
        print(f"PDK not available: {exc}", file=sys.stderr)
        return EXIT_PDK
    except MissingInput as exc:
        print(f"{study_id} cannot run on this pack: {exc}", file=sys.stderr)
        return EXIT_INPUT
    print(d)
    return EXIT_OK


def study_gates(gates: Iterable[Gate], study_id: str) -> list[Gate]:
    """The gates ``gates.yaml`` gives a study: those whose ``study`` lists it (``S-1`` or ``"S-1, S-2"``)."""
    return [g for g in gates if study_id in (s.strip() for s in g.study.split(","))]


# --------------------------------------------------------------------------- which gate asks for what

#: The quantities the studies compute for a gate.
FIBRE_TO_FIBRE = "fibre-to-fibre loss"
LOSS_PER_MZI = "loss per MZI"
PHASE_RANGE = "phase range"
EXTINCTION = "extinction"
CALIBRATION_ERROR = "calibration error"
HOM_VISIBILITY = "HOM visibility"
GATE_FIDELITY = "gate fidelity"
SETTLING = "settling time"
DRIFT_RATE = "drift rate"
DRIFT_ERROR = "error after drift"

#: For each study, the words in a gate's ``name`` or ``metric`` that ask for each quantity, tried in this order
#: (case and hyphens ignored). The one place where a gate is matched to what a study computes: if gates come to
#: carry an explicit key for it (decision D-B-12 (1)), :func:`quantity_of` reads that key instead.
GATE_WORDS: dict[str, tuple[tuple[str, tuple[str, ...]], ...]] = {
    "S-1": (
        (LOSS_PER_MZI, ("per mzi",)),
        (FIBRE_TO_FIBRE, ("fibre to fibre", "fiber to fiber", "insertion loss")),
        (PHASE_RANGE, ("phase range", "phase vs power")),
    ),
    "S-2": (
        (EXTINCTION, ("extinction",)),
        (CALIBRATION_ERROR, ("calibration", "amplitude error", "ε_amp", "error")),
    ),
    "S-3": ((HOM_VISIBILITY, ("visibility", "hom")),),
    "S-4": ((GATE_FIDELITY, ("fidelity", "truth table", "cnot", "cz gate", "two photon gate")),),
    "S-5": (
        (SETTLING, ("settl", "switch")),
        (DRIFT_RATE, ("drift rate",)),
        (DRIFT_ERROR, ("drift", "error", "stability")),
    ),
}


def quantity_of(gate: Gate, study_id: str) -> str | None:
    """What a gate asks of a study, from its ``name`` and ``metric``; ``None`` for a quantity the study does not compute."""
    text = f"{gate.name} {gate.metric}".lower().replace("-", " ")
    return next((q for q, words in GATE_WORDS.get(study_id, ()) if any(w in text for w in words)), None)


def asked_gates(gates: Iterable[Gate], study_id: str) -> list[tuple[Gate, str | None]]:
    """The gates given to a study (:func:`study_gates`), each with what it asks (:func:`quantity_of`)."""
    return [(g, quantity_of(g, study_id)) for g in study_gates(gates, study_id)]


def gate_for(gates: Iterable[Gate], study_id: str, quantity: str) -> Gate | None:
    """The first gate given to ``study_id`` that asks for ``quantity``: how one study reads another study's line."""
    return next((g for g, q in asked_gates(gates, study_id) if q == quantity), None)


def gate_numbers(text: str) -> list[float]:
    """Every number in a threshold, in order: ``"< 1 % mean; < 3 % max"`` → ``[1.0, 3.0]``."""
    return [float(x) for x in re.findall(r"\d+(?:\.\d+)?", text)]


def pct(x: float) -> str:
    """Percent with enough digits that a small error never prints as 0.000 %."""
    if x == 0:
        return "0 %"
    if x < 1e-5:
        return f"{x * 100:.1e} %"
    return f"{x * 100:.3f} %" if x < 0.01 else f"{x * 100:.2f} %"


# --------------------------------------------------------------------------- pack values


@dataclass
class PdkCompare:
    """One quantity where the run looked at both the pack and the PDK."""

    label: str
    pack: Leaf | None
    pack_value: Any
    pdk: PdkValue | None
    pdk_note: str
    used: str  # "pack" | "pdk" | "none"


@dataclass
class Inputs:
    """The pack values a study used, so the report and the worst label come from one list."""

    pack: Pack
    corner: str
    adapter: PdkAdapter | None = None
    used: list[tuple[Leaf, Any]] = field(default_factory=list)
    pdk_used: list[PdkValue] = field(default_factory=list)
    compared: list[PdkCompare] = field(default_factory=list)

    def find(self, section: str, key: str, which: str = "profile") -> Leaf | None:
        for leaf in getattr(self.pack, which):
            if leaf.section == section and leaf.key == key:
                return leaf
        return None

    def leaf(self, section: str, key: str, which: str = "profile") -> Leaf:
        leaf = self.find(section, key, which)
        if leaf is None:
            raise MissingInput(f"{self.pack.name} {which}.yaml has no {section}.{key}")
        return leaf

    def value(self, section: str, key: str, which: str = "profile") -> Any:
        """The value at this run's corner: an explicit ``corners`` entry, else a ``[lo, hi]``
        design range resolved best → lo, nominal → middle, weak → hi."""
        leaf = self.leaf(section, key, which)
        v = leaf.at_corner(self.corner)
        self.used.append((leaf, v))
        return v

    def spread_frac(self, section: str, key: str, which: str = "profile") -> float:
        """Within-die spread as a fraction (``spread_pct`` / 100); 0 when the pack gives none."""
        leaf = self.leaf(section, key, which)
        return float(leaf.spread_pct or 0) / 100

    def value_or_pdk(self, label: str, section: str, key: str, element: str | None, pdk_note: str = "") -> Any:
        """The pack value if the pack has one, else the PDK's; both are recorded for the report."""
        leaf = self.find(section, key)
        pv = self.adapter.element(element) if (self.adapter and element) else None
        if leaf is not None:
            v = self.value(section, key)
            self.compared.append(PdkCompare(label, leaf, v, pv, pdk_note, "pack"))
            return v
        if pv is not None:
            self.pdk_used.append(pv)
            self.compared.append(PdkCompare(label, None, None, pv, pdk_note, "pdk"))
            return pv.value
        self.compared.append(PdkCompare(label, None, None, None, pdk_note, "none"))
        raise MissingInput(f"{label}: neither {self.pack.name} profile.yaml {section}.{key} nor the PDK gives a value")

    def note_missing(self, label: str, pack_note: str, pdk_note: str) -> None:
        """A quantity neither side gives, listed so the report says so."""
        self.compared.append(PdkCompare(label, None, pack_note, None, pdk_note, "none"))

    def worst(self) -> EvidenceLabel:
        labels = [EvidenceLabel(leaf.status, leaf.inference) for leaf, _ in self.used]
        labels += [EvidenceLabel(p.status) for p in self.pdk_used]
        return worst_label(labels)


def open_adapter(choice: str | None, pack: Pack) -> PdkAdapter:
    """The run's adapter, chosen in the order of :func:`qmemory_sim.pdk.resolve`."""
    return pdk_mod.get_adapter(pdk_mod.resolve(choice, pack.adapter, pack.pdk.get("run_pdk")))


# --------------------------------------------------------------------------- verdicts


def verdict_le(predicted: float, threshold: float, margin: float = 0.05) -> Verdict:
    """For an upper limit: PASS with more than ``margin`` headroom, AT RISK inside it, FAIL above."""
    if predicted > threshold:
        return Verdict.FAIL
    return Verdict.AT_RISK if predicted > threshold * (1 - margin) else Verdict.PASS


def yield_verdict(y: float) -> Verdict:
    """For a yield of virtual chips: PASS when at least 90 % pass, AT RISK from 50 %, FAIL below **[inference]**."""
    return Verdict.PASS if y >= 0.9 else Verdict.AT_RISK if y >= 0.5 else Verdict.FAIL


def status_label(status: str) -> EvidenceLabel:
    """``"target+inference"`` (or ``"target + inference"``) as an evidence label."""
    words = [w.strip() for w in status.split("+")]
    return EvidenceLabel(words[0], "inference" in words)


def worst_verdict(verdicts: list[Verdict]) -> Verdict:
    order = [Verdict.FAIL, Verdict.AT_RISK, Verdict.PASS, Verdict.INFO, Verdict.NOT_RUN, Verdict.NA]
    return min(verdicts, key=order.index) if verdicts else Verdict.NOT_RUN


#: The words a run's root ``verdict`` may hold (B§3.5): the study's own verdict, as web shows it.
ROOT_VERDICTS = (Verdict.PASS, Verdict.AT_RISK, Verdict.FAIL, Verdict.NA)


def root_verdict(v: Verdict) -> str:
    """The root verdict of a run: PASS, AT RISK, FAIL, or N/A for a run that judges no gate (INFO only, or none)."""
    return v.value if v in ROOT_VERDICTS else Verdict.NA.value


# --------------------------------------------------------------------------- the run folder


def run_dir(results: Path, study_n: int, pack: str, corner: str, now: datetime) -> Path:
    """Make the run folder ``<results>/s<N>/<run id>/``; an existing one is refused (``FileExistsError``).

    The run id is the one given with ``--run-id``, else ``<minute>_s<N>_<pack>_<corner>``. Inside :func:`run_all`
    a corner's folder is ``<run of corner all>/.corners/<corner>/``, and the first one makes the ``all`` run's
    folder. Every folder below ``results`` is made without following a link (:func:`_make_below`).
    """
    results = Path(results)
    if _ALL_RUN is not None and corner != ALL:
        if _ALL_RUN.top is None:
            _ALL_RUN.top = run_dir(results, study_n, pack, ALL, now)
        return _make_below(results, (*_ALL_RUN.top.relative_to(results).parts, STAGING, corner))
    name = _RUN_ID if _RUN_ID is not None else f"{now:%Y-%m-%dT%H-%M}_s{study_n}_{pack}_{corner}"
    return _make_below(results, (f"s{study_n}", name))


def _make_below(base: Path, parts: Sequence[str]) -> Path:
    """Make ``base/<parts…>``, the last folder new (``FileExistsError`` when it is there), the others when missing.

    Each folder is made and then opened relative to the one above with ``O_NOFOLLOW`` (POSIX ``mkdirat`` and
    ``openat``), so a link anywhere below ``base``, even one planted after a check, is refused (``OSError``) and
    nothing is made through it (F9). ``base`` itself is the caller's, as the data root is the operator's: it may be
    a link, and is made when missing. The engine's worker makes ``base`` and ``s<N>`` with no link followed just
    before the study starts. Studies do not import the engine, so this is the same walk as its storage's.
    """
    base.mkdir(parents=True, exist_ok=True)
    fd = os.open(base, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        for i, part in enumerate(parts):
            if part in ("", ".", "..") or "/" in part:
                raise ValueError(f"not one folder name: {part!r}")
            try:
                os.mkdir(part, 0o755, dir_fd=fd)
            except FileExistsError:
                if i == len(parts) - 1:
                    raise FileExistsError(f"the run folder exists already: {base.joinpath(*parts)}") from None
            below = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
            os.close(fd)
            fd = below
    finally:
        os.close(fd)
    return base.joinpath(*parts)


def _set(obj, key: str, value) -> None:
    """One attribute. A dict is a subgroup of its own; None is an empty attribute, which the engine reads as null;
    an empty list is an empty array of numbers."""
    import h5py
    import numpy as np

    if isinstance(value, dict):
        sub = obj.create_group(key)
        for k, v in value.items():
            _set(sub, k, v)
    elif value is None:
        obj.attrs[key] = h5py.Empty("f8")
    elif isinstance(value, (list, tuple)) and not value:
        obj.attrs[key] = np.array([], dtype=float)
    elif isinstance(value, (list, tuple)) and all(isinstance(x, str) for x in value):
        obj.attrs[key] = np.array(value, dtype=h5py.string_dtype("utf-8"))
    else:
        obj.attrs[key] = value


def write_h5(path: Path, root: dict, gates: list[dict], summary: dict | None = None) -> None:
    """``results.h5``: the root attributes, a ``gates`` group with one subgroup per row and an optional ``summary``
    group (a dict in it, the chart, is a subgroup). A gate row's ``status`` is written as report text
    (``"calculated + inference"``)."""
    import h5py

    with h5py.File(path, "w") as f:
        for k, v in root.items():
            _set(f, k, v)
        g = f.create_group("gates")
        for i, gate in enumerate(gates):
            sub = g.create_group(f"{i:03d}")
            for k, v in gate.items():
                _set(sub, k, tag(v) if k == "status" and isinstance(v, str) else v)
        if summary:
            s = f.create_group("summary")
            for k, v in summary.items():
                _set(s, k, v)
    if _ALL_RUN is not None and _ALL_RUN.top is not None and Path(path).parent.parent == _ALL_RUN.top / STAGING:
        _ALL_RUN.mirror(root)


def seed_count(seeds: int | str) -> tuple[int, int | None]:
    """A run's seeds as (count, base): ``50`` → (50, None), ``"1000:50"`` → (50, 1000)."""
    if isinstance(seeds, int):
        return seeds, None
    base, count = (int(x) for x in str(seeds).split(":"))
    return count, base


def created_now() -> str:
    """The time a run finishes, ISO 8601 with its zone (B§3.5 ``created``)."""
    return datetime.now().astimezone().isoformat(timespec="seconds")


def root_attrs(pack: Pack, adapter: PdkAdapter, corner: str, label: EvidenceLabel, seeds: int | str, started: float,
               now: datetime, *, calibration: Choice | None = None, source_id: str = "", source_version: str = "",
               source_commit: str = "", study: str = "", run_id: str = "", meta: RunMeta | None = None) -> dict[str, Any]:
    """The root attributes that do not depend on the study: the run header of B§3.5 and what the engine adds.

    ``seeds`` is the number of virtual chips, or ``"base:count"`` (then ``seed_base`` is written too); a
    deterministic study gives 1. ``study`` is the study id (``S-1``), ``run_id`` the run folder's name, ``meta``
    the project and pack version the worker gives (:class:`RunMeta`): without them ``project`` is the pack's
    name and ``pack_version`` :data:`DEFAULT_PACK_VERSION`. The pack's own name and README version are
    ``pack_name`` and ``pack_release``. ``created`` and ``wall_time`` are set again when the run ends
    (:func:`finish_root`).

    ``calibration`` is what :func:`qmemory_sim.calibration.choose` returned for a study that
    calibrates a chip: ``calibration_method`` is the method that ran (``ideal`` in the fallback),
    ``calibration_requested`` the one the pack asked for. Both are empty for a study that does not
    calibrate. ``source_*`` name the data source a pack's values came from; empty without one.
    """
    meta = meta or RunMeta()
    count, base = seed_count(seeds)
    attrs = {
        "run_id": run_id,
        "project": meta.project or pack.name,
        "study": study,
        "pack_version": meta.pack_version or DEFAULT_PACK_VERSION,
        "pack_name": pack.name,
        "pack_release": pack.version,
        "pack_date": pack.date,
        "adapter": adapter.name,
        "pdk_version": adapter.version,
        "pack_adapter": pack.adapter,
        "seeds": count,
        **({"seed_base": base} if base is not None else {}),
        "git_commit": git_commit(),
        "evidence_label": str(label),
        "rung": "none",
        "corner": corner,
        "created": created_now(),
        "wall_time": round(time.monotonic() - started, 1),
        "source_id": source_id,
        "source_version": source_version,
        "source_commit": source_commit,
        "calibration_method": calibration.name if calibration else "",
        "calibration_requested": calibration.requested if calibration else "",
    }
    if pack.variant_of:
        attrs["variant_of"] = pack.variant_of
    return attrs


def start_progress(path: Path, root: dict, total: int, unit: str) -> None:
    """A first ``results.h5`` with ``state`` running and ``progress`` "0 of <total> <unit>", so the worker can read
    how far the run is while it runs (a study that runs many chips writes more as it goes)."""
    root.update({"state": "running", "progress": f"0 of {total} {unit}"})
    write_h5(path, root, [])


def finish_root(root: dict, started: float, verdict: Verdict, line: str, **more: Any) -> dict:
    """The root attributes of a finished run: ``state`` done, the root verdict (:func:`root_verdict`), the
    one-line ``summary``, when it finished and how long it took; ``more`` adds the study's own."""
    if "progress" in root and "progress" not in more:
        done = re.fullmatch(r"\d+ of (\d+) (.+)", str(root["progress"]))
        if done:
            more["progress"] = f"{done[1]} of {done[1]} {done[2]}"
    root.update({"state": "done", "verdict": root_verdict(verdict), "summary": line, "created": created_now(),
                 "wall_time": round(time.monotonic() - started, 1), **more})
    return root


# --------------------------------------------------------------------------- corner `all`: one run (J-10)

#: The folder inside an ``all`` run where each corner runs before the three are joined; gone once they are.
STAGING = ".corners"
_PROGRESS = re.compile(r"(\d+) of (\d+) (.+)")
#: Report headings a corner's report keeps, one level down under its corner's heading.
_HEADING = re.compile(r"^(#{1,5}) ")
_FIGURE_LINK = re.compile(r"\]\((fig_[A-Za-z0-9_-]+)\.svg\)")
_FOOTER = re.compile(r"\n(?:-{3,}|\*{3,})\s*\n+\s*Worst evidence label:.*\Z", re.DOTALL)
NOT_MEASURED = "Nothing here is measured."


@dataclass
class _AllRun:
    """The ``all`` run being made: its folder (made with the first corner's) and the corner running now."""

    top: Path | None = None
    index: int = 0

    def mirror(self, root: dict) -> None:
        """A corner wrote its ``results.h5``: write the ``all`` run's own with the progress of the three corners,
        "N of M" with M the corners' total (each corner counts its own), so the worker reads one file."""
        text = str(root.get("progress", ""))
        found = _PROGRESS.fullmatch(text)
        if found:
            done, total = int(found[1]), int(found[2])
            text = f"{self.index * total + done} of {len(CORNERS) * total} {found[3]}"
        elif not text:
            text = f"{self.index} of {len(CORNERS)} corners"
        head = {**{k: v for k, v in root.items() if not isinstance(v, dict)}, "run_id": self.top.name,
                "corner": ALL, "state": "failed" if root.get("state") == "failed" else "running", "progress": text}
        write_h5(self.top / "results.h5", head, [])


#: The ``all`` run being made in this process, or None.
_ALL_RUN: _AllRun | None = None


def run_all(run_one: Callable[[str], Path]) -> Path:
    """One run of the three corners: ``run_one(corner)`` for each, as for one corner, then :func:`join_corners`.

    Each corner's :func:`run_dir` is a folder inside the ``all`` run's own, and while a corner runs the ``all``
    run's ``results.h5`` holds the progress of the three. A corner that raises ends the ``all`` run with
    ``state`` failed; the error goes on.
    """
    global _ALL_RUN
    started = time.monotonic()
    making = _AllRun()
    _ALL_RUN = making
    folders: dict[str, Path] = {}
    try:
        for making.index, corner in enumerate(CORNERS):
            folders[corner] = Path(run_one(corner))
    except BaseException:
        if making.top is not None and (making.top / "results.h5").is_file():
            root = _read_h5(making.top / "results.h5")[0]
            write_h5(making.top / "results.h5", {**root, "state": "failed"}, [])
        raise
    finally:
        _ALL_RUN = None
    if making.top is None or any(folders[c] != making.top / STAGING / c for c in CORNERS):
        raise RuntimeError("each corner of an `all` run must write its run with run_dir")
    return join_corners(making.top, folders, started)


def _decoded(value: Any) -> Any:
    import h5py

    if isinstance(value, h5py.Empty):
        return None
    if isinstance(value, bytes):
        return value.decode("utf-8")
    if hasattr(value, "tolist"):
        value = value.tolist()
    if isinstance(value, list):
        return [_decoded(x) for x in value]
    return value


def _h5_group(group) -> dict[str, Any]:
    out = {k: _decoded(v) for k, v in group.attrs.items()}
    out.update({k: _h5_group(v) for k, v in group.items() if hasattr(v, "attrs") and hasattr(v, "items")})
    return out


def _read_h5(path: Path) -> tuple[dict, list[dict], dict | None]:
    """A ``results.h5`` as :func:`write_h5` wrote it: root attributes, gate rows, summary (None without one)."""
    import h5py

    with h5py.File(path, "r") as f:
        root = {k: _decoded(v) for k, v in f.attrs.items()}
        gates = [_h5_group(f["gates"][k]) for k in sorted(f["gates"])] if "gates" in f else []
        summary = _h5_group(f["summary"]) if "summary" in f else None
    return root, gates, summary


def _cell(value: Any) -> str:
    """Text for one table cell: a ``|`` would end the cell, and a line break the row."""
    return str(value).replace("|", "\\|").replace("\n", " ")


def _verdict(text: Any) -> Verdict:
    try:
        return Verdict(text)
    except ValueError:
        return Verdict.NA


def join_gates(per_corner: dict[str, list[dict]]) -> list[dict]:
    """The gate rows of the three corners as one table: a row the same at every corner but for its corner is
    written once with corner ``all``; any other is written for each corner. Rows are matched by gate id and
    their place among that gate's rows; the order is the first corner's, then rows only other corners have."""
    def keyed(rows: list[dict]) -> dict[tuple[str, int], dict]:
        seen: dict[str, int] = {}
        out = {}
        for row in rows:
            n = seen[str(row.get("gate"))] = seen.get(str(row.get("gate")), -1) + 1
            out[(str(row.get("gate")), n)] = row
        return out

    rows = {c: keyed(per_corner.get(c, [])) for c in CORNERS}
    order = list(dict.fromkeys(k for c in CORNERS for k in rows[c]))
    joined = []
    for key in order:
        found = [rows[c].get(key) for c in CORNERS]
        bare = [None if r is None else {k: v for k, v in r.items() if k != "corner"} for r in found]
        if all(b is not None for b in bare) and all(b == bare[0] for b in bare):
            joined.append({**found[0], "corner": ALL})
        else:
            joined += [{**r, "corner": c} for c, r in zip(CORNERS, found, strict=True) if r is not None]
    return joined


def _corner_body(report: str, corner: str) -> tuple[list[str], bool]:
    """A corner's report under its corner's heading: no ``#`` title, no footer, every heading one level down,
    figure links to the corner's own figures. Also whether its footer said something was measured."""
    footer_found = _FOOTER.search(report)
    measured = bool(footer_found) and NOT_MEASURED not in footer_found.group(0)
    body = report[:footer_found.start()] if footer_found else report
    lines = body.strip("\n").split("\n")
    if lines and lines[0].startswith("# "):
        lines = lines[1:]
    out, fenced = [], False
    for line in lines:
        if line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
        if not fenced:
            line = _HEADING.sub(lambda m: "#" + m[1] + " ", line)
            line = _FIGURE_LINK.sub(lambda m: f"]({m[1]}_{corner}.svg)", line)
        out.append(line)
    while out and not out[0].strip():
        out.pop(0)
    return out, measured


def _join_csv(texts: dict[str, str]) -> str:
    """The corners' CSV files as one, with a first column ``corner``; columns in the order first seen."""
    import csv
    import io

    tables = {c: list(csv.DictReader(io.StringIO(t))) for c, t in texts.items()}
    fields = list(dict.fromkeys(f for t in texts.values() for f in (next(csv.reader(io.StringIO(t)), []))))
    out = io.StringIO()
    w = csv.DictWriter(out, fieldnames=["corner", *fields], lineterminator="\n")
    w.writeheader()
    for c, rows in tables.items():
        for row in rows:
            w.writerow({"corner": c, **row})
    return out.getvalue()


def join_corners(top: Path, folders: dict[str, Path], started: float) -> Path:
    """Join the three corners' runs (``folders``, inside ``top``) into the one run at ``top``.

    ``results.h5``: the root attributes the three share, with ``corner`` ``all``, the worst verdict and evidence
    label, a summary line naming each corner's verdict, the progress of the three; each corner's own root
    attributes under ``corners/<corner>``, with its ``summary`` group in place of its one-line ``summary`` (the
    group's ``line``) when it wrote one; the gate rows of :func:`join_gates`; the summary and chart
    of the nominal corner (one figure; its title names the corner). ``report.md``: one title, the gate rows and
    the verdict of each corner, then each corner's report, and one footer. CSV files: one each, with a
    ``corner`` column. ``run.log``: the corners' in turn. Any other file, such as a figure, is kept per corner as
    ``<name>_<corner><suffix>``. Then the corners' folders are removed.
    """
    read = {c: _read_h5(folders[c] / "results.h5") for c in CORNERS}
    roots = {c: read[c][0] for c in CORNERS}
    first = roots[CORNERS[0]]

    # files other than results.h5 and report.md
    csvs: dict[str, dict[str, str]] = {}
    logs = []
    for c in CORNERS:
        for path in sorted(folders[c].iterdir()):
            if path.name in ("results.h5", "report.md") or not path.is_file():
                continue
            if path.suffix == ".csv":
                csvs.setdefault(path.name, {})[c] = path.read_text(encoding="utf-8")
            elif path.name == "run.log":
                logs.append(f"== {c} ==\n" + path.read_text(encoding="utf-8", errors="replace").rstrip("\n") + "\n")
            else:
                shutil.copyfile(path, top / f"{path.stem}_{c}{path.suffix}")
    for name, texts in csvs.items():
        (top / name).write_text(_join_csv(texts), encoding="utf-8")
    if logs:
        (top / "run.log").write_text("".join(logs), encoding="utf-8")

    # the root attributes
    verdicts = {c: _verdict(roots[c].get("verdict")) for c in CORNERS}
    labels = [roots[c]["evidence_label"] for c in CORNERS if roots[c].get("evidence_label")]
    label = str(worst_label(labels)) if labels else ""
    shared = {k: v for k, v in first.items()
              if not isinstance(v, dict) and all(k in roots[c] and roots[c][k] == v for c in CORNERS)}
    progress = [_PROGRESS.fullmatch(str(roots[c].get("progress", ""))) for c in CORNERS]
    if all(progress) and len({(int(m[2]), m[3]) for m in progress}) == 1:
        total = len(CORNERS) * int(progress[0][2])
        done = f"{total} of {total} {progress[0][3]}"
    else:
        done = f"{len(CORNERS)} of {len(CORNERS)} corners"
    each = ", ".join(f"{c} {verdicts[c].value}" for c in CORNERS)
    line = (each[:1].upper() + each[1:] + "."
            + (f" At {CORNERS[0]}: {first['summary']}" if first.get("summary") else ""))
    root = {**shared, "run_id": top.name, "corner": ALL}
    if label:
        root["evidence_label"] = label
    finish_root(root, started, worst_verdict(list(verdicts.values())), line, progress=done)
    # each corner's root attributes; with a summary group, that group in place of the one-line `summary`
    # (its `line`), as an attribute and a subgroup of one name would not read back as one dict
    root["corners"] = {c: {**{k: v for k, v in roots[c].items() if not isinstance(v, dict)}, "run_id": top.name,
                           **({"summary": read[c][2]} if read[c][2] else {})} for c in CORNERS}
    gates = join_gates({c: read[c][1] for c in CORNERS})
    summary = read[CORNERS[0]][2]
    if summary:
        summary = {**summary, "line": line, "status": tag(label) if label else summary.get("status", "")}
        if isinstance(summary.get("chart"), dict):
            title = summary["chart"].get("title") or ""
            summary["chart"] = {**summary["chart"], "title": f"{title} ({CORNERS[0]} corner)".strip()}

    # the report
    reports = {c: (folders[c] / "report.md").read_text(encoding="utf-8") for c in CORNERS}
    title = next((x for x in reports[CORNERS[0]].split("\n") if x.startswith("# ")), "# Report")
    out = [f"{title}, every corner", "",
           (f"One run of the three corners, {', '.join(CORNERS[:-1])} and {CORNERS[-1]}: the gate rows and verdict "
            "of each corner first, then each corner's report. A gate row whose corner is `all` holds the same value "
            "at every corner. `results.csv` holds the three corners, with a `corner` column."),
           "", "## Gates at every corner", ""]
    if gates:
        out += ["| Gate | Corner | Predicted | Threshold | Verdict | Status |", "|---|---|---|---|---|---|"]
        out += [f"| {_cell(g.get('gate', ''))} | {g['corner']} | {_cell(g.get('predicted', ''))} | "
                f"{_cell(g.get('threshold', ''))} | {_cell(g.get('verdict', ''))} | {_cell(tag(str(g.get('status') or '—')))} |"
                for g in gates]
    else:
        out.append("No gate was scored at any corner.")
    out += ["", "## Verdict at each corner", "", "| Corner | Verdict | Summary | Status |", "|---|---|---|---|"]
    out += [f"| {c} | {root_verdict(verdicts[c])} | {_cell(roots[c].get('summary', ''))} | "
            f"{tag(str(roots[c].get('evidence_label') or '—'))} |" for c in CORNERS]
    measured = False
    for c in CORNERS:
        body, was_measured = _corner_body(reports[c], c)
        measured = measured or was_measured
        out += ["", f"## {c.capitalize()} corner", "", *body]
    worst = parse_label(label) if label else EvidenceLabel("target", True)
    out += footer(worst, measured=measured)

    write_h5(top / "results.h5", root, gates, summary=summary)
    shutil.rmtree(top / STAGING)
    (top / "report.md").write_text("\n".join(out), encoding="utf-8")
    return top


# --------------------------------------------------------------------------- the summary web draws

#: The keys of ``summary.chart`` (B§3.5): how web draws ``summary.spark``; web calculates nothing.
CHART_KEYS = ("kind", "x", "title", "x_label", "y_label", "unit", "threshold", "threshold_label", "better", "y_max")


def chart(kind: str, x: Sequence[Any], *, title: str, x_label: str, y_label: str, unit: str = "",
          threshold: float | None = None, threshold_label: str = "", better: str = "lower",
          y_max: float | None = None) -> dict[str, Any]:
    """``summary.chart``: ``kind`` line or bars, one ``x`` per spark value (numbers for a line), a dashed
    ``threshold`` (None for none), which side of it is ``better``, and an optional ``y_max``."""
    if kind not in ("line", "bars") or better not in ("higher", "lower"):
        raise ValueError(f"chart kind {kind!r}, better {better!r}")
    xs = [(int(v) if isinstance(v, numbers.Integral) else float(v)) if kind == "line" else str(v) for v in x]
    return {"kind": kind, "x": xs, "title": title, "x_label": x_label, "y_label": y_label, "unit": unit,
            "threshold": None if threshold is None else float(threshold), "threshold_label": threshold_label,
            "better": better, "y_max": None if y_max is None else float(y_max)}


def summary_attrs(line: str, status: str | EvidenceLabel, spark: Sequence[float], figure: dict[str, Any]) -> dict[str, Any]:
    """The ``summary`` group: the study card's ``line``, its evidence label, the figure's values and how to draw them."""
    values = [float(v) for v in spark]
    if len(values) != len(figure["x"]):
        raise ValueError(f"{len(values)} spark values for {len(figure['x'])} x values")
    if not all(math.isfinite(v) for v in values):
        raise ValueError(f"spark values must be finite: {values}")
    return {"line": line, "status": tag(str(status)), "spark": values, "chart": figure}


def thin(n: int, most: int = 40) -> list[int]:
    """At most ``most`` indices of ``range(n)``, evenly spread, first and last kept: a spark of a few dozen values."""
    if n <= most:
        return list(range(n))
    return sorted({round(i * (n - 1) / (most - 1)) for i in range(most)})


# --------------------------------------------------------------------------- report text


def tag(status: str, inference: bool = False) -> str:
    """An evidence label as report text, for a ``Status`` cell: ``target``, ``calculated + inference``.

    ``status`` may join several words with ``+`` (``"literature+calculated+inference"``); ``inference``
    adds that word. Plain text, so it is the same in CommonMark, in web's table and in ``results.h5``.
    """
    words = [w.strip() for w in status.split("+") if w.strip()]
    if inference and "inference" not in words:
        words.append("inference")
    return " + ".join(words)


def footer(label: EvidenceLabel, measured: bool = False) -> list[str]:
    """The report's closing lines (B§3.5 rule 3): a ``---`` line, then a paragraph that starts
    ``Worst evidence label:``. Web cuts them and writes its own honesty line from the run's attributes."""
    return ["", "---", "", f"Worst evidence label: **{label}**." + ("" if measured else " Nothing here is measured."), ""]


def describe(leaf: Leaf, v: Any, corner: str) -> str:
    """Value text for a report's Inputs table, saying how a range resolved and the spread."""
    unit = f" {leaf.unit}" if leaf.unit else ""
    if isinstance(v, list):
        text = f"{v[0]}–{v[1]}{unit}"
    else:
        text = f"{v:g}{unit}" if isinstance(v, (int, float)) else f"{v}{unit}"
    if leaf.spread_pct:
        text += f" ± {leaf.spread_pct:g} % within die"
    elif leaf.spread:
        text += f" ± {leaf.spread:g}{unit} within die"
    if leaf.is_range and corner not in leaf.corners:
        which = {"best": "low end", "weak": "high end"}.get(corner, "midpoint")
        text += f" (design range {leaf.value[0]:g}–{leaf.value[1]:g}; {corner} → {which})"
    elif corner in leaf.corners:
        text += f" ({corner} override)"
    return text


def leaf_tag(leaf: Leaf) -> str:
    return tag(leaf.status, leaf.inference)
