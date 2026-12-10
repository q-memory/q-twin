"""One virtual chip drawn from a pack and calibrated as a bench would: what S-2, S-3, S-4, S-5 and S-7 share.

A seed and a pack give one virtual chip. The draws happen in a fixed order, so a seed gives the same
chip in every study and with every calibration method.

The method is the one the pack names (``design.yaml`` ``calibration.method``), as
:func:`qmemory_sim.calibration.choose` gives it: a pack that names a method which is not installed
here runs with ideal calibration, and the report says so (:func:`calibration_row`,
:func:`calibration_note`). A method that calibrates from readings sees only drive settings and power
readings (``Bench``); only ideal calibration, and the local-variance method's simulated scan, read the
chip as it is.

Also here: the bench assumptions the studies share (:data:`BENCH`), the scores of a programmed
chip, the settling helpers of S-5 and S-7, and the chip loss and detectors of S-3 and S-4.
"""

from __future__ import annotations

import multiprocessing
import re
import time
import traceback
from collections.abc import Callable, Sequence
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import numpy as np

from qmemory_sim import calibration, classical, mesh, thermal
from qmemory_sim.calibration import Bench, CalibrationMethod, ChipModel, Choice, FitReport
from qmemory_sim.detectors import ClickDetector
from qmemory_sim.packs import Pack

from ._run import Inputs, MissingInput, gate_numbers, number, tag, write_h5

#: The seed of the Haar-random validation targets: every chip, study and method is scored on the same targets.
TARGET_SEED = 20261010
#: Methods that program with the analytic decomposition, which needs the θ/φ cell in the Clements order.
DECOMPOSITION_METHODS = ("ideal", "local_variance")

#: Bench and procedure assumptions: (value, status, source). Not pack values.
BENCH: dict[str, tuple[Any, str, str]] = {
    "settings": (50, "target+inference", "drive settings a calibration from readings may take; our choice"),
    "noise_rel": (1e-3, "target+inference", "power-meter read-out, relative, per reading; our assumption"),
    "xt_err": (0.10, "target+inference", "first estimate of the crosstalk, relative error per term; our assumption"),
    "ppi_err": (0.02, "target+inference", "Pπ from a per-heater sweep, relative error; our assumption"),
    "phi0_sigma": (0.15, "literature", "φ₀ start error ±0.1–0.2 rad, as a variance bootstrap gives it (arXiv:2607.14759)"),
    "eta": ((0.6, 1.0), "target+inference", "per-port coupling spread, relative; our assumption"),
}
BENCH_NAMES = {"settings": "Drive settings for a calibration", "noise_rel": "Power read-out noise",
               "xt_err": "Crosstalk estimate error", "ppi_err": "Pπ sweep error", "phi0_sigma": "φ₀ start error",
               "eta": "Port coupling spread"}


def bench_values(xt_err: float | None = None) -> dict[str, tuple[Any, str, str]]:
    """:data:`BENCH`, with the crosstalk estimate error set on the command line if given."""
    bench = dict(BENCH)
    if xt_err is not None:
        bench["xt_err"] = (xt_err, "target+inference", "set on the command line (--xt-err)")
    return bench


# --------------------------------------------------------------------------- the pack values of a chip


def mesh_columns(design: dict[str, Any]) -> list:
    """``mesh.columns_for``, with a mesh that has no columns (reck, multiport, custom) as a missing input: exit 5, not a traceback."""
    try:
        return mesh.columns_for(design)
    except NotImplementedError as exc:
        raise MissingInput(str(exc)) from None


def chip_params(pack: Pack, inp: Inputs, bench: dict, targets: int, fit_xt: bool, choice: Choice) -> dict[str, Any]:
    """The values a virtual chip is drawn from, read through ``inp`` so the report lists them.

    ``choice`` is :func:`qmemory_sim.calibration.choose` for the pack's method; the method that runs
    is ``params["method"]``, opened again by name in each worker process.
    """
    cols = mesh_columns(pack.design)
    modes = int(pack.design["modes"])
    pairs = mesh.mzi_pairs(cols)
    if choice.name in DECOMPOSITION_METHODS and (
            pairs != mesh.mzi_pairs(mesh.clements_columns(modes)) or mesh.cell_layout(pack.design) != "theta_phi"):
        raise MissingInput(f"calibration method {choice.name} programs with the analytic decomposition, which needs the "
                           f"θ/φ cell in the Clements order; {pack.name} has another mesh or cell")
    splitter = (pack.design.get("cell") or {}).get("splitter", "dc")
    if splitter == "dc":
        kappa0 = number(inp.value_or_pdk("Coupler split, nominal", "optics", "coupler_split_pct", None)) / 100
        spread = number(inp.value("optics", "coupler_spread_pct")) / 100
    else:
        k = inp.value_or_pdk("MMI split, nominal", "optics", "mmi_split_pct", "mmi2x2_split")
        kappa0 = number(k) / 100 if inp.compared[-1].used == "pack" else float(k)
        spread = number(inp.value("optics", "mmi_split_spread_pct")) / 100   # a design range resolves by corner
    variant = (pack.design.get("cell") or {}).get("theta", {}).get("variant", "standard")
    ppi_key = "p_pi_mW" if inp.find("heaters", "p_pi_mW") else f"p_pi_{variant}_mW"
    # Pπ: the design range resolves by corner; heaters vary within the die by spread_pct
    ppi_nom = number(inp.value("heaters", ppi_key))
    ppi_spread = inp.spread_frac("heaters", ppi_key)
    xt = number(inp.value("heaters", "crosstalk_neighbour_pct")) / 100
    return {
        "modes": modes, "pairs": pairs, "columns": cols, "kappa0": kappa0, "spread": spread,
        "ppi_lo": ppi_nom * (1 - ppi_spread), "ppi_hi": ppi_nom * (1 + ppi_spread), "xt": xt, "targets": targets,
        "fit_xt": fit_xt, "variant": variant, "differential_theta": bool(pack.design.get("differential_theta")),
        "method": choice.name, "options": {},
        **{k: v[0] for k, v in bench.items()},
    }


# --------------------------------------------------------------------------- one chip


@dataclass
class CalibratedChip:
    """One virtual chip: the chip as it is, and what its calibration believes."""

    rng: np.random.Generator
    modes: int
    pairs: list
    columns: list
    truth: ChipModel            # the chip as it is; truth.x is the true crosstalk
    x_est: np.ndarray           # the first crosstalk estimate the bench supplies
    noise_rel: float
    method: CalibrationMethod
    options: dict[str, Any] = field(default_factory=dict)
    model: ChipModel | None = None    # what the calibration believes; model.x is the crosstalk it uses
    report: FitReport | None = None

    @property
    def x(self) -> np.ndarray:
        return self.truth.x

    @property
    def x_used(self) -> np.ndarray:
        return self.model.x if self.model is not None and self.model.x is not None else self.x_est

    def drifted(self, offset: np.ndarray | None) -> ChipModel:
        """The chip as it is with an extra phase per heater on top of the drive (drift, unsettled heaters)."""
        return self.truth if offset is None else replace(self.truth, phi0=self.truth.phi0 + offset)

    def measure(self, power: np.ndarray, offset: np.ndarray | None = None) -> np.ndarray:
        """Noisy power matrices (S, N, N) the bench reads for drive powers (S, H)."""
        m = true_powers(self, power, offset)
        return m * (1 + self.rng.normal(0, self.noise_rel, m.shape))

    def transfer(self, power: np.ndarray, offset: np.ndarray | None = None) -> np.ndarray:
        """The true chip's transfer matrices (S, N, N) for drive powers (S, H), port coupling left out."""
        t = self.drifted(offset)
        return mesh.transfer(self.modes, self.pairs, t.kappa, thermal.phases_from_power(power, t.phi0, t.p_pi, t.x))

    def program(self, u_target: np.ndarray, **options: Any) -> np.ndarray:
        """Drive powers (H,) for ``u_target`` from the calibrated model."""
        return self.method.program(self.modes, self.pairs, self.model, self.x_est, u_target, self.rng, **options)

    def recalibrate(self, model: ChipModel, settings: np.ndarray, offset: np.ndarray | None) -> ChipModel:
        """Recalibrate after drift by ``offset``, starting from ``model``; the method reads ``settings`` on the drifted chip.

        The study asks for φ₀ only (option ``phi0_only``): couplers, Pπ and crosstalk are held.
        """
        bench = Bench(self.modes, self.pairs, self.x_est, settings, lambda s: self.measure(s, offset), model,
                      self.noise_rel, self.rng, truth=self.drifted(offset), options={**self.options, "phi0_only": True})
        return self.method.refit(bench, model)


def true_powers(chip: CalibratedChip, power: np.ndarray, offset: np.ndarray | None = None) -> np.ndarray:
    """Noise-free power matrices of the chip as it is (with ``offset`` on each heater's phase)."""
    return calibration.model_powers(chip.modes, chip.pairs, chip.drifted(offset), chip.x, power)


def calibrate_chip(seed: int, p: dict[str, Any]) -> CalibratedChip:
    """Draw the chip as it is (step 1) and calibrate it with ``p["method"]`` (step 2). ``p`` is :func:`chip_params`."""
    rng = np.random.default_rng(seed)
    modes, pairs, cols = p["modes"], p["pairs"], p["columns"]
    nm, h = len(pairs), 2 * len(pairs)
    # 1. the chip as it is
    kappa = p["kappa0"] + rng.uniform(-p["spread"], p["spread"], (nm, 2))
    p_pi = rng.uniform(p["ppi_lo"], p["ppi_hi"], h)
    phi0 = rng.uniform(0, 2 * np.pi, h)
    lo, hi = p["eta"]
    x = thermal.crosstalk_matrix(cols, p["xt"])
    truth = ChipModel(kappa, p_pi, phi0, rng.uniform(lo, hi, modes), rng.uniform(lo, hi, modes), x=x)
    # 2. what the bench starts from: a crosstalk estimate, Pπ and φ₀ with their errors, the nominal split
    x_est = x.copy()
    off = ~np.eye(h, dtype=bool)
    x_est[off] *= 1 + rng.normal(0, p["xt_err"], off.sum())
    start = ChipModel(np.full((nm, 2), p["kappa0"]), p_pi * (1 + rng.normal(0, p["ppi_err"], h)),
                      phi0 + rng.normal(0, p["phi0_sigma"], h), np.ones(modes), np.ones(modes))
    settings = rng.uniform(0, 2, (p["settings"], h)) * start.p_pi
    options = {"fit_xt": p["fit_xt"], **p.get("options", {})}
    chip = CalibratedChip(rng, modes, pairs, cols, truth, x_est, p["noise_rel"], calibration.get(p["method"]), options)
    bench = Bench(modes, pairs, x_est, settings, chip.measure, start, p["noise_rel"], rng, truth=truth.copy(), options=options)
    chip.model, chip.report = chip.method.fit(bench)
    return chip


def corrected(chip: CalibratedChip, m: np.ndarray) -> np.ndarray:
    """Coupling-corrected, column-normalised power matrices, as the error metrics score them."""
    eta = chip.model.eta_out[..., :, None] * chip.model.eta_in[..., None, :]
    return classical.normalise_columns(m / eta)


def scores(chip: CalibratedChip, m: np.ndarray, u_th: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """ε_A and ε_B per target for a batch of read power matrices."""
    mc = corrected(chip, m)
    a = np.array([classical.eps_amp(u, x) for u, x in zip(u_th, mc)])
    b = np.array([classical.eps_tv(u, x) for u, x in zip(u_th, mc)])
    return a, b


def haar_targets(modes: int, count: int) -> np.ndarray:
    """The first ``count`` Haar-random targets of :data:`TARGET_SEED`."""
    from scipy.stats import unitary_group

    rng = np.random.default_rng(TARGET_SEED)
    return np.array([unitary_group.rvs(modes, random_state=rng) for _ in range(count)])


# --------------------------------------------------------------------------- many chips


def run_chips(d: Path, root: dict, fn: Callable[[Any], dict], jobs: Sequence[Any], workers: int, unit: str = "seeds",
              log: Callable[[dict], None] | None = None, log_error: Callable[[str], None] | None = None) -> list[dict]:
    """``fn(job)`` for every job, in ``workers`` processes (in this one for 1), with ``progress`` "N of M <unit>" in ``results.h5``.

    A job that raises marks the run ``failed`` ("stopped after N of M …") and the error goes on.
    """
    count = len(jobs)
    rows: list[dict] = []
    root.update({"state": "running", "progress": f"0 of {count} {unit}"})
    write_h5(d / "results.h5", root, [])
    last = time.monotonic()

    def done(row: dict) -> None:
        nonlocal last
        rows.append(row)
        if log:
            log(row)
        if time.monotonic() - last > 3 or len(rows) == count:
            root["progress"] = f"{len(rows)} of {count} {unit}"
            write_h5(d / "results.h5", root, [])
            last = time.monotonic()

    try:
        if workers <= 1:
            for job in jobs:
                done(fn(job))
        else:
            # spawn, not fork: a forked threaded parent (a PDK adapter may run threads) can deadlock a long run
            with ProcessPoolExecutor(max_workers=workers, mp_context=multiprocessing.get_context("spawn")) as ex:
                for f in as_completed([ex.submit(fn, job) for job in jobs]):
                    done(f.result())
    except Exception:
        if log_error:
            log_error(traceback.format_exc())
        root.update({"state": "failed", "progress": f"stopped after {len(rows)} of {count} {unit}"})
        write_h5(d / "results.h5", root, [])
        raise
    root["progress"] = f"{count} of {count} {unit}"
    return rows


def seed_range(seeds: str) -> tuple[int, int]:
    """``"base:count"`` → (base, count)."""
    try:
        base, count = (int(s) for s in seeds.split(":"))
    except ValueError:
        raise ValueError(f"--seeds {seeds!r}: expected base:count, as 1000:50") from None
    if count < 1:
        raise ValueError(f"--seeds {seeds!r}: the count must be at least 1")
    return base, count


def parse_seeds(parser, args) -> tuple[int, int]:
    """``--seeds`` checked on the command line: a bad value is a command-line error (exit 2)."""
    try:
        return seed_range(args.seeds)
    except ValueError as exc:
        parser.error(str(exc))
        raise  # parser.error exits


# --------------------------------------------------------------------------- report text


def calibration_row(choice: Choice) -> str:
    """The Inputs-table row that says which calibration ran."""
    if choice.fallback:
        text = (f"ideal calibration: the pack names `{choice.requested}`, which is not installed here, "
                "so the run uses ideal calibration in its place")
        status = tag("target", True)
    elif choice.name == calibration.IDEAL:
        text, status = "ideal calibration, as the pack names it", tag("target", True)
    else:
        text, status = f"{choice.name}, as the pack names it (version {choice.method.version})", tag("target")
    return f"| Calibration method | {text} | {status} | design.yaml calibration.method |"


def calibration_note(choice: Choice) -> str:
    """A paragraph for the report on the calibration that ran."""
    if choice.name != calibration.IDEAL:
        return (f"Calibration method `{choice.name}` (version {choice.method.version}), as the pack names it. "
                "It sees only drive settings and power readings, except where its own description says otherwise.")
    why = (f"The pack names `{choice.requested}`, which is not installed here, so the run uses ideal calibration in its place. "
           if choice.fallback else "The pack names ideal calibration. ")
    return (f"**Ideal calibration was used.** {why}Ideal calibration knows every phase offset, Pπ, coupler and crosstalk "
            "term of the chip exactly and programs each target with the analytic decomposition for 50 % couplers, so "
            "this run shows what the rest of the chip allows: what remains is the couplers' own error, the read-out "
            "noise and the drift, not a calibration error **[inference]**.")


def bench_rows(bench: dict) -> list[str]:
    """The bench-assumptions table."""
    out = ["| Assumption | Value | Status | Source |", "|---|---|---|---|"]
    for k, (v, st, src) in bench.items():
        val = (f"{v[0]}–{v[1]}" if isinstance(v, tuple) else f"{v:g} rad" if k == "phi0_sigma"
               else f"{v:.0%}" if k in ("xt_err", "ppi_err") else f"{v:g}")
        out.append(f"| {BENCH_NAMES[k]} | {val} | " + tag(st) + f" | {src} |")
    return out


def extinction_line(params: dict) -> str:
    """What sets the worst-MZI extinction: the couplers' split, with the phases ideal. Centre offset and spread apart."""
    k0, sp = params["kappa0"], params["spread"]
    edge = float(mesh.extinction_db(np.array([[k0 - sp] * 2]))[0])
    centred = float(mesh.extinction_db(np.array([[0.5 - sp] * 2]))[0])
    line = (f"Extinction follows from the split alone (phases ideal; crosstalk and read-out noise do not enter it): a {k0:.1%} nominal split "
            f"with ± {sp:.1%} spread reaches {k0 - sp:.1%}, and two couplers at that split give {edge:.1f} dB")
    if abs(k0 - 0.5) > 1e-6:
        line += (f"; the same spread about a 50 % centre gives {centred:.1f} dB, so the {abs(k0 - 0.5):.1%} offset of the centre costs "
                 f"{centred - edge:.1f} dB **[inference]**")
    return line + "."


# --------------------------------------------------------------------------- settling (S-5, S-7)

#: Time after a step, in units of the heater's τ.
SETTLE_GRID = np.linspace(0, 8, 161)


def settle_time(err: np.ndarray, thr: float) -> float:
    """First time on :data:`SETTLE_GRID` after which ``err`` stays at or below ``thr``; interpolated; inf if never."""
    above = np.nonzero(err > thr)[0]
    if len(above) == 0:
        return 0.0
    k = above[-1]
    if k == len(err) - 1:
        return float("inf")
    t0, t1, e0, e1 = SETTLE_GRID[k], SETTLE_GRID[k + 1], err[k], err[k + 1]
    return float(t0 + (t1 - t0) * (e0 - thr) / (e0 - e1))


def response_tau_ms(inp: Inputs, variant: str) -> float:
    """The heater's response time τ in ms: ``heaters.response_<variant>_ms`` or ``_us``, else ``response_us`` or ``response_ms``."""
    for key, scale in ((f"response_{variant}_ms", 1.0), (f"response_{variant}_us", 1e-3), ("response_us", 1e-3), ("response_ms", 1.0)):
        if inp.find("heaters", key):
            return number(inp.value("heaters", key)) * scale
    raise MissingInput(f"{inp.pack.name} profile.yaml has no heater response time (heaters.response_{variant}_ms or _us)")


def settling_line_ms(text: str, variant: str) -> tuple[float, str | None]:
    """A settling gate's line for a heater variant: ``"< 1 ms (standard heater); < 3 ms (undercut)"`` → 3.0 for undercut.

    Returns the number and the variant it was found for; without a matching variant, the first number and ``None``.
    """
    found = {m.group(2): float(m.group(1)) for m in re.finditer(r"[<≤]\s*([\d.]+)\s*ms\s*\((\w+)(?: heater)?\)", text)}
    if variant in found:
        return found[variant], variant
    nums = gate_numbers(text)
    return (nums[0] if nums else 1.0), None


# --------------------------------------------------------------------------- chip loss and detectors (S-3, S-4)


def chip_transmission_db(inp: Inputs) -> tuple[float, str]:
    """Fibre-to-fibre loss along the longest path, as S-1 sums it; else the pack's ``loss_budget`` total."""
    keys = ("edge_coupler_db", "propagation_db_per_cm", "path_length_cm", "mmi_excess_loss_db", "pigtails_db")
    if all(inp.find("optics", k) for k in keys):
        cols = mesh_columns(inp.pack.design)
        n_long = mesh.longest_path_mzis(int(inp.pack.design["modes"]), cols)
        v = {k: number(inp.value("optics", k)) for k in keys}
        total = 2 * v["edge_coupler_db"] + v["propagation_db_per_cm"] * v["path_length_cm"] + n_long * 2 * v["mmi_excess_loss_db"] + v["pigtails_db"]
        return total, f"S-1 sum over {n_long} MZIs"
    return number(inp.value("loss_budget", "total")), "loss_budget.total"


def detector(inp: Inputs, kind: str) -> ClickDetector:
    """A click detector from ``bench.yaml`` ``detectors.<kind>_efficiency_pct``, ``_dark_hz`` and ``_window_ns``."""
    return ClickDetector(
        kind.upper(),
        number(inp.value("detectors", f"{kind}_efficiency_pct", "bench")) / 100,
        number(inp.value("detectors", f"{kind}_dark_hz", "bench")),
        number(inp.value("detectors", f"{kind}_window_ns", "bench")) * 1e-9,
    )
