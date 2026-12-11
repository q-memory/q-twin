"""S-7 Sensitivity.

Every study reads one pack (``--pack-dir <folder>`` or ``--design <name>``). Output:
``<results>/s7/<run_id>/`` with ``results.h5``, ``results.csv``, ``effects.csv``, ``run.log``,
``report.md`` and ``fig_tornado.svg``. S-7 scores no gate itself: its verdict is INFO.

One input at a time is set to a low and a high value while everything else stays at nominal; the
change in each gate quantity is expressed as a fraction of that gate's threshold, and the inputs are
ranked by their largest such effect. The gates are those the pack gives the other studies, matched by
name (``_run.GATE_WORDS``): the fibre-to-fibre loss gate of S-1, the calibration gate of S-2, and the
drift-error and settling gates of S-5. A quantity without a gate is judged on a default line, which
the report marks **[inference]**.

* Chip inputs (split spread, Pπ nominal and spread, crosstalk level, crosstalk estimate error,
  read-out noise) re-run the chip: S-2 calibration, programming, then ε_A after calibration, ε_A after
  30 min of linear drift and the worst switch to the calibration gate's max line in units of τ. The
  same seeds are used for every setting, so the differences are not chip-to-chip noise. Reduced load:
  8 chips and 20 targets per setting by default.
* Drift rate and τ only scale a result: drift is evaluated at three rates on the nominal chips; the
  switch time is the τ-unit time times τ.
* Loss inputs (edge coupler, propagation, MMI excess loss, pigtails) change only the fibre-to-fibre
  loss, summed as S-1 does; only when the pack gives a per-element path.

Ranges: the pack's design range where there is one; otherwise a factor of the pack value, marked
**[inference]** in the report.
"""

from __future__ import annotations

import os

for _v in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_v, "1")

import csv
import sys
import time
from datetime import datetime
from pathlib import Path

import numpy as np

from qmemory_sim import calibration, mesh, thermal
from qmemory_sim.labels import EvidenceLabel, Verdict, worst_label
from qmemory_sim.packs import load_pack

from ._chip import (
    SETTLE_GRID,
    bench_values,
    calibrate_chip,
    calibration_note,
    calibration_row,
    chip_params,
    haar_targets,
    mesh_columns,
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
    FIBRE_TO_FIBRE,
    SETTLING,
    Inputs,
    RunMeta,
    chart,
    finish_root,
    footer,
    gate_for,
    gate_numbers,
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
    write_h5,
)

STUDY_N = 7
STUDY_ID = "S-7"
TITLE = "Sensitivity"
DRIFT_MINUTES = 30
LOSS_KEYS = ("edge_coupler_db", "propagation_db_per_cm", "path_length_cm", "mmi_excess_loss_db", "pigtails_db")
#: The quantities S-7 moves: key, the study whose gate sets the line, the quantity it asks for, the default line.
QUANTITIES = {
    "loss": ("S-1", FIBRE_TO_FIBRE, 4.0, "fibre-to-fibre loss, dB", "dB"),
    "cal": ("S-2", CALIBRATION_ERROR, 1.0, "ε_A mean after calibration", "%"),
    "drift": ("S-5", DRIFT_ERROR, 2.0, f"ε_A after {DRIFT_MINUTES} min drift", "%"),
    "settle": ("S-5", SETTLING, 1.0, "worst switch, ms", "ms"),
}


# --------------------------------------------------------------------------- one chip


def chip_run(job: tuple[str, str, int, dict]) -> dict:
    """One chip at one setting: ε_A after calibration, after drift at several rates, and the worst switch in τ units."""
    name, side, seed, p = job
    chip = calibrate_chip(seed, p)
    rng, h = chip.rng, 2 * len(chip.pairs)
    u_th = haar_targets(chip.modes, p["targets"])
    power = np.array([chip.program(u) for u in u_th])
    a0, b0 = scores(chip, chip.measure(power), u_th)
    signs = rng.choice([-1.0, 1.0], h)
    drift = {}
    for rate in p["drift_rates"]:
        a, _ = scores(chip, chip.measure(power, signs * rate / 1000 * DRIFT_MINUTES), u_th)
        drift[f"a30_r{rate:g}"] = float(a.mean())
    err = np.zeros((len(SETTLE_GRID), len(u_th) - 1))
    for k, t in enumerate(SETTLE_GRID):
        err[k], _ = scores(chip, chip.measure(thermal.settled_power(power[:-1], power[1:], t, 1.0)), u_th[1:])
    settle = max(settle_time(err[:, j], p["settle_thr"]) for j in range(err.shape[1]))
    return {"input": name, "side": side, "seed": seed, "a_mean": float(a0.mean()), "b_mean": float(b0.mean()),
            "settle_tau": float(settle), "fit_rms_rel": float(chip.report.rms_rel), **drift}


# --------------------------------------------------------------------------- settings


def _chip_settings(base: dict, ppi_nom: float, ppi_spread: float, spread_range: tuple[float, float],
                   spread_basis: str) -> list[tuple[str, str, dict, str, str]]:
    """(name, side, params, value text, range basis) for every chip input at low and high."""

    def with_ppi(nom, sp):
        return {"ppi_lo": nom * (1 - sp), "ppi_hi": nom * (1 + sp)}

    lo, hi = spread_range
    xt, xe, nr = base["xt"], base["xt_err"], base["noise_rel"]
    return [
        ("Split spread", "low", {"spread": lo / 100}, f"± {lo:g} %", spread_basis),
        ("Split spread", "high", {"spread": hi / 100}, f"± {hi:g} %", spread_basis),
        ("Pπ, nominal", "low", with_ppi(base["ppi_lo_range"], ppi_spread), f"{base['ppi_lo_range']:g} mW", base["ppi_basis"]),
        ("Pπ, nominal", "high", with_ppi(base["ppi_hi_range"], ppi_spread), f"{base['ppi_hi_range']:g} mW", base["ppi_basis"]),
        ("Pπ, within-die spread", "low", with_ppi(ppi_nom, ppi_spread / 2), f"± {ppi_spread * 50:g} %", "× 0.5 [inference]"),
        ("Pπ, within-die spread", "high", with_ppi(ppi_nom, ppi_spread * 2), f"± {ppi_spread * 200:g} %", "× 2 [inference]"),
        ("Thermal crosstalk", "low", {"xt": xt / 2}, f"{xt * 50:g} %", "× 0.5 [inference]"),
        ("Thermal crosstalk", "high", {"xt": xt * 2}, f"{xt * 200:g} %", "× 2 [inference]"),
        ("Crosstalk estimate error", "low", {"xt_err": xe * 0.3}, f"{xe * 30:g} %", "× 0.3 [inference]"),
        ("Crosstalk estimate error", "high", {"xt_err": xe * 2}, f"{xe * 200:g} %", "× 2 [inference]"),
        ("Read-out noise", "low", {"noise_rel": nr * 0.3}, f"{nr * 0.3:.1e}", "× 0.3 [inference]"),
        ("Read-out noise", "high", {"noise_rel": nr * 3}, f"{nr * 3:.1e}", "× 3 [inference]"),
    ]


def _lines(pack) -> dict[str, dict]:
    """For each quantity, the gate that sets its line (or none) and the line."""
    out = {}
    for key, (study, quantity, default, *_rest) in QUANTITIES.items():
        g = gate_for(pack.gates, study, quantity)
        out[key] = {"gate": g, "label": g.id if g else f"{quantity} (no gate)", "default": g is None, "default_line": default}
    return out


# --------------------------------------------------------------------------- run


def run(design: str, corner: str, designs: Path, results: Path, pdk: str | None = None,
        seeds: str = "1000:8", targets: int = 20, workers: int = 4, meta: RunMeta | None = None) -> Path:
    """One S-7 run of pack ``design`` under ``designs``; ``pdk`` as ``--pdk``."""
    started = time.monotonic()
    pack = load_pack(designs, design)
    adapter = open_adapter(pdk, pack)
    inp = Inputs(pack, corner, adapter)
    base_seed, count = seed_range(seeds)
    bench = bench_values()
    choice = calibration.choose(pack.calibration_method)
    params = chip_params(pack, inp, bench, max(targets, 2), True, choice)

    variant = params["variant"]
    ppi_leaf = inp.leaf("heaters", "p_pi_mW" if inp.find("heaters", "p_pi_mW") else f"p_pi_{variant}_mW")
    ppi_nom = (params["ppi_lo"] + params["ppi_hi"]) / 2
    ppi_spread = float(ppi_leaf.spread_pct or 0) / 100
    if ppi_leaf.is_range:
        (params["ppi_lo_range"], params["ppi_hi_range"]), params["ppi_basis"] = ppi_leaf.value, "pack design range"
    else:
        (params["ppi_lo_range"], params["ppi_hi_range"]), params["ppi_basis"] = (ppi_nom / 2, ppi_nom * 2), "× 0.5, × 2 [inference]"
    spread_leaf = inp.find("optics", "mmi_split_spread_pct") or inp.find("optics", "coupler_spread_pct")
    if spread_leaf is not None and spread_leaf.is_range:
        spread_range, spread_basis = tuple(spread_leaf.value), "pack design range"
    else:
        spread_range, spread_basis = (params["spread"] * 50, params["spread"] * 200), "× 0.5, × 2 [inference]"
    drift = number(inp.value("heaters", "drift_mrad_per_min"))
    params["drift_rates"] = (drift / 2, drift, drift * 2)
    tau_ms = response_tau_ms(inp, variant)
    tau_leaf = next(inp.leaf("heaters", k) for k in (f"response_{variant}_ms", f"response_{variant}_us", "response_us", "response_ms")
                    if inp.find("heaters", k))
    tau_scale = 1e-3 if tau_leaf.key.endswith("_us") else 1.0
    tau_range = tuple(x * tau_scale for x in tau_leaf.value) if tau_leaf.is_range else (tau_ms / 2, tau_ms * 2)
    tau_basis = "pack design range" if tau_leaf.is_range else "× 0.5, × 2 [inference]"

    lines = _lines(pack)
    cal_nums = gate_numbers(lines["cal"]["gate"].threshold) if lines["cal"]["gate"] else []
    cal_nums = cal_nums or [QUANTITIES["cal"][2], 3 * QUANTITIES["cal"][2]]
    params["settle_thr"] = (cal_nums[1] if len(cal_nums) > 1 else 3 * cal_nums[0]) / 100
    thr = {"cal": cal_nums[0] / 100}
    g = lines["loss"]["gate"]
    thr["loss"] = (gate_numbers(g.threshold.split(";")[0].split("(")[0]) or [QUANTITIES["loss"][2]])[0] if g else QUANTITIES["loss"][2]
    g = lines["drift"]["gate"]
    thr["drift"] = ((gate_numbers(g.threshold) or [QUANTITIES["drift"][2]])[0] if g else QUANTITIES["drift"][2]) / 100
    g = lines["settle"]["gate"]
    thr["settle"] = settling_line_ms(g.threshold, variant)[0] if g else QUANTITIES["settle"][2]

    settings = [("nominal", "nominal", {}, "", "")] + _chip_settings(params, ppi_nom, ppi_spread, spread_range, spread_basis)
    jobs = [(name, side, base_seed + i, {**params, **over}) for name, side, over, _, _ in settings for i in range(count)]

    now = datetime.now()
    d = run_dir(results, STUDY_N, pack.name, corner, now)
    label = worst_label([inp.worst()] + [status_label(v[1]) for v in bench.values()] + [EvidenceLabel("target", True)])
    root = root_attrs(pack, adapter, corner, label, f"{base_seed}:{count}", started, now, calibration=choice,
                      study=STUDY_ID, run_id=d.name, meta=meta)
    with open(d / "run.log", "w", encoding="utf-8") as log:
        log.write(f"{now:%Y-%m-%d %H:%M:%S} {STUDY_ID} {pack.name} v{pack.version} corner {corner} PDK {adapter.name} {adapter.version}\n")
        log.write(f"{len(settings)} settings × {count} chips × {params['targets']} targets = {len(jobs)} chip runs; calibration {choice.name}"
                  + (f" (the pack names {choice.requested})" if choice.fallback else "") + "\n")
        log.flush()

        def line(r):
            log.write(f"{r['input']} {r['side']} seed {r['seed']}: A {r['a_mean']:.3%}, A30 {r[f'a30_r{drift:g}']:.3%}, "
                      f"switch {r['settle_tau']:.2f} τ\n")
            log.flush()

        rows = run_chips(d, root, chip_run, jobs, workers, "chip runs", log=line, log_error=log.write)
    return _finish(d, pack, adapter, inp, corner, root, rows, settings, params, thr, lines, drift, tau_ms, tau_range, tau_basis,
                   choice, label, started, count)


def _loss_effects(inp: Inputs, thr: float, gate: str) -> list[dict]:
    """Fibre-to-fibre loss as S-1 sums it, one loss input at a time; none when the pack gives no per-element path."""
    if not all(inp.find("optics", k) for k in LOSS_KEYS):
        return []
    cols = mesh_columns(inp.pack.design)
    n_long = mesh.longest_path_mzis(int(inp.pack.design["modes"]), cols)
    v = {k: number(inp.value("optics", k)) for k in LOSS_KEYS}

    def total(x):
        return 2 * x["edge_coupler_db"] + x["propagation_db_per_cm"] * x["path_length_cm"] + n_long * 2 * x["mmi_excess_loss_db"] + x["pigtails_db"]

    nominal = total(v)
    # the edge coupler spans the pack's best and weak corners when it gives them, else 0.5 dB and 2.0 dB [inference]
    ec = inp.leaf("optics", "edge_coupler_db")
    ec_lo, ec_hi = (number(ec.corners[c]) if c in ec.corners else dflt for c, dflt in (("best", 0.5), ("weak", 2.0)))
    ec_basis = "; ".join(f"pack {c} corner {number(ec.corners[c]):g} dB" if c in ec.corners else f"{dflt:g} dB [inference]"
                         for c, dflt in (("best", 0.5), ("weak", 2.0)))
    prop, mmi = v["propagation_db_per_cm"], v["mmi_excess_loss_db"]
    ranges = [
        ("Edge coupler, per facet", "edge_coupler_db", ec_lo, ec_hi, ec_basis, "dB"),
        ("Propagation loss", "propagation_db_per_cm", prop * 0.5, prop * 3, "× 0.5, × 3 [inference]", "dB/cm"),
        ("MMI excess loss", "mmi_excess_loss_db", mmi * 0.5, mmi * 2, "× 0.5, × 2 [inference]", "dB"),
        ("Array pigtails, connectors", "pigtails_db", 0.2, 0.5, "[inference]", "dB"),
    ]
    out = []
    for name, key, lo, hi, basis, unit in ranges:
        lo_v, hi_v = total({**v, key: lo}), total({**v, key: hi})
        out.append({"input": name, "gate": gate, "quantity": QUANTITIES["loss"][3], "low": f"{lo:g} {unit}", "high": f"{hi:g} {unit}",
                    "basis": basis, "nominal_q": nominal, "low_q": lo_v, "high_q": hi_v,
                    "effect": max(abs(lo_v - nominal), abs(hi_v - nominal)) / thr, "unit": "dB"})
    return out


def _finish(d, pack, adapter, inp, corner, root, rows, settings, params, thr, lines, drift, tau_ms, tau_range, tau_basis,
            choice, label, started, count) -> Path:
    def med(name, side, key):
        return float(np.median([r[key] for r in rows if r["input"] == name and r["side"] == side]))

    nom = {k: med("nominal", "nominal", k) for k in ("a_mean", "b_mean", "settle_tau", f"a30_r{drift:g}")}
    effects = []
    quantities = [("cal", "a_mean", 1.0), ("drift", f"a30_r{drift:g}", 1.0), ("settle", "settle_tau", tau_ms)]
    seen = []
    for name, _side, _over, _txt, basis in settings[1:]:
        if name in seen:
            continue
        seen.append(name)
        lo_txt = next(t for n, s, _, t, _ in settings if n == name and s == "low")
        hi_txt = next(t for n, s, _, t, _ in settings if n == name and s == "high")
        for q, key, scale in quantities:
            lo_q, hi_q, nq = med(name, "low", key) * scale, med(name, "high", key) * scale, nom[key] * scale
            effects.append({"input": name, "gate": lines[q]["label"], "quantity": QUANTITIES[q][3], "low": lo_txt, "high": hi_txt,
                            "basis": basis, "nominal_q": nq, "low_q": lo_q, "high_q": hi_q,
                            "effect": max(abs(lo_q - nq), abs(hi_q - nq)) / thr[q], "unit": QUANTITIES[q][4]})
    # drift rate: three rates on the nominal chips
    r_lo, r_hi = params["drift_rates"][0], params["drift_rates"][2]
    q = {r: med("nominal", "nominal", f"a30_r{r:g}") for r in params["drift_rates"]}
    effects.append({"input": "Drift rate", "gate": lines["drift"]["label"], "quantity": QUANTITIES["drift"][3], "low": f"{r_lo:g} mrad/min",
                    "high": f"{r_hi:g} mrad/min", "basis": "÷ 2, × 2 of the pack's planning rate [inference]", "nominal_q": q[drift],
                    "low_q": q[r_lo], "high_q": q[r_hi], "effect": max(abs(q[r_lo] - q[drift]), abs(q[r_hi] - q[drift])) / thr["drift"],
                    "unit": "%"})
    # τ: the τ-unit switch time times τ
    st = nom["settle_tau"]
    effects.append({"input": "Heater response τ", "gate": lines["settle"]["label"], "quantity": QUANTITIES["settle"][3],
                    "low": f"{tau_range[0]:g} ms", "high": f"{tau_range[1]:g} ms", "basis": tau_basis, "nominal_q": st * tau_ms,
                    "low_q": st * tau_range[0], "high_q": st * tau_range[1],
                    "effect": max(abs(st * tau_range[0] - st * tau_ms), abs(st * tau_range[1] - st * tau_ms)) / thr["settle"], "unit": "ms"})
    loss = _loss_effects(inp, thr["loss"], lines["loss"]["label"])
    effects += loss

    by_input = {}
    for e in effects:
        if e["effect"] > by_input.get(e["input"], {"effect": -1})["effect"]:
            by_input[e["input"]] = e
    ranked = sorted(by_input.values(), key=lambda e: -e["effect"])
    top3 = [e["input"] for e in ranked[:3]]

    with open(d / "results.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(sorted(rows, key=lambda r: (r["input"], r["side"], r["seed"])))
    with open(d / "effects.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(effects[0]))
        w.writeheader()
        w.writerows(sorted(effects, key=lambda e: -e["effect"]))
    _figure(d, pack, corner, ranked)
    summary = (f"{pack.name}: top inputs " + ", ".join(f"{e['input']} ({e['gate']}, {e['effect']:.0%} of the threshold)" for e in ranked[:3])
               + "; " + ("ideal calibration." if choice.name == calibration.IDEAL else f"calibration {choice.name}."))
    (d / "report.md").write_text(_report(pack, adapter, inp, corner, effects, ranked, params, thr, lines, drift, tau_ms, choice, label,
                                         count, bool(loss)), encoding="utf-8")
    # S-7 ranks inputs and judges no gate of its own: N/A (B§3.5 allows no INFO verdict)
    finish_root(root, started, Verdict.NA, summary, progress=f"{len(rows)} of {len(rows)} chip runs", top_inputs=top3)
    figure = chart("bars", [e["input"] for e in ranked[:6]], title="Largest effect of each input, as a share of its gate's threshold",
                   x_label="input", y_label="effect", unit="%", better="lower")
    write_h5(d / "results.h5", root, [], summary=summary_attrs(summary, label, [round(e["effect"] * 100, 1) for e in ranked[:6]], figure))
    return d


def _figure(d, pack, corner, ranked):
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    from theme.report_style import RC_PARAMS, SERIES

    plt.rcParams.update(RC_PARAMS)
    gates = sorted({e["gate"] for e in ranked})
    colour = {g: SERIES[i % len(SERIES)] for i, g in enumerate(gates)}
    fig, ax = plt.subplots(figsize=(7.2, 0.42 * len(ranked) + 1.2))
    names = [e["input"] for e in ranked][::-1]
    vals = [e["effect"] * 100 for e in ranked][::-1]
    cols = [colour[e["gate"]] for e in ranked][::-1]
    ax.barh(names, vals, color=cols)
    for i, e in enumerate(ranked[::-1]):
        ax.text(vals[i], i, f"  {e['gate']}", va="center", fontsize=8)
    ax.set_xlabel("largest change of a gate quantity, % of that gate's threshold")
    ax.set_title(f"{pack.name}, {corner}: what moves the gates", fontsize=10, loc="left")
    fig.tight_layout()
    fig.savefig(d / "fig_tornado.svg")
    plt.close(fig)


def _fmt(e, x):
    return f"{x:.3g} {e['unit']}" if e["unit"] != "%" else pct(x)


def _report(pack, adapter, inp, corner, effects, ranked, params, thr, lines, drift, tau_ms, choice, label, count, has_loss) -> str:
    t, calc, inf = tag("target"), tag("calculated"), tag("inference")
    out = [
        f"# {STUDY_ID} · {TITLE}, {pack.name}",
        "",
        f'Which inputs move the gate quantities most, one input at a time over its range, for pack {pack.name} at the {corner} corner.',
        "",
        "## Question",
        "",
        "Which inputs decide the gates, so that the measurements and the foundry questions can be put in order?",
    ]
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
        f"| Chips per setting, targets per chip | {count}, {params['targets']} (the same seeds for every setting) | {t} + {inf} | reduced load for a sensitivity scan |",
        f"| Drift rate, τ at nominal | {drift:g} mrad/min, {tau_ms:g} ms | {t} | pack |",
    ]
    for key, ln in lines.items():
        g = ln["gate"]
        line = f"{thr[key]:.0%}" if QUANTITIES[key][4] == "%" else f"{thr[key]:g} {QUANTITIES[key][4]}"
        out.append(f"| Line for {QUANTITIES[key][3]} | {line} | " + (f"{t} | gate {g.id}, given to {QUANTITIES[key][0]} |" if g else
                   f"{t} + {inf} | no gate in the pack; a default line |"))
    out += [
        "",
        "## Method",
        "",
        ("This study moves your pack's inputs one at a time to a low and a high value and ranks them by how "
         'much each one moves the results your gates judge. It judges no gate of its own, so its verdict is '
         'N/A: the ranking shows which inputs matter most.'),
        "",
        "### Step by step",
        "",
        "1. Nominal: every input at the pack value. Then one input at a time at a low and a high value (ranges in the table below).",
        (f"2. Chip inputs re-run the chips: S-2 calibration and programming (mean ε_A), ε_A after {DRIFT_MINUTES} min of linear drift, and the "
        "worst switch to the calibration gate's max line. Drift rate and τ scale results of the nominal chips; loss inputs change only the "
        "S-1 loss sum."),
        ("3. Effect = the larger of |low − nominal| and |high − nominal|, as a fraction of that gate's threshold. An input is ranked by its "
        "largest effect over the gates."),
        "",
        "## Result",
        "",
        "![Figure 1](fig_tornado.svg)",
        "",
        f"**Top three inputs: {', '.join(e['input'] for e in ranked[:3])}.**",
        "",
        "| Rank | Input | Gate | Quantity | Low → high | Nominal | At low | At high | Effect, % of threshold | Range basis | Status |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for i, e in enumerate(ranked, 1):
        out.append(f"| {i} | {e['input']} | {e['gate']} | {e['quantity']} | {e['low']} → {e['high']} | {_fmt(e, e['nominal_q'])} | "
                   f"{_fmt(e, e['low_q'])} | {_fmt(e, e['high_q'])} | {e['effect']:.1%} | {e['basis']} | {calc} + {inf} |")
    out += [
        "",
        "Every input against every gate it touches:",
        "",
        "| Input | Gate | Nominal | At low | At high | Effect | Status |",
        "|---|---|---|---|---|---|---|",
    ]
    for e in sorted(effects, key=lambda e: (e["input"], e["gate"])):
        out.append(f"| {e['input']} | {e['gate']} | {_fmt(e, e['nominal_q'])} | {_fmt(e, e['low_q'])} | {_fmt(e, e['high_q'])} | "
                   f"{e['effect']:.1%} | {calc} + {inf} |")
    if not has_loss:
        out += ["", ("The pack gives no per-element path (edge coupler, propagation, path length, MMI excess loss and pigtails), so no loss "
                "input is ranked here.")]
    out += [
        "",
        "Ranges marked [inference] are ours; a measured or PDK range replaces them.",
        *footer(label),
    ]
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    parser = study_parser(STUDY_ID, TITLE, seeds="1000:8", seeds_help="base:count, the same chips for every setting", corner_all=False)
    parser.add_argument("--targets", type=int, default=20)
    args = parse_study_args(parser, argv)
    parse_seeds(parser, args)
    meta = RunMeta.of(args)
    return run_corners(args, lambda c: run(args.pack_name, c, args.pack_root, args.results, args.pdk, args.seeds, args.targets,
                                           args.workers, meta=meta), STUDY_ID)


if __name__ == "__main__":
    sys.exit(main())
