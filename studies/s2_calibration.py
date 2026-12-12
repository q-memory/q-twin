"""S-2 Calibration yield.

Every study reads one pack (``--pack-dir <folder>`` or ``--design <name>``) and scores the gates that
the pack's ``gates.yaml`` gives it by ``study:``. Output: ``<results>/s2/<run_id>/`` with
``results.h5`` (root attributes and a ``gates`` group), ``results.csv``, ``run.log``, ``report.md``
and ``fig_yield.svg``.

Per seed (one virtual chip, ``studies._chip``):

1. Draw the chip from the pack: coupler splits with their spread, Pπ and φ₀ per heater, per-port
   coupling, thermal crosstalk.
2. Calibrate it with the pack's method (``calibration.choose``; ideal calibration when the method
   is not installed). A method that calibrates from readings sees only drive settings and power
   readings with read-out noise.
3. Validate: program Haar-random targets from a fixed seed with the calibrated model, apply the
   powers to the chip as it is, read the power matrix and score ε_amp (A), ε_TV (B) and 1 − F_U (C).

A chip passes a gate when its metric meets the threshold; the yield is the fraction of chips that
pass. Which gate asks for what is read from its ``name`` and ``metric`` (``_run.GATE_WORDS``). Beside
the calibration gate the study reports permutation targets and, with ``--lv``, the published
local-variance method on the same chips; both are INFO rows.
"""

from __future__ import annotations

import os

# One BLAS thread per worker: the matrices are small and the seeds already run in parallel.
for _v in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_v, "1")

import csv
import itertools
import math
import sys
import time
from dataclasses import replace
from datetime import datetime
from functools import partial
from pathlib import Path

import numpy as np

from qmemory_sim import calibration, classical, mesh
from qmemory_sim.calibration import ChipModel
from qmemory_sim.labels import EvidenceLabel, Verdict, worst_label
from qmemory_sim.packs import load_pack

from ._chip import (
    TARGET_SEED,
    bench_rows,
    bench_values,
    calibrate_chip,
    calibration_note,
    calibration_row,
    chip_params,
    extinction_line,
    haar_targets,
    parse_seeds,
    run_chips,
    seed_range,
)
from ._run import (
    EXTINCTION,
    Inputs,
    RunMeta,
    asked_gates,
    chart,
    describe,
    finish_root,
    footer,
    gate_numbers,
    leaf_tag,
    open_adapter,
    parse_study_args,
    pct,
    root_attrs,
    run_corners,
    run_dir,
    status_label,
    study_parser,
    summary_attrs,
    tag,
    thin,
    worst_verdict,
    write_h5,
    yield_verdict,
)

STUDY_N = 2
STUDY_ID = "S-2"
TITLE = "Calibration yield"
#: The line beside a pack that has no extinction gate, for reference only.
EXTINCTION_REFERENCE_DB = (20, 25)
#: The most ranked chips the figure holds: the engine's default most seeds (QTWIN_MAX_SEEDS), so a run is never thinned.
FIGURE_CHIPS = 1000


# --------------------------------------------------------------------------- one chip


def chip_run(seed: int, p: dict) -> dict:
    """Draw, calibrate and validate one virtual chip. Runs in a worker process."""
    chip = calibrate_chip(seed, p)
    model, x, x_est, cols = chip.model, chip.x, chip.x_est, chip.columns
    # Crosstalk error per neighbour term. Terms touching a first-column φ heater are not observable from power
    # readings: that heater acts on an input port, which a power reading does not see.
    x_model = chip.x_used
    ia, ib = np.nonzero(np.triu(x, 1))
    first_phi = {2 * m + 1 for m in range(len(cols[0]))}
    obs = np.array([a not in first_phi and b not in first_phi for a, b in zip(ia, ib)], bool)
    e_start = np.abs(x_est[ia, ib] - x[ia, ib]) / x[ia, ib] if len(ia) else np.zeros(1)
    e_fit = np.abs(x_model[ia, ib] - x[ia, ib]) / x[ia, ib] if len(ia) else np.zeros(1)

    def score(u_th, c=chip):
        power = c.program(u_th)
        m = classical.normalise_columns(c.measure(power[None])[0] / (c.model.eta_out[:, None] * c.model.eta_in[None, :]))
        u = c.transfer(power[None])[0]
        return classical.eps_amp(u_th, m), classical.eps_tv(u_th, m), 1 - classical.fidelity_u(u_th, u)

    a, b, c = np.array([score(u) for u in haar_targets(chip.modes, p["targets"])]).T
    # permutation targets: they ask outputs to be dark, which random targets never do; the identity is the first
    perm = {}
    if p.get("perm_list"):
        pa, pb, pc = np.array([score(np.eye(chip.modes)[list(q)]) for q in p["perm_list"]]).T
        perm = {"perm_a_mean": float(pa.mean()), "perm_a_max": float(pa.max()), "perm_b_mean": float(pb.mean()),
                "perm_b_max": float(pb.max()), "perm_c_mean": float(pc.mean()), "perm_c_max": float(pc.max()),
                "id_a": float(pa[0]), "id_b": float(pb[0])}
    # the local-variance method (arXiv:2607.14759) on the same chip and targets, after everything above so those
    # draws do not move; with the crosstalk estimate and without any crosstalk matrix
    lvr = {}
    if p.get("lv"):
        lrng = np.random.default_rng([seed, 2])
        lv = calibration.get("local_variance")
        h = len(chip.truth.p_pi)
        start = ChipModel(np.full((len(chip.pairs), 2), p["kappa0"]), np.full(h, (p["ppi_lo"] + p["ppi_hi"]) / 2),
                          np.zeros(h), np.ones(chip.modes), np.ones(chip.modes))
        for key, use_xt in (("lv", True), ("lvnx", False)):
            bench = calibration.Bench(chip.modes, chip.pairs, x_est, np.zeros((0, h)), chip.measure, start, p["noise_rel"],
                                      lrng, truth=chip.truth.copy(), options={"use_xt": use_xt})
            lm, lrep = lv.fit(bench)
            other = replace(chip, method=lv, model=lm, rng=lrng)
            la, lb, lc = np.array([score(u, other) for u in haar_targets(chip.modes, p["targets"])]).T
            lvr.update({f"{key}_a_mean": float(la.mean()), f"{key}_a_max": float(la.max()), f"{key}_b_mean": float(lb.mean()),
                        f"{key}_c_mean": float(lc.mean()), f"{key}_readings": lrep.readings,
                        f"{key}_phi0_rms": lrep.notes["phi0_err_rms"], f"{key}_ppi_rms": lrep.notes["p_pi_err_rms"]})
    kappa = chip.truth.kappa
    return {
        "seed": seed,
        "split_spread_max": float(np.abs(kappa - p["kappa0"]).max()),
        "ext_min_db": float(mesh.extinction_db(kappa).min()),
        "fit_rms_rel": float(chip.report.rms_rel),
        "readings": int(chip.report.readings),
        "xt_err_start": float(np.median(e_start)),
        "xt_err_fit": float(np.median(e_fit)),
        "xt_err_fit_obs_max": float(e_fit[obs].max()) if obs.any() else 0.0,
        "kappa_err_max": float(np.abs(model.kappa - kappa).max()),
        "a_mean": float(a.mean()), "a_max": float(a.max()),
        "b_mean": float(b.mean()), "b_max": float(b.max()),
        "c_mean": float(c.mean()), "c_max": float(c.max()),
        **perm,
        **lvr,
    }


def permutation_targets(modes: int, cap: int) -> list[tuple[int, ...]]:
    """Every permutation of the modes when N! ≤ ``cap``, else the identity, the full reversal (the deepest route) and
    ``cap`` − 2 drawn with the targets' seed."""
    if cap <= 0:
        return []
    if math.factorial(modes) <= cap:
        return list(itertools.permutations(range(modes)))
    r = np.random.default_rng(TARGET_SEED + 1)
    return [tuple(range(modes)), tuple(range(modes - 1, -1, -1))] + [tuple(int(i) for i in r.permutation(modes)) for _ in range(cap - 2)]


# --------------------------------------------------------------------------- run


def run(design: str, corner: str, designs: Path, results: Path, pdk: str | None = None,
        seeds: str = "1000:50", targets: int = 100, workers: int = 4, xt_err: float | None = None,
        fit_xt: bool = True, perms: int = 100, lv: bool = False, meta: RunMeta | None = None) -> Path:
    """One S-2 run of pack ``design`` under ``designs``; ``pdk`` as ``--pdk``."""
    started = time.monotonic()
    pack = load_pack(designs, design)
    adapter = open_adapter(pdk, pack)
    inp = Inputs(pack, corner, adapter)
    base, count = seed_range(seeds)
    bench = bench_values(xt_err)
    choice = calibration.choose(pack.calibration_method)
    params = chip_params(pack, inp, bench, targets, fit_xt, choice)
    params["perm_list"] = permutation_targets(params["modes"], perms)
    params["lv"] = lv
    now = datetime.now()
    d = run_dir(results, STUDY_N, pack.name, corner, now)
    labels = [inp.worst()] + [status_label(v[1]) for v in bench.values()]
    if choice.fallback:
        labels.append(EvidenceLabel("target", True))
    label = worst_label(labels)
    root = root_attrs(pack, adapter, corner, label, f"{base}:{count}", started, now, calibration=choice,
                      study=STUDY_ID, run_id=d.name, meta=meta)
    root["targets_seed"] = TARGET_SEED

    with open(d / "run.log", "w", encoding="utf-8") as log:
        log.write(f"{now:%Y-%m-%d %H:%M:%S} {STUDY_ID} {pack.name} v{pack.version} corner {corner} PDK {adapter.name} {adapter.version}\n")
        log.write(f"seeds {base}–{base + count - 1}, {targets} targets (seed {TARGET_SEED}), calibration {choice.name}"
                  + (f" (the pack names {choice.requested})" if choice.fallback else "")
                  + f", crosstalk {'fitted' if fit_xt else 'held at the first estimate'}\n")
        log.flush()

        def line(r):
            log.write(f"seed {r['seed']}: A mean {r['a_mean']:.4%}, B mean {r['b_mean']:.4%}\n")
            log.flush()

        rows = run_chips(d, root, partial(chip_run, p=params), [base + i for i in range(count)], workers, "seeds",
                         log=line, log_error=log.write)
    rows.sort(key=lambda r: r["seed"])
    return _finish(d, pack, adapter, inp, corner, root, rows, bench, params, choice, label, started)


def _gate_ok(arr: dict, prefix: str, thr: list[float]) -> np.ndarray:
    """Chips inside a calibration line: mean ε_amp under the first number and, where the gate gives a second, worst under it."""
    ok = arr[f"{prefix}a_mean"] < thr[0] / 100
    if len(thr) > 1:
        ok &= arr[f"{prefix}a_max"] < thr[1] / 100
    return ok


def _finish(d, pack, adapter, inp, corner, root, rows, bench, params, choice, label, started) -> Path:
    arr = {k: np.array([r[k] for r in rows]) for k in rows[0] if k != "seed"}
    n = len(rows)
    gates, verdicts, unscored = [], [], []
    gstatus = "calculated+inference"
    cal = None
    asked = asked_gates(pack.gates, STUDY_ID)
    for g, q in asked:
        thr = gate_numbers(g.threshold)
        if q is None:
            unscored.append((g, "S-2 computes no quantity this gate names"))
            continue
        if not thr:
            unscored.append((g, "its threshold holds no number"))
            continue
        if q == EXTINCTION:
            ok = arr["ext_min_db"] > thr[0]
            pred = (f"yield {ok.mean():.0%}; worst MZI {np.median(arr['ext_min_db']):.1f} dB median chip, "
                    f"{arr['ext_min_db'].min():.1f} dB worst chip")
        else:  # CALIBRATION_ERROR
            ok = _gate_ok(arr, "", thr)
            pred = (f"yield {ok.mean():.0%} on metric A (ε_amp); mean ε_amp {pct(arr['a_mean'].mean())}, "
                    f"beside it B ε_TV {arr['b_mean'].mean():.2%}, C {pct(arr['c_mean'].mean())}")
            cal = cal or {"gate": g.id, "threshold": g.threshold, "thr": thr}
        v = yield_verdict(float(ok.mean()))
        gates.append({"gate": g.id, "pack": pack.name, "corner": corner, "predicted": pred, "threshold": g.threshold,
                      "verdict": v.value, "status": gstatus})
        verdicts.append(v)
    if not any(q == EXTINCTION for _, q in asked):
        # a pack with no extinction gate gets the number beside its calibration gate, judged on nothing
        e = arr["ext_min_db"]
        lo, hi = EXTINCTION_REFERENCE_DB
        gates.append({"gate": "extinction", "pack": pack.name, "corner": corner,
                      "predicted": (f"no extinction gate in this pack: worst MZI {np.median(e):.1f} dB median chip, {e.min():.1f} dB worst chip; "
                                    f"{(e > hi).mean():.0%} of chips > {hi} dB, {(e > lo).mean():.0%} > {lo} dB"),
                      "threshold": "none", "verdict": Verdict.INFO.value, "status": gstatus})
    if "perm_a_mean" in arr and cal:
        # the calibration gate's line applied to permutation targets, reported beside it; the verdict stays on the random targets
        ok = _gate_ok(arr, "perm_", cal["thr"])
        gates.append({"gate": f"{cal['gate']}-perm", "pack": pack.name, "corner": corner,
                      "predicted": (f"{len(params['perm_list'])} permutation targets: {ok.mean():.0%} of chips inside the {cal['gate']} line "
                                    f"on metric A; mean ε_amp {pct(np.median(arr['perm_a_mean']))} median chip, "
                                    f"{pct(arr['perm_a_mean'].max())} worst chip, worst target {pct(arr['perm_a_max'].max())}; "
                                    f"beside it B ε_TV {np.median(arr['perm_b_mean']):.2%}; identity ε_amp {pct(np.median(arr['id_a']))}"),
                      "threshold": f"{cal['threshold']} (the {cal['gate']} line, applied to permutations)",
                      "verdict": Verdict.INFO.value, "status": gstatus})
    if "lv_a_mean" in arr and cal:
        for key, name in (("lv", "local variance, with the crosstalk estimate"), ("lvnx", "local variance, no crosstalk matrix")):
            ok = _gate_ok(arr, f"{key}_", cal["thr"])
            gates.append({"gate": f"{cal['gate']}-{key}", "pack": pack.name, "corner": corner,
                          "predicted": (f"{name}: {ok.mean():.0%} of chips inside the {cal['gate']} line on metric A; mean ε_amp "
                                        f"{pct(np.median(arr[f'{key}_a_mean']))} median chip, {pct(arr[f'{key}_a_mean'].max())} worst chip, "
                                        f"worst target {pct(arr[f'{key}_a_max'].max())}; B ε_TV {np.median(arr[f'{key}_b_mean']):.2%}; "
                                        f"φ₀ error {np.median(arr[f'{key}_phi0_rms']):.2f} rad rms; "
                                        f"{int(np.median(arr[f'{key}_readings']))} readings"),
                          "threshold": f"{cal['threshold']} (the {cal['gate']} line, another calibration method)",
                          "verdict": Verdict.INFO.value, "status": gstatus})
    overall = worst_verdict(verdicts) if verdicts else Verdict.NA

    with open(d / "results.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)

    _figure(d, pack, corner, arr, cal)
    how = f"{choice.name} calibration" if choice.name == calibration.IDEAL else f"calibration {choice.name}"
    main_row = next((g for g in gates if cal and g["gate"] == cal["gate"]), None)
    summary = (f"{pack.name}: {main_row['gate']} {main_row['predicted'].split(';')[0]} over {n} virtual chips at {corner} "
               f"({how}); A ε_amp {pct(arr['a_mean'].mean())}, B ε_TV {arr['b_mean'].mean():.2%}." if main_row else
               f"{pack.name}: A ε_amp {pct(arr['a_mean'].mean())}, B ε_TV {arr['b_mean'].mean():.2%} over {n} virtual chips "
               f"at {corner} ({how}); no calibration gate.")
    (d / "report.md").write_text(_report(pack, adapter, inp, corner, rows, arr, bench, params, choice, gates, unscored, label),
                                 encoding="utf-8")
    finish_root(root, started, overall, summary, progress=f"{n} of {n} seeds",
                crosstalk="fitted" if params["fit_xt"] else "fixed")   # S-8 leaves out a run with crosstalk held fixed
    errs, keep = np.sort(arr["a_mean"]) * 100, thin(n, FIGURE_CHIPS)
    figure = chart("line", [i + 1 for i in keep], title="Mean amplitude error per virtual chip, best to worst",
                   x_label="virtual chip, ranked", y_label="mean ε_amp", unit="%", threshold=cal["thr"][0] if cal else None,
                   threshold_label=f"{cal['gate']} {cal['thr'][0]:g} % mean" if cal else "", better="lower")
    write_h5(d / "results.h5", root, gates, summary=summary_attrs(summary, label, [round(float(errs[i]), 4) for i in keep], figure))
    return d


def _figure(d, pack, corner, arr, cal):
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    from theme.report_style import RC_PARAMS, SERIES

    plt.rcParams.update(RC_PARAMS)
    fig, ax = plt.subplots(figsize=(6.4, 3.4))
    n = len(arr["a_mean"])
    y = np.arange(1, n + 1) / n
    for key, name, col in (("a_mean", "A  ε_amp, mean per chip", SERIES[0]), ("b_mean", "B  ε_TV, mean per chip", SERIES[2]),
                           ("c_mean", "C  1 − F_U, mean per chip", SERIES[1])):
        ax.step(np.maximum(np.sort(arr[key]) * 100, 1e-9), y, where="post", label=name, color=col)
    if cal:
        thr = cal["thr"][0]
        ax.axvline(thr, color="#15202b", linestyle="--", linewidth=1)
        ax.text(thr, 0.04, f" {cal['gate']} {thr:g} %", fontsize=9)
    ax.set_xscale("log")
    ax.set_xlabel("error over the targets, %")
    ax.set_ylabel("fraction of chips at or below")
    ax.set_ylim(0, 1.02)
    ax.legend(loc="lower right", fontsize=8)
    ax.set_title(f"{pack.name}, {corner}: yield curve, {n} virtual chips", fontsize=10, loc="left")
    fig.tight_layout()
    fig.savefig(d / "fig_yield.svg")
    plt.close(fig)


def _lv_line(arr: dict, params: dict, gates: list[dict]) -> str:
    """Does the local-variance method reach the calibration gate without taps, and at how many readings?"""
    row = next((g for g in gates if g["gate"].endswith("-lv")), None)
    if row is None:
        return ""
    from qmemory_sim.calibration.local_variance import GRID, M_SAMPLES

    thr = gate_numbers(row["threshold"])[0] / 100
    med, worst, nx = (float(np.median(arr["lv_a_mean"])), float(arr["lv_a_mean"].max()), float(np.median(arr["lvnx_a_mean"])))
    reach = ("yes, on every chip" if worst < thr else f"on the median chip ({pct(med)}), not on every chip (worst {pct(worst)})" if med < thr
             else f"no: the median chip averages {pct(med)}")
    return (f"The local-variance method (arXiv:2607.14759) sets each heater from the variance of one output over {M_SAMPLES} random "
            f"settings, {GRID} scan points per heater, {int(np.median(arr['lv_readings']))} power readings per chip; it needs no taps and "
            f"measures neither the coupler split nor the crosstalk. Does it reach the {row['gate'][:-3]} line ({thr:.0%} mean ε_amp)? "
            f"{reach[0].upper() + reach[1:]}. Without a crosstalk matrix the median chip averages {pct(nx)}, so the matrix is "
            f"{'still needed' if nx > thr else 'not needed'}. The twin scans each heater on its own and takes light routing to and from "
            "it as done, so this is the method's local accuracy, an optimistic bound **[inference]**.")


def _permutation_line(arr: dict, params: dict, gates: list[dict]) -> str:
    """Can the calibrated mesh realise a permutation to the calibration gate's line, with its couplers where they are?"""
    row = next((g for g in gates if g["gate"].endswith("-perm")), None)
    if row is None or "perm_a_mean" not in arr:
        return ""
    thr = gate_numbers(row["threshold"])[0] / 100
    worst, med = float(arr["perm_a_mean"].max()), float(np.median(arr["perm_a_mean"]))
    rnd = float(np.median(arr["a_mean"]))
    verdict = ("yes, on every chip" if worst < thr else f"not on every chip: the worst chip averages {pct(worst)}" if med < thr
               else f"no: the median chip averages {pct(med)}")
    return (f"Permutation targets ({len(params['perm_list'])}, identity first) ask outputs to be dark, which random targets never do; a coupler off "
            f"50 % leaks into those outputs and no phase setting removes it. Can this calibrated mesh realise a permutation to the "
            f"{row['gate'][:-5]} line ({thr:.0%} mean ε_amp)? {verdict[0].upper() + verdict[1:]}. On the median chip, permutations average "
            f"{pct(med)} against {pct(rnd)} on random targets **[inference]**.")


def _report(pack, adapter, inp, corner, rows, arr, bench, params, choice, gates, unscored, label) -> str:
    t, calc = tag("target"), tag("calculated")
    n = len(rows)
    questions = sorted({g.question for g, _ in asked_gates(pack.gates, STUDY_ID) if g.question})
    out = [
        f"# {STUDY_ID} · {TITLE}, {pack.name}",
        "",
        (f'Fraction of virtual {params["modes"]}-path chips that calibrate under the pack\'s error gate, '
        f'with split spread, Pπ spread, thermal crosstalk and read-out noise, for pack {pack.name} at the {corner} corner.'),
        "",
        "## Question",
        "",
        ("**" + ", ".join(questions) + ".** " if questions else "")
        + f"With the pack's coupler split and spread, Pπ range and thermal crosstalk, what fraction of chips calibrate "
        f"under the error gate over {params['targets']} random unitaries, and which input limits it?",
        "",
        ("Gates scored: " + ", ".join(f"**{g['gate']}**" for g in gates) if gates else "No gate scored")
        + ", from the pack's `gates.yaml` (the gates whose `study` lists S-2) and the rows S-2 adds beside them.",
    ]
    if unscored:
        out += ["", "Given to S-2 and not scored here:", ""]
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
        f"| PDK for this run | {adapter.name}, {adapter.version} | {tag('literature')} | --pdk, else QTWIN_PDK, else the pack's run_pdk, else its adapter |",
        f"| Modes, MZIs, heaters | {params['modes']}, {len(params['pairs'])}, {2 * len(params['pairs'])} | {t} | design.yaml |",
        calibration_row(choice),
    ]
    seen = set()
    for leaf, v in inp.used:
        if (leaf.section, leaf.key) in seen:
            continue
        seen.add((leaf.section, leaf.key))
        out.append(f"| {leaf.title} | {describe(leaf, v, corner)} | {leaf_tag(leaf)} | {leaf.source} |")
    for c in inp.compared:
        if c.used == "pdk":
            out.append(f"| {c.label} | {c.pdk.value:g} {c.pdk.unit} ({c.pdk.note}) | {tag('literature')} | {c.pdk.source} |")
    out.append(f"| Split used, nominal ± spread | {params['kappa0']:.3f} ± {params['spread']:.3f} (uniform) | {tag('target', True)} | "
               "from the rows above; a design range resolves by corner |")
    out.append(f"| Pπ drawn per heater | {params['ppi_lo']:.4g}–{params['ppi_hi']:.4g} mW (uniform) | {t} | nominal ± within-die spread from the Pπ row |")
    out += ["", "Bench and procedure assumptions (not pack values):", "", *bench_rows(bench)]
    out += [
        "",
        "## Method",
        "",
        ("This study makes many virtual chips from your pack's values, calibrates each one as a bench "
         'would, and checks how closely each calibrated chip reproduces a set of random target settings. A '
         'chip passes when its errors meet your gate; the study passes when at least 90 % of the chips '
         'pass, is at risk from 50 %, and fails below that.'),
        "",
        "### Step by step",
        "",
        (f"1. For each of {n} seeds, draw one virtual chip: coupler cross fractions, Pπ and φ₀ per heater, port coupling; "
        "crosstalk between neighbouring heaters (θ and φ of one MZI, and same-kind heaters on adjacent MZIs in a column) **[inference]**."),
        f"2. Calibrate it with the method in the Inputs table. A method that calibrates from readings is given {bench['settings'][0]} drive "
        "settings, the power matrices they read with read-out noise, start values with the errors above and the crosstalk estimate"
        + (", which it may refine" if params["fit_xt"] else ", held as given (--fixed-xt)")
        + "; it never sees the chip as it is.",
        (f"3. Program {params['targets']} Haar-random targets from the fixed seed {TARGET_SEED} with the calibrated model, apply the "
        "powers to the chip as it is, and read the power matrix."),
        ("4. Score A (ε_amp) and B (ε_TV) on the coupling-corrected power matrix and C (1 − F_U) on the true matrix. "
        "C uses the simulated chip; on a bench it needs a two-input reconstruction."),
        ("5. A chip passes a gate when its mean (and, where the gate gives a second number, worst) error meets the threshold. "
        "Verdict on the yield: PASS at ≥ 90 % of chips, AT RISK from 50 %, FAIL below **[inference]**."),
        "",
        "## Result",
        "",
        "![Figure 1](fig_yield.svg)",
        "",
        f"| Metric, per chip over {params['targets']} targets | Mean over chips | p95 over chips | Worst chip | Status |",
        "|---|---|---|---|---|",
    ]
    for key, name in (("a_mean", "A ε_amp, mean"), ("a_max", "A ε_amp, worst target"), ("b_mean", "B ε_TV, mean"),
                      ("b_max", "B ε_TV, worst target"), ("c_mean", "C 1 − F_U, mean")):
        x = arr[key]
        out.append(f"| {name} | {pct(x.mean())} | {pct(np.percentile(x, 95))} | {pct(x.max())} | {calc} + {tag('inference')} |")
    x = arr["fit_rms_rel"]
    if np.isfinite(x).all() and arr["readings"].max() > 0:     # a method that fits readings
        out.append(f"| Calibration residual, relative rms | {pct(x.mean())} | {pct(np.percentile(x, 95))} | {pct(x.max())} | {calc} |")
    out.append(f"| Crosstalk error, median term: first estimate → used | {arr['xt_err_start'].mean():.1%} → {arr['xt_err_fit'].mean():.1%} | "
               f"— | {arr['xt_err_start'].max():.1%} → {arr['xt_err_fit'].max():.1%} | {calc} + {tag('inference')} |")
    out.append(f"| Crosstalk error used, worst observable term | {arr['xt_err_fit_obs_max'].mean():.2%} | "
               f"{np.percentile(arr['xt_err_fit_obs_max'], 95):.2%} | {arr['xt_err_fit_obs_max'].max():.2%} | {calc} + {tag('inference')} |")
    out.append(f"| Worst MZI extinction | {arr['ext_min_db'].mean():.1f} dB | — | {arr['ext_min_db'].min():.1f} dB | {calc} |")
    if gates:
        out += ["", "| Gate | Predicted | Threshold | Verdict | Status |", "|---|---|---|---|---|"]
        out += [f"| {g['gate']} | {g['predicted']} | {g['threshold']} | {g['verdict']} | {tag(g['status'])} |"
                for g in gates]
    out += ["", extinction_line(params)]
    for extra in (_permutation_line(arr, params, gates), _lv_line(arr, params, gates)):
        if extra:
            out += ["", extra]
    out += [
        "",
        ("Metric B is the stricter one: it is linear in the deviation where A is quadratic. Terms between a first-column φ heater "
        "and its neighbours are not observable from power readings (that heater acts on an input port), so a calibration from "
        "readings leaves them where it started; they change no result."),
        *footer(label),
    ]
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    parser = study_parser(STUDY_ID, TITLE, seeds="1000:50")
    parser.add_argument("--targets", type=int, default=100, help="Haar-random validation targets per chip")
    parser.add_argument("--xt-err", type=float, default=None, help="crosstalk estimate error, relative (default 0.10)")
    parser.add_argument("--perms", type=int, default=100,
                        help="permutation targets per chip: all N! when N! is at most this, else this many drawn; 0 = off")
    parser.add_argument("--lv", action="store_true",
                        help="also calibrate each chip by the local-variance method and score it beside the pack's method")
    parser.add_argument("--fixed-xt", action="store_true", help="hold the crosstalk at its first estimate instead of letting the method refine it")
    args = parse_study_args(parser, argv)
    parse_seeds(parser, args)
    meta = RunMeta.of(args)
    return run_corners(args, lambda c: run(args.pack_name, c, args.pack_root, args.results, args.pdk, args.seeds, args.targets,
                                           args.workers, args.xt_err, fit_xt=not args.fixed_xt, perms=args.perms, lv=args.lv, meta=meta),
                       STUDY_ID)


if __name__ == "__main__":
    sys.exit(main())
