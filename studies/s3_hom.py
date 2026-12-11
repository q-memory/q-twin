"""S-3 HOM and timing.

Every study reads one pack (``--pack-dir <folder>`` or ``--design <name>``) and scores the gates that
the pack's ``gates.yaml`` gives it by ``study:``. Output: ``<results>/s3/<run_id>/`` with
``results.h5``, ``results.csv``, ``run.log``, ``report.md`` and ``fig_hom.svg``.

Per seed: the same virtual chip and calibration as S-2 (``studies._chip``). The calibrated model then
programs one MZI (modes 0 and 1, first column) as a 50:50 splitter and every other MZI to pass light
straight through. Two photons of one pair enter inputs 0 and 1; the study scans their relative delay
and reads coincidences between outputs 0 and 1: P = I·P_identical + (1 − I)·P_distinguishable,
I(ΔL) = I0·exp(−(ΔL / L_c)²).

Then, once per run: counts and accidentals for the APD and the SNSPD of the pack's bench, the
visibility a bench reads raw, the counts per point for ±0.5 % on V and the scan time, and the path
mismatch at which the gate is lost. A published two-photon interference result (Ahn et al.,
arXiv:2605.07281) is checked for consistency; the paper states no error bars.
"""

from __future__ import annotations

import os

for _v in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_v, "1")

import csv
import math
import sys
import time
from datetime import datetime
from functools import partial
from pathlib import Path

import numpy as np

from qmemory_sim import calibration, mesh, photons
from qmemory_sim.detectors import ClickDetector, accidental_rate
from qmemory_sim.labels import EvidenceLabel, Verdict, worst_label
from qmemory_sim.packs import load_pack
from qmemory_sim.sources import PairSource

from ._chip import (
    bench_values,
    calibrate_chip,
    calibration_note,
    calibration_row,
    chip_params,
    chip_transmission_db,
    detector,
    parse_seeds,
    run_chips,
    seed_range,
)
from ._run import (
    Inputs,
    RunMeta,
    asked_gates,
    chart,
    describe,
    finish_root,
    footer,
    gate_numbers,
    leaf_tag,
    number,
    open_adapter,
    parse_study_args,
    root_attrs,
    run_corners,
    run_dir,
    status_label,
    study_parser,
    summary_attrs,
    tag,
    worst_verdict,
    write_h5,
    yield_verdict,
)

STUDY_N = 3
STUDY_ID = "S-3"
TITLE = "HOM and timing"
DELAY_GRID = np.linspace(-3, 3, 121)       # ΔL in units of L_c
SCAN_POINTS = 41                           # delay points a bench scan takes
SIGMA_V = 0.005                            # wanted standard error on V per scan **[inference]**
BS = np.array([[1, 1j], [1j, 1]]) / np.sqrt(2)


def target_unitary(modes: int) -> np.ndarray:
    """50:50 on modes 0 and 1, straight through elsewhere."""
    u = np.eye(modes, dtype=complex)
    u[:2, :2] = BS
    return u


# --------------------------------------------------------------------------- one chip


def chip_run(seed: int, p: dict) -> dict:
    chip = calibrate_chip(seed, p)
    power = chip.program(target_unitary(chip.modes))
    t = chip.transfer(power[None])[0]
    # Lossless transfer matrix: port coupling scales both coincidence terms alike, so it leaves V and the
    # split unchanged; photon loss enters once, through the chip loss in the rates.
    i0 = p["indist"]
    v = photons.hom_visibility(t, (0, 1), (0, 1), i0)
    c_far = photons.two_photon_probability(t, (0, 1), (0, 1), 0.0)
    curve = [photons.two_photon_probability(t, (0, 1), (0, 1), float(photons.overlap(x, 1.0, i0))) / c_far for x in DELAY_GRID]
    split = abs(t[0, 0]) ** 2 / (abs(t[0, 0]) ** 2 + abs(t[1, 0]) ** 2)
    stay = float((abs(t[:2, :2]) ** 2).sum() / (abs(t[:, :2]) ** 2).sum())   # light from inputs 0, 1 that leaves at outputs 0, 1
    return {
        "seed": seed,
        "fit_rms_rel": float(chip.report.rms_rel),
        "visibility": float(v),
        "split_reflect": float(split),
        "kept_in_modes_01": float(stay),
        "c_far_rel": float(c_far),
        "curve": curve,
    }


# --------------------------------------------------------------------------- run


def run(design: str, corner: str, designs: Path, results: Path, pdk: str | None = None,
        seeds: str = "1000:50", workers: int = 4, meta: RunMeta | None = None) -> Path:
    """One S-3 run of pack ``design`` under ``designs``; ``pdk`` as ``--pdk``."""
    started = time.monotonic()
    pack = load_pack(designs, design)
    adapter = open_adapter(pdk, pack)
    inp = Inputs(pack, corner, adapter)
    base, count = seed_range(seeds)
    bench = bench_values()
    choice = calibration.choose(pack.calibration_method)
    params = chip_params(pack, inp, bench, 1, True, choice)
    src = PairSource(number(inp.value("source", "pair_rate_hz", "bench")),
                     number(inp.value("source", "indist_zero_delay", "bench")),
                     number(inp.value("source", "coherence_length_mm", "bench")) * 1e-3)
    loss_db, loss_src = chip_transmission_db(inp)
    dets = [detector(inp, "apd"), detector(inp, "snspd")]
    params["indist"] = src.indist

    now = datetime.now()
    d = run_dir(results, STUDY_N, pack.name, corner, now)
    labels = [inp.worst()] + [status_label(v[1]) for v in bench.values()] + [EvidenceLabel("target", True)]
    label = worst_label(labels)
    root = root_attrs(pack, adapter, corner, label, f"{base}:{count}", started, now, calibration=choice,
                      study=STUDY_ID, run_id=d.name, meta=meta)
    with open(d / "run.log", "w", encoding="utf-8") as log:
        log.write(f"{now:%Y-%m-%d %H:%M:%S} {STUDY_ID} {pack.name} v{pack.version} corner {corner} PDK {adapter.name} {adapter.version}\n")
        log.write(f"seeds {base}–{base + count - 1}; I0 {src.indist:g}, L_c {src.coherence_length_m * 1e3:g} mm, pairs {src.pair_rate_hz:g}/s, "
                  f"chip {loss_db:.2f} dB; calibration {choice.name}"
                  + (f" (the pack names {choice.requested})" if choice.fallback else "") + "\n")
        log.flush()

        def line(r):
            log.write(f"seed {r['seed']}: V {r['visibility']:.4%}, split {r['split_reflect']:.4f}\n")
            log.flush()

        rows = run_chips(d, root, partial(chip_run, p=params), [base + i for i in range(count)], workers, "seeds",
                         log=line, log_error=log.write)
    rows.sort(key=lambda r: r["seed"])
    return _finish(d, pack, adapter, inp, corner, root, rows, params, choice, label, started, src, loss_db, loss_src, dets)


def anchor_ahn(indist_fibre_ahn: float = 0.975, er_db: float = 20.0) -> dict:
    """A consistency check against a published chip result (Ahn et al., arXiv:2605.07281).

    From their fibre-splitter value (their definition, accidental-corrected) take I0; build an MZI
    whose two equal MMIs give the stated ~20 dB extinction; tune it to 50:50 and predict the chip
    visibility in their definition. The paper reports ~98.5 % for the chip and states no error bars.
    """
    i0 = photons.indist_from_ahn(indist_fibre_ahn)
    k = (1 - 10 ** (-er_db / 20)) / 2                 # bar extinction 1 / (1 − 2κ)² for two equal couplers
    thetas = np.linspace(0, 2 * np.pi, 20001)[::50]
    split = np.array([abs(mesh.transfer(2, [(0, 1)], np.array([[k, k]]), np.array([[th, 0.0]]))[0][0, 0]) ** 2 for th in thetas])
    th = thetas[np.argmin(abs(split - 0.5))]
    t = mesh.transfer(2, [(0, 1)], np.array([[k, k]]), np.array([[th, 0.0]]))[0]
    c_min = photons.two_photon_probability(t, (0, 1), (0, 1), i0)
    c_max = photons.two_photon_probability(t, (0, 1), (0, 1), 0.0)
    return {"i0": i0, "kappa": k, "v_chip_ahn_def": photons.visibility_ahn(c_min, c_max),
            "v_chip_dip": photons.visibility_from_ratio(c_min, c_max), "reported_chip": 0.985, "reported_fibre": indist_fibre_ahn}


def _rates(src: PairSource, det: ClickDetector, loss_db: float, v: float, c_far_rel: float) -> dict:
    eta = 10 ** (-loss_db / 10)
    s = det.singles_hz(src.singles_hz(eta))
    c_far = src.pair_rate_hz * (eta * det.efficiency) ** 2 * c_far_rel
    acc = accidental_rate(s, s, det.window_s)
    c_dip = c_far * (1 - v)
    v_raw = 1 - (c_dip + acc) / (c_far + acc)
    n_off = photons.counts_for_precision(v_raw, SIGMA_V)
    return {"singles_hz": s, "coinc_hz": c_far, "acc_hz": acc, "v_raw": v_raw, "counts_per_point": n_off,
            "scan_s": SCAN_POINTS * n_off / (c_far + acc)}


def _finish(d, pack, adapter, inp, corner, root, rows, params, choice, label, started, src, loss_db, loss_src, dets) -> Path:
    n = len(rows)
    vis = np.array([r["visibility"] for r in rows])
    split = np.array([r["split_reflect"] for r in rows])
    curves = np.array([r["curve"] for r in rows])
    c_far_rel = float(np.median([r["c_far_rel"] for r in rows]))
    rates = {det.name: _rates(src, det, loss_db, float(np.median(vis)), c_far_rel) for det in dets}
    # raw visibility per chip with the first (baseline) detector
    base = dets[0]
    v_raw_chips = np.array([_rates(src, base, loss_db, v, r["c_far_rel"])["v_raw"] for v, r in zip(vis, rows)])

    gates, verdicts, unscored, tol = [], [], [], {}
    for g, q in asked_gates(pack.gates, STUDY_ID):
        nums = gate_numbers(g.threshold)
        if q is None or not nums:
            unscored.append((g, "S-3 computes no quantity this gate names" if q is None else "its threshold holds no number"))
            continue
        thr = nums[0] / 100
        ok = v_raw_chips > thr
        ratio = float(np.median(vis)) / thr
        tol[g.id] = src.coherence_length_m * math.sqrt(math.log(ratio)) if ratio > 1 else 0.0
        pred = (f"yield {ok.mean():.0%}; raw V {np.median(v_raw_chips):.2%} median with the {base.name} "
                f"(intrinsic {np.median(vis):.2%}, worst chip {v_raw_chips.min():.2%}); lost beyond ΔL {tol[g.id] * 1e3:.2f} mm")
        v = yield_verdict(float(ok.mean()))
        gates.append({"gate": g.id, "pack": pack.name, "corner": corner, "predicted": pred, "threshold": g.threshold,
                      "verdict": v.value, "status": "literature+calculated+inference"})
        verdicts.append(v)
    overall = worst_verdict(verdicts) if verdicts else Verdict.NA
    anchor = anchor_ahn()

    with open(d / "results.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=[k for k in rows[0] if k != "curve"] + ["v_raw_" + base.name.lower()])
        w.writeheader()
        for r, vr in zip(rows, v_raw_chips):
            w.writerow({**{k: v for k, v in r.items() if k != "curve"}, "v_raw_" + base.name.lower(): vr})
    _figure(d, pack, corner, curves, src, gates)

    g0 = gates[0] if gates else None
    summary = (f"{pack.name}: " + ("; ".join(f"{g['gate']} {g['verdict']}" for g in gates) or "no HOM gate")
               + f". HOM V {np.median(v_raw_chips):.2%} raw ({base.name}), scan {rates[base.name]['scan_s'] / 60:.1f} min with the "
               f"{base.name}, {rates[dets[1].name]['scan_s']:.0f} s with the {dets[1].name}; "
               + ("ideal calibration." if choice.name == calibration.IDEAL else f"calibration {choice.name}."))
    (d / "report.md").write_text(_report(pack, adapter, inp, corner, n, vis, split, v_raw_chips, rates, params, choice,
                                         gates, unscored, label, src, loss_db, loss_src, dets, tol, anchor), encoding="utf-8")
    finish_root(root, started, overall, summary, progress=f"{n} of {n} seeds", indist_zero_delay=src.indist,
                anchor_ahn_chip_pred=anchor["v_chip_ahn_def"])
    dip = 1 - gate_numbers(g0["threshold"])[0] / 100 if g0 else None
    figure = chart("line", [round(float(x), 4) for x in DELAY_GRID[::4] * src.coherence_length_m * 1e3],
                   title="HOM dip through one MZI, median chip", x_label="path mismatch ΔL (mm)",
                   y_label="coincidences / far from the dip", unit="", threshold=dip,
                   threshold_label=f"{g0['gate']}: dip below {dip:.2f}" if g0 else "", better="lower")
    write_h5(d / "results.h5", root, gates,
             summary=summary_attrs(summary, label, [round(float(x), 5) for x in np.median(curves, axis=0)[::4]], figure))
    return d


def _figure(d, pack, corner, curves, src, gates):
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    from theme.report_style import RC_PARAMS, SERIES

    plt.rcParams.update(RC_PARAMS)
    fig, ax = plt.subplots(figsize=(6.4, 3.4))
    x = DELAY_GRID * src.coherence_length_m * 1e3
    ax.plot(x, np.median(curves, axis=0), color=SERIES[0], label="median chip")
    ax.fill_between(x, curves.min(axis=0), curves.max(axis=0), color=SERIES[0], alpha=0.15, linewidth=0, label="all chips")
    g = gates[0] if gates else None
    if g:
        thr = gate_numbers(g["threshold"])[0] / 100
        ax.axhline(1 - thr, color="#15202b", linestyle="--", linewidth=1)
        ax.text(x[0], 1 - thr + 0.02, f" {g['gate']}: dip below {1 - thr:.2f}", fontsize=8)
    ax.set_xlabel("path mismatch ΔL, mm")
    ax.set_ylabel("coincidences / far from the dip")
    ax.set_ylim(0, 1.1)
    ax.legend(fontsize=8, loc="lower right")
    ax.set_title(f"{pack.name}, {corner}: HOM dip through one MZI, {len(curves)} virtual chips", fontsize=10, loc="left")
    fig.tight_layout()
    fig.savefig(d / "fig_hom.svg")
    plt.close(fig)


def _report(pack, adapter, inp, corner, n, vis, split, v_raw_chips, rates, params, choice, gates, unscored, label, src, loss_db,
            loss_src, dets, tol, anchor) -> str:
    t, calc, lit, inf = tag("target"), tag("calculated"), tag("literature"), tag("inference")
    out = [
        f"# {STUDY_ID} · {TITLE}, {pack.name}",
        "",
        (f'Two-photon interference through one MZI of the calibrated {params["modes"]}-path chip: visibility, counts and scan time '
        f'with APD and SNSPD, and the path mismatch the gate allows, for pack {pack.name} at the {corner} corner.'),
        "",
        "## Question",
        "",
        ("With the chip calibrated as in S-2 and one MZI set to 50:50, what HOM visibility does the bench read, how long does a scan take, "
        "and how much path mismatch does the gate tolerate?"),
        "",
        ("Gates scored: " + ", ".join(f"**{g['gate']}**" for g in gates) if gates else "No gate scored")
        + ", from the pack's `gates.yaml` (the gates whose `study` lists S-3).",
    ]
    if unscored:
        out += ["", "Given to S-3 and not scored here:", ""]
        out += [f"- **{g.id}** ({g.name or g.metric or g.threshold}): {why}." for g, why in unscored]
    if pack.warnings:
        out += ["", "The pack loaded with these warnings:", ""]
        out += [f"- `{w.file}` `{w.key}`: {w.message}" for w in pack.warnings]
    out += [
        "",
        calibration_note(choice),
        "",
        "## Inputs",
        "",
        "| Parameter | Value | Status | Source |",
        "|---|---|---|---|",
        f"| Design pack | {pack.name} v{pack.version} | {t} | the pack's README.md |",
        f"| PDK for this run | {adapter.name}, {adapter.version} | {lit} | --pdk, else QTWIN_PDK, else the pack's run_pdk, else its adapter |",
        calibration_row(choice),
        f"| Chip loss per photon, fibre to fibre | {loss_db:.2f} dB ({loss_src}) | {t} | as S-1 |",
    ]
    seen = set()
    for leaf, v in inp.used:
        if (leaf.section, leaf.key) in seen:
            continue
        seen.add((leaf.section, leaf.key))
        via = f" (from {leaf.extra['inherited_from']} bench)" if leaf.extra.get("inherited_from") else ""
        out.append(f"| {leaf.title}{via} | {describe(leaf, v, corner)} | {leaf_tag(leaf)} | {leaf.source} |")
    out += [
        f"| Wanted precision on V | ± {SIGMA_V:.1%} per scan of {SCAN_POINTS} delay points | {t} + {inf} | our choice |",
        "",
        "## Method",
        "",
        ('This study calibrates many virtual chips as the calibration study does, sets each one to split '
         'two photons evenly, and works out the two-photon interference your bench would see with your '
         'source, chip loss and detectors. It passes when at least 90 % of the chips meet your visibility '
         'gate, is at risk from 50 %, and fails below that.'),
        "",
        "### Step by step",
        "",
        (f"1. For each of {n} seeds, draw and calibrate the chip as S-2 does. Program the target \"50:50 on modes 0 and 1, straight through "
        "elsewhere\" with the calibrated model."),
        ("2. Apply the powers to the chip as it is and take its transfer matrix. Port coupling scales every coincidence term alike, so it does "
        "not change V; photon loss enters once, through the chip loss in the rates."),
        ("3. Two photons of one pair enter inputs 0 and 1. Coincidences between outputs 0 and 1: P = I·|perm|² + (1 − I)·(|T₀₀T₁₁|² + |T₀₁T₁₀|²), "
        "I(ΔL) = I0·exp(−(ΔL/L_c)²) (the shape factor c₁ = 1 **[inference]**). Visibility V = 1 − C(0)/C(far)."),
        (f"4. Counts: each photon reaches the chip output with 10^(−{loss_db:.2f}/10); singles add dark counts; accidentals S₁S₂τ_w. "
        "Raw visibility includes the accidentals, as the bench reads it before any correction."),
        (f"5. The gate is judged on the raw visibility with the baseline detector ({dets[0].name}) per chip; verdict on the yield: "
        "PASS at ≥ 90 %, AT RISK from 50 %, FAIL below **[inference]**."),
        "",
        "## Result",
        "",
        "![Figure 1](fig_hom.svg)",
        "",
        "| Per chip | Median | Worst chip | Status |",
        "|---|---|---|---|",
        f"| Intrinsic visibility (chip + source, no accidentals) | {np.median(vis):.3%} | {vis.min():.3%} | {calc} + {inf} |",
        f"| Raw visibility, {dets[0].name} | {np.median(v_raw_chips):.3%} | {v_raw_chips.min():.3%} | {calc} + {inf} |",
        f"| Splitting achieved (reflected fraction) | {np.median(split):.4f} | {split[np.argmax(abs(split - 0.5))]:.4f} | {calc} |",
        "",
        "| Detector | Singles per detector | True coincidences (far) | Accidentals | Raw V | Counts per point for ± 0.5 % | Scan time | Status |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for det in dets:
        r = rates[det.name]
        out.append(f"| {det.name} | {r['singles_hz']:.3g} /s | {r['coinc_hz']:.3g} /s | {r['acc_hz']:.2g} /s | {r['v_raw']:.3%} | "
                   f"{r['counts_per_point']:.0f} | {r['scan_s'] / 60:.1f} min | {calc} + {inf} |")
    if gates:
        out += ["", "| Gate | Predicted | Threshold | Verdict | Status |", "|---|---|---|---|---|"]
        out += [f"| {g['gate']} | {g['predicted']} | {g['threshold']} | {g['verdict']} | {tag(g['status'])} |"
                for g in gates]
    rule = inp.find("chip", "path_rule_um")
    rule_um = number(rule.value) if rule else pack.design.get("path_rule_um")
    for gid, dl in tol.items():
        line = (f"Path mismatch tolerance for {gid}: the dip stays deep enough for ΔL up to {dl * 1e3:.2f} mm "
                f"(L_c {src.coherence_length_m * 1e3:g} mm).")
        if rule_um:
            pr = float(rule_um) * 1e-6
            cols = len(params["columns"])
            line += (f" The pack's path rule is {pr * 1e6:g} µm per column; {cols} columns in the worst case add to {pr * cols * 1e3:.2f} mm, "
                     f"a margin of {dl / (pr * cols):.1f}×.")
        out += ["", line]
    out += [
        "",
        ("Where the calibrated MZI reaches 50:50, the intrinsic visibility sits at the source value I0 and the chip adds almost nothing: "
        "the source, not the chip, then limits the visibility gate."),
        "",
        "## Literature anchor",
        "",
        "| Quantity | Value | Status |",
        "|---|---|---|",
        f"| I0 from the fibre-splitter reference, 97.5 % in their definition (C_max − C_min)/(C_max + C_min) | {anchor['i0']:.4f} | {lit} + {inf} |",
        f"| MZI with two equal MMIs at the stated ~20 dB extinction | κ = {anchor['kappa']:.3f} each | {calc} |",
        f"| Predicted chip visibility, their definition | {anchor['v_chip_ahn_def']:.2%} | {calc} |",
        f"| Reported chip visibility | ~{anchor['reported_chip']:.1%}, no error bar | {lit} |",
        "",
        (f"The model puts the tuned chip at the fibre value ({anchor['v_chip_ahn_def']:.1%}); the paper (Ahn et al., arXiv:2605.07281) reports "
        "~98.5 %. A 20 dB MZI can be tuned exactly to 50:50, so the chip cannot beat a good fibre splitter in this model; the one-point gap is "
        "inside what an unstated error bar and a slightly unbalanced fibre splitter could give. **Consistent, not reproduced**: the paper "
        "gives neither error bars nor source bandwidth."),
        *footer(label),
    ]
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    parser = study_parser(STUDY_ID, TITLE, seeds="1000:50")
    args = parse_study_args(parser, argv)
    parse_seeds(parser, args)
    meta = RunMeta.of(args)
    return run_corners(args, lambda c: run(args.pack_name, c, args.pack_root, args.results, args.pdk, args.seeds, args.workers, meta=meta),
                       STUDY_ID)


if __name__ == "__main__":
    sys.exit(main())
