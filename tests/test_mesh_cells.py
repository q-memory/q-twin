"""Dual-arm MZI cell, its universality check and the deterministic compiler."""

from __future__ import annotations

import numpy as np
import pytest
from scipy.optimize import least_squares
from scipy.stats import unitary_group

from qmemory_sim import mesh


def test_dual_arm_cell_formula():
    # |T|² = [[sin² Δ, cos² Δ], [cos² Δ, sin² Δ]], Δ = (θ₁ − θ₂)/2
    th1, th2 = 1.1, 0.3
    t = mesh.transfer(2, [(0, 1)], np.array([[0.5, 0.5]]), np.array([[th1, th2]]), "dual_arm")[0]
    d = (th1 - th2) / 2
    assert np.allclose(np.abs(t) ** 2, [[np.sin(d) ** 2, np.cos(d) ** 2], [np.cos(d) ** 2, np.sin(d) ** 2]], atol=1e-12)


def test_dual_arm_common_shift_keeps_split():
    # the behaviour the cell is chosen for: equal heat on both arms moves only the common phase
    base = mesh.transfer(2, [(0, 1)], np.array([[0.5, 0.5]]), np.array([[1.1, 0.3], [1.6, 0.8]]), "dual_arm")
    assert np.allclose(np.abs(base[0]) ** 2, np.abs(base[1]) ** 2, atol=1e-12)


def test_dual_arm_edges_count():
    for n in (4, 6, 8, 16):
        assert len(mesh.dual_arm_edges(mesh.clements_columns(n))) == n // 2 - 1


@pytest.mark.parametrize("n", [4, 6, 8])
def test_dual_arm_rank(n):
    cols = mesh.clements_columns(n)
    pairs, edges = mesh.mzi_pairs(cols), mesh.dual_arm_edges(cols)
    rng = np.random.default_rng(n)
    need = (n - 1) ** 2
    plain = max(mesh.phase_rank(n, pairs, "dual_arm", rng.uniform(0, 2 * np.pi, 2 * len(pairs))) for _ in range(3))
    fixed = max(mesh.phase_rank(n, pairs, "dual_arm", rng.uniform(0, 2 * np.pi, 2 * len(pairs) + len(edges)),
                                edges=edges) for _ in range(3))
    ref = max(mesh.phase_rank(n, pairs, "theta_phi", rng.uniform(0, 2 * np.pi, 2 * len(pairs))) for _ in range(3))
    assert ref == need
    assert plain == need - (n // 2 - 1)
    assert fixed == need


def test_dual_arm_fit_n4_with_edges():
    n = 4
    cols = mesh.clements_columns(n)
    pairs, edges = mesh.mzi_pairs(cols), mesh.dual_arm_edges(cols)
    npar = 2 * len(pairs) + len(edges)
    rng = np.random.default_rng(1)
    target = unitary_group.rvs(n, random_state=rng)
    kappa = np.full((len(pairs), 2), 0.5)

    def res(x):
        u = mesh.transfer(n, pairs, kappa, x[:npar], "dual_arm", edges)[0]
        d = np.exp(1j * x[npar:npar + n])[:, None] * target * np.exp(1j * x[npar + n:])[None, :]
        r = (u - d).ravel()
        return np.concatenate([r.real, r.imag])

    best = min(np.linalg.norm(least_squares(res, rng.uniform(0, 2 * np.pi, npar + 2 * n), xtol=1e-12,
                                            ftol=1e-12, max_nfev=4000).fun) for _ in range(3))
    assert best < 1e-8


# --- deterministic compiler ------------------------------------------------------------------------

def _setup(n):
    cols = mesh.clements_columns(n)
    pairs = mesh.mzi_pairs(cols)
    return pairs, mesh.dual_arm_edges(cols), np.full((len(pairs), 2), 0.5)


@pytest.mark.parametrize("n", [4, 6, 8])
def test_decompose_theta_phi(n):
    pairs, _, kappa = _setup(n)
    rng = np.random.default_rng(100 + n)
    for _ in range(3):
        u = unitary_group.rvs(n, random_state=rng)
        p, d_out = mesh.decompose_theta_phi(u)
        assert p.shape == (2 * len(pairs),)
        assert np.all((p[0::2] >= 0) & (p[0::2] <= np.pi)) and np.all((p[1::2] >= 0) & (p[1::2] < 2 * np.pi))
        rec = d_out[:, None] * mesh.transfer(n, pairs, kappa, p)[0]
        assert np.linalg.norm(rec - u) / np.sqrt(n) < 1e-12


@pytest.mark.parametrize("n", [4, 6, 8])
@pytest.mark.parametrize("min_phase", [False, True])
def test_decompose_dual_arm(n, min_phase):
    pairs, edges, kappa = _setup(n)
    rng = np.random.default_rng(200 + n)
    for _ in range(3):
        u = unitary_group.rvs(n, random_state=rng)
        p, d_in, d_out = mesh.decompose_dual_arm(u, min_phase)
        assert p.shape == (2 * len(pairs) + len(edges),)
        assert np.all((p >= 0) & (p < 2 * np.pi))
        assert np.allclose(np.abs(d_in), 1) and np.allclose(np.abs(d_out), 1)
        rec = d_out[:, None] * mesh.transfer(n, pairs, kappa, p, "dual_arm", edges)[0] * d_in[None, :]
        assert np.linalg.norm(rec - u) / np.sqrt(n) < 1e-12


def test_theta_phi_min_phase_and_real_target():
    # min-phase re-gauge keeps the matrix and never raises the total; a real orthogonal target works too
    n = 6
    pairs, _, kappa = _setup(n)
    q, _ = np.linalg.qr(np.random.default_rng(7).standard_normal((n, n)))
    for u in (q, np.eye(n)):
        p, d_in, d_out = mesh.compile_mesh(u, "theta_phi")
        rec = d_out[:, None] * mesh.transfer(n, pairs, kappa, p)[0] * d_in[None, :]
        assert np.linalg.norm(rec - u) / np.sqrt(n) < 1e-12
        assert p.sum() <= mesh.compile_mesh(u, "theta_phi", min_phase=False)[0].sum() + 1e-9
