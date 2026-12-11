"""S-5 Drift and recalibration.

Every study reads one pack (``--pack-dir <folder>`` or ``--design <name>``) and scores the gates that
the pack's ``gates.yaml`` gives it by ``study:``. Output: ``<results>/s5/<run_id>/`` with
``results.h5``, ``results.csv``, ``drift_curves.csv``, ``run.log``, ``report.md`` and ``fig_drift.svg``.

Per seed: the same virtual chip and calibration as S-2 (``studies._chip``), then

1. **Drift.** The targets are set once and left; each heater's phase drifts for 60 minutes at the
   pack's planning rate. Two models, both reported: linear (every heater at ± the rate, a random sign
   each; conservative, gated) and random walk (rms = rate × √(t / 1 min)) **[inference]**. Each minute
   the bench reads the power matrices; ε_A and ε_B are scored against the targets. The recalibration
   interval is the first minute the mean crosses a line.
2. **Settling.** The chip steps from each target to the next; heater power relaxes as e^{−t/τ}
   (``thermal.settled_power``). The switch time is when ε_A of the new target falls back under the
   calibration gate's line; a chip is judged on its worst transition. Overdrive, a driver clamp from
   the pack's bench and differential heaters are reported beside it.
3. **Tracking** (``--refit-min``): the method recalibrates φ₀ every n minutes during the drift.

The lines come from the pack's gates: the calibration gate of S-2 (its mean and max lines), and the
drift-error and settling gates of S-5, matched by name (``_run.GATE_WORDS``).

Not modelled: the slower die-level term after large power steps (no pack gives a number) and the
common-mode stage-temperature term.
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

from qmemory_sim import calibration, thermal
from qmemory_sim.labels import EvidenceLabel, Verdict, worst_label
from qmemory_sim.packs import load_pack

from ._chip import (
    SETTLE_GRID,
    TARGET_SEED,
    bench_rows,
    bench_values,
    calibrate_chip,
    calibration_note,
    calibration_row,
    chip_params,
    haar_targets,
    parse_seeds,
    response_tau_ms,
    run_chips,
    scores,
    seed_range,
    settle_time,
    settling_line_ms,
)
from ._run import (
    CALIBRATION_ERROR,
    DRIFT_ERROR,
    SETTLING,
    Inputs,
    RunMeta,
    asked_gates,
    chart,
    describe,
    finish_root,
    footer,
    gate_for,
    gate_numbers,
    leaf_tag,
    number,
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

STUDY_N = 5
STUDY_ID = "S-5"
TITLE = "Drift and recalibration"
MINUTES = 60
OVERDRIVE = (0.0, 1.0, 1.5, 2.0, 3.0)      # drive past the target by this × the step (0: none)
TRACK_RATES = (5.0, 6.4, 10.0, 15.0, 20.0)  # mrad/min, linear drift, every heater at ± the rate
TRACK_SETTINGS = 10                         # power matrices per φ₀ recalibration
#: Lines used when the pack gives no gate for them **[inference]**.
DEFAULT_CAL_LINES = (1.0, 3.0)              # % mean, % max
DEFAULT_DRIFT_LINE = 2.0                    # %
DEFAULT_SETTLE_MS = 1.0


def _fkey(f: float) -> str:
    return "f" + f"{f:g}".replace(".", "p")


def _cooling_limited(arr: dict) -> bool:
    """True when every overdrive factor ≥ 1 gives the same switch time (within 1 %): passive cooling sets it."""
    med = [float(np.median(arr[f"settle_a3_worst_tau_{_fkey(f)}"])) for f in OVERDRIVE if f]
    return max(med) - min(med) <= 0.01 * max(med)


# --------------------------------------------------------------------------- one chip


def chip_run(seed: int, p: dict) -> dict:
    """Calibrate one chip as S-2 does, then drift and settling. Runs in a worker process."""
    chip = calibrate_chip(seed, p)
    rng, h = chip.rng, 2 * len(chip.pairs)
    u_th = haar_targets(chip.modes, p["targets"])
    power = np.array([chip.program(u) for u in u_th])

    # 1. drift, targets held
    rate = p["drift_rate"]                                    # rad per minute
    signs = rng.choice([-1.0, 1.0], h)
    walk = np.vstack([np.zeros(h), np.cumsum(rng.normal(0, rate, (MINUTES, h)), axis=0)])
    curves = {k: np.zeros(MINUTES + 1) for k in ("a_lin", "b_lin", "a_walk", "b_walk")}
    for t in range(MINUTES + 1):
        for name, off in (("lin", signs * rate * t), ("walk", walk[t])):
            a, b = scores(chip, chip.measure(power, off), u_th)
            curves[f"a_{name}"][t], curves[f"b_{name}"][t] = a.mean(), b.mean()

    # 2. settling, target i → i + 1, without and with drive overdrive
    p_old, p_new, u_new = power[:-1], power[1:], u_th[1:]
    settle = {}
    for f in OVERDRIVE:
        err_a = np.zeros((len(SETTLE_GRID), len(u_new)))
        err_b = np.zeros_like(err_a)
        for k, t in enumerate(SETTLE_GRID):
            pw = thermal.settled_power(p_old, p_new, t, 1.0, overdrive=f, p_max=p["p_max"])
            err_a[k], err_b[k] = scores(chip, chip.measure(pw), u_new)
        for line, thr in (("1", p["settle_thr1"]), ("3", p["settle_thr3"])):
            st = np.array([settle_time(err_a[:, j], thr) for j in range(err_a.shape[1])])
            settle[f"settle_a{line}_worst_tau_{_fkey(f)}"] = float(st.max())
            settle[f"settle_a{line}_mean_tau_{_fkey(f)}"] = float(st[np.isfinite(st)].mean()) if np.isfinite(st).any() else float("inf")
        if f == 0:
            st_b = np.array([settle_time(err_b[:, j], p["settle_thr1"]) for j in range(err_b.shape[1])])
            settle["settle_b1_worst_tau_f0"] = float(st_b.max())
    # the same steps with the driver clamp (pulse amplitude and width), and each pulse's peak power
    if p.get("clamp"):
        c = p["clamp"]
        for f in [x for x in OVERDRIVE if x > 0]:
            err_a = np.zeros((len(SETTLE_GRID), len(u_new)))
            for k, t in enumerate(SETTLE_GRID):
                pw = thermal.settled_power(p_old, p_new, t, 1.0, overdrive=f, p_max=c["p_max"], width=c["width_tau"])
                err_a[k], _ = scores(chip, chip.measure(pw), u_new)
            st = np.array([settle_time(err_a[:, j], p["settle_thr3"]) for j in range(err_a.shape[1])])
            settle[f"settle_a3_worst_tau_clamp_{_fkey(f)}"] = float(st.max())
            settle[f"peak_mw_{_fkey(f)}"] = float(thermal.overdrive_level(p_old, p_new, f, p["p_max"]).max())
            settle[f"peak_mw_clamp_{_fkey(f)}"] = float(thermal.overdrive_level(p_old, p_new, f, c["p_max"]).max())
        settle["peak_mw_f0"] = float(max(p_old.max(), p_new.max()))
    # differential pairs take a negative effective drive, so overdrive works on steps down too.
    # "diff_theta": θ heaters as pairs (even indices); "diff_all" adds φ, a hypothetical beside it.
    if p.get("differential_theta"):
        for mode, idx in (("diff_theta", np.arange(0, h, 2)), ("diff_all", np.arange(h))):
            p_min = np.zeros(h)
            p_min[idx] = -p["p_max"]
            for f in [x for x in OVERDRIVE if x > 0]:
                err_a = np.zeros((len(SETTLE_GRID), len(u_new)))
                for k, t in enumerate(SETTLE_GRID):
                    pw = thermal.settled_power(p_old, p_new, t, 1.0, overdrive=f, p_max=p["p_max"], p_min=p_min)
                    err_a[k], _ = scores(chip, chip.measure(pw), u_new)
                st = np.array([settle_time(err_a[:, j], p["settle_thr3"]) for j in range(err_a.shape[1])])
                settle[f"settle_a3_worst_tau_{mode}_{_fkey(f)}"] = float(st.max())

    # 3. drift tracking: every n minutes recalibrate φ₀ and re-derive the drive; runs last so the results
    #    above use the same random draws whether or not it runs
    tracking = _tracking(chip, power, u_th, signs, p) if p.get("refit_min") else {}

    def first_cross(c, thr):
        over = np.nonzero(c > thr)[0]
        return float(over[0]) if len(over) else float("inf")

    return {
        "seed": seed,
        "fit_rms_rel": float(chip.report.rms_rel),
        **{f"{k}_t{t}": float(v[t]) for k, v in curves.items() for t in (0, 10, 30, 60)},
        "a_lin_max30": float(curves["a_lin"][:31].max()),
        "recal_cal_lin_min": first_cross(curves["a_lin"], p["cal_thr"]),
        "recal_drift_lin_min": first_cross(curves["a_lin"], p["drift_thr"]),
        "recal_cal_walk_min": first_cross(curves["a_walk"], p["cal_thr"]),
        "recal_b1_lin_min": first_cross(curves["b_lin"], 0.01),
        **settle,
        **tracking,
        "curve_a_lin": curves["a_lin"].tolist(), "curve_b_lin": curves["b_lin"].tolist(),
        "curve_a_walk": curves["a_walk"].tolist(), "curve_b_walk": curves["b_walk"].tolist(),
    }


def _tracking(chip, power, u_th, signs, p) -> dict:
    """Worst ε_A over 60 min with a φ₀ recalibration every n minutes, for each n in ``refit_min`` and each drift rate."""
    h = 2 * len(chip.pairs)
    out = {}
    for n in p["refit_min"]:
        for rate in TRACK_RATES:
            model = chip.model
            x = chip.x_used
            drive = power.copy()
            want = thermal.phases_from_power(power, model.phi0, model.p_pi, x)     # the phases the model set
            worst = 0.0
            for t in range(MINUTES + 1):
                off = signs * rate / 1000 * t
                if t and t % n == 0:
                    sets = chip.rng.uniform(0, 2, (TRACK_SETTINGS, h)) * model.p_pi
                    model = chip.recalibrate(model, sets, off)
                    x = model.x if model.x is not None else chip.x_est
                    drive = np.array([thermal.power_for_phases(w, model.phi0, model.p_pi, x) for w in want])
                a, _ = scores(chip, chip.measure(drive, off), u_th)
                worst = max(worst, float(a.mean()))
            out[f"track_max_r{rate:g}_n{n}"] = worst
    return out


def refit_intervals(value) -> tuple[int, ...]:
    """``--refit-min`` as a sorted tuple: 0 or empty is off, an int is one interval, "5,10,30" is several."""
    if isinstance(value, str):
        value = [int(v) for v in value.split(",") if v.strip()]
    elif isinstance(value, int):
        value = [value]
    return tuple(sorted({int(v) for v in value if int(v) > 0}))


# --------------------------------------------------------------------------- run


def _clamp(inp: Inputs, variant: str, p_max: float, tau_ms: float) -> dict:
    """The measured overdrive envelope (arXiv:2608.12943) as a driver clamp, when the pack's bench gives it.

    Amplitude: ``driver.overdrive_v_max_pct`` of the DC safe voltage, so (pct/100)² × the safe power, where the
    pack gives ``heaters.safe_power_<variant>_mW``; otherwise the channel ceiling stays. Width:
    ``driver.overdrive_width_max_<variant>_us`` in units of τ, where the bench gives one for this heater variant;
    a width measured on one heater type does not carry to another, so without it the clamp is amplitude only.
    The safe power is also the line every pulse peak is compared with.
    """
    width_key = f"overdrive_width_max_{variant}_us"
    has_width = inp.find("driver", width_key, "bench") is not None
    pct_v = number(inp.value("driver", "overdrive_v_max_pct", "bench")) / 100 if inp.find("driver", "overdrive_v_max_pct", "bench") else None
    safe_key = f"safe_power_{variant}_mW"
    p_safe = number(inp.value("heaters", safe_key)) if inp.find("heaters", safe_key) else None
    if not has_width and not (pct_v and p_safe):
        return {}
    width_tau = number(inp.value("driver", width_key, "bench")) / 1000 / tau_ms if has_width else np.inf
    p_clamp = min(p_max, pct_v ** 2 * p_safe) if (pct_v and p_safe) else p_max
    return {"clamp": {"width_tau": width_tau, "width_us": width_tau * tau_ms * 1000 if has_width else None, "p_max": p_clamp,
                      "p_safe": p_safe, "v_pct": pct_v, "p_channel": p_max}}


def run(design: str, corner: str, designs: Path, results: Path, pdk: str | None = None,
        seeds: str = "1000:50", targets: int = 100, workers: int = 4, refit_min: int | str = 0, meta: RunMeta | None = None) -> Path:
    """One S-5 run of pack ``design`` under ``designs``; ``pdk`` as ``--pdk``."""
    started = time.monotonic()
    pack = load_pack(designs, design)
    adapter = open_adapter(pdk, pack)
    inp = Inputs(pack, corner, adapter)
    base, count = seed_range(seeds)
    bench = bench_values()
    choice = calibration.choose(pack.calibration_method)
    params = chip_params(pack, inp, bench, max(targets, 2), True, choice)
    tau_ms = response_tau_ms(inp, params["variant"])
    drift = number(inp.value("heaters", "drift_mrad_per_min"))
    cal_gate = gate_for(pack.gates, "S-2", CALIBRATION_ERROR)
    cal_nums = gate_numbers(cal_gate.threshold) if cal_gate else []
    cal_nums = cal_nums or list(DEFAULT_CAL_LINES)
    drift_gate = gate_for(pack.gates, STUDY_ID, DRIFT_ERROR)
    drift_nums = gate_numbers(drift_gate.threshold) if drift_gate else []
    # overdrive ceiling: the channel's most power over any heater R, V·I (heater R is not in the pack) **[inference]**
    p_max = np.inf
    if inp.find("driver", "i_max_mA", "bench") and inp.find("driver", "v_max_V", "bench"):
        p_max = number(inp.value("driver", "i_max_mA", "bench")) * number(inp.value("driver", "v_max_V", "bench"))   # mW
    params.update({
        "refit_min": refit_intervals(refit_min), "drift_rate": drift / 1000,
        "cal_thr": cal_nums[0] / 100, "drift_thr": (drift_nums[0] if drift_nums else DEFAULT_DRIFT_LINE) / 100,
        "settle_thr1": cal_nums[0] / 100, "settle_thr3": (cal_nums[1] if len(cal_nums) > 1 else 3 * cal_nums[0]) / 100,
        "p_max": p_max, "cal_gate": cal_gate.id if cal_gate else None, "drift_gate": drift_gate.id if drift_gate else None,
        **_clamp(inp, params["variant"], p_max, tau_ms),
    })

    now = datetime.now()
    d = run_dir(results, STUDY_N, pack.name, corner, now)
    labels = [inp.worst()] + [status_label(v[1]) for v in bench.values()] + [EvidenceLabel("target", True)]
    label = worst_label(labels)
    root = root_attrs(pack, adapter, corner, label, f"{base}:{count}", started, now, calibration=choice,
                      study=STUDY_ID, run_id=d.name, meta=meta)
    root["targets_seed"] = TARGET_SEED
    with open(d / "run.log", "w", encoding="utf-8") as log:
        log.write(f"{now:%Y-%m-%d %H:%M:%S} {STUDY_ID} {pack.name} v{pack.version} corner {corner} PDK {adapter.name} {adapter.version}\n")
        log.write(f"seeds {base}–{base + count - 1}, {params['targets']} targets (seed {TARGET_SEED}), drift {drift:g} mrad/min, "
                  f"τ {tau_ms:g} ms, calibration {choice.name}" + (f" (the pack names {choice.requested})" if choice.fallback else "") + "\n")
        log.flush()

        def line(r):
            log.write(f"seed {r['seed']}: ε_A at 30 min {r['a_lin_t30']:.3%} (linear), worst switch to the max line "
                      f"{r['settle_a3_worst_tau_f0'] * tau_ms:.3g} ms, with overdrive ×3 {r['settle_a3_worst_tau_f3'] * tau_ms:.3g} ms\n")
            log.flush()

        rows = run_chips(d, root, partial(chip_run, p=params), [base + i for i in range(count)], workers, "seeds",
                         log=line, log_error=log.write)
    rows.sort(key=lambda r: r["seed"])
    return _finish(d, pack, adapter, inp, corner, root, rows, bench, params, choice, label, started, tau_ms, drift)


def _finish(d, pack, adapter, inp, corner, root, rows, bench, params, choice, label, started, tau_ms, drift) -> Path:
    n = len(rows)
    curves = {k: np.array([r[f"curve_{k}"] for r in rows]) for k in ("a_lin", "b_lin", "a_walk", "b_walk")}
    flat = [{k: v for k, v in r.items() if not k.startswith("curve_")} for r in rows]
    arr = {k: np.array([r[k] for r in flat]) for k in flat[0] if k != "seed"}
    # the settling gate is judged on the calibration gate's max line without overdrive; overdrive is reported beside it
    settle_ms = arr["settle_a3_worst_tau_f0"] * tau_ms
    best_f = min((f for f in OVERDRIVE if f > 0), key=lambda f: np.median(arr[f"settle_a3_worst_tau_{_fkey(f)}"]))
    settle_od_ms = arr[f"settle_a3_worst_tau_{_fkey(best_f)}"] * tau_ms
    settle_gate = gate_for(pack.gates, STUDY_ID, SETTLING)
    line_ms, gate_variant = settling_line_ms(settle_gate.threshold, params["variant"]) if settle_gate else (DEFAULT_SETTLE_MS, None)
    tau_max = {"none": line_ms / arr["settle_a3_worst_tau_f0"].max(),
               "od": line_ms / arr[f"settle_a3_worst_tau_{_fkey(best_f)}"].max()}
    od = {"best_f": best_f, "settle_od_ms": settle_od_ms, "tau_max": tau_max, "gate_variant": gate_variant, "line_ms": line_ms,
          "gate": settle_gate.id if settle_gate else None}
    if params.get("differential_theta"):
        fs = [f for f in OVERDRIVE if f > 0]
        for mode in ("diff_theta", "diff_all"):
            bf = min(fs, key=lambda f: np.median(arr[f"settle_a3_worst_tau_{mode}_{_fkey(f)}"]))
            x = arr[f"settle_a3_worst_tau_{mode}_{_fkey(bf)}"]
            od[mode] = {"best_f": bf, "ms": x * tau_ms, "tau_units": x, "tau_max": line_ms / x.max(),
                        "per_f": {f: float(np.median(arr[f"settle_a3_worst_tau_{mode}_{_fkey(f)}"])) * tau_ms for f in fs}}
    if params.get("clamp"):
        # settling with the measured pulse envelope as a clamp; the best factor is picked again under the clamp
        fs = [f for f in OVERDRIVE if f > 0]
        bf = min(fs, key=lambda f: np.median(arr[f"settle_a3_worst_tau_clamp_{_fkey(f)}"]))
        ms = arr[f"settle_a3_worst_tau_clamp_{_fkey(bf)}"] * tau_ms
        od["clamp"] = {**params["clamp"], "best_f": bf, "ms": ms, "yield": float((ms < line_ms).mean()),
                       "per_f": {f: (float(np.median(arr[f"settle_a3_worst_tau_{_fkey(f)}"])) * tau_ms,
                                     float(np.median(arr[f"settle_a3_worst_tau_clamp_{_fkey(f)}"])) * tau_ms,
                                     float(arr[f"peak_mw_{_fkey(f)}"].max()), float(arr[f"peak_mw_clamp_{_fkey(f)}"].max()))
                                 for f in fs},
                       "peak_dc_mw": float(arr["peak_mw_f0"].max())}

    gates, verdicts, unscored = [], [], []
    for g, q in asked_gates(pack.gates, STUDY_ID):
        thr = gate_numbers(g.threshold)
        if q is None:
            unscored.append((g, "S-5 computes no quantity this gate names"))
            continue
        if q == SETTLING:
            g_ms = settling_line_ms(g.threshold, params["variant"])[0]
            ok = settle_ms < g_ms
            ok_od = settle_od_ms < g_ms
            single = (f"worst switch {np.median(settle_ms):.3g} ms median, {settle_ms.max():.3g} ms worst "
                      f"({params['variant']} heater, τ {tau_ms:g} ms, ε_A back under {params['settle_thr3']:.0%}); "
                      f"with overdrive ×{best_f:g} {np.median(settle_od_ms):.3g} ms, yield {ok_od.mean():.0%}; "
                      f"passes for τ < {g_ms / arr['settle_a3_worst_tau_f0'].max():.3g} ms, "
                      f"< {g_ms / arr[f'settle_a3_worst_tau_{_fkey(best_f)}'].max():.3g} ms with overdrive")
            if "clamp" in od:
                c = od["clamp"]
                env = f"pulse ≤ {c['width_us']:g} µs, ≤ {c['p_max']:.0f} mW" if c["width_us"] is not None else f"amplitude only, ≤ {c['p_max']:.0f} mW"
                single += (f"; with the driver clamp ({env}) ×{c['best_f']:g} "
                           f"{np.median(c['ms']):.3g} ms median, {c['ms'].max():.3g} ms worst, yield {c['yield']:.0%}")
            if "diff_theta" in od:
                # a pack with differential θ heaters is judged on its pairs at the best overdrive; single heaters stay beside it
                dp = od["diff_theta"]
                ok = dp["ms"] < g_ms
                pred = (f"differential θ pair, overdrive ×{dp['best_f']:g}: yield {ok.mean():.0%}; worst switch "
                        f"{np.median(dp['ms']):.3g} ms median, {dp['ms'].max():.3g} ms worst ({np.median(dp['tau_units']):.2f} τ, "
                        f"{params['variant']} heater, τ {tau_ms:g} ms); passes for τ < {g_ms / dp['tau_units'].max():.3g} ms. "
                        f"Beside it, single heaters: yield {(settle_ms < g_ms).mean():.0%}, {single}; "
                        f"gate line {g_ms:g} ms for the {params['variant']} heater")
            else:
                pred = f"yield {ok.mean():.0%}; {single}; gate line {g_ms:g} ms for the {params['variant']} heater"
            v = yield_verdict(float(ok.mean()))
            if settling_line_ms(g.threshold, params["variant"])[1] is None and "(" in g.threshold:
                # the gate names lines for other heater variants only: report against the first one, do not fail on it
                pred += f". The gate names no line for the {params['variant']} heater"
                if v == Verdict.FAIL:
                    v = Verdict.AT_RISK
        elif q == DRIFT_ERROR and thr:
            mins = min(int(thr[1]) if len(thr) > 1 else 30, MINUTES)
            worst = curves["a_lin"][:, :mins + 1].max(axis=1)
            ok = worst < thr[0] / 100
            pred = (f"yield {ok.mean():.0%} on metric A; ε_A at {mins} min {pct(np.median(curves['a_lin'][:, mins]))} median "
                    f"(linear drift {drift:g} mrad/min), beside it B {pct(np.median(curves['b_lin'][:, mins]))}")
            v = yield_verdict(float(ok.mean()))
        else:  # the drift rate, or a drift gate with no number
            pred = f"drift rate is a pack input ({drift:g} mrad/min); ε_A after 30 min {pct(np.median(curves['a_lin'][:, 30]))}"
            v = Verdict.INFO
        gates.append({"gate": g.id, "pack": pack.name, "corner": corner, "predicted": pred, "threshold": g.threshold,
                      "verdict": v.value, "status": "calculated+inference"})
        if v is not Verdict.INFO:
            verdicts.append(v)
    overall = worst_verdict(verdicts) if verdicts else Verdict.NA       # INFO rows judge nothing: the run says N/A

    with open(d / "results.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(flat[0]))
        w.writeheader()
        w.writerows(flat)
    with open(d / "drift_curves.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["minute"] + [f"{k}_{q}" for k in curves for q in ("median", "p95")])
        for t in range(MINUTES + 1):
            w.writerow([t] + [f"{np.percentile(curves[k][:, t], q):.6g}" for k in curves for q in (50, 95)])

    _figure(d, pack, corner, curves, settle_ms, settle_od_ms, best_f, params, od, tau_ms)
    rec = arr["recal_cal_lin_min"]
    rec_txt = f"{np.median(rec):.0f} min" if np.isfinite(np.median(rec)) else f"> {MINUTES} min"
    switch = (f"differential θ pair {np.median(od['diff_theta']['ms']):.3g} ms median with overdrive, single heaters "
              f"{np.median(settle_ms):.3g} ms" if "diff_theta" in od else
              f"worst switch {np.median(settle_ms):.3g} ms median, {np.median(settle_od_ms):.3g} ms with overdrive")
    summary = (f"{pack.name}: " + ("; ".join(f"{g['gate']} {g['verdict']}" for g in gates) or "no gate for S-5")
               + f". Recalibrate every {rec_txt} (calibration line, linear drift); {switch}; "
               + ("ideal calibration." if choice.name == calibration.IDEAL else f"calibration {choice.name}."))
    (d / "report.md").write_text(_report(pack, adapter, inp, corner, n, curves, arr, settle_ms, bench, params, choice,
                                         gates, unscored, label, tau_ms, drift, od), encoding="utf-8")
    finish_root(root, started, overall, summary, **{
                 "progress": f"{n} of {n} seeds",
                 "tau_max_settling_ms": float(tau_max["none"]), "tau_max_settling_od_ms": float(tau_max["od"]),
                 "overdrive_best": float(best_f), "heater_variant": params["variant"],
                 **({"settling_yield_clamp": od["clamp"]["yield"], "overdrive_best_clamp": float(od["clamp"]["best_f"])} if "clamp" in od else {}),
                 **({"tau_max_settling_pair_ms": float(od["diff_theta"]["tau_max"]), "settling_judged_on": "differential theta pair"}
                    if "diff_theta" in od else {"settling_judged_on": "single heaters"})})
    keep, line = thin(MINUTES + 1, MINUTES // 2 + 1), params["drift_thr"] * 100
    figure = chart("line", keep, title="Amplitude error after calibration, median chip, linear drift",
                   x_label="minutes since calibration", y_label="ε_amp", unit="%", threshold=line,
                   threshold_label=(f"{params['drift_gate']} {line:g} %" if params["drift_gate"] else f"{line:g} % (no gate; a default line)"),
                   better="lower")
    median = np.median(curves["a_lin"], axis=0)
    write_h5(d / "results.h5", root, gates, summary=summary_attrs(summary, label, [round(float(median[i]) * 100, 5) for i in keep], figure))
    return d


def _figure(d, pack, corner, curves, settle_ms, settle_od_ms, best_f, params, od, tau_ms):
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    from theme.report_style import RC_PARAMS, SERIES

    plt.rcParams.update(RC_PARAMS)
    fig, (ax, bx) = plt.subplots(1, 2, figsize=(9.6, 3.4), gridspec_kw={"width_ratios": [3, 2]})
    t = np.arange(MINUTES + 1)
    for key, name, col, ls in (("a_lin", "A, linear drift", SERIES[0], "-"), ("b_lin", "B, linear drift", SERIES[2], "-"),
                               ("a_walk", "A, random walk", SERIES[0], ":"), ("b_walk", "B, random walk", SERIES[2], ":")):
        med = np.median(curves[key], axis=0) * 100
        ax.plot(t, np.maximum(med, 1e-7), ls, color=col, label=name)
        if ls == "-":
            ax.fill_between(t, np.maximum(np.percentile(curves[key], 5, axis=0) * 100, 1e-7),
                            np.maximum(np.percentile(curves[key], 95, axis=0) * 100, 1e-7), color=col, alpha=0.15, linewidth=0)
    for thr, lab in ((params["cal_thr"], params["cal_gate"] or "calibration line"), (params["drift_thr"], params["drift_gate"] or "drift line")):
        ax.axhline(thr * 100, color="#15202b", linestyle="--", linewidth=1)
        ax.text(1, thr * 100 * 1.15, f"{lab} {thr:.0%}", fontsize=8)
    ax.set_yscale("log")
    ax.set_xlabel("minutes after calibration, no recalibration")
    ax.set_ylabel("mean error over targets, %")
    ax.legend(fontsize=7, loc="lower right")
    ax.set_title(f"{pack.name}, {corner}: drift", fontsize=10, loc="left")
    both = np.concatenate([settle_ms[np.isfinite(settle_ms)], settle_od_ms[np.isfinite(settle_od_ms)]])
    bins = np.linspace(0, max(both.max() if both.size else 0, 1e-9) * 1.05, 30)
    bx.hist(settle_ms[np.isfinite(settle_ms)], bins=bins, color=SERIES[1], alpha=0.8, label="no overdrive")
    bx.hist(settle_od_ms[np.isfinite(settle_od_ms)], bins=bins, color=SERIES[3], alpha=0.8, label=f"overdrive ×{best_f:g}")
    bx.legend(fontsize=7)
    if od["gate"]:
        bx.axvline(od["line_ms"], color="#15202b", linestyle="--", linewidth=1)
        bx.text(od["line_ms"], bx.get_ylim()[1] * 0.9, f" {od['gate']} {od['line_ms']:g} ms", fontsize=8)
    bx.set_xlabel(f"worst switch time per chip, ms (τ {tau_ms:g} ms)")
    bx.set_ylabel("chips")
    bx.set_title("settling", fontsize=10, loc="left")
    fig.tight_layout()
    fig.savefig(d / "fig_drift.svg")
    plt.close(fig)


def _report(pack, adapter, inp, corner, n, curves, arr, settle_ms, bench, params, choice, gates, unscored, label, tau_ms, drift, od) -> str:
    t, calc, inf = tag("target"), tag("calculated"), tag("inference")
    cal = params["cal_gate"] or "the calibration line"
    dri = params["drift_gate"] or "the drift line"
    out = [
        f"# {STUDY_ID} · {TITLE}, {pack.name}",
        "",
        (f'How long a calibrated {params["modes"]}-path chip stays under its error gates while the heaters drift, and how fast it '
        f'switches between unitaries, for pack {pack.name} at the {corner} corner.'),
        "",
        "## Question",
        "",
        ("After calibration, how long do the error gates hold with the heaters drifting at the planning rate, and how long does the chip take to "
        "settle after switching to a new unitary?"),
        "",
        ("Gates scored: " + ", ".join(f"**{g['gate']}**" for g in gates) if gates else "No gate scored")
        + ", from the pack's `gates.yaml` (the gates whose `study` lists S-5). The error lines come from the calibration gate of S-2"
        + (f" (**{params['cal_gate']}**)" if params["cal_gate"] else f"; the pack has none, so {DEFAULT_CAL_LINES[0]:g} % mean and "
           f"{DEFAULT_CAL_LINES[1]:g} % max are used **[inference]**") + ".",
    ]
    if unscored:
        out += ["", "Given to S-5 and not scored here:", ""]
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
        calibration_row(choice),
    ]
    seen = set()
    for leaf, v in inp.used:
        if (leaf.section, leaf.key) in seen:
            continue
        seen.add((leaf.section, leaf.key))
        out.append(f"| {leaf.title} | {describe(leaf, v, corner)} | {leaf_tag(leaf)} | {leaf.source} |")
    p_max = "no ceiling (the bench gives no driver channel)" if not np.isfinite(params["p_max"]) else f"{params['p_max']:g} mW"
    out += [
        f"| Drift model, gated | linear, each heater at ± {drift:g} mrad/min | {t} + {inf} | planning rate from the pack; sign random per heater |",
        f"| Drift model, beside it | random walk, rms {drift:g} mrad × √(t / 1 min) | {t} + {inf} | our choice |",
        (f"| Settling | first order, τ = {tau_ms:g} ms ({params['variant']} heater) on every heater and its crosstalk | {t} + {inf} | "
        "die-level term not modelled |"),
        (f"| Overdrive | drive past the target by f × the step until the response lands, f ∈ {{{', '.join(f'{f:g}' for f in OVERDRIVE if f)}}}; "
        f"clipped to 0 and to {p_max}; the driver knows τ | {t} + {inf} | ceiling V·I, as heater R is not in the pack |"),
        "",
        "Bench and procedure assumptions (not pack values):",
        "",
        *bench_rows(bench),
        "",
        "## Method",
        "",
        ('This study calibrates many virtual chips, lets their heater phases drift for an hour and switches '
         'each chip from one setting to the next, to find how soon it needs recalibrating and how fast it '
         'settles after a change. It passes when at least 90 % of the chips meet your gates, is at risk '
         'from 50 %, and fails below that.'),
        "",
        "### Step by step",
        "",
        (f"1. For each of {n} seeds, draw and calibrate the chip exactly as S-2 does, then set the {params['targets']} Haar-random targets "
        f"(seed {TARGET_SEED})."),
        f"2. Drift: hold the drive, let each heater's phase move for {MINUTES} minutes, read the power matrices every minute and score ε_A and ε_B.",
        (f"3. Recalibration interval: the first minute the mean over targets crosses {cal} ({params['cal_thr']:.0%}) or {dri} "
        f"({params['drift_thr']:.0%})."),
        (f"4. Settling: step from each target to the next; heater power relaxes as e^(−t/τ). The switch time is when ε_A of the new target falls "
        f"back under a line and stays there: the calibration gate's max line ({params['settle_thr3']:.0%}, the gate line for one unitary) and "
        f"its mean line ({params['settle_thr1']:.0%}, beside it). A chip passes the settling gate on its worst of {params['targets'] - 1} "
        "transitions, without overdrive; overdrive is reported beside it."),
        "5. Verdict on the yield of chips: PASS at ≥ 90 %, AT RISK from 50 %, FAIL below **[inference]**.",
        "",
        "## Result",
        "",
        "![Figure 1](fig_drift.svg)",
        "",
        "| Mean error over targets, median chip | 0 min | 10 min | 30 min | 60 min | Status |",
        "|---|---|---|---|---|---|",
    ]
    for key, name in (("a_lin", "A ε_amp, linear drift"), ("b_lin", "B ε_TV, linear drift"),
                      ("a_walk", "A ε_amp, random walk"), ("b_walk", "B ε_TV, random walk")):
        out.append(f"| {name} | " + " | ".join(pct(np.median(curves[key][:, m])) for m in (0, 10, 30, 60)) + f" | {calc} + {inf} |")

    def mins(x):
        med = np.median(x)
        return f"> {MINUTES} min" if not np.isfinite(med) else f"{med:.0f} min"

    out += [
        "",
        "| Recalibration interval, median chip | Value | Status |",
        "|---|---|---|",
        f"| A crosses {cal} ({params['cal_thr']:.0%}), linear drift | {mins(arr['recal_cal_lin_min'])} | {calc} + {inf} |",
        f"| A crosses {dri} ({params['drift_thr']:.0%}), linear drift | {mins(arr['recal_drift_lin_min'])} | {calc} + {inf} |",
        f"| A crosses {cal} ({params['cal_thr']:.0%}), random walk | {mins(arr['recal_cal_walk_min'])} | {calc} + {inf} |",
        f"| B crosses 1 %, linear drift | {mins(arr['recal_b1_lin_min'])} | {calc} + {inf} |",
        "",
        *(_tracking_rows(arr, params, curves, drift, calc, inf) if params.get("refit_min") else []),
        "| Switch time | Median chip | Worst chip | Status |",
        "|---|---|---|---|",
        (f"| ε_A back under {params['settle_thr3']:.0%} (gate line), no overdrive | {np.median(settle_ms):.3g} ms ({np.median(arr['settle_a3_worst_tau_f0']):.2f} τ) | "
        f"{settle_ms.max():.3g} ms | {calc} + {inf} |"),
        (f"| ε_A back under {params['settle_thr3']:.0%}, overdrive ×{od['best_f']:g} | {np.median(od['settle_od_ms']):.3g} ms "
        f"({np.median(arr['settle_a3_worst_tau_' + _fkey(od['best_f'])]):.2f} τ) | {od['settle_od_ms'].max():.3g} ms | {calc} + {inf} |"),
        (f"| ε_A back under {params['settle_thr1']:.0%}, no overdrive | {np.median(arr['settle_a1_worst_tau_f0']) * tau_ms:.3g} ms | "
        f"{arr['settle_a1_worst_tau_f0'].max() * tau_ms:.3g} ms | {calc} + {inf} |"),
        (f"| ε_A back under {params['settle_thr1']:.0%}, overdrive ×{od['best_f']:g} | {np.median(arr['settle_a1_worst_tau_' + _fkey(od['best_f'])]) * tau_ms:.3g} ms | "
        f"{arr['settle_a1_worst_tau_' + _fkey(od['best_f'])].max() * tau_ms:.3g} ms | {calc} + {inf} |"),
        (f"| ε_B back under {params['settle_thr1']:.0%}, no overdrive | {np.median(arr['settle_b1_worst_tau_f0']) * tau_ms:.3g} ms | "
        f"{arr['settle_b1_worst_tau_f0'].max() * tau_ms:.3g} ms | {calc} + {inf} |"),
        "",
        "| Overdrive factor | Switch to the gate line, median chip | Worst chip | Status |",
        "|---|---|---|---|",
    ]
    for f in OVERDRIVE:
        x = arr[f"settle_a3_worst_tau_{_fkey(f)}"] * tau_ms
        out.append(f"| {'none' if f == 0 else f'×{f:g}'} | {np.median(x):.3g} ms | {x.max():.3g} ms | {calc} + {inf} |")
    out += [""]
    if _cooling_limited(arr):
        out += [("Every overdrive factor from ×1 up gives the same switch time: the switch is **cooling-limited**. In almost every transition "
                 "some heater must drop a lot of power; drive cannot go below zero, so that heater cools passively at τ whatever the factor. "
                 "A larger factor only speeds the rising heaters, which already finish first. A differential θ pair (P_a + P_b constant, "
                 "heat moved between arms) would cool actively; "
                 + ("the table below models it **[inference]**." if "diff_theta" in od else
                    "a pack with `differential_theta: true` in design.yaml has S-5 model it **[inference]**.")), ""]
    if "diff_theta" in od:
        out += _differential_rows(od, params, settle_ms, tau_ms, calc, inf)
    if "clamp" in od:
        out += _clamp_rows(od, params, tau_ms, calc, inf)
    gname = od["gate"] or "A settling gate"
    out += [
        (f"**{gname} passes for τ < {od['tau_max']['none']:.3g} ms** without overdrive and τ < {od['tau_max']['od']:.3g} ms with overdrive "
         f"×{od['best_f']:g} (the {od['line_ms']:g} ms line divided by the worst chip's switch time in τ units; the τ-unit time does not "
         "depend on the corner)."
         + (f" This pack has differential θ heaters, so the gate row judges the pair (τ < {od['diff_theta']['tau_max']:.3g} ms with "
            f"overdrive ×{od['diff_theta']['best_f']:g}); the single-heater numbers are beside it." if "diff_theta" in od else "")),
    ]
    if gates:
        out += ["", "| Gate | Predicted | Threshold | Verdict | Status |", "|---|---|---|---|---|"]
        out += [f"| {g['gate']} | {g['predicted']} | {g['threshold']} | {g['verdict']} | {tag(g['status'])} |"
                for g in gates]
    out += [
        "",
        "The settling time scales with τ: the switch time in units of τ is set by how far the phases move and how much error the gate allows, "
        "so the corner value of τ moves the settling gate directly."
        + (f" The settling gate is judged on its {od['line_ms']:g} ms line for the {params['variant']} heater." if od["gate_variant"] else ""),
        *footer(label),
    ]
    return "\n".join(out)


def _clamp_rows(od, params, tau_ms, calc, inf) -> list[str]:
    """Switch time and pulse peak with and without the measured overdrive envelope as a driver clamp."""
    c = od["clamp"]
    lit = "**[literature]**"
    safe = f"{c['p_safe']:g} mW" if c["p_safe"] else "none in the pack"
    amp_binds = c["p_max"] < c.get("p_channel", c["p_max"])
    head = (f"**Driver clamp.** A measured overdrive envelope (arXiv:2608.12943, a standard SiN heater, τ ≈ 21 µs) is a pulse at "
            f"{(c['v_pct'] or 1) * 100:.0f} % of the DC safe voltage for at most 10 µs: about 3× faster, τ unchanged; a 1 µs pulse at 2.9× "
            f"destroyed the heater {lit}. Destructive limit for the {params['variant']} heater: {safe}. ")
    if c["width_us"] is not None:
        head += (f"Here the clamp holds the pulse to {c['p_max']:.0f} mW and {c['width_us']:g} µs, which is {c['width_tau']:.3g} τ at τ {tau_ms:g} ms; "
                 f"{'both bind' if amp_binds else 'the width binds, the amplitude stays under the channel ceiling'}. "
                 f"Applying a width measured on another heater to this one is our assumption **[inference]**.")
    else:
        head += (f"The bench gives no pulse width for the {params['variant']} heater, so the clamp is amplitude only: the pulse is held to "
                 f"{c['p_max']:.0f} mW ({(c['v_pct'] or 1) * 100:.0f} %² of {safe}), "
                 f"{'below' if amp_binds else 'at'} the channel's {c.get('p_channel', c['p_max']):.0f} mW, for as long as it needs **[inference]**.")
    rows = [
        head,
        "",
        "| Overdrive | Switch, unclamped (median chip) | Switch, clamped (median chip) | Peak pulse, unclamped | Peak pulse, clamped | Status |",
        "|---|---|---|---|---|---|",
    ]
    for f, (ms_u, ms_c, pk_u, pk_c) in c["per_f"].items():
        rows.append(f"| ×{f:g} | {ms_u:.3g} ms | {ms_c:.3g} ms | {pk_u:.0f} mW | {pk_c:.0f} mW | {calc} |")
    margin = ""
    if c["p_safe"]:
        worst_u = max(v[2] for v in c["per_f"].values())
        margin = (f" Against the {c['p_safe']:g} mW limit: the largest DC drive is {c['peak_dc_mw']:.0f} mW ({c['peak_dc_mw'] / c['p_safe']:.2f}×), "
                  f"the largest unclamped pulse {worst_u:.0f} mW ({worst_u / c['p_safe']:.2f}×).")
    return rows + ["", (f"With the clamp the best factor is ×{c['best_f']:g}: {np.median(c['ms']):.3g} ms median, {c['ms'].max():.3g} ms worst, "
                   f"settling yield {c['yield']:.0%} against the {od['line_ms']:g} ms line.{margin}"), ""]


def _differential_rows(od, params, settle_ms, tau_ms, calc, inf) -> list[str]:
    """Switch time with single heaters against differential pairs, each with its best overdrive."""
    d1, d2 = od["diff_theta"], od["diff_all"]
    rows = [("Differential heaters (P_a + P_b constant, phase ∝ P_a − P_b). A step down heats the other filament, "
            "so overdrive also speeds the steps that a single heater can only take by cooling. Without overdrive a pair settles at τ like a "
            "single heater. Crosstalk is kept as for single heaters **[inference]**."), "",
            "| Heaters | Best overdrive | Switch to the gate line, median chip | Worst chip | In τ units | Gate passes for τ below | Status |",
            "|---|---|---|---|---|---|---|",
            (f"| Single, no overdrive | — | {np.median(settle_ms):.3g} ms | {settle_ms.max():.3g} ms | "
            f"{np.median(settle_ms) / tau_ms:.2f} | {od['tau_max']['none']:.3g} ms | {calc} + {inf} |"),
            (f"| Single, overdrive | ×{od['best_f']:g} | {np.median(od['settle_od_ms']):.3g} ms | {od['settle_od_ms'].max():.3g} ms | "
            f"{np.median(od['settle_od_ms']) / tau_ms:.2f} | {od['tau_max']['od']:.3g} ms | {calc} + {inf} |")]
    for name, d in (("Differential θ (as the pack has it), overdrive", d1), ("Differential θ and φ, overdrive (a hypothetical)", d2)):
        rows.append(f"| {name} | ×{d['best_f']:g} | {np.median(d['ms']):.3g} ms | {d['ms'].max():.3g} ms | {np.median(d['tau_units']):.2f} | "
                    f"{d['tau_max']:.3g} ms | {calc} + {inf} |")
    per = " · ".join(f"×{f:g}: {v:.3g} ms" for f, v in d1["per_f"].items())
    lim = ("the φ heaters, still single, now set the switch time" if np.median(d2["ms"]) < 0.9 * np.median(d1["ms"]) else
           "θ and φ pairs give about the same time, so the φ heaters are not the limit")
    return rows + ["", (f"Differential θ by overdrive factor: {per}. With θ and φ both differential the switch is {np.median(d2['ms']):.3g} ms; "
                   f"{lim}."), ""]


def tracking_table(arr: dict, intervals: tuple[int, ...], thr: float) -> dict:
    """Median worst ε_A per (rate, interval), the longest interval tried that keeps ``thr``, and the (rate × interval)²
    scaling from the reference interval (10 min if tried, else the shortest) for comparison."""
    ref = 10 if 10 in intervals else intervals[0]
    out = {}
    for r in TRACK_RATES:
        med = {n: float(np.median(arr[f"track_max_r{r:g}_n{n}"])) for n in intervals}
        keeps = [n for n in intervals if med[n] < thr]
        out[r] = {"med": med, "longest": max(keeps) if keeps else None,
                  "scaled": ref * np.sqrt(thr / med[ref]) if med[ref] > 0 else float("inf")}
    return {"ref": ref, "rates": out}


def _tracking_rows(arr, params, curves, drift, calc, inf) -> list[str]:
    """Worst ε_A by drift rate and recalibration interval; the longest interval that keeps the calibration line."""
    intervals, thr = params["refit_min"], params["cal_thr"]
    cal = params["cal_gate"] or "the calibration line"
    tt = tracking_table(arr, intervals, thr)
    n = tt["ref"]
    rows = [(f"Drift tracking: the method recalibrates φ₀ every n min from {TRACK_SETTINGS} power matrices and the drive is re-derived; "
            "couplers, Pπ and crosstalk are held. The drift gate above is judged without tracking, as the gate says; this table is beside it. "
            f"Each cell is the worst ε_A over {MINUTES} min, median chip."), "",
            "| Linear drift rate | " + " | ".join(f"Recalibrate every {k} min" for k in intervals)
            + f" | Longest interval that keeps {cal} ({thr:.0%}) for the hour | Scaled from {n} min, (rate × interval)² | Status |",
            "|---|" + "---|" * len(intervals) + "---|---|---|"]
    meds, agree = [], []
    for r in TRACK_RATES:
        t = tt["rates"][r]
        meds.append(t["med"][n])
        longest = (f"< {intervals[0]} min" if t["longest"] is None else
                   f"≥ {t['longest']} min" if t["longest"] == intervals[-1] else f"{t['longest']} min")
        rows.append(f"| {r:g} mrad/min | " + " | ".join(pct(t["med"][k]) for k in intervals)
                    + f" | {longest} | ≈ {t['scaled']:.0f} min | {calc} + {inf} |")
        grid = [k for k in intervals if k <= t["scaled"]]      # the scaling holds when it picks the same interval as the runs
        agree.append((max(grid) if grid else None) == t["longest"])
    above = [i for i, m in enumerate(meds) if m >= thr]
    if not above:
        msg = f"Tracking every {n} min keeps {cal} for the hour up to {TRACK_RATES[-1]:g} mrad/min, the highest rate tried."
    elif above[0] == 0:
        msg = f"Tracking every {n} min does not keep {cal} even at {TRACK_RATES[0]:g} mrad/min."
    else:
        i = above[0]
        r0, r1, m0, m1 = TRACK_RATES[i - 1], TRACK_RATES[i], meds[i - 1], meds[i]
        r_cross = r0 + (r1 - r0) * (thr - m0) / (m1 - m0) if m1 != m0 else r1
        msg = (f"**Tracking every {n} min keeps {cal} for the hour up to ≈ {r_cross:.1f} mrad/min** "
               f"(without tracking: {pct(float(np.median(curves['a_lin'][:, MINUTES])))} after {MINUTES} min at {drift:g} mrad/min).")
    if len(intervals) > 1:
        msg += (f" The (rate × interval)² scaling from {n} min {'held' if all(agree) else 'did not hold'}: it picks the same interval as the "
                f"runs at {sum(agree)} of {len(agree)} rates.")
    return rows + ["", msg, ""]


def main(argv: list[str] | None = None) -> int:
    parser = study_parser(STUDY_ID, TITLE, seeds="1000:50")
    parser.add_argument("--targets", type=int, default=100, help="Haar-random targets per chip")
    parser.add_argument("--refit-min", default="0",
                        help="drift tracking: recalibrate φ₀ every N minutes, or several as 5,10,30, and report it beside the "
                             "result without tracking; 0 = off")
    args = parse_study_args(parser, argv)
    parse_seeds(parser, args)
    try:
        refit_intervals(args.refit_min)
    except ValueError:
        parser.error(f"--refit-min {args.refit_min!r}: expected minutes, as 10 or 5,10,30")
    meta = RunMeta.of(args)
    return run_corners(args, lambda c: run(args.pack_name, c, args.pack_root, args.results, args.pdk, args.seeds, args.targets,
                                           args.workers, args.refit_min, meta=meta), STUDY_ID)


if __name__ == "__main__":
    sys.exit(main())
