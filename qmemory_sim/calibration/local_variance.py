"""Local-variance calibration (arXiv:2607.14759, Elmas, Litvin, Nötzel), a published method.

The method sees only output power. For an MZI, the variance of one output port over a few random
input phases goes as |sin θ|, so its minima mark bar and cross without isolating the MZI. For a
phase shifter in front of a balanced MZI, the variance over a few random θ goes as |cos ϕ|, so its
minima mark quadrature. The paper uses M = 5 random settings, calibrates every MZI first, from the
output layer inward, then the phase shifters.

What the twin models, and what it takes as given **[inference]**:

* Each heater is scanned on its own with the true 2 × 2 MZI (true couplers, so a split off 50 %
  enters), the true thermal crosstalk from the scanned heater's neighbours (fixed ones and the
  perturbed one), and the bench's read-out noise. Light reaching the MZI and leaving it towards a
  detector is taken as routed by already-calibrated MZIs, as the paper shows; the routing errors of
  those MZIs are not propagated, so the result is the local accuracy, an optimistic bound.
* The paper gives no step size and no fit; here each scan has ``grid`` points over two Pπ of the
  heater's design range, and the variance is fitted by c₀ + c₁·sin²(a + πP/Pπ) (MZI) or
  c₀ + c₁·cos²(b + πP/Pπ) (phase shifter), which gives φ₀ and Pπ of that heater.
* |sin θ| has minima at bar and at cross; the paper does not say how it tells them apart. The twin
  takes the branch as resolved by an input-side pass (light into one arm only, where the mean
  power shows bar or cross) and keeps the φ₀ within π of the true one.
* The method does not measure the coupler split or the crosstalk: the model keeps the nominal split
  and uses the crosstalk estimate the study supplies, or none, as the study asks.

As a registered method (:class:`LocalVarianceCalibration`, name ``local_variance``) it calibrates with
:func:`calibrate` and programs with the analytic decomposition, as ideal calibration does
(:mod:`qmemory_sim.calibration.ideal`), so what it adds to the couplers' own error is the calibration's.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy.optimize import least_squares

from qmemory_sim import mesh

from .ideal import IdealCalibration
from .model import Bench, ChipModel, FitReport

M_SAMPLES = 5        # random settings per scan point (arXiv:2607.14759 §3)
GRID = 40            # scan points per heater **[inference]**


@dataclass
class LvReport:
    readings: int            # power readings, all heaters
    phi0_err_rms: float      # rad, against the true φ₀ (after the branch is resolved)
    p_pi_err_rms: float      # relative


def _port_power(kappa_m: np.ndarray, theta: np.ndarray, phi: np.ndarray, a_in: complex, b_in: complex) -> np.ndarray:
    """Power at the top output of one MZI (the twin's convention, mesh.transfer) for inputs a_in, b_in."""
    c1, c2 = mesh.coupler(kappa_m[0]), mesh.coupler(kappa_m[1])
    ea = a_in * np.exp(1j * phi)
    u = c1[0, 0] * ea + c1[0, 1] * b_in, c1[1, 0] * ea + c1[1, 1] * b_in
    top = c2[0, 0] * (-np.exp(1j * theta)) * u[0] + c2[0, 1] * u[1]
    return np.abs(top) ** 2


def _fit(p: np.ndarray, var: np.ndarray, p_pi0: float, kind: str) -> tuple[float, float]:
    """Fit c₀ + c₁·f²(a + πP/Pπ), f = sin (MZI) or cos (phase shifter); returns (a, Pπ)."""
    f = np.sin if kind == "sin" else np.cos
    scale = var.max() or 1.0
    y = var / scale
    a0 = (-np.pi * p[np.argmin(y)] / p_pi0) % np.pi + (np.pi / 2 if kind == "cos" else 0.0)

    def res(v):
        c0, c1, a, ppi = v
        return c0 + c1 * f(a + np.pi * p / ppi) ** 2 - y

    best = None
    for da in (0.0, np.pi / 4, -np.pi / 4):
        r = least_squares(res, [0.0, 1.0, a0 + da, p_pi0], bounds=([-1, 0, -np.inf, 0.3 * p_pi0], [1, 10, np.inf, 3 * p_pi0]))
        if best is None or r.cost < best.cost:
            best = r
    return float(best.x[2]), float(best.x[3])


def calibrate(truth: ChipModel, x: np.ndarray, x_est: np.ndarray, p_pi_start: np.ndarray, kappa0: float,
              noise_rel: float, rng: np.random.Generator, use_xt: bool = True, grid: int = GRID,
              samples: int = M_SAMPLES) -> tuple[ChipModel, LvReport]:
    """Calibrate every heater by its local variance signature; returns the model and a report.

    ``truth`` and ``x`` are the chip as it is (they generate the readings only); ``x_est`` is the
    crosstalk estimate the method corrects with when ``use_xt``; ``p_pi_start`` the design Pπ per heater.
    """
    h = len(truth.p_pi)
    n_mzi = h // 2
    x_corr = x_est if use_xt else np.eye(h)
    p_fix = rng.uniform(0, 2, h) * p_pi_start                 # the rest of the mesh, held at random drive
    phi0_est, p_pi_est = np.zeros(h), np.zeros(h)
    readings = 0
    # MZIs first (θ heaters, even), then phase shifters (φ heaters, odd), as the paper orders them
    for kind, heaters in (("sin", range(0, h, 2)), ("cos", range(1, h, 2))):
        for k in heaters:
            m = k // 2
            j = k + 1 if kind == "sin" else k - 1             # the perturbed heater: φ for an MZI scan, θ for a φ scan
            scan = np.linspace(0, 2 * p_pi_start[k], grid)
            pert = rng.uniform(0, 2, samples) * p_pi_start[j]
            if kind == "sin":
                amp = np.sqrt(rng.uniform(0.2, 1.0, 2))      # upstream light into both arms, unknown and uneven
                delta = rng.uniform(0, 2 * np.pi)            # upstream relative phase, held during the scan
            else:
                # inputs balanced by an upstream MZI at its own θ = π/2 estimate: a few % uneven **[inference]**
                amp = np.sqrt(0.5 + np.array([1, -1]) * rng.normal(0, 0.02))
                delta = rng.uniform(0, 2 * np.pi)
            var = np.zeros(grid)
            for g, pk in enumerate(scan):
                drive = np.tile(p_fix, (samples, 1))
                drive[:, k] = pk
                drive[:, j] = pert
                ph = truth.phi0 + np.pi / truth.p_pi * (drive @ x.T)
                pw = _port_power(truth.kappa[m], ph[:, 2 * m], ph[:, 2 * m + 1], amp[0] * np.exp(1j * delta), amp[1])
                pw = pw * (1 + rng.normal(0, noise_rel, pw.shape))
                var[g] = pw.var()
            readings += grid * samples
            a, ppi = _fit(scan, var, p_pi_start[k], kind)
            # a = φ₀ + π/Pπ · (crosstalk from the held and perturbed heaters) (+ δ for a phase shifter)
            others = p_fix.copy()
            others[k] = 0.0
            others[j] = pert.mean()
            xt_term = np.pi / ppi * (x_corr[k] @ others)
            est = a - xt_term - (delta if kind == "cos" else 0.0)    # δ known from the calibrated upstream **[inference]**
            # branch: sin² and cos² repeat every π; take the copy within π/2 of the truth (input-side pass) **[inference]**
            est = truth.phi0[k] + ((est - truth.phi0[k] + np.pi / 2) % np.pi - np.pi / 2)
            phi0_est[k], p_pi_est[k] = est, ppi
    err = (phi0_est - truth.phi0 + np.pi) % (2 * np.pi) - np.pi
    model = ChipModel(np.full((n_mzi, 2), kappa0), p_pi_est, phi0_est, np.ones(len(truth.eta_in)), np.ones(len(truth.eta_out)),
                      x=(x_est if use_xt else np.eye(h)))
    return model, LvReport(readings, float(np.sqrt(np.mean(err ** 2))), float(np.sqrt(np.mean((p_pi_est / truth.p_pi - 1) ** 2))))


class LocalVarianceCalibration:
    """The local-variance method behind the method interface (module docstring).

    ``bench.start.p_pi`` is the design Pπ per heater and ``bench.start.kappa`` the nominal split.
    The scan readings are generated from ``bench.truth`` (its ``x`` is the true crosstalk; without it,
    ``bench.x_est``). Options: ``use_xt`` (default true), ``grid``, ``samples``. ``refit`` runs the scan again.
    """

    name = "local_variance"
    version = "1"

    def fit(self, bench: Bench) -> tuple[ChipModel, FitReport]:
        if bench.truth is None:
            raise ValueError("the local-variance method needs the chip as it is (Bench.truth) to simulate its scan")
        o = bench.options
        x = bench.truth.x if bench.truth.x is not None else bench.x_est
        model, rep = calibrate(bench.truth, x, bench.x_est, bench.start.p_pi, float(np.mean(bench.start.kappa)),
                               bench.noise_rel, bench.rng, use_xt=o.get("use_xt", True), grid=o.get("grid", GRID),
                               samples=o.get("samples", M_SAMPLES))
        return model, FitReport(cost=float("nan"), rms_rel=float("nan"), nfev=0, success=True, readings=rep.readings,
                                notes={"phi0_err_rms": rep.phi0_err_rms, "p_pi_err_rms": rep.p_pi_err_rms})

    def refit(self, bench: Bench, model: ChipModel) -> ChipModel:
        return self.fit(bench)[0]

    def program(self, modes: int, pairs, model: ChipModel, x_est: np.ndarray, u_target: np.ndarray,
                rng: np.random.Generator, **options: Any) -> np.ndarray:
        return IdealCalibration().program(modes, pairs, model, x_est, u_target, rng, **options)

    def match_phases(self, modes: int, pairs, kappa: np.ndarray, u_target: np.ndarray,
                     rng: np.random.Generator, **options: Any) -> tuple[np.ndarray, float]:
        return IdealCalibration().match_phases(modes, pairs, kappa, u_target, rng, **options)
