"""BUG-B01: the crosstalk system of a chip is factored once and reused, and nothing a study writes changes.

`thermal.power_for_phases` solved the H×H crosstalk system with `np.linalg.solve` for every target and every 2π
round. It now factors the matrix once (LU) and solves each right-hand side with that factor; a matrix that differs
in any element is factored again. The drive powers must equal the old ones to the last bit, so every study that
programs a chip (S-2, S-3, S-4, S-5, S-7 through ideal calibration; S-5's tracking directly) writes the same numbers.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from qmemory_sim import mesh, thermal

REPO = Path(__file__).resolve().parent.parent
PACKS = REPO / "tests" / "packs"


def reference_power_for_phases(phases, phi0, p_pi, x, rounds: int = 50):
    """The code before the fix, kept here as the reference."""
    want = np.mod(phases - phi0, 2 * np.pi)
    for _ in range(rounds):
        p = np.linalg.solve(x, want * p_pi / np.pi)
        neg = p < 0
        if not neg.any():
            return p
        want = want + 2 * np.pi * neg
    raise ValueError("no non-negative power setting found within the 2π rounds")


def a_chip(modes: int, seed: int, fraction: float = 0.1):
    """A crosstalk estimate as a study's bench has it (the matrix with a relative error per term), φ₀ and Pπ."""
    rng = np.random.default_rng(seed)
    x = thermal.crosstalk_matrix(mesh.clements_columns(modes), fraction)
    h = x.shape[0]
    off = ~np.eye(h, dtype=bool)
    x[off] *= 1 + rng.normal(0, 0.1, off.sum())
    return rng, x, rng.uniform(0, 2 * np.pi, h), rng.uniform(0.02, 0.03, h)


@pytest.mark.parametrize("modes", [6, 16, 32])
def test_the_drive_equals_the_old_solve_to_the_last_bit(modes):
    rounds_seen = set()
    for seed in range(2):
        rng, x, phi0, p_pi = a_chip(modes, seed, fraction=0.3)
        for _ in range(6):
            phases = rng.uniform(0, 2 * np.pi, x.shape[0])
            new = thermal.power_for_phases(phases, phi0, p_pi, x)
            old = reference_power_for_phases(phases, phi0, p_pi, x)
            assert np.array_equal(new, old)
            first = np.linalg.solve(x, np.mod(phases - phi0, 2 * np.pi) * p_pi / np.pi)
            rounds_seen.add(bool((first < 0).any()))
    assert True in rounds_seen or modes == 6, "the cases cover a second 2π round"


def test_one_chip_s_matrix_is_factored_once(monkeypatch):
    import scipy.linalg

    factored = []
    real = scipy.linalg.lu_factor
    monkeypatch.setattr(scipy.linalg, "lu_factor", lambda a, **kw: factored.append(1) or real(a, **kw))
    monkeypatch.setattr(np.linalg, "solve", lambda *a, **k: pytest.fail("np.linalg.solve called"))
    thermal.forget_factor()
    rng, x, phi0, p_pi = a_chip(16, 3, fraction=0.3)
    for _ in range(20):
        thermal.power_for_phases(rng.uniform(0, 2 * np.pi, x.shape[0]), phi0, p_pi, x.copy())
    assert len(factored) == 1


def test_a_matrix_that_differs_in_one_element_is_factored_again(monkeypatch):
    import scipy.linalg

    factored = []
    real = scipy.linalg.lu_factor
    monkeypatch.setattr(scipy.linalg, "lu_factor", lambda a, **kw: factored.append(1) or real(a, **kw))
    thermal.forget_factor()
    rng, x, phi0, p_pi = a_chip(6, 4)
    phases = rng.uniform(0, 2 * np.pi, x.shape[0])
    thermal.power_for_phases(phases, phi0, p_pi, x)
    x[0, 1] *= 1.0000001                    # changed in place: the kept factor no longer fits
    assert np.array_equal(thermal.power_for_phases(phases, phi0, p_pi, x),
                          reference_power_for_phases(phases, phi0, p_pi, x))
    other = a_chip(6, 5)[1]
    thermal.power_for_phases(phases, phi0, p_pi, other)
    assert len(factored) == 3


# ---------- every study that programs a chip writes the same numbers as with the old solve


def run_s2(root):
    from studies.s2_calibration import run
    return run("demo-mesh-6", "nominal", PACKS, root, seeds="1000:2", targets=8, perms=8, workers=1)


def run_s3(root):
    from studies.s3_hom import run
    return run("demo-mesh-6", "nominal", PACKS, root, seeds="1000:2", workers=1)


def run_s4(root):
    from studies.s4_gate import run
    return run("demo-mesh-6", "nominal", PACKS, root, seeds="1000:2", workers=1)


def run_s5(root):
    from studies.s5_drift import run
    return run("demo-mesh-6", "nominal", PACKS, root, seeds="1000:1", targets=6, workers=1, refit_min="10,30")


def run_s7(root):
    from studies.s7_sensitivity import run
    return run("demo-mesh-6", "nominal", PACKS, root, seeds="1000:1", targets=4, workers=1)


@pytest.mark.parametrize("study", [run_s2, run_s3, run_s4, run_s5, run_s7], ids=["S-2", "S-3", "S-4", "S-5", "S-7"])
def test_each_study_writes_the_same_numbers_as_with_the_old_solve(tmp_path, monkeypatch, study):
    thermal.forget_factor()
    new = study(tmp_path / "new")
    monkeypatch.setattr(thermal, "power_for_phases", reference_power_for_phases)
    old = study(tmp_path / "old")
    tables = sorted(p.name for p in new.glob("*.csv"))
    assert tables and tables == sorted(p.name for p in old.glob("*.csv"))
    for name in tables:
        assert (new / name).read_text() == (old / name).read_text(), name
