"""The public forward model and the two built-in methods, on small made-up chips."""

from __future__ import annotations

import ast
import math
from pathlib import Path

import numpy as np
import pytest

from qmemory_sim import classical, mesh, thermal
from qmemory_sim.calibration import Bench, CalibrationMethod, ChipModel, FitReport, get, model_powers
from qmemory_sim.calibration.ideal import IdealCalibration, decomposition_phases
from qmemory_sim.calibration.local_variance import LocalVarianceCalibration, LvReport, calibrate

CALIBRATION = Path(__file__).resolve().parent.parent / "qmemory_sim" / "calibration"
MODES = 4
PAIRS = mesh.mzi_pairs(mesh.clements_columns(MODES))
H = 2 * len(PAIRS)


def made_up_chip(seed: int = 1, spread: float = 0.0, xt: float = 0.05) -> ChipModel:
    """A 4-mode chip with made-up values; ``spread`` moves the couplers off 50 %."""
    rng = np.random.default_rng(seed)
    x = thermal.crosstalk_matrix(mesh.clements_columns(MODES), xt)
    return ChipModel(
        kappa=0.5 + rng.uniform(-spread, spread, (len(PAIRS), 2)),
        p_pi=rng.uniform(0.02, 0.03, H),
        phi0=rng.uniform(0, 2 * np.pi, H),
        eta_in=rng.uniform(0.7, 1.0, MODES),
        eta_out=rng.uniform(0.7, 1.0, MODES),
        x=x,
    )


def bench_for(truth: ChipModel | None, seed: int = 2, **options) -> Bench:
    rng = np.random.default_rng(seed)
    ref = truth or made_up_chip()
    x = ref.x

    def measure(p):
        return model_powers(MODES, PAIRS, ref, x, p) * (1 + rng.normal(0, 1e-3, (len(p), MODES, MODES)))

    start = ChipModel(np.full((len(PAIRS), 2), 0.5), np.full(H, 0.025), ref.phi0 + 0.1, np.ones(MODES), np.ones(MODES))
    return Bench(MODES, PAIRS, x_est=x.copy(), settings=rng.uniform(0, 2, (10, H)) * 0.025, measure=measure,
                 start=start, noise_rel=1e-3, rng=rng, truth=truth, options=options)


def haar(seed: int) -> np.ndarray:
    from scipy.stats import unitary_group

    return unitary_group.rvs(MODES, random_state=seed)


# ---- the forward model ------------------------------------------------------------


def test_model_powers_are_coupling_times_the_squared_transfer():
    chip = made_up_chip()
    p = np.random.default_rng(3).uniform(0, 0.05, (3, H))
    u = mesh.transfer(MODES, PAIRS, chip.kappa, thermal.phases_from_power(p, chip.phi0, chip.p_pi, chip.x))
    want = chip.eta_out[None, :, None] * np.abs(u) ** 2 * chip.eta_in[None, None, :]
    assert np.allclose(model_powers(MODES, PAIRS, chip, chip.x, p), want)


def test_a_lossless_chip_conserves_power_per_input():
    chip = made_up_chip()
    chip.eta_in[:] = 1.0
    chip.eta_out[:] = 1.0
    m = model_powers(MODES, PAIRS, chip, chip.x, np.full((2, H), 0.01))
    assert m.shape == (2, MODES, MODES)
    assert np.allclose(m.sum(axis=1), 1.0)


def test_a_chip_model_copy_shares_no_array():
    chip = made_up_chip()
    twin = chip.copy()
    twin.phi0[0] += 1.0
    twin.x[0, 0] = 9.0
    assert chip.phi0[0] != twin.phi0[0] and chip.x[0, 0] != 9.0


def test_the_model_module_holds_no_fitting():
    """D-B-7: only the chip model and the forward model are public; fitting stays in the plug-in."""
    tree = ast.parse((CALIBRATION / "model.py").read_text())
    imported = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    imported |= {n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    assert not any(m.startswith("scipy") for m in imported)
    defined = {n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.ClassDef))}
    assert defined == {"ChipModel", "model_powers", "Bench", "FitReport", "CalibrationMethod"}
    protocol = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "CalibrationMethod")
    for f in (n for n in protocol.body if isinstance(n, ast.FunctionDef)):
        assert ast.unparse(f.body[0]) == "...", f"{f.name} is a signature only, with no body"


# ---- ideal calibration ------------------------------------------------------------


def test_the_built_ins_offer_the_interface():
    assert isinstance(IdealCalibration(), CalibrationMethod)
    assert isinstance(LocalVarianceCalibration(), CalibrationMethod)


def test_ideal_fit_returns_the_chip_as_it_is():
    truth = made_up_chip()
    model, report = IdealCalibration().fit(bench_for(truth))
    assert model is not truth
    assert np.array_equal(model.phi0, truth.phi0) and np.array_equal(model.x, truth.x)
    assert report == FitReport(cost=0.0, rms_rel=0.0, nfev=0, success=True, readings=0)


def test_ideal_needs_the_chip_as_it_is():
    with pytest.raises(ValueError, match="needs the chip as it is"):
        IdealCalibration().fit(bench_for(None))


def test_ideal_refit_returns_the_drifted_chip():
    truth = made_up_chip()
    drifted = truth.copy()
    drifted.phi0 += 0.2
    model = IdealCalibration().refit(bench_for(drifted), truth)
    assert np.allclose(model.phi0, truth.phi0 + 0.2)


def test_decomposition_phases_rebuild_the_target_on_ideal_couplers():
    u = haar(5)
    phases, d_out, d_in = decomposition_phases(MODES, PAIRS, u)
    built = mesh.transfer(MODES, PAIRS, np.full((len(PAIRS), 2), 0.5), phases[None])[0]
    assert np.allclose(np.exp(1j * d_out)[:, None] * u * np.exp(1j * d_in)[None, :], built)


def test_decomposition_needs_the_clements_order():
    with pytest.raises(ValueError, match="Clements order"):
        decomposition_phases(MODES, PAIRS[::-1], haar(5))


def test_ideal_programming_reaches_the_target_on_a_chip_with_ideal_couplers():
    truth = made_up_chip()
    method = IdealCalibration()
    model, _ = method.fit(bench_for(truth))
    u_target = haar(7)
    power = method.program(MODES, PAIRS, model, truth.x, u_target, np.random.default_rng(0))
    assert power.shape == (H,) and (power >= 0).all()
    u = mesh.transfer(MODES, PAIRS, truth.kappa, thermal.phases_from_power(power, truth.phi0, truth.p_pi, truth.x))[0]
    assert classical.fidelity_u(u_target, u) > 1 - 1e-9


def test_ideal_programming_leaves_only_the_coupler_error():
    truth = made_up_chip(spread=0.03)
    method = IdealCalibration()
    model, _ = method.fit(bench_for(truth))
    u_target = haar(7)
    power = method.program(MODES, PAIRS, model, truth.x, u_target, np.random.default_rng(0))
    u = mesh.transfer(MODES, PAIRS, truth.kappa, thermal.phases_from_power(power, truth.phi0, truth.p_pi, truth.x))[0]
    assert 0.9 < classical.fidelity_u(u_target, u) < 1 - 1e-9


def test_ideal_match_phases_has_no_cost_on_ideal_couplers():
    u = haar(9)
    v, cost = IdealCalibration().match_phases(MODES, PAIRS, np.full((len(PAIRS), 2), 0.5), u, np.random.default_rng(0))
    assert v.shape == (H + 2 * MODES,)
    assert cost < 1e-20


def test_get_ideal_programs_like_the_class():
    truth = made_up_chip()
    a = get("ideal").program(MODES, PAIRS, truth, truth.x, haar(3), np.random.default_rng(0))
    b = IdealCalibration().program(MODES, PAIRS, truth, truth.x, haar(3), np.random.default_rng(0))
    assert np.allclose(a, b)


# ---- local variance ---------------------------------------------------------------


def test_local_variance_finds_the_phase_offsets():
    truth = made_up_chip(seed=4)
    rng = np.random.default_rng(11)
    model, rep = calibrate(truth, truth.x, truth.x, np.full(H, 0.025), 0.5, 1e-3, rng, grid=24)
    assert isinstance(rep, LvReport)
    assert rep.readings == H * 24 * 5
    assert rep.phi0_err_rms < 0.1
    assert rep.p_pi_err_rms < 0.1
    assert model.kappa.shape == truth.kappa.shape and np.allclose(model.kappa, 0.5)


def test_local_variance_as_a_method_reports_its_readings():
    truth = made_up_chip(seed=4)
    model, report = LocalVarianceCalibration().fit(bench_for(truth, grid=24))
    assert report.readings == H * 24 * 5
    assert math.isnan(report.rms_rel)
    assert set(report.notes) == {"phi0_err_rms", "p_pi_err_rms"}
    assert report.notes["phi0_err_rms"] < 0.1
    power = LocalVarianceCalibration().program(MODES, PAIRS, model, truth.x, haar(2), np.random.default_rng(0))
    assert power.shape == (H,)


def test_local_variance_needs_the_chip_as_it_is():
    with pytest.raises(ValueError, match="needs the chip as it is"):
        LocalVarianceCalibration().fit(bench_for(None))
