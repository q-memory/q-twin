"""Fock states, permanents, partial distinguishability.

Built so far (for S-3): the permanent (Ryser, with brute force as the cross-check),
two-photon output probabilities through any transfer matrix, partial
distinguishability for two photons, and the HOM visibility. More than two photons and
the post-selected CZ gate are not built yet.
Holds no chip numbers; every value comes from a design pack.
"""

from __future__ import annotations

import itertools
import math

import numpy as np

__all__ = ["permanent", "permanent_brute", "two_photon_probability", "overlap", "hom_visibility",  # noqa: RUF022
           "visibility_from_ratio", "visibility_ahn"]


def permanent(a: np.ndarray) -> complex:
    """Ryser's formula: perm(A) = (−1)^n Σ_{S ⊆ cols} (−1)^{|S|} Π_i Σ_{j∈S} a_ij. Fine up to n ≈ 20."""
    a = np.asarray(a, dtype=complex)
    n = a.shape[0]
    if n == 0:
        return 1.0 + 0j
    total = 0j
    for k in range(1, n + 1):
        for cols in itertools.combinations(range(n), k):
            total += (-1) ** k * np.prod(a[:, cols].sum(axis=1))
    return complex((-1) ** n * total)


def permanent_brute(a: np.ndarray) -> complex:
    """Sum over permutations; the independent check for ``permanent``."""
    a = np.asarray(a, dtype=complex)
    n = a.shape[0]
    return complex(sum(np.prod([a[i, p[i]] for i in range(n)]) for p in itertools.permutations(range(n))))


def two_photon_probability(t: np.ndarray, inputs: tuple[int, int], outputs: tuple[int, int], indist: float) -> float:
    """Probability of one photon in each of two different output modes.

    ``t``: field transfer matrix, column j is input j. ``indist``: indistinguishability I.
    P = I · |perm(T_sub)|² + (1 − I) · (|T_ki T_lj|² + |T_kj T_li|²).
    """
    (i, j), (k, l) = inputs, outputs
    sub = t[np.ix_([k, l], [i, j])]
    p_ident = abs(permanent(sub)) ** 2
    p_dist = abs(sub[0, 0] * sub[1, 1]) ** 2 + abs(sub[0, 1] * sub[1, 0]) ** 2
    return float(indist * p_ident + (1 - indist) * p_dist)


def overlap(delta_l: np.ndarray | float, l_c: float, i0: float = 1.0, c1: float = 1.0) -> np.ndarray:
    """Indistinguishability against path mismatch: I = I0 · exp(−(ΔL / L_c)² · c₁) (c₁ **[inference]**)."""
    return i0 * np.exp(-((np.asarray(delta_l, dtype=float) / l_c) ** 2) * c1)


def hom_visibility(t: np.ndarray, inputs: tuple[int, int], outputs: tuple[int, int], indist: float) -> float:
    """Dip visibility V = 1 − C(I) / C(I = 0): the coincidence dip against fully distinguishable photons."""
    c = two_photon_probability(t, inputs, outputs, indist)
    c_far = two_photon_probability(t, inputs, outputs, 0.0)
    return 1 - c / c_far if c_far > 0 else float("nan")


def visibility_from_ratio(c_min: float, c_max: float) -> float:
    """Dip visibility from coincidence counts: 1 − C_min / C_max."""
    return 1 - c_min / c_max


def visibility_ahn(c_min: float, c_max: float) -> float:
    """The definition Ahn et al. (arXiv:2605.07281) use: (C_max − C_min) / (C_max + C_min)."""
    return (c_max - c_min) / (c_max + c_min)


def indist_from_ahn(v_ahn: float) -> float:
    """I that gives Ahn's visibility on an ideal 50:50 splitter: C_min / C_max = 1 − I, so I = 2V / (1 + V)."""
    return 2 * v_ahn / (1 + v_ahn)


def counts_for_precision(v: float, sigma: float) -> float:
    """Off-dip coincidences per point for a Poisson error ``sigma`` on V = 1 − N_dip / N_off.

    σ² ≈ (1 − V) / N_off + (1 − V)² / N_off, so N_off = ((1 − V) + (1 − V)²) / σ².
    """
    q = max(1 - v, 0.0)
    return max((q + q * q) / sigma**2, 1.0)


def coherence_length(lambda_m: float, d_lambda_m: float) -> float:
    """L_c = λ² / (π Δλ)."""
    return lambda_m**2 / (math.pi * d_lambda_m)
