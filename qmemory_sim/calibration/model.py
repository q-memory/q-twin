"""The chip model, the forward model, and what a calibration method is given and returns.

Public on purpose: a study needs the forward model to simulate a chip, whichever method
calibrates it, and with no method installed at all. What a method does with the readings
(how it fits, recalibrates or programs a chip) is the method's own business.

* :class:`ChipModel`: the values of one chip. In a simulation it holds the chip as it is;
  a calibration returns one that holds what the calibration believes.
* :func:`model_powers`: the power matrices a bench reads for given drive powers, from the
  mesh model (:func:`qmemory_sim.mesh.transfer`) and the heater model
  (:func:`qmemory_sim.thermal.phases_from_power`).
* :class:`Bench`, :class:`FitReport` and :class:`CalibrationMethod`: the interface every
  method meets, built in or installed as a plug-in (``qmemory_sim.calibration``).

Heaters are numbered as in :mod:`qmemory_sim.mesh`: θ of MZI m is heater 2m, φ is 2m + 1.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any, Protocol, runtime_checkable

import numpy as np

from qmemory_sim import mesh, thermal

__all__ = ["Bench", "CalibrationMethod", "ChipModel", "FitReport", "model_powers"]


@dataclass
class ChipModel:
    """The values of one chip: the chip as it is, or what a calibration believes about it."""

    kappa: np.ndarray    # (n_mzi, 2) coupler cross fractions
    p_pi: np.ndarray     # (H,) heater power for a π phase
    phi0: np.ndarray     # (H,) heater phase at zero drive
    eta_in: np.ndarray   # (N,) coupling per input port
    eta_out: np.ndarray  # (N,) coupling per output port
    x: np.ndarray | None = None   # (H, H) thermal crosstalk the model uses; None means the study's estimate

    def copy(self) -> ChipModel:
        """A copy that shares no array with this one."""
        return replace(
            self,
            kappa=self.kappa.copy(), p_pi=self.p_pi.copy(), phi0=self.phi0.copy(),
            eta_in=self.eta_in.copy(), eta_out=self.eta_out.copy(),
            x=None if self.x is None else self.x.copy(),
        )


def model_powers(modes, pairs, model: ChipModel, x: np.ndarray, p: np.ndarray) -> np.ndarray:
    """Power matrices a bench would read for drive powers ``p`` (S, H): η_out,i |U_ij|² η_in,j.

    ``x`` is the crosstalk to apply; returns (S, N, N), column j being the output for input j.
    """
    u = mesh.transfer(modes, pairs, model.kappa, thermal.phases_from_power(p, model.phi0, model.p_pi, x))
    return model.eta_out[None, :, None] * np.abs(u) ** 2 * model.eta_in[None, None, :]


@dataclass
class Bench:
    """What a method is given to calibrate one chip.

    A method that calibrates from readings uses only the bench side: ``settings``,
    ``measure``, ``start``, ``x_est``, ``noise_rel`` and ``rng``. ``truth`` is the chip as it
    is, which only a simulation can know: ideal calibration returns it, and the local-variance
    method generates its own scan readings from it. A method that calibrates from readings
    must not read it. In a recalibration after drift, ``truth`` is the drifted chip.
    """

    modes: int
    pairs: list[tuple[int, int]]
    x_est: np.ndarray                              # (H, H) the crosstalk estimate the study supplies
    settings: np.ndarray                           # (S, H) drive powers for the calibration readings
    measure: Callable[[np.ndarray], np.ndarray]    # drive powers (S, H) -> read power matrices (S, N, N)
    start: ChipModel                               # design values and first estimates
    noise_rel: float                               # relative read-out noise per reading
    rng: np.random.Generator
    truth: ChipModel | None = None
    options: dict[str, Any] = field(default_factory=dict)   # options of the method, named by the study


@dataclass
class FitReport:
    """How a calibration went. ``rms_rel`` is NaN for a method that fits no power matrices."""

    cost: float
    rms_rel: float
    nfev: int
    success: bool
    readings: int = 0                                     # power readings the method took
    notes: dict[str, float] = field(default_factory=dict)  # further figures, by name


@runtime_checkable
class CalibrationMethod(Protocol):
    """The interface of a calibration method. ``name`` is the name a pack gives; ``version`` goes into the run.

    * ``fit(bench)``: calibrate a chip; returns the model and a report. The model carries the
      crosstalk it was calibrated with in ``model.x``.
    * ``refit(bench, model)``: recalibrate after drift, starting from ``model``.
    * ``program(modes, pairs, model, x_est, u_target, rng, **options)``: non-negative drive
      powers (H,) that make the chip of ``model`` equal ``u_target`` up to input and output phases.
    * ``match_phases(modes, pairs, kappa, u_target, rng, **options)``: heater phases (H,)
      followed by the output and input port phases (2N,) for which the mesh with couplers
      ``kappa`` equals ``u_target``; returns them and the remaining cost.
    """

    name: str
    version: str

    def fit(self, bench: Bench) -> tuple[ChipModel, FitReport]: ...

    def refit(self, bench: Bench, model: ChipModel) -> ChipModel: ...

    def program(self, modes: int, pairs: list[tuple[int, int]], model: ChipModel, x_est: np.ndarray,
                u_target: np.ndarray, rng: np.random.Generator, **options: Any) -> np.ndarray: ...

    def match_phases(self, modes: int, pairs: list[tuple[int, int]], kappa: np.ndarray, u_target: np.ndarray,
                     rng: np.random.Generator, **options: Any) -> tuple[np.ndarray, float]: ...
