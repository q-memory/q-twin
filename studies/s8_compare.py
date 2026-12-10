"""S-8 Cross-design comparison.

Collects the latest finished run per pack and study at one corner into one report, each design
scored against its own gates. No new physics: every number is read from an existing
``results.h5``. Every table row names a design. Output: ``<results>/s8/<run_id>/`` with
``results.h5`` (root attributes, ``gates`` copied from the source runs, ``summary``, ``compare``),
``compare.csv`` and ``report.md``.

The command line names the packs, two or more, and nothing is compared by default::

    python -m studies.s8_compare --pack-dir A --runs-root RA --pack-dir B --runs-root RB --results-root OUT
    python -m studies.s8_compare --design a b [--designs <folder>] [--results <folder>]

``--runs-root`` is the folder that holds one pack's runs, as ``<folder>/s<N>/<run id>/``; give one
per pack, in the order of the packs, or none, and then every pack's runs are looked for under
``--results-root``. ``--pack-version`` is the project version of one pack, one per pack in the same
order, or none (each is then version 1). A pack reads only its own runs folder, and packs are told apart by it:
two projects of one workspace may share a name and a version, and each reads its own runs (one pack named twice
with one runs folder is refused). Each pack is labelled by its name, or, when names repeat, by more (:func:`labels`). A run belongs to a
pack when it ran that pack at that version: its ``pack_name``, ``pack_release`` (the README's
version) and ``pack_version`` attributes are the pack's (:func:`pack_version`); a run whose
``variant_of`` names the pack is listed as one of its variants. S-8 reads only the folders it is
given: which packs a job may compare is decided before it starts. A run of corner ``all`` (J-10) counts at each of
its corners, with that corner's own attributes and gate rows. S-8 itself runs one corner: it refuses ``all``.

The comparison's own run header (B§3.5) takes ``--project`` (the job's project) and the first pack's
version as its ``pack_version``; ``pack_versions`` lists every pack's, and ``packs`` every pack by its label
(:func:`labels`), as ``compare.packs`` does.
"""

from __future__ import annotations

import argparse
import csv
import re
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from qmemory_sim.labels import EvidenceLabel, Verdict, parse_label, split_tags, worst_label
from qmemory_sim.packs import Pack, PackLoadError, load_pack

from ._run import (
    ALL,
    CORNERS,
    DEFAULT_PACK_VERSION,
    EXIT_OK,
    EXIT_USAGE,
    REPO,
    RunMeta,
    add_run_args,
    add_run_id_arg,
    chart,
    finish_root,
    footer,
    git_commit,
    pack_refused,
    run_dir,
    start_progress,
    summary_attrs,
    tag,
    use_run_id,
    write_h5,
)

STUDY_N = 8
STUDY_ID = "S-8"
TITLE = "Cross-design comparison"
STUDIES = ("s1", "s2", "s3", "s4", "s5", "s7")
# a study a pack cannot run reads "not applicable", not "not run"; S-4's CZ gate needs six modes
APPLICABLE = {"s4": lambda pack: int(pack.design["modes"]) >= 6}


@dataclass
class Compared:
    """One pack of the comparison and the folder its runs are read from."""

    pack: Pack
    runs: Path
    label: str = ""
    project_version: int = DEFAULT_PACK_VERSION

    @property
    def version(self) -> str:
        """The pack as people name it: ``<name> v<README version>``."""
        return f"{self.pack.name} v{self.pack.version}"

    @property
    def key(self) -> tuple[str, str, int]:
        return pack_version(self.pack, self.project_version)


def pack_version(pack: Pack, version: int | None = None) -> tuple[str, str, int]:
    """What a run of ``pack`` at project version ``version`` carries to say which pack it ran
    (``studies._run.root_attrs``): its ``pack_name``, ``pack_release`` and ``pack_version`` attributes."""
    return (pack.name, pack.version, version or DEFAULT_PACK_VERSION)


def run_pack(root: dict) -> tuple[Any, Any, Any]:
    """The pack a run ran, as :func:`pack_version` gives it."""
    return (root.get("pack_name"), root.get("pack_release"), root.get("pack_version"))


def _when(root: dict) -> tuple[float, str]:
    """A run's ``created`` for sorting: ISO 8601, with or without its zone (without, taken as this machine's)."""
    text = str(root.get("created", ""))
    try:
        return datetime.fromisoformat(text).astimezone().timestamp(), text
    except ValueError:
        return 0.0, text


def _seeds(root: dict) -> str:
    """A run's seeds as ``base:count`` when it says its base, else the count."""
    base = root.get("seed_base")
    return f"{base}:{root.get('seeds')}" if base is not None else str(root.get("seeds", ""))


def _study_name(study: str) -> str:
    return study.upper().replace("S", "S-")


def _decode(v: Any) -> Any:
    if isinstance(v, bytes):
        return v.decode("utf-8")
    if hasattr(v, "tolist"):
        v = v.tolist()
    if isinstance(v, list):
        return [_decode(x) for x in v]
    return v


def _group(group) -> dict:
    out = {k: _decode(v) for k, v in group.attrs.items()}
    out.update({k: _group(v) for k, v in group.items() if hasattr(v, "attrs") and hasattr(v, "items")})
    return out


def read_run(d: Path) -> dict | None:
    """Root attributes, gates and summary of one run, and for a run of corner ``all`` each corner's root attributes
    and summary (``corners``, J-10); None unless it finished."""
    import h5py

    try:
        with h5py.File(d / "results.h5", "r") as f:
            root = {k: _decode(v) for k, v in f.attrs.items()}
            gates = [{k: _decode(v) for k, v in f["gates"][k2].attrs.items()} for k2 in sorted(f["gates"])] if "gates" in f else []
            summary = _group(f["summary"]) if "summary" in f else {}
            corners = _group(f["corners"]) if "corners" in f else {}
    except OSError:
        return None
    if root.get("state", "done") != "done" or not (d / "report.md").is_file():
        return None
    # a run made with crosstalk held fixed is a comparison run, not the design's result
    if root.get("crosstalk") == "fixed":
        return None
    return {"dir": d, "run_id": d.name, "root": root, "gates": gates, "summary": summary, "corners": corners}


def at_corner(r: dict, corner: str) -> dict | None:
    """A finished run as seen at ``corner``: the run itself when it is of that corner; for a run of corner ``all``
    (J-10), that corner's root attributes and summary and the gate rows of that corner or of ``all``; else None."""
    if r["root"].get("corner") == corner:
        return r
    own = r.get("corners", {}).get(corner) if r["root"].get("corner") == ALL else None
    if not own or own.get("crosstalk") == "fixed":
        return None
    gates = [{**g, "corner": corner} for g in r["gates"] if g.get("corner") in (corner, ALL)]
    summary = own.get("summary")
    root = {**own, "summary": summary.get("line", "") if isinstance(summary, dict) else (summary or "")}
    return {**r, "root": root, "gates": gates, "summary": summary if isinstance(summary, dict) else {}}


def _finished_runs(runs: Path, corner: str) -> list[tuple[str, dict]]:
    """(study, run) for every finished run under ``runs`` at ``corner`` (a run of corner ``all`` counts at each of
    its corners), oldest first."""
    found = []
    for study in STUDIES:
        sdir = Path(runs) / study
        if not sdir.is_dir():
            continue
        for d in sorted(p for p in sdir.iterdir() if p.is_dir()):
            r = read_run(d)
            seen = at_corner(r, corner) if r else None
            if seen:
                found.append((study, seen))
    return sorted(found, key=lambda sr: (_when(sr[1]["root"]), sr[1]["run_id"]))


def latest_runs(items: list[Compared], corner: str) -> tuple[dict[tuple[int, str], dict], dict[tuple[str, str, str], dict]]:
    """The latest finished run at ``corner`` per (pack index, study), and per (variant, base, study).

    Each pack reads only its own runs folder. A run is the pack's when it ran the pack at the pack's
    version (:func:`pack_version`); a later ``created`` wins.
    """
    found: dict[tuple[int, str], dict] = {}
    variants: dict[tuple[str, str, str], dict] = {}
    for i, item in enumerate(items):
        for study, r in _finished_runs(item.runs, corner):
            if run_pack(r["root"]) == item.key:
                found[(i, study)] = r
            elif r["root"].get("variant_of") == item.pack.name:
                name = str(r["root"].get("pack_name") or r["run_id"])
                variants[(name, item.label, study)] = r
    return found, variants


def fibre_to_fibre_db(run: dict) -> float | None:
    m = re.search(r"([\d.]+) dB fibre to fibre", run["root"].get("summary", ""))
    if m:
        return float(m.group(1))
    # S-1's figure: the elements' bars, then the fibre-to-fibre total
    spark = run["summary"].get("spark")
    return float(spark[-1]) if spark and (run["summary"].get("chart") or {}).get("kind") == "bars" else None


def hom_scan_apd(run: dict) -> str | None:
    m = re.search(r"scan ([\d.]+ \w+) with the APD", run["root"].get("summary", ""))
    return m.group(1) if m else None


def _status_tags(status: str) -> str:
    """Status chips for a copied row; a row without a readable status is marked calculated."""
    try:
        words = split_tags(status)
    except ValueError:
        words = []
    return tag("+".join(words)) if words else tag("calculated")


def run(items: list[Compared], corner: str, results: Path, meta: RunMeta | None = None) -> Path:
    """The comparison of ``items`` at ``corner``; ``meta`` the job's project (``--project``)."""
    started = time.monotonic()
    meta = meta or RunMeta()
    found, variants = latest_runs(items, corner)
    names = [c.label for c in items]

    now = datetime.now()
    d = run_dir(results, STUDY_N, "compare", corner, now)
    start_progress(d / "results.h5", {"run_id": d.name, "study": STUDY_ID, "corner": corner}, 1, "steps")
    rows, gates_out = [], []
    for i, c in enumerate(items):
        for study in STUDIES:
            r = found.get((i, study))
            for g in (r["gates"] if r else []):
                rows.append({**g, "pack": c.label, "study": _study_name(study), "run_id": r["run_id"]})
                gates_out.append({**g, "pack": c.label, "corner": corner, "run": r["run_id"]})

    used = list(found.values()) + list(variants.values())
    labels = [parse_label(r["root"]["evidence_label"]) for r in used if r["root"].get("evidence_label")]
    label = worst_label(labels) if labels else EvidenceLabel("target", True)
    db = [fibre_to_fibre_db(found[(i, "s1")]) if (i, "s1") in found else None for i in range(len(items))]
    trans = [100 * 10 ** (-v / 10) if v is not None else None for v in db]
    ref = trans[0]
    compare = {
        "packs": names,
        "fibre_to_fibre_db": [round(v, 2) if v is not None else float("nan") for v in db],
        "transmission_pct": [round(t, 1) if t is not None else float("nan") for t in trans],
        "coincidence_gain": [round((t / ref) ** 2, 1) if t and ref else float("nan") for t in trans],
        "hom_scan_apd": [(hom_scan_apd(found[(i, "s3")]) if (i, "s3") in found else None) or "not run" for i in range(len(items))],
    }
    seeds = sorted({_seeds(r["root"]) for (i, s), r in found.items() if s != "s1"})
    tally = [(sum(g["verdict"] == "PASS" for g in gates_out if g["pack"] == n),
              sum(g["verdict"] != "INFO" for g in gates_out if g["pack"] == n)) for n in names]
    summary = (f"{' vs '.join(names)} at {corner}, latest runs, each against its own gates: "
               + "; ".join(f"{n} {tally[i][0]} of {tally[i][1]} pass/fail gates PASS"
                           + (f", {db[i]:.2f} dB fibre to fibre" if db[i] is not None else "") for i, n in enumerate(names)) + ".")

    with open(d / "compare.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["pack", "study", "gate", "predicted", "threshold", "verdict", "run_id"])
        for r in rows:
            w.writerow([r["pack"], r["study"], r["gate"], r["predicted"], r["threshold"], r["verdict"], r["run_id"]])
    na = {(i, s) for i, c in enumerate(items) for s, ok in APPLICABLE.items() if not ok(c.pack)}
    (d / "report.md").write_text(_report(items, corner, found, variants, rows, compare, tally, seeds, label, db, na), encoding="utf-8")
    first = items[0]
    root = {
        "run_id": d.name, "project": meta.project or first.pack.name, "study": STUDY_ID,
        # the run header names one pack version: the first pack's (the job's own); every pack's is beside it.
        # `packs` holds compare's labels, so two packs of one name are told apart here too
        "pack_version": first.project_version, "pack_versions": [c.project_version for c in items],
        "pack_name": first.pack.name, "pack_release": first.pack.version, "packs": names,
        "pack_date": first.pack.date, "pack_dates": [c.pack.date for c in items],
        "adapter": " · ".join(sorted({str(r["root"].get("adapter", "—")) for r in used})) or "—",
        "pdk_version": " · ".join(sorted({str(r["root"].get("pdk_version", "—")) for r in used})) or "—",
        "seeds": 1,                                   # S-8 draws no chip: it reads finished runs
        "source_seeds": seeds or ["—"],
        "git_commit": git_commit(), "evidence_label": str(label), "rung": "none", "corner": corner,
        "source_id": "", "source_version": "", "source_commit": "",
        "calibration_method": "", "calibration_requested": "",
        "source_runs": sorted(r["run_id"] for r in used) or ["—"],
    }
    # each design is judged against its own gates; the comparison has no verdict of its own
    finish_root(root, started, Verdict.NA, summary, progress="1 of 1 steps")
    gate_rows = [{k: v for k, v in g.items() if k != "run"} for g in gates_out]
    have = [i for i, v in enumerate(db) if v is not None]
    figure = chart("bars", [names[i] for i in have], title="Fibre-to-fibre loss of each design (S-1)", x_label="design",
                   y_label="fibre-to-fibre loss", unit="dB", better="lower")
    write_h5(d / "results.h5", root, gate_rows, summary=summary_attrs(summary, label, [round(db[i], 2) for i in have], figure))
    _write_compare(d / "results.h5", compare)
    return d


def _write_compare(path: Path, compare: dict) -> None:
    import h5py
    import numpy as np

    with h5py.File(path, "a") as f:
        c = f.create_group("compare")
        for k, v in compare.items():
            c.attrs[k] = np.array(v, dtype=h5py.string_dtype("utf-8")) if isinstance(v[0], str) else np.array(v, dtype=float)


def _report(items, corner, found, variants, rows, compare, tally, seeds, label, db, na=frozenset()) -> str:
    calc = tag("calculated")
    names = [c.label for c in items]
    out = [
        f"# {STUDY_ID} · {TITLE}, {' / '.join(names)}", "",
        "The latest finished run of every study for each design pack, each scored against its own gates; no new physics.", "",
        "## Question", "",
        ("Same question, several packs: fibre-to-fibre loss, calibration and the rest of each design's gates, on one table, "
        f"each design against its own gates, at the {corner} corner."), "",
        "## Headline", "",
        "| Design | Fibre to fibre (S-1) | Transmission | Coincidence rate vs " + names[0] + " (T²) | HOM scan, APD (S-3) | Pass/fail gates PASS | Status |",
        "|---|---|---|---|---|---|---|",
    ]
    for i, n in enumerate(names):
        f2f = f"{db[i]:.2f} dB" if db[i] is not None else "not run"
        t = f"{compare['transmission_pct'][i]:.1f} %" if db[i] is not None else "—"
        gain = f"{compare['coincidence_gain'][i]:g}×" if db[i] is not None and db[0] is not None else "—"
        out.append(f"| {n} | {f2f} | {t} | {gain} | {compare['hom_scan_apd'][i]} | {tally[i][0]} of {tally[i][1]} | {calc} |")
    out += ["", "## Each design against its own gates", ""]
    if rows:
        out += ["| Design | Study | Gate | Predicted | Own gate | Verdict | Run | Status |", "|---|---|---|---|---|---|---|---|"]
        for r in rows:
            out.append(f"| {r['pack']} | {r['study']} | {r['gate']} | {r['predicted']} | {r['threshold']} | {r['verdict']} | "
                       f"`{r['run_id']}` | {_status_tags(r.get('status', ''))} |")
    else:
        out.append("No run at this corner scored a gate.")
    missing = [f"{n} {_study_name(s)}" for i, n in enumerate(names) for s in STUDIES if (i, s) not in found and (i, s) not in na]
    out += ["", f"Not run at this corner: {', '.join(missing)}." if missing else "Every applicable study ran for every design."]
    if na:
        out.append("Not applicable: " + ", ".join(f"{names[i]} {_study_name(s)}" for i, s in sorted(na))
                   + " (the S-4 CZ gate needs six modes).")
    out += ["", "## Variants", ""]
    if variants:
        out += ["| Variant | Base | Study | Summary | Verdict | Run | Status |", "|---|---|---|---|---|---|---|"]
        for (v, base, s), r in sorted(variants.items()):
            out.append(f"| {v} | {base} | {_study_name(s)} | {r['root'].get('summary', '')} | "
                       f"{r['root'].get('verdict', '—')} | `{r['run_id']}` | {_status_tags(r['root'].get('evidence_label', ''))} |")
    else:
        out.append(f"No variant of {', '.join(names)} has run at this corner.")
    out += ["", "## Runs used", ""]
    if found:
        out += ["| Design | Study | Run | Seeds | Commit | PDK | Status |", "|---|---|---|---|---|---|---|"]
        for (i, s), r in sorted(found.items()):
            rt = r["root"]
            out.append(f"| {names[i]} | {_study_name(s)} | `{r['run_id']}` | {_seeds(rt)} | {rt.get('git_commit', '—')} | "
                       f"{rt.get('adapter', '—')} {rt.get('pdk_version', '')} | {_status_tags(rt.get('evidence_label', ''))} |")
    else:
        out.append("No finished run of these packs at this corner.")
    same = len(seeds) <= 1
    out += ["", ("Every Monte Carlo run used the same seeds (" + (seeds[0] if seeds else "—") + "), so chip i is the same draw in every study."
                 if same else f"The runs used different seeds ({', '.join(seeds)}): compare distributions, not chip by chip."),
            ("Each design is judged on its own gates, read from its own `gates.yaml`; two designs' gates with the same "
            "subject can differ in line and metric, so compare verdicts, not raw numbers across designs **[inference]**."),
            *footer(label)]
    return "\n".join(out)


def labels(items: list[Compared]) -> list[str]:
    """One readable name per pack, all different: the pack's name; when two share it, ``<name> v<README version>``;
    then that and ``(version <n>)``; when even that is shared (two projects of one name at one version, J-12),
    the name and the pack's place on the command line, ``<name> (pack <i>)``."""
    forms = (lambda c: c.pack.name, lambda c: c.version, lambda c: f"{c.version} (version {c.project_version})")
    out = []
    for i, c in enumerate(items):
        out.append(next((form(c) for form in forms if [form(o) for o in items].count(form(c)) == 1),
                        f"{c.pack.name} (pack {i + 1})"))
    # a label of one form can still equal another pack's label of another form: number every one that repeats
    return [lab if out.count(lab) == 1 else f"{lab} (pack {i + 1})" for i, lab in enumerate(out)]


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="studies.s8_compare", description=f"{STUDY_ID} {TITLE}")
    which = parser.add_mutually_exclusive_group(required=True)
    which.add_argument("--pack-dir", type=Path, action="append", default=None,
                       help="a folder that holds the six files of one pack; give it once per pack, two or more")
    which.add_argument("--design", nargs="+", default=None, help="two or more pack names under --designs")
    parser.add_argument("--designs", type=Path, default=None,
                        help="the folder of packs that --design names (default: designs/ beside the code)")
    parser.add_argument("--runs-root", type=Path, action="append", default=None,
                        help="the folder of one pack's runs, as <folder>/s<N>/<run id>/; one per pack, in the order "
                             "of the packs (default: every pack's runs under --results-root)")
    parser.add_argument("--results-root", "--results", dest="results", type=Path, default=None,
                        help="the folder the comparison is written under, as <folder>/s8/<run id>/ "
                             "(default: results/ beside the code)")
    parser.add_argument("--corner", default="nominal", choices=list(CORNERS))
    parser.add_argument("--seeds", default=None, help="ignored: S-8 reads finished runs")
    parser.add_argument("--workers", type=int, default=1, help="ignored: S-8 reads finished runs")
    parser.add_argument("--pdk", default=None, help="ignored: S-8 reads finished runs")
    add_run_id_arg(parser)
    add_run_args(parser, per_pack=True)
    args = parser.parse_args(argv)
    use_run_id(parser, args)
    if args.pack_dir is not None:
        if args.designs is not None:
            parser.error("--designs goes with --design; --pack-dir names each pack folder itself")
        folders = [p.resolve() for p in args.pack_dir]
        for given, folder in zip(args.pack_dir, folders, strict=True):
            if not folder.is_dir():
                parser.error(f"--pack-dir {given}: not a folder")
        args.packs = [(f.parent, f.name) for f in folders]
    else:
        root = args.designs or REPO / "designs"
        args.packs = [(root, n) for n in args.design]
    if len(args.packs) < 2:
        parser.error("S-8 compares two or more packs: name each with --pack-dir (or several names after --design)")
    if args.runs_root is not None and len(args.runs_root) != len(args.packs):
        parser.error(f"give one --runs-root per pack, in the order of the packs, or none: "
                     f"{len(args.packs)} packs, {len(args.runs_root)} runs folders")
    if args.pack_version is not None and len(args.pack_version) != len(args.packs):
        parser.error(f"give one --pack-version per pack, in the order of the packs, or none: "
                     f"{len(args.packs)} packs, {len(args.pack_version)} versions")
    if args.results is None:
        args.results = REPO / "results"
    return args


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        packs = [load_pack(root, name) for root, name in args.packs]
    except PackLoadError as exc:
        return pack_refused(exc)
    runs = args.runs_root or [args.results] * len(packs)
    numbers = args.pack_version or [DEFAULT_PACK_VERSION] * len(packs)
    items = [Compared(p, r, project_version=n) for p, r, n in zip(packs, runs, numbers, strict=True)]
    # a pack is told apart by its runs folder as well: two projects may share a name and a version (J-12)
    seen = [(c.key, Path(c.runs).resolve()) for c in items]
    twice = sorted({c.version + (f" (version {c.project_version})" if args.pack_version else "")
                    for c, k in zip(items, seen, strict=True) if seen.count(k) > 1})
    if twice:
        print(f"{STUDY_ID} compares different packs; named more than once with one runs folder: {', '.join(twice)}",
              file=sys.stderr)
        return EXIT_USAGE
    for c, label in zip(items, labels(items), strict=True):
        c.label = label
    print(run(items, args.corner, args.results, RunMeta(args.project)))
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
