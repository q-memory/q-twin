"""Heater to phase, DAC codes, limits, settling, drift, crosstalk, differential theta.

Built so far: the drive envelope S-1 needs, from ``P = I² R`` under a current and a
compliance-voltage limit ("power from DAC code"), and for S-2 the phase
model ``φ_k = φ0_k + (π / Pπ_k) · Σ_j X_kj P_j`` with a
nearest-neighbour crosstalk matrix and its inversion to non-negative powers.
For S-5, first-order settling of the heater power after a step;
the slower die-level term and differential θ are not built yet.
Holds no chip numbers; every value comes from a design pack.
"""

from __future__ import annotations

import math

import numpy as np

__all__ = ["max_power_W", "resistance_window_ohm", "dac_code_for_power", "phase_step_rad", "crosstalk_matrix", "phases_from_power", "power_for_phases", "settled_power", "overdrive_level"]  # noqa: RUF022


def max_power_W(r_ohm: float, i_max_A: float, v_max_V: float) -> float:
    """Most power one channel delivers into ``r_ohm``: current-limited below ``V/I``, voltage-limited above."""
    return min(i_max_A**2 * r_ohm, v_max_V**2 / r_ohm)


def resistance_window_ohm(p_W: float, i_max_A: float, v_max_V: float) -> tuple[float, float] | None:
    """Heater resistances for which the channel delivers ``p_W``; ``None`` when no resistance does."""
    lo, hi = p_W / i_max_A**2, v_max_V**2 / p_W
    return (lo, hi) if lo <= hi else None


def dac_code_for_power(p_W: float, r_ohm: float, i_max_A: float, bits: int) -> float:
    """Code giving ``p_W``, with ``I = code / 2^bits · I_max``. Fractional; may exceed full scale."""
    return math.sqrt(p_W / r_ohm) / i_max_A * 2**bits


def phase_step_rad(phase_rad: float, p_pi_W: float, r_ohm: float, i_max_A: float, bits: int) -> float:
    """Phase change of one DAC code at ``phase_rad``. Phase ∝ code², so the step is ``2 φ / code``."""
    code = dac_code_for_power(phase_rad / math.pi * p_pi_W, r_ohm, i_max_A, bits)
    return 2 * phase_rad / code


def crosstalk_matrix(columns: list[list[tuple[int, int]]], fraction: float) -> np.ndarray:
    """X with X_kk = 1 and ``fraction`` between neighbouring heaters, symmetric. **[inference]**

    Neighbours, until a simulated (FEM) or measured matrix replaces this: θ and φ of the same MZI, and
    heaters of the same kind on MZIs next to each other in one column (θ/φ pairs on one MZI
    are expected to dominate). Heater order as ``mesh.mzi_pairs``.
    """
    pairs = [p for col in columns for p in col]
    n = 2 * len(pairs)
    x = np.eye(n)
    m = 0
    for col in columns:
        for i, _ in enumerate(col):
            x[2 * m, 2 * m + 1] = x[2 * m + 1, 2 * m] = fraction
            if i + 1 < len(col):
                for k in (0, 1):
                    a, b = 2 * m + k, 2 * (m + 1) + k
                    x[a, b] = x[b, a] = fraction
            m += 1
    return x


def phases_from_power(p: np.ndarray, phi0: np.ndarray, p_pi: np.ndarray, x: np.ndarray) -> np.ndarray:
    """Heater phases for powers ``p`` (…, H): φ = φ0 + π/Pπ · X P."""
    return phi0 + np.pi / p_pi * (p @ x.T)


#: The last crosstalk matrix factored in this process, as (a copy of the matrix, its LU factor). A study works on one
#: chip at a time in each process, so one entry is enough; a matrix that differs in any element is factored again.
_FACTORED: list[tuple[np.ndarray, tuple[np.ndarray, np.ndarray]]] = []


def _factor(x: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    if _FACTORED:
        kept, factor = _FACTORED[0]
        if kept.shape == x.shape and kept.dtype == x.dtype and np.array_equal(kept, x):
            return factor
    import scipy.linalg  # here, not at the top: only the studies need it

    factor = scipy.linalg.lu_factor(x, check_finite=False)
    _FACTORED[:] = [(np.array(x, copy=True), factor)]
    return factor


def _lu_solve(factor: tuple[np.ndarray, np.ndarray], b: np.ndarray) -> np.ndarray:
    import scipy.linalg

    return scipy.linalg.lu_solve(factor, b, check_finite=False)


def forget_factor() -> None:
    """Drop the kept factor (tests)."""
    _FACTORED.clear()


def power_for_phases(phases: np.ndarray, phi0: np.ndarray, p_pi: np.ndarray, x: np.ndarray, rounds: int = 50) -> np.ndarray:
    """Non-negative powers giving ``phases`` mod 2π through crosstalk ``x``.

    Solves X P = Pπ/π · (φ − φ0) and, where a power comes out negative, adds 2π to that
    heater's target and solves again: the 2π freedom the procedure uses to stay at P ≥ 0.
    X is factored once (LU, the same LAPACK steps ``np.linalg.solve`` takes, so the powers are the
    same to the last bit) and the factor kept for the next call with an equal matrix: one chip's
    targets and rounds share it (BUG-B01).
    """
    want = np.mod(phases - phi0, 2 * np.pi)
    factor = _factor(x)
    for _ in range(rounds):
        p = _lu_solve(factor, want * p_pi / np.pi)
        neg = p < 0
        if not neg.any():
            return p
        want = want + 2 * np.pi * neg
    raise ValueError("no non-negative power setting found within the 2π rounds")


def overdrive_level(p_old: np.ndarray, p_new: np.ndarray, factor: float, p_max: float,
                    p_min: np.ndarray | float = 0.0) -> np.ndarray:
    """Drive level during overdrive: past the target by ``factor`` × the step, clipped to [``p_min``, ``p_max``].

    A single heater cannot be cooled below zero drive (``p_min`` 0), so a large step down is
    limited by cooling. A differential pair drives its phase with P_a − P_b: a step
    down heats the other filament, so the effective drive can go below zero (``p_min`` −p_max).
    """
    return np.clip(p_new + factor * (p_new - p_old), p_min, p_max)


def settled_power(p_old: np.ndarray, p_new: np.ndarray, t: float, tau: float,
                  overdrive: float = 0.0, p_max: float = np.inf, p_min: np.ndarray | float = 0.0,
                  width: float = np.inf) -> np.ndarray:
    """Effective heater power ``t`` after a step from ``p_old`` to ``p_new`` (first order, time constant ``tau``).

    The phase follows the heater temperature, so working in power keeps 2π wraps right:
    phases come from ``phases_from_power`` of the result. Crosstalk follows with the same τ
    **[inference]**; the slower die-level term after large steps is not modelled.

    ``overdrive``: the driver holds each heater at ``overdrive_level`` until
    the first-order response reaches ``p_new``, then holds ``p_new``. For an unclipped heater
    that takes τ·ln((1 + f) / f); a clipped one lands later, and a step down to zero drive
    never lands early (pure cooling). The driver is assumed to know τ **[inference]**.

    ``p_min`` per heater: 0 for a single filament; −``p_max`` for a differential pair, whose
    effective drive P_a − P_b can go negative. Without overdrive a pair still settles at τ:
    one filament cools, the other heats, both at τ.

    ``width``: the longest overdrive pulse the heater survives, in the units of ``t``. A
    pulse cut before it lands leaves the heater short of ``p_new``, and it relaxes there at τ.
    """
    if overdrive <= 0:
        return p_new + (p_old - p_new) * np.exp(-t / tau)
    u = overdrive_level(p_old, p_new, overdrive, p_max, p_min)
    with np.errstate(divide="ignore", invalid="ignore"):
        ratio = (u - p_old) / (u - p_new)
        t_land = np.where((p_new == p_old), 0.0, np.where(ratio > 1, tau * np.log(ratio), np.inf))
    x = u + (p_old - u) * np.exp(-t / tau)
    if not np.isfinite(width):
        return np.where(t >= t_land, p_new, x)
    x_cut = u + (p_old - u) * np.exp(-width / tau)            # where a cut pulse leaves the heater
    after = p_new + (x_cut - p_new) * np.exp(-max(t - width, 0.0) / tau)
    return np.where(t_land <= width, np.where(t >= t_land, p_new, x), np.where(t < width, x, after))
