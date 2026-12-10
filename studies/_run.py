"""What every study shares: the command line, the run folder, ``results.h5`` and pack lookups.

The command line. Every study names one pack in one of two ways::

    python -m studies.sN --pack-dir <folder> --results-root <folder> --corner … --seeds … --workers …
    python -m studies.sN --design <name> [--designs <folder>] [--results <folder>] …

``--pack-dir`` is a folder that holds the six pack files; it may be anywhere. ``--design`` is a
pack name under ``--designs`` (default ``designs/`` beside the code). ``--results-root`` and
``--results`` are two names of one argument: the folder a run is written under, as
``<results>/s<N>/<run_id>/`` (default ``results/`` beside the code).

The run folder holds ``results.h5`` (root attributes, a ``gates`` group with one subgroup per gate
row, an optional ``summary`` group), ``report.md`` and the study's own files. :func:`root_attrs`
writes the attributes every study shares.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from qmemory_sim import pdk as pdk_mod
from qmemory_sim.calibration import Choice
from qmemory_sim.labels import EvidenceLabel, Verdict, worst_label
from qmemory_sim.packs import Leaf, Pack
from qmemory_sim.pdk import PdkAdapter, PdkValue

REPO = Path(__file__).resolve().parent.parent

#: The corners of a run; ``--corner all`` runs each of them.
CORNERS: tuple[str, ...] = ("nominal", "weak", "best")
ALL = "all"
#: Set when the code is built into an image, which has no ``git``.
GIT_COMMIT_ENV = "QTWIN_GIT_COMMIT"
NO_COMMIT = "—"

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
    return parser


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
    return args


def corners_of(args: argparse.Namespace) -> list[str]:
    """The corners to run: all three for ``--corner all``, else the one named."""
    return list(CORNERS) if args.corner == ALL else [args.corner]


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
            raise KeyError(f"{self.pack.name} {which}.yaml has no {section}.{key}")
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
        raise KeyError(f"{label}: neither {self.pack.name} nor the PDK gives a value")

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


def worst_verdict(verdicts: list[Verdict]) -> Verdict:
    order = [Verdict.FAIL, Verdict.AT_RISK, Verdict.PASS, Verdict.INFO, Verdict.NOT_RUN, Verdict.NA]
    return min(verdicts, key=order.index) if verdicts else Verdict.NOT_RUN


# --------------------------------------------------------------------------- the run folder


def run_dir(results: Path, study_n: int, pack: str, corner: str, now: datetime) -> Path:
    d = Path(results) / f"s{study_n}" / f"{now:%Y-%m-%dT%H-%M}_s{study_n}_{pack}_{corner}"
    d.mkdir(parents=True, exist_ok=False)
    return d


def _set(obj, key: str, value) -> None:
    import h5py
    import numpy as np

    if isinstance(value, (list, tuple)) and value and all(isinstance(x, str) for x in value):
        obj.attrs[key] = np.array(value, dtype=h5py.string_dtype("utf-8"))
    else:
        obj.attrs[key] = value


def write_h5(path: Path, root: dict, gates: list[dict], summary: dict | None = None) -> None:
    import h5py

    with h5py.File(path, "w") as f:
        for k, v in root.items():
            _set(f, k, v)
        g = f.create_group("gates")
        for i, gate in enumerate(gates):
            sub = g.create_group(f"{i:03d}")
            for k, v in gate.items():
                _set(sub, k, v)
        if summary:
            s = f.create_group("summary")
            for k, v in summary.items():
                _set(s, k, v)


def root_attrs(pack: Pack, adapter: PdkAdapter, corner: str, label: EvidenceLabel, seeds: str, started: float,
               now: datetime, *, calibration: Choice | None = None, source_id: str = "", source_version: str = "",
               source_commit: str = "") -> dict[str, Any]:
    """The root attributes that do not depend on the study.

    ``calibration`` is what :func:`qmemory_sim.calibration.choose` returned for a study that
    calibrates a chip: ``calibration_method`` is the method that ran (``ideal`` in the fallback),
    ``calibration_requested`` the one the pack asked for. Both are empty for a study that does not
    calibrate. ``source_*`` name the data source a pack's values came from; empty without one.
    """
    attrs = {
        "pack_version": f"{pack.name} v{pack.version}",
        "pack_date": pack.date,
        "adapter": adapter.name,
        "pdk_version": adapter.version,
        "pack_adapter": pack.adapter,
        "seeds": seeds,
        "git_commit": git_commit(),
        "evidence_label": "+".join(label.tags()),
        "rung": "none",
        "corner": corner,
        "created": f"{now:%Y-%m-%d %H:%M:%S}",
        "wall_time": f"{time.monotonic() - started:.1f} s",
        "source_id": source_id,
        "source_version": source_version,
        "source_commit": source_commit,
        "calibration_method": calibration.name if calibration else "",
        "calibration_requested": calibration.requested if calibration else "",
    }
    if pack.variant_of:
        attrs["variant_of"] = pack.variant_of
    return attrs


# --------------------------------------------------------------------------- report text


def tag(status: str, inference: bool = False) -> str:
    """Markdown evidence chip for a report table."""
    out = f"[{status}]{{.tag .{status}}}"
    return out + (" [inference]{.tag .inference}" if inference else "")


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
