"""Ideal calibration: the chip as it is, programmed with the phases of the analytic decomposition.

The method every pack falls back to when the method it names is not installed. It stands for
a calibration with no error, so a study shows what the rest of the chip allows:

* ``fit`` and ``refit`` return the chip as it is (``bench.truth``): every phase offset, Pπ,
  coupler and crosstalk term known exactly.
* ``program`` takes the heater phases of a target from the published decomposition for ideal
  50 % couplers (Clements et al., Optica 3, 1460 (2016); :func:`qmemory_sim.mesh.decompose_theta_phi`)
  and turns them into drive powers with the model's φ₀, Pπ and crosstalk. On a chip whose couplers
  are off 50 % the result keeps that error, which is the chip's, not the calibration's.

It reads no power matrix, so it takes no readings. It works on the θ/φ cell in the Clements order.
"""

from __future__ import annotations

from typing import Any

import numpy as np

from qmemory_sim import mesh, thermal

from .model import Bench, ChipModel, FitReport

__all__ = ["IdealCalibration", "decomposition_phases", "forget_decompositions"]


def _truth(bench: Bench) -> ChipModel:
    if bench.truth is None:
        raise ValueError("ideal calibration needs the chip as it is (Bench.truth); a bench without it cannot use it")
    return bench.truth.copy()


def decomposition_phases(modes: int, pairs, u_target: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """``(phases, d_out, d_in)`` with ``transfer(modes, pairs, ½, phases) = diag(e^{i d_out}) · u_target · diag(e^{i d_in})``.

    ``pairs`` must be the Clements order of ``modes`` (``mesh.mzi_pairs(mesh.clements_columns(modes))``).
    """
    if [tuple(p) for p in pairs] != mesh.mzi_pairs(mesh.clements_columns(modes)):
        raise ValueError("the analytic decomposition needs the MZIs in the Clements order of the mesh")
    phases, d = _decomposed(u_target)
    return phases, -np.angle(d), np.zeros(modes)


#: Decompositions done in this process, keyed by the target's exact bytes (BUG-B05). A study's targets are the same
#: for every chip (one fixed seed draws them), so each is decomposed once per run, not once per chip. A target that
#: differs in any bit is decomposed again. Emptied when full, so a long-lived process does not grow without bound.
_DECOMPOSED: dict[tuple, tuple[np.ndarray, np.ndarray]] = {}
_DECOMPOSED_MAX = 1024


def _decomposed(u_target: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """``mesh.decompose_theta_phi(u_target)``, kept for the next call with the same target; returns copies."""
    u = np.asarray(u_target)
    key = (u.shape, u.dtype.str, u.tobytes())
    kept = _DECOMPOSED.get(key)
    if kept is None:
        if len(_DECOMPOSED) >= _DECOMPOSED_MAX:
            _DECOMPOSED.clear()
        kept = _DECOMPOSED[key] = mesh.decompose_theta_phi(u)
    return kept[0].copy(), kept[1].copy()


def forget_decompositions() -> None:
    """Drop the kept decompositions (tests)."""
    _DECOMPOSED.clear()


class IdealCalibration:
    """Calibration with no error (module docstring)."""

    name = "ideal"
    version = "1"

    def fit(self, bench: Bench) -> tuple[ChipModel, FitReport]:
        return _truth(bench), FitReport(cost=0.0, rms_rel=0.0, nfev=0, success=True, readings=0)

    def refit(self, bench: Bench, model: ChipModel) -> ChipModel:
        return _truth(bench)

    def program(self, modes: int, pairs, model: ChipModel, x_est: np.ndarray, u_target: np.ndarray,
                rng: np.random.Generator, **options: Any) -> np.ndarray:
        """Drive powers for ``u_target``; ``rng`` and ``options`` (search settings of other methods) are not used."""
        phases, _, _ = decomposition_phases(modes, pairs, u_target)
        x = model.x if model.x is not None else x_est
        return thermal.power_for_phases(phases, model.phi0, model.p_pi, x)

    def match_phases(self, modes: int, pairs, kappa: np.ndarray, u_target: np.ndarray,
                     rng: np.random.Generator, **options: Any) -> tuple[np.ndarray, float]:
        """The decomposition's phases and port phases, with their cost on the couplers ``kappa``."""
        phases, d_out, d_in = decomposition_phases(modes, pairs, u_target)
        u = mesh.transfer(modes, pairs, kappa, phases[None])[0]
        diff = u - np.exp(1j * d_out)[:, None] * u_target * np.exp(1j * d_in)[None, :]
        return np.concatenate([phases, d_out, d_in]), float(0.5 * np.sum(np.abs(diff) ** 2))
