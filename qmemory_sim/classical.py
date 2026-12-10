"""Fields, powers, taps and monitor PDs, readout noise, gate metrics A/B/C.

Built so far: the three calibration metrics, which S-2 scores. Taps,
monitor PDs and readout noise models are not built yet.
Holds no chip numbers; every value comes from a design pack.

Notation: ``u_th`` is the target unitary; ``m`` the measured,
coupling-corrected power matrix with each column (input) normalised to 1.
"""

from __future__ import annotations

import numpy as np

__all__ = ["normalise_columns", "eps_amp", "eps_tv", "fidelity_u"]  # noqa: RUF022


def normalise_columns(m: np.ndarray) -> np.ndarray:
    return m / m.sum(axis=-2, keepdims=True)


def eps_amp(u_th: np.ndarray, m: np.ndarray) -> float:
    """Metric A: ε_amp = 1 − (1/d) Σ_ij |U_th,ij| √M_ij (amplitude fidelity, QuiX definition)."""
    d = u_th.shape[-1]
    return float(1 - np.sum(np.abs(u_th) * np.sqrt(np.clip(m, 0, None))) / d)


def eps_tv(u_th: np.ndarray, m: np.ndarray) -> float:
    """Metric B: mean total-variation distance of the output distribution per input."""
    d = u_th.shape[-1]
    return float(np.sum(0.5 * np.abs(m - np.abs(u_th) ** 2)) / d)


def fidelity_u(u_th: np.ndarray, u: np.ndarray, iters: int = 30) -> float:
    """Metric C: max over diagonal phases of |Tr(U_thᴴ D_out U D_in)|² / d².

    Alternating maximisation: for fixed D_in the best D_out cancels the phase of each
    diagonal term, and the other way round. Converges in a few steps for near-matches.
    """
    d = u_th.shape[-1]
    d_in = np.ones(d, complex)
    d_out = np.ones(d, complex)
    for _ in range(iters):
        c = np.diag((u * d_in[None, :]) @ u_th.conj().T)          # Tr(U_thᴴ D_out W) = Σ_i D_out,i (W U_thᴴ)_ii
        d_out = np.exp(-1j * np.angle(c))
        c = np.diag(u_th.conj().T @ (d_out[:, None] * u))         # Σ_j D_in,j (U_thᴴ D_out U)_jj
        d_in = np.exp(-1j * np.angle(c))
    tr = np.trace(u_th.conj().T @ (d_out[:, None] * u * d_in[None, :]))
    return float(np.abs(tr) ** 2 / d**2)
