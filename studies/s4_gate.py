"""S-4 Two-photon gate.

Every study reads one pack (``--pack-dir <folder>`` or ``--design <name>``) and scores the gates that
the pack's ``gates.yaml`` gives it by ``study:``. Output: ``<results>/s4/<run_id>/`` with
``results.h5``, ``results.csv``, ``run.log``, ``report.md`` and ``fig_gate.svg``.

The gate is the standard post-selected linear-optics CZ (Ralph et al. 2002, O'Brien et al. 2003): two
dual-rail qubits and two vacuum ancilla modes on 6 modes, three couplers of reflectivity 1/3, success
1/9 when one photon is found in each qubit. A CZ only changes a phase, so its truth table in the
computational basis is the identity whatever the phase; S-4 therefore measures the gate as a CNOT (a
50:50 splitter on the target before and after the CZ), where the truth table depends on the
two-photon interference.

Per seed: the S-2 chip and calibration (``studies._chip``); the calibrated model programs the CNOT
unitary (on a chip of more than 6 modes, the 6-mode gate on modes 0 to 5 and the identity on the rest); the true chip's transfer matrix gives, for each of the four inputs, the probabilities of the
four post-selected outputs with partial distinguishability I0. Truth-table fidelity is the mean
probability of the right output; success is the post-selected fraction. Accidentals from the click
detectors mix in uniformly.
"""

from __future__ import annotations

import os

for _v in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_v, "1")

import csv
import sys
import time
from datetime import datetime
from functools import partial
from pathlib import Path

import numpy as np

from qmemory_sim import calibration, photons
from qmemory_sim.detectors import accidental_rate
from qmemory_sim.labels import EvidenceLabel, Verdict, worst_label
from qmemory_sim.packs import load_pack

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
    MissingInput,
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

STUDY_N = 4
STUDY_ID = "S-4"
TITLE = "Two-photon gate"
#: Mode roles on the 6-mode mesh: vacuum ancilla, control |0>, |1>, target |0>, |1>, vacuum ancilla.
A, C0, C1, T0, T1, B = range(6)
#: The modes the gate acts on; on a larger chip the other modes are programmed to the identity.
GATE_MODES = range(6)
INPUTS = [(c, t) for c in (C0, C1) for t in (T0, T1)]          # |00>, |01>, |10>, |11>
CNOT_TRUTH = [0, 1, 3, 2]                                      # right output index for each input
INDIST_SWEEP = (0.80, 0.90, 0.95, 0.987, 1.0)


def _embed(m2: np.ndarray, i: int, j: int) -> np.ndarray:
    u = np.eye(6, dtype=complex)
    u[np.ix_([i, j], [i, j])] = m2
    return u


def cz_unitary() -> np.ndarray:
    """Post-selected CZ: 1/3 couplers on (c1, t1), (c0, a), (t0, b); a phase on t1 makes the sign land on |11>."""
    r = 1 / 3
    b = np.array([[np.sqrt(r), np.sqrt(1 - r)], [np.sqrt(1 - r), -np.sqrt(r)]])
    u = _embed(b, C1, T1) @ _embed(b, C0, A) @ _embed(b, T0, B)
    return np.diag([1, 1, 1, 1, -1, 1]).astype(complex) @ u


def cnot_unitary(modes: int = 6) -> np.ndarray:
    """The CNOT on ``GATE_MODES``, embedded in the identity on the other modes of a ``modes``-mode chip."""
    if modes < len(GATE_MODES):
        raise ValueError(f"{modes} modes: the post-selected CZ needs 6 modes")
    h = _embed(np.array([[1, 1], [1, -1]]) / np.sqrt(2), T0, T1)
    u = np.eye(modes, dtype=complex)
    g = list(GATE_MODES)
    u[np.ix_(g, g)] = h @ cz_unitary() @ h
    return u


def gate_modes_text(modes: int) -> str:
    """Which modes the gate uses on a ``modes``-mode chip, for the log and the report."""
    g = list(GATE_MODES)
    text = f"modes {g[0]}–{g[-1]} of {modes}"
    if modes > len(g):
        rest = f"mode {g[-1] + 1}" if modes == len(g) + 1 else f"modes {g[-1] + 1}–{modes - 1}"
        text += f"; identity on {rest}"
    return text


def truth_table(u: np.ndarray, indist: float) -> tuple[np.ndarray, np.ndarray]:
    """Post-selected output probabilities (4 × 4, rows = inputs) and the success per input."""
    tt = np.zeros((4, 4))
    succ = np.zeros(4)
    for a, (c, t) in enumerate(INPUTS):
        p = np.array([photons.two_photon_probability(u, (c, t), (oc, ot), indist) for (oc, ot) in INPUTS])
        succ[a] = p.sum()
        tt[a] = p / p.sum()
    return tt, succ


def fidelity(tt: np.ndarray) -> float:
    return float(np.mean([tt[a, CNOT_TRUTH[a]] for a in range(4)]))


# --------------------------------------------------------------------------- one chip


def chip_run(seed: int, p: dict) -> dict:
    chip = calibrate_chip(seed, p)
    power = chip.program(cnot_unitary(chip.modes))
    u = chip.transfer(power[None])[0]
    tt, succ = truth_table(u, p["indist"])
    sweep = {f"fid_I{i:g}": fidelity(truth_table(u, i)[0]) for i in INDIST_SWEEP}
    ideal_tt, _ = truth_table(u, 1.0)
    return {
        "seed": seed,
        "fit_rms_rel": float(chip.report.rms_rel),
        "fidelity": fidelity(tt),
        "fidelity_perfect_photons": fidelity(ideal_tt),
        "success": float(succ.mean()),
        "success_min": float(succ.min()),
        **sweep,
        "tt": tt.tolist(),
    }


# --------------------------------------------------------------------------- run


def run(design: str, corner: str, designs: Path, results: Path, pdk: str | None = None,
        seeds: str = "1000:50", workers: int = 4, meta: RunMeta | None = None) -> Path:
    """One S-4 run of pack ``design`` under ``designs``; ``pdk`` as ``--pdk``."""
    started = time.monotonic()
    pack = load_pack(designs, design)
    adapter = open_adapter(pdk, pack)
    inp = Inputs(pack, corner, adapter)
    if int(pack.design["modes"]) < 6:
        raise MissingInput(f"{pack.name} has {pack.design['modes']} modes; the post-selected CZ needs 6 modes")
    base, count = seed_range(seeds)
    bench = bench_values()
    choice = calibration.choose(pack.calibration_method)
    params = chip_params(pack, inp, bench, 1, True, choice)
    pair_rate = number(inp.value("source", "pair_rate_hz", "bench"))
    params["indist"] = number(inp.value("source", "indist_zero_delay", "bench"))
    loss_db, loss_src = chip_transmission_db(inp)
    dets = [detector(inp, "apd"), detector(inp, "snspd")]

    now = datetime.now()
    d = run_dir(results, STUDY_N, pack.name, corner, now)
    label = worst_label([inp.worst()] + [status_label(v[1]) for v in bench.values()] + [EvidenceLabel("target", True)])
    root = root_attrs(pack, adapter, corner, label, f"{base}:{count}", started, now, calibration=choice,
                      study=STUDY_ID, run_id=d.name, meta=meta)
    with open(d / "run.log", "w", encoding="utf-8") as log:
        log.write(f"{now:%Y-%m-%d %H:%M:%S} {STUDY_ID} {pack.name} v{pack.version} corner {corner} PDK {adapter.name} {adapter.version}\n")
        log.write(f"seeds {base}–{base + count - 1}; CNOT form of the 1/9 post-selected CZ on {gate_modes_text(params['modes'])}; I0 {params['indist']:g}; chip {loss_db:.2f} dB; "
                  f"calibration {choice.name}" + (f" (the pack names {choice.requested})" if choice.fallback else "") + "\n")
        log.flush()

        def line(r):
            log.write(f"seed {r['seed']}: truth-table fidelity {r['fidelity']:.4%}, success {r['success']:.4f}\n")
            log.flush()

        rows = run_chips(d, root, partial(chip_run, p=params), [base + i for i in range(count)], workers, "seeds",
                         log=line, log_error=log.write)
    rows.sort(key=lambda r: r["seed"])
    return _finish(d, pack, adapter, inp, corner, root, rows, params, choice, label, started, pair_rate, loss_db, loss_src, dets)


def _rates(pair_rate: float, det, loss_db: float, success: float) -> dict:
    """Post-selected events per second and the accidental mix-in for one detector type (4 detectors, one per qubit mode)."""
    eta = 10 ** (-loss_db / 10) * det.efficiency
    true_hz = pair_rate * eta**2 * success
    singles = pair_rate * eta / 2 + det.dark_hz          # each photon reaches one of two detectors of its qubit
    acc_hz = 4 * accidental_rate(singles, singles, det.window_s)   # 4 post-selected detector pairs
    return {"events_hz": true_hz, "acc_hz": acc_hz, "acc_frac": acc_hz / (true_hz + acc_hz)}


def _finish(d, pack, adapter, inp, corner, root, rows, params, choice, label, started, pair_rate, loss_db, loss_src, dets) -> Path:
    n = len(rows)
    fid = np.array([r["fidelity"] for r in rows])
    succ = np.array([r["success"] for r in rows])
    tt = np.median(np.array([r["tt"] for r in rows]), axis=0)
    rates = {det.name: _rates(pair_rate, det, loss_db, float(np.median(succ))) for det in dets}
    base = dets[0]
    acc = rates[base.name]["acc_frac"]
    fid_meas = fid * (1 - acc) + acc * 0.25           # accidentals land on the four outputs alike

    gates, verdicts, unscored = [], [], []
    for g, q in asked_gates(pack.gates, STUDY_ID):
        nums = gate_numbers(g.threshold)
        if q is None or not nums:
            unscored.append((g, "S-4 computes no quantity this gate names" if q is None else "its threshold holds no number"))
            continue
        thr = nums[0] / 100
        ok = fid_meas > thr
        pred = (f"yield {ok.mean():.0%}; truth-table fidelity {np.median(fid_meas):.2%} median as the {base.name} bench reads it "
                f"(chip + source {np.median(fid):.2%}, worst chip {fid_meas.min():.2%}); success {np.median(succ):.4f} (ideal 1/9)")
        v = yield_verdict(float(ok.mean()))
        gates.append({"gate": g.id, "pack": pack.name, "corner": corner, "predicted": pred, "threshold": g.threshold,
                      "verdict": v.value, "status": "literature+calculated+inference"})
        verdicts.append(v)
    overall = worst_verdict(verdicts) if verdicts else Verdict.NA

    with open(d / "results.csv", "w", newline="", encoding="utf-8") as fh:
        keys = [k for k in rows[0] if k != "tt"]
        w = csv.DictWriter(fh, fieldnames=keys + ["fidelity_" + base.name.lower()])
        w.writeheader()
        for r, fm in zip(rows, fid_meas):
            w.writerow({**{k: r[k] for k in keys}, "fidelity_" + base.name.lower(): fm})
    _figure(d, pack, corner, tt, rows)
    summary = (f"{pack.name}: " + ("; ".join(f"{g['gate']} {g['verdict']}" for g in gates) or "no gate for S-4")
               + f". CNOT truth-table fidelity {np.median(fid_meas):.1%} ({base.name}), success {np.median(succ):.3f}; "
               f"{rates[base.name]['events_hz'] * 3600:.0f} events/h with the {base.name}; "
               + ("ideal calibration." if choice.name == calibration.IDEAL else f"calibration {choice.name}."))
    (d / "report.md").write_text(_report(pack, adapter, inp, corner, n, rows, fid, fid_meas, succ, rates, params, choice,
                                         gates, unscored, label, loss_db, loss_src, dets), encoding="utf-8")
    finish_root(root, started, overall, summary, progress=f"{n} of {n} seeds")
    line = gate_numbers(gates[0]["threshold"])[0] if gates else None
    figure = chart("bars", [f"I {i:g}" for i in INDIST_SWEEP], title="Truth-table fidelity against photon indistinguishability",
                   x_label="indistinguishability I", y_label="truth-table fidelity, chip + source", unit="%", threshold=line,
                   threshold_label=f"{gates[0]['gate']} {line:g} %" if gates else "", better="higher", y_max=100)
    spark = [round(float(np.median([r[f'fid_I{i:g}'] for r in rows])) * 100, 2) for i in INDIST_SWEEP]
    write_h5(d / "results.h5", root, gates, summary=summary_attrs(summary, label, spark, figure))
    return d


def _figure(d, pack, corner, tt, rows):
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    from theme.report_style import RC_PARAMS, SERIES

    plt.rcParams.update(RC_PARAMS)
    fig, (ax, bx) = plt.subplots(1, 2, figsize=(9.0, 3.4), gridspec_kw={"width_ratios": [1, 1.2]})
    labels = ["00", "01", "10", "11"]
    im = ax.imshow(tt, vmin=0, vmax=1, cmap="Blues")
    for i in range(4):
        for j in range(4):
            ax.text(j, i, f"{tt[i, j]:.3f}", ha="center", va="center", fontsize=8, color="#ffffff" if tt[i, j] > 0.5 else "#15202b")
    ax.set_xticks(range(4), labels)
    ax.set_yticks(range(4), labels)
    ax.set_xlabel("output (control, target)")
    ax.set_ylabel("input")
    ax.grid(False)
    ax.set_title("CNOT truth table, median chip", fontsize=10, loc="left")
    fig.colorbar(im, ax=ax, fraction=0.046)
    xs = np.array(INDIST_SWEEP)
    med = np.array([np.median([r[f"fid_I{i:g}"] for r in rows]) for i in INDIST_SWEEP])
    bx.plot(xs, med * 100, "o-", color=SERIES[0])
    bx.set_xlabel("photon indistinguishability I")
    bx.set_ylabel("truth-table fidelity, %")
    bx.set_title(f"{pack.name}, {corner}", fontsize=10, loc="left")
    fig.tight_layout()
    fig.savefig(d / "fig_gate.svg")
    plt.close(fig)


def _report(pack, adapter, inp, corner, n, rows, fid, fid_meas, succ, rates, params, choice, gates, unscored, label, loss_db,
            loss_src, dets) -> str:
    t, calc, lit, inf = tag("target"), tag("calculated"), tag("literature"), tag("inference")
    out = [
        f"# {STUDY_ID} · {TITLE}, {pack.name}",
        "",
        (f'Post-selected linear-optics CZ, measured as a CNOT, on the calibrated {params["modes"]}-path chip: truth-table fidelity, '
        f'success and event rate, for pack {pack.name} at the {corner} corner.'),
        "",
        "## Question",
        "",
        "With the chip calibrated as in S-2, what truth-table fidelity and success does the post-selected two-photon gate reach, and what limits it?",
        "",
        ("Gates scored: " + ", ".join(f"**{g['gate']}**" for g in gates) if gates else "No gate scored")
        + ", from the pack's `gates.yaml` (the gates whose `study` lists S-4).",
    ]
    if unscored:
        out += ["", "Given to S-4 and not scored here:", ""]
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
        f"| Gate | post-selected CZ, three 1/3 couplers, success 1/9; measured as a CNOT | {calc} | Ralph et al. 2002, O'Brien et al. 2003 |",
        (f"| Mode roles | 0 ancilla · 1–2 control · 3–4 target · 5 ancilla ({gate_modes_text(params['modes'])}) | {t} + {inf} | "
         "our choice; the mesh is programmed as a whole |"),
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
        "",
        "## Method",
        "",
        ('This study calibrates many virtual chips, sets each one to a two-photon controlled-NOT gate, and '
         'works out how often each input gives the right output with your source and detectors. It passes '
         'when at least 90 % of the chips meet your gate, is at risk from 50 %, and fails below that.'),
        "",
        "### Step by step",
        "",
        (f"1. For each of {n} seeds, draw and calibrate the chip as S-2 does; program the 6 × 6 CNOT unitary with the calibrated model "
         f"({gate_modes_text(params['modes'])})."),
        ("2. A CZ only changes a phase, so its own truth table is the identity whatever the phase; the CNOT form (a 50:50 splitter on the target "
        "before and after) makes the truth table depend on the two-photon interference that makes the gate."),
        ("3. For each of the four inputs, the probability of each of the four post-selected outputs (one photon per qubit) through the chip as "
        "it is: P = I·|perm|² + (1 − I)·P_distinguishable. Fidelity = mean probability of the right output; success = post-selected fraction."),
        (f"4. Accidentals from the {dets[0].name} land on the four outputs alike and lower the fidelity the bench reads. Double pairs "
        "from a CW source are counted inside the accidentals **[inference]**."),
        "5. Verdict on the yield of chips: PASS at ≥ 90 %, AT RISK from 50 %, FAIL below **[inference]**.",
        "",
        "## Result",
        "",
        "![Figure 1](fig_gate.svg)",
        "",
        "| Per chip | Median | Worst chip | Status |",
        "|---|---|---|---|",
        f"| Truth-table fidelity, chip + source (I0 {params['indist']:g}) | {np.median(fid):.3%} | {fid.min():.3%} | {calc} + {inf} |",
        f"| Truth-table fidelity as the {dets[0].name} bench reads it | {np.median(fid_meas):.3%} | {fid_meas.min():.3%} | {calc} + {inf} |",
        (f"| Truth-table fidelity, perfect photons (I = 1): chip only | {np.median([r['fidelity_perfect_photons'] for r in rows]):.4%} | "
        f"{min(r['fidelity_perfect_photons'] for r in rows):.4%} | {calc} |"),
        f"| Success, post-selected fraction | {np.median(succ):.4f} | {min(r['success_min'] for r in rows):.4f} | {calc} |",
        "",
        "| Photon indistinguishability I | Truth-table fidelity, median chip | Status |",
        "|---|---|---|",
    ]
    out += [f"| {i:g} | {np.median([r[f'fid_I{i:g}'] for r in rows]):.3%} | {calc} + {inf} |" for i in INDIST_SWEEP]
    out += ["", "| Detector | Post-selected events | Accidental fraction | Status |", "|---|---|---|---|"]
    for det in dets:
        r = rates[det.name]
        out.append(f"| {det.name} | {r['events_hz']:.3g} /s ({r['events_hz'] * 3600:.0f} /h) | {r['acc_frac']:.2e} | {calc} + {inf} |")
    if gates:
        out += ["", "| Gate | Predicted | Threshold | Verdict | Status |", "|---|---|---|---|---|"]
        out += [f"| {g['gate']} | {g['predicted']} | {g['threshold']} | {g['verdict']} | {tag(g['status'])} |"
                for g in gates]
    out += [
        "",
        ("The chip on its own (perfect photons) is set by the couplers and the calibration; the rest of the fidelity loss is photon "
        "distinguishability. The table above shows how fast the gate degrades with I. Process fidelity, beyond the truth table, needs "
        "phase-sensitive tomography and is not modelled here."),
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
