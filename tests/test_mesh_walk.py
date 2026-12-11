"""BUG-B05: the mesh is walked a column at a time, each target is decomposed once per run, and nothing changes.

`mesh.transfer` walked the MZIs one at a time in Python, a dozen small numpy steps for each. It now builds every
cell's 2×2 matrix in one set of steps and applies the cells a column at a time: the cells of one column touch
different waveguides, so applying them together is applying them one after the other. The 2×2 products are the same
products, element by element, so the transfer matrices must equal the old ones to the last bit.

Ideal calibration decomposed a target again for every chip, although the targets are the same for every seed. It
now keeps each target's decomposition for the run (keyed by the target's exact bytes).

The proof, as for BUG-B01: the old walk and the old decomposition are kept here as the reference; the new walk equals
the old one to the last bit at 6, 16 and 32 modes; and S-2, S-3, S-4, S-5 and S-7, each run with the new code and
with the old, write byte-identical result tables and reports.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from qmemory_sim import mesh, thermal
from qmemory_sim.calibration import ideal

REPO = Path(__file__).resolve().parent.parent
PACKS = REPO / "tests" / "packs"


def reference_transfer(modes, pairs, kappa, phases, cell="theta_phi", edges=None):
    """The walk before the fix, one cell at a time, kept here as the reference."""
    if cell not in mesh.CELLS:
        raise ValueError(f"unknown cell `{cell}`")
    phases = np.atleast_2d(phases)
    s = phases.shape[0]
    c1, c2 = mesh.coupler(kappa[:, 0]), mesh.coupler(kappa[:, 1])
    u = np.broadcast_to(np.eye(modes, dtype=complex), (s, modes, modes)).copy()
    for m, (a, b) in enumerate(pairs):
        p0, p1 = phases[:, 2 * m], phases[:, 2 * m + 1]
        if cell == "dual_arm":
            d_mid = np.stack([np.exp(1j * p0), np.exp(1j * p1)], -1)
            t = c2[m] @ (d_mid[:, :, None] * c1[m][None])
        else:
            d_in = np.ones((s, 2), complex)
            d_in[:, 0] = np.exp(1j * p1)
            d_mid = np.ones((s, 2), complex)
            d_mid[:, 0] = -np.exp(1j * p0)
            t = c2[m] @ (d_mid[:, :, None] * (c1[m][None] * d_in[:, None, :]))
        rows = u[:, [a, b], :]
        u[:, [a, b], :] = t @ rows
        for e, (after, mode) in enumerate(edges or ()):
            if after == m:
                u[:, mode, :] *= np.exp(1j * phases[:, 2 * len(pairs) + e])[:, None]
    return u


def reference_decomposition_phases(modes, pairs, u_target):
    """Ideal calibration's decomposition before the fix: done again for every call."""
    if [tuple(p) for p in pairs] != mesh.mzi_pairs(mesh.clements_columns(modes)):
        raise ValueError("the analytic decomposition needs the MZIs in the Clements order of the mesh")
    phases, d = mesh.decompose_theta_phi(u_target)
    return phases, -np.angle(d), np.zeros(modes)


def a_mesh(modes: int, settings: int, seed: int, cell: str = "theta_phi"):
    rng = np.random.default_rng(seed)
    cols = mesh.clements_columns(modes)
    pairs = mesh.mzi_pairs(cols)
    edges = mesh.dual_arm_edges(cols) if cell == "dual_arm" else None
    kappa = 0.5 + rng.uniform(-0.05, 0.05, (len(pairs), 2))
    h = 2 * len(pairs) + len(edges or ())
    # phases as a study gives them: φ₀ plus a drive, so some past 2π, and a few negative ones
    phases = rng.uniform(-1, 4 * np.pi, (settings, h))
    return pairs, kappa, phases, edges


# ---------- the function: the new walk equals the old one to the last bit


@pytest.mark.parametrize("modes", [6, 16, 32])
@pytest.mark.parametrize("settings", [1, 20, 100])
def test_the_walk_equals_the_old_one_to_the_last_bit(modes, settings):
    for seed in range(2):
        pairs, kappa, phases, _ = a_mesh(modes, settings, seed)
        assert np.array_equal(mesh.transfer(modes, pairs, kappa, phases),
                              reference_transfer(modes, pairs, kappa, phases))


@pytest.mark.parametrize("modes", [6, 16, 32])
def test_the_dual_arm_walk_with_edges_equals_the_old_one_to_the_last_bit(modes):
    pairs, kappa, phases, edges = a_mesh(modes, 20, 7, "dual_arm")
    assert edges
    assert np.array_equal(mesh.transfer(modes, pairs, kappa, phases, "dual_arm", edges),
                          reference_transfer(modes, pairs, kappa, phases, "dual_arm", edges))
    assert np.array_equal(mesh.transfer(modes, pairs, kappa, phases[:, :2 * len(pairs)], "dual_arm"),
                          reference_transfer(modes, pairs, kappa, phases[:, :2 * len(pairs)], "dual_arm"))


def test_one_setting_as_a_flat_array_and_any_order_of_pairs_equal_the_old_walk():
    rng = np.random.default_rng(11)
    pairs = [(0, 1), (2, 3), (1, 2), (3, 4), (0, 1), (4, 5), (1, 2), (2, 3), (2, 3), (0, 1)]
    kappa = 0.5 + rng.uniform(-0.05, 0.05, (len(pairs), 2))
    phases = rng.uniform(0, 2 * np.pi, 2 * len(pairs) + 2)
    edges = [(1, 0), (6, 3)]
    for cell, e in (("theta_phi", None), ("dual_arm", edges)):
        assert np.array_equal(mesh.transfer(6, pairs, kappa, phases, cell, e),
                              reference_transfer(6, pairs, kappa, phases, cell, e))


def test_a_clements_mesh_is_walked_a_column_at_a_time():
    for modes in (6, 16, 32):
        cols = mesh.clements_columns(modes)
        steps = mesh.column_steps(tuple(mesh.mzi_pairs(cols)), ())
        assert [len(cells) for cells, *_ in steps] == [len(col) for col in cols]


# ---------- each target is decomposed once per run


def test_a_target_is_decomposed_once_and_gives_the_old_phases(monkeypatch):
    from scipy.stats import unitary_group

    modes = 6
    pairs = mesh.mzi_pairs(mesh.clements_columns(modes))
    targets = unitary_group.rvs(modes, size=3, random_state=np.random.default_rng(3))
    wanted = [reference_decomposition_phases(modes, pairs, u) for u in targets]
    calls = []
    real = mesh.decompose_theta_phi
    monkeypatch.setattr(mesh, "decompose_theta_phi", lambda u: calls.append(1) or real(u))
    ideal.forget_decompositions()
    for _ in range(4):                       # four chips, the same targets
        for u, want in zip(targets, wanted):
            got = ideal.decomposition_phases(modes, pairs, u)
            assert all(np.array_equal(g, w) for g, w in zip(got, want))
            got[0][:] = 0                    # a caller that changes its copy changes nothing kept
    assert len(calls) == 3
    other = targets[0].copy()
    other[0, 0] += 1e-15                     # a target that differs in one bit is decomposed again
    ideal.decomposition_phases(modes, pairs, other)
    assert len(calls) == 4


# ---------- every study that reads a chip writes the same numbers as with the old walk and decomposition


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
    return run("demo-mesh-6", "nominal", PACKS, root, seeds="1000:2", targets=6, workers=1, refit_min="10,30")


def run_s7(root):
    from studies.s7_sensitivity import run
    return run("demo-mesh-6", "nominal", PACKS, root, seeds="1000:2", targets=4, workers=1)


@pytest.mark.parametrize("study", [run_s2, run_s3, run_s4, run_s5, run_s7], ids=["S-2", "S-3", "S-4", "S-5", "S-7"])
def test_each_study_writes_the_same_numbers_as_with_the_old_walk(tmp_path, monkeypatch, study):
    thermal.forget_factor()
    ideal.forget_decompositions()
    new = study(tmp_path / "new")
    monkeypatch.setattr(mesh, "transfer", reference_transfer)
    monkeypatch.setattr(ideal, "decomposition_phases", reference_decomposition_phases)
    thermal.forget_factor()
    old = study(tmp_path / "old")
    files = sorted(p.name for p in [*new.glob("*.csv"), new / "report.md"])
    assert len(files) > 1 and files == sorted(p.name for p in [*old.glob("*.csv"), old / "report.md"])
    for name in files:                        # the tables and the report, which holds no time or date
        assert (new / name).read_bytes() == (old / name).read_bytes(), name
