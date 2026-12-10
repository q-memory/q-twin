"""The physics modules: they import only the standard library and the scientific stack, and a few checks on made-up values."""

from __future__ import annotations

import ast
import math
from pathlib import Path

import numpy as np

from qmemory_sim import classical, photons, sources, thermal

PHYSICS = ("mesh", "thermal", "classical", "photons", "sources")
STACK = {"__future__", "typing", "math", "itertools", "dataclasses", "numpy", "scipy"}
PACKAGE = Path(__file__).resolve().parent.parent / "qmemory_sim"


def test_physics_modules_import_only_the_scientific_stack():
    for name in PHYSICS:
        tree = ast.parse((PACKAGE / f"{name}.py").read_text(encoding="utf-8"))
        roots = {a.name.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.Import) for a in node.names}
        roots |= {(node.module or "").split(".")[0] for node in ast.walk(tree)
                  if isinstance(node, ast.ImportFrom) and node.level == 0}
        assert roots <= STACK, f"{name}: {sorted(roots - STACK)}"
        assert not any(isinstance(node, ast.ImportFrom) and node.level for node in ast.walk(tree)), name


def test_drive_envelope_is_current_then_voltage_limited():
    assert thermal.max_power_W(100.0, 0.01, 10.0) == 0.01  # I² R below V / I
    assert thermal.max_power_W(10_000.0, 0.01, 10.0) == 0.01  # V² / R above
    lo, hi = thermal.resistance_window_ohm(0.01, 0.01, 10.0)
    assert math.isclose(lo, 100.0) and math.isclose(hi, 10_000.0)
    assert thermal.resistance_window_ohm(1.0, 0.01, 10.0) is None


def test_power_for_phases_inverts_phases_from_power():
    x = thermal.crosstalk_matrix([[(0, 1)], [(1, 2)]], 0.05)
    assert np.allclose(x, x.T) and np.allclose(np.diag(x), 1)
    phi0, p_pi = np.zeros(4), np.full(4, 0.02)
    want = np.array([0.4, 2.0, 5.5, 1.0])
    p = thermal.power_for_phases(want, phi0, p_pi, x)
    assert np.all(p >= 0)
    assert np.allclose(np.mod(thermal.phases_from_power(p, phi0, p_pi, x), 2 * np.pi), want)


def test_settled_power_is_first_order_without_overdrive():
    p = thermal.settled_power(np.array([0.0]), np.array([1.0]), t=1.0, tau=1.0)
    assert np.allclose(p, 1 - math.exp(-1))


def test_metrics_of_a_perfect_match():
    u = np.array([[1, 1j], [1j, 1]]) / math.sqrt(2)
    m = classical.normalise_columns(np.abs(u) ** 2)
    assert math.isclose(classical.eps_amp(u, m), 0.0, abs_tol=1e-12)
    assert math.isclose(classical.eps_tv(u, m), 0.0, abs_tol=1e-12)
    phased = np.diag([1, 1j]) @ u @ np.diag([-1, 1j])
    assert math.isclose(classical.fidelity_u(u, phased), 1.0, rel_tol=1e-9)


def test_permanent_and_hong_ou_mandel_dip():
    a = np.random.default_rng(3).standard_normal((4, 4)) + 1j * np.random.default_rng(4).standard_normal((4, 4))
    assert np.isclose(photons.permanent(a), photons.permanent_brute(a))
    splitter = np.array([[1, 1j], [1j, 1]]) / math.sqrt(2)
    assert math.isclose(photons.two_photon_probability(splitter, (0, 1), (0, 1), 1.0), 0.0, abs_tol=1e-12)
    assert math.isclose(photons.hom_visibility(splitter, (0, 1), (0, 1), 0.9), 0.9, rel_tol=1e-9)


def test_pair_source_singles():
    source = sources.PairSource(pair_rate_hz=1000.0, indist=0.95, coherence_length_m=1e-3)
    assert source.singles_hz(0.25) == 250.0
