"""S-1 Drive envelope and loss.

Every study reads one pack (``--pack-dir <folder>`` or ``--design <name>``) and scores the gates
that the pack's ``gates.yaml`` gives it by ``study:``. Output: ``<results>/s1/<run_id>/`` with
``results.h5`` (root attributes and a ``gates`` group), ``results.csv``, ``report.md`` and
``fig_loss.svg``.

What this version computes, all from pack values:

* the longest input-to-output path in MZIs, from the pack's column list;
* fibre-to-fibre loss along that path: two facets, propagation, MZIs, pigtails;
* loss per MZI from two MMI couplers' excess loss;
* the heater-resistance window in which the driver reaches 2π at the largest Pπ,
  and the DAC phase step at 2π across that window.

Which gate asks for which of these is read from the gate's ``name`` and ``metric`` (see
:func:`quantity_of`); a gate S-1 is given but cannot score is listed in the report.

It is deterministic: no seed enters. A DAC-code sweep at fixed resistance corners waits for a
heater resistance, which no pack holds yet.
"""

from __future__ import annotations

import csv
import math
import sys
import time
from datetime import datetime

from qmemory_sim import mesh, pdk, thermal
from qmemory_sim.labels import Verdict
from qmemory_sim.packs import Gate, load_pack

from . import _run
from ._run import (
    Inputs,
    MissingInput,
    RunMeta,
    chart,
    describe,
    finish_root,
    footer,
    leaf_tag,
    number,
    open_adapter,
    parse_study_args,
    root_attrs,
    run_corners,
    run_dir,
    start_progress,
    study_gates,
    study_parser,
    summary_attrs,
    tag,
    verdict_le,
    worst_verdict,
    write_h5,
)

STUDY_N = 1
STUDY_ID = "S-1"
TITLE = "Drive envelope and loss"

#: What S-1 computes for a gate (the words that ask for each are in ``_run.GATE_WORDS``).
FIBRE_TO_FIBRE = _run.FIBRE_TO_FIBRE
LOSS_PER_MZI = _run.LOSS_PER_MZI
PHASE_RANGE = _run.PHASE_RANGE


def quantity_of(gate: Gate) -> str | None:
    """What a gate asks of S-1, from its ``name`` and ``metric``; ``None`` for a quantity S-1 does not compute."""
    return _run.quantity_of(gate, STUDY_ID)


def _limit(threshold: str) -> float:
    """The number of an upper limit: ``"≤ 4.0 dB (stretch 3.0)"`` → 4.0; the part after ``;`` or ``(`` is a note."""
    return number(threshold.split(";")[0].split("(")[0])


def phase_turns(threshold: str | None, variant: str) -> int:
    """Pπ multiples a phase-range gate asks of a heater variant.

    ``"all reach 2π (undercut); all reach π (standard)"`` gives 2 for undercut and 1 for standard.
    A line that names no variant, or no threshold, asks 2π.
    """
    for part in (threshold or "").split(";"):
        if f"({variant})" in part:
            return 2 if "2π" in part else 1
    return 2


def run(design: str, corner: str, designs, results, pdk_name: str | None = None, meta: RunMeta | None = None):
    """One S-1 run of pack ``design`` under ``designs``; ``pdk_name`` as ``--pdk``; ``meta`` the project and its
    version (``--project``, ``--pack-version``)."""
    started = time.monotonic()
    pack = load_pack(designs, design)
    adapter = open_adapter(pdk_name, pack)
    inp = Inputs(pack, corner, adapter)
    mine = study_gates(pack.gates, STUDY_ID)
    asked = [(g, quantity_of(g)) for g in mine]
    loss_gates = [g for g, q in asked if q == FIBRE_TO_FIBRE]
    phase_gates = [g for g, q in asked if q == PHASE_RANGE]

    # --- topology (design.yaml)
    try:
        cols = mesh.columns_for(pack.design)
    except NotImplementedError as exc:                  # reck, multiport or custom with no columns: exit 5, not a traceback
        raise MissingInput(str(exc)) from None
    modes = int(pack.design["modes"])
    n_mzi = mesh.mzi_count(cols)
    n_long = mesh.longest_path_mzis(modes, cols)

    # --- loss along the longest path (profile.yaml optics). A pack value wins over a PDK value; both are printed.
    budget = [l for l in pack.profile if l.section == "loss_budget" and not l.extra.get("total") and not l.extra.get("after_total")]
    if budget and (inp.find("optics", "edge_coupler_db") is None or inp.find("optics", "path_length_cm") is None):
        # a pack that states its own budget and gives no per-element path is summed as written
        rows = [(l.title, number(inp.value("loss_budget", l.key))) for l in budget]
        per_mzi = None
    else:
        gc = adapter.element("grating_coupler") if pdk.supplies(adapter, "grating_coupler") else None
        edge = number(inp.value_or_pdk("Edge coupler, per facet", "optics", "edge_coupler_db", "edge_coupler",
                                       f"no edge-coupler model; grating coupler {gc.value:g} dB" if gc else ""))
        prop_cm = number(inp.value_or_pdk("Propagation loss", "optics", "propagation_db_per_cm", "straight"))
        length_cm = number(inp.value("optics", "path_length_cm"))
        mmi = number(inp.value_or_pdk("MMI 2×2 loss", "optics", "mmi_excess_loss_db", "mmi2x2"))
        pig = number(inp.value("optics", "pigtails_db"))
        per_mzi = 2 * mmi
        rows = [
            ("Edge coupler in", edge),
            (f"Propagation, {length_cm:g} cm", prop_cm * length_cm),
            (f"Mesh, {n_long} MZIs × {per_mzi:.2f} dB", n_long * per_mzi),
            ("Edge coupler out", edge),
            ("Array pigtails, connectors", pig),
        ]
    total = sum(v for _, v in rows)
    transmission = 10 ** (-total / 10)

    # --- drive envelope (profile.yaml heaters, bench.yaml driver)
    variant = (pack.design.get("cell") or {}).get("theta", {}).get("variant", "standard")
    # Pπ at this corner (a design range resolves by corner); the worst heater sits at the top of the within-die spread
    ppi_key = "p_pi_mW" if inp.find("heaters", "p_pi_mW") else f"p_pi_{variant}_mW"   # one Pπ, or one per variant
    p_pi = number(inp.value("heaters", ppi_key))
    s_pi = inp.spread_frac("heaters", ppi_key)
    p_pi_lo, p_pi_hi = p_pi * (1 - s_pi), p_pi * (1 + s_pi)
    has_driver = inp.find("driver", "i_max_mA", "bench") is not None
    i_max = number(inp.value("driver", "i_max_mA", "bench")) / 1e3 if has_driver else None
    v_max = number(inp.value("driver", "v_max_V", "bench")) if has_driver else None
    bits = int(number(inp.value("driver", "dac_bits", "bench"))) if has_driver else None
    n_heaters = 2 * n_mzi
    if adapter.heater(variant) is None:
        inp.note_missing("Heater R, Pπ, safe current", "Pπ only; no R", "no heater model")
    turns = phase_turns(phase_gates[0].threshold if phase_gates else None, variant)
    ph = "2π" if turns == 2 else "π"
    p_2pi_W = turns * p_pi_hi / 1e3                   # power for the phase range the gate asks of this variant
    # a heater's destructive limit, where the pack gives one for this variant
    safe_key = f"safe_power_{variant}_mW"
    p_safe_mW = number(inp.value("heaters", safe_key)) if inp.find("heaters", safe_key) else None
    window = thermal.resistance_window_ohm(p_2pi_W, i_max, v_max) if has_driver else None
    r_cross = v_max / i_max if has_driver else None
    sweep = []  # resistance, max power, phase step at the gate's phase for the largest Pπ
    if window:
        r_lo, r_hi = window
        for r in sorted({r_lo, math.sqrt(r_lo * r_cross), r_cross, math.sqrt(r_cross * r_hi), r_hi}):
            sweep.append((r, thermal.max_power_W(r, i_max, v_max), thermal.phase_step_rad(turns * math.pi, p_pi_hi / 1e3, r, i_max, bits)))

    # --- gates (the pack's gates.yaml, those with `study: S-1`)
    gates, verdicts, unscored = [], [], []
    status_loss = "+".join(sorted({l.status for l, _ in inp.used if l.section in ("optics", "loss_budget")}))
    for g, q in asked:
        if q is None:
            unscored.append((g, "S-1 computes no quantity this gate names"))
        elif q == FIBRE_TO_FIBRE:
            try:
                v = verdict_le(total, _limit(g.threshold))
            except ValueError:
                unscored.append((g, "its threshold is not one number in dB"))
                continue
            gates.append({"gate": g.id, "pack": pack.name, "corner": corner, "predicted": f"{total:.2f} dB",
                          "threshold": g.threshold, "verdict": v.value, "status": status_loss or "calculated"})
            verdicts.append(v)
        elif q == LOSS_PER_MZI:
            if per_mzi is None:
                unscored.append((g, "the pack states its own loss budget and no per-element path, so no per-MZI loss"))
                continue
            try:
                lim = _limit(g.threshold)
            except ValueError:
                unscored.append((g, "its threshold is not one number in dB"))
                continue
            v = verdict_le(per_mzi, lim)
            pred = f"{per_mzi:.2f} dB per MZI"
            if abs(per_mzi - lim) < 1e-9:
                pred += " (two MMIs at the target equal the limit: no margin by construction; the gate binds the measurement)"
            gates.append({"gate": g.id, "pack": pack.name, "corner": corner, "predicted": pred, "threshold": g.threshold,
                          "verdict": v.value, "status": "target"})
            verdicts.append(v)
        else:  # PHASE_RANGE
            if not has_driver:
                pred, v = "no driver channel in bench.yaml: resistance window not computed", Verdict.INFO
            else:
                pred = f"{ph} for R {window[0]:.0f} Ω – {window[1] / 1e3:.2f} kΩ" if window else f"{ph} unreachable at any R"
                v = Verdict.INFO if window else Verdict.FAIL
            if p_safe_mW is not None:
                lim = verdict_le(p_2pi_W * 1e3, p_safe_mW)       # within 5 % of the limit is AT RISK, as for any upper limit
                pred += (f"; {ph} needs {p_2pi_W * 1e3:.0f} mW on the worst heater against a {p_safe_mW:g} mW destructive limit"
                         f" ({p_2pi_W * 1e3 / p_safe_mW:.2f}×)")
                if lim is not Verdict.PASS:
                    v = lim
            gates.append({"gate": g.id, "pack": pack.name, "corner": corner, "predicted": pred, "threshold": g.threshold,
                          "verdict": v.value, "status": "target+calculated" + ("+literature" if p_safe_mW is not None else "")})
            verdicts.append(v)
    overall = worst_verdict(verdicts) if verdicts else Verdict.NA

    label = inp.worst()
    now = datetime.now()
    d = run_dir(results, STUDY_N, pack.name, corner, now)
    # deterministic: one evaluation, so one "seed"
    root = root_attrs(pack, adapter, corner, label, 1, started, now, study=STUDY_ID, run_id=d.name, meta=meta)
    start_progress(d / "results.h5", root, 1, "steps")

    # --- figure
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    from theme.report_style import RC_PARAMS, STATUS_COLOURS

    plt.rcParams.update(RC_PARAMS)
    fig, ax = plt.subplots(figsize=(6.4, 2.8))
    left = 0.0
    for name, val in rows:
        ax.barh([0], [val], left=left, color=STATUS_COLOURS["target"], edgecolor="#ffffff", height=0.5)
        if val >= 0.3:
            ax.text(left + val / 2, 0, f"{val:.1f}", ha="center", va="center", color="#ffffff", fontsize=9)
        left += val
    scored_loss = [g for g in loss_gates if any(r["gate"] == g.id for r in gates)]
    thr = _limit(scored_loss[0].threshold) if scored_loss else None
    if thr is not None:
        ax.axvline(thr, color="#15202b", linestyle="--", linewidth=1)
        ax.text(thr, 0.36, f"{scored_loss[0].id} {thr:g} dB", ha="center", fontsize=9)
    ax.set_yticks([])
    ax.set_xlabel("dB, fibre to fibre along the longest path")
    ax.set_xlim(0, max(left, thr or 0, 4.5) * 1.05)
    ax.set_title(f"{pack.name}, {corner}: {total:.2f} dB ({transmission * 100:.0f} %)", fontsize=10, loc="left")
    fig.tight_layout()
    fig.savefig(d / "fig_loss.svg")
    plt.close(fig)

    # --- csv
    with open(d / "results.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["quantity", "value", "unit"])
        for name, val in rows:
            w.writerow([name, f"{val:.4f}", "dB"])
        w.writerow(["fibre_to_fibre", f"{total:.4f}", "dB"])
        w.writerow(["longest_path_mzis", n_long, ""])
        for r, _pmax, step in sweep:
            w.writerow([f"phase_step_at_2pi_R{r:.0f}", f"{step * 1e3:.4f}", "mrad"])

    # --- report
    if thr is not None:
        summary = (f"{pack.name}: {total:.2f} dB fibre to fibre over {n_long} MZIs at {corner} "
                   f"({'misses' if total > thr else 'meets'} {scored_loss[0].id}); "
                   + (f"{ph} reachable for heater R {window[0]:.0f} Ω – {window[1] / 1e3:.1f} kΩ." if window else f"{ph} not reachable."))
    else:
        summary = f"{pack.name}: {total:.2f} dB fibre to fibre at {corner} (no loss gate)." + (
            f" {ph} needs {p_2pi_W * 1e3:.0f} mW against a {p_safe_mW:g} mW heater limit." if p_safe_mW is not None else "")
    (d / "report.md").write_text(
        _report(pack, corner, inp, cols, modes, n_mzi, n_long, rows, total, transmission, per_mzi, variant, p_pi_lo, p_pi_hi,
                i_max, v_max, bits, n_heaters, window, r_cross, sweep, gates, unscored, label, p_safe_mW, turns),
        encoding="utf-8",
    )

    finish_root(root, started, overall, summary)
    figure = chart("bars", [n for n, _ in rows] + ["Fibre to fibre"], title="Loss along the longest path",
                   x_label="element", y_label="loss", unit="dB", threshold=thr,
                   threshold_label=f"{scored_loss[0].id} ≤ {thr:g} dB" if thr is not None else "", better="lower")
    write_h5(d / "results.h5", root, gates,
             summary=summary_attrs(summary, label, [round(v, 3) for _, v in rows] + [round(total, 3)], figure))
    return d


def _report(pack, corner, inp, cols, modes, n_mzi, n_long, rows, total, transmission, per_mzi, variant, p_pi_lo, p_pi_hi,
            i_max, v_max, bits, n_heaters, window, r_cross, sweep, gates, unscored, label, p_safe_mW=None, turns=2) -> str:
    ph = "2π" if turns == 2 else "π"
    t = tag("target")
    calc = tag("calculated")
    questions = sorted({g.question for g in study_gates(pack.gates, STUDY_ID) if g.question})
    out = [
        f"# {STUDY_ID} · {TITLE}, {pack.name}",
        "",
        f"Fibre-to-fibre loss along the longest path and the heater-resistance window in which the driver reaches 2π, for pack {pack.name} at the {corner} corner.",
        "",
        "## Question",
        "",
        ("**" + ", ".join(questions) + ".** " if questions else "")
        + "With the pack's edge-coupler, propagation and MMI losses, does the longest path stay within the insertion-loss gate, "
        "and can the driver reach 2π on every heater?",
        "",
        ("Gates scored: " + ", ".join(f"**{g['gate']}**" for g in gates) if gates else "No gate scored")
        + ", from the pack's `gates.yaml` (the gates whose `study` lists S-1).",
    ]
    if unscored:
        out += ["", "Given to S-1 and not scored here:", ""]
        out += [f"- **{g.id}** ({g.name or g.metric or g.threshold}): {why}." for g, why in unscored]
    if pack.warnings:
        out += ["", "The pack loaded with these warnings:", ""]
        out += [f"- `{w.file}` `{w.key}`: {w.message}" for w in pack.warnings]
    out += [
        "",
        "## Inputs",
        "",
        "| Parameter | Value | Status | Source |",
        "|---|---|---|---|",
        f"| Design pack | {pack.name} v{pack.version}; its pdk.yaml names {pack.adapter}, pin {pack.pdk_pin} | {t} | the pack's README.md |",
        f"| PDK for this run | {inp.adapter.name}, {inp.adapter.version}"
        + (f"; the pack names {pack.adapter}" if inp.adapter.name != pack.adapter else "")
        + f" | {tag('literature')} | --pdk, else QTWIN_PDK, else the pack's run_pdk, else its adapter |",
        f"| Modes, MZIs, columns | {modes}, {n_mzi}, {len(cols)} ({pack.design['mesh']['family']}) | {t} | design.yaml |",
    ]
    seen = set()
    for leaf, v in inp.used:
        if (leaf.section, leaf.key) in seen:
            continue
        seen.add((leaf.section, leaf.key))
        out.append(f"| {leaf.title} | {describe(leaf, v, corner)} | {leaf_tag(leaf)} | {leaf.source} |")
    if corner != "nominal" and not any(corner in leaf.corners or leaf.is_range for leaf, _ in inp.used):
        out += ["", f"No input has a `{corner}` value in the pack, so this run equals the nominal run."]
    if inp.compared:
        out += [
            "",
            f"PDK values from {inp.adapter.version} next to the pack's. The pack value is used where it has one.",
            "",
            "| Quantity | Pack | PDK | Used | Status |",
            "|---|---|---|---|---|",
        ]
        for c in inp.compared:
            pk = (f"{c.pack_value} {c.pack.unit or ''}".strip() if c.pack else (c.pack_value or "—"))
            pd = (f"{c.pdk.value:g} {c.pdk.unit}" + (f" ({c.pdk.note})" if c.pdk.note else "")) if c.pdk else (c.pdk_note or "—")
            st = " + ".join(x for x in (leaf_tag(c.pack) if c.pack else "", tag("literature") if c.pdk else "") if x) or tag("target")
            out.append(f"| {c.label} | {pk} | {pd} | {c.used} | {st} |")
    out += [
        "",
        "## Method",
        "",
        ('This study adds up the light lost along the longest route through your mesh, from the losses your '
         'pack gives, and checks whether your heaters and driver can reach the phase range your gates ask '
         'for. A value that must stay under a limit passes with more than 5 % to spare, is at risk within 5 '
         '% of the limit, and fails above it.'),
        "",
        "### Step by step",
        "",
        f"1. Trace every route through the {len(cols)} columns of `design.yaml`; light leaving an MZI may take either mode. The longest route passes {n_long} MZIs.",
        ("2. Sum the loss along that route: two facets, propagation over the path length, two MMI couplers per MZI, pigtails. Arm propagation inside an MZI is in the path-length term."
         if per_mzi is not None else
         "2. The pack states its own loss budget (`profile.yaml` `loss_budget`) and no per-element path (no edge coupler, or no path length): "
         "sum its rows at this corner as written."),
        f"3. For the heater variant `{variant}`, the phase-range gate asks for {ph} ({turns} Pπ). One channel delivers at most min(I² R, V² / R); solve for the resistances where that reaches {turns} Pπ at the largest Pπ."
        + ("" if i_max is not None else " The pack's bench has no driver channel, so only the heater's own limit is checked."),
        (f"4. DAC: I = code / 2^{bits} · I_max, so phase ∝ code² and one code at {ph} moves the phase by 2 · {ph} / code." if bits is not None else
         "4. DAC: not computed (no driver channel in bench.yaml)."),
        "5. Verdict for an upper limit: PASS with more than 5 % headroom, AT RISK inside 5 %, FAIL above.",
        "",
        "## Result",
        "",
        "![Figure 1](fig_loss.svg)",
        "",
        "| Element | dB | Status |",
        "|---|---|---|",
    ]
    out += [f"| {name} | {val:.2f} | {t} |" for name, val in rows]
    out.append(f"| **Fibre to fibre** | **{total:.2f}** ({transmission * 100:.1f} % transmitted) | {calc} |")
    ec = inp.find("optics", "edge_coupler_db")
    if ec is not None and corner in ec.corners and per_mzi is not None:
        out += ["", f"At the {corner} corner the edge coupler is {number(ec.corners[corner]):g} dB per facet. Source: {ec.source}."]
    if ec is not None and ec.corners and per_mzi is None:
        cs = ", ".join(f"{c} {number(x):g}" for c, x in ec.corners.items())
        out += ["", (f"The pack's edge coupler ({number(ec.value):g} dB per facet; {cs}) has corners its `loss_budget` does not carry; "
                "the sum above is the budget as written, the same at every corner.")]
    if gates:
        out += ["", "| Gate | Predicted | Threshold | Verdict | Status |", "|---|---|---|---|---|"]
        out += [f"| {g['gate']} | {g['predicted']} | {g['threshold']} | {g['verdict']} | {tag(g['status'])} |" for g in gates]
    out += [""]
    if window:
        out += [
            (f"Drive: {ph} on the worst heater (Pπ {p_pi_hi:.3g} mW, top of the within-die spread at {corner}) needs {turns * p_pi_hi:.3g} mW. "
            f"A {i_max * 1e3:g} mA / {v_max:g} V channel delivers that for heater resistance between "
            f"{window[0]:.1f} Ω and {window[1]:.0f} Ω; the channel gives most power at {r_cross:.0f} Ω."),
            "",
            f"| Heater R (Ω) | Most power (mW) | Phase step at {ph} (mrad) | Status |",
            "|---|---|---|---|",
        ]
        out += [f"| {r:.0f} | {p * 1e3:.0f} | {s * 1e3:.2f} | {calc} |" for r, p, s in sweep]
        out += ["", ("The heater resistance is not in the pack, and the adapter gives no heater model. "
                f"The phase-range gate therefore stays INFO until a resistance is known; any R inside the window lets all {n_heaters} heaters reach {ph}.")]
    elif i_max is None:
        out += [(f"Drive: {ph} on the worst heater (Pπ {p_pi_hi:.3g} mW at {corner}) needs {turns * p_pi_hi:.3g} mW. "
                "The pack's bench.yaml has no driver channel, so the resistance window and DAC step are not computed.")]
    else:
        out += [f"Drive: no heater resistance lets a {i_max * 1e3:g} mA / {v_max:g} V channel reach {ph} at Pπ {p_pi_hi:g} mW."]
    if p_safe_mW is not None:
        ratio = turns * p_pi_hi / p_safe_mW
        sl = inp.leaf("heaters", f"safe_power_{variant}_mW")
        out += ["", f"Heater limit ({variant} heater): {ph} dissipates {turns * p_pi_hi:.3g} mW in the worst heater against a "
                f"destructive limit of {p_safe_mW:g} mW ({ratio:.2f}× the limit; {leaf_tag(sl)}; {sl.source}). "
                + (f"The heater would not survive {ph}, so the phase range fails whatever the driver delivers **[inference]**." if ratio > 1 else
                   f"{ph} stays below the limit with {(1 - ratio) * 100:.0f} % margin" + (", inside the 5 % AT RISK band." if ratio > 0.95 else "."))]
    if turns == 1:
        out += ["", (f"The {variant} heater is judged on π, as the gate asks: θ needs only [0, π] for any unitary, and φ "
                "can run in [0, π] with the sign taken in software, so π-only costs nothing on programming accuracy. It costs "
                "switching: a φ step that would wrap past π must go the long way round, through up to the full range, "
                "instead of across the 2π boundary **[inference]**.")]
    out += footer(label, measured=any(leaf.status == "measured" for leaf, _ in inp.used))
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    parser = study_parser(STUDY_ID, TITLE, seeds_help="ignored: S-1 is deterministic")
    args = parse_study_args(parser, argv)
    meta = RunMeta.of(args)
    return run_corners(args, lambda c: run(args.pack_name, c, args.pack_root, args.results, args.pdk, meta), STUDY_ID)


if __name__ == "__main__":
    sys.exit(main())
