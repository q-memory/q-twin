"""The shared pieces of the studies that calibrate a chip (``studies/_chip.py``) and the gate matching of ``_run.py``.

C-10: a virtual chip is calibrated through ``calibration.choose(pack.calibration_method)``; with no plug-in
installed a pack that names a private method runs with ideal calibration, and the run says so.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import numpy as np
import pytest
import yaml

from qmemory_sim import calibration, classical, mesh, pdk
from qmemory_sim.packs import Gate, load_pack
from studies import _chip, _run

REPO = Path(__file__).resolve().parent.parent
PACKS = REPO / "tests" / "packs"
DEMO = "demo-mesh-6"


@pytest.fixture(autouse=True)
def no_env(monkeypatch):
    monkeypatch.delenv(pdk.ENV_VAR, raising=False)


def params_for(name: str = DEMO, root: Path = PACKS, corner: str = "nominal", method: str | None = None, **more):
    pack = load_pack(root, name)
    inp = _run.Inputs(pack, corner, _run.open_adapter(None, pack))
    choice = calibration.choose(method or pack.calibration_method)
    p = _chip.chip_params(pack, inp, _chip.bench_values(), targets=3, fit_xt=True, choice=choice)
    p.update(more)
    return p, choice, inp


# --------------------------------------------------------------------------- the choice of method


def test_the_demo_pack_names_a_private_method_and_runs_ideal():
    p, choice, _ = params_for()
    assert (choice.requested, choice.name) == ("miller", "ideal") and choice.warning
    assert p["method"] == "ideal"
    row = _chip.calibration_row(choice)
    assert "ideal calibration" in row and "miller" in row
    assert "ideal calibration" in _chip.calibration_note(choice)


def test_a_built_in_method_runs_as_named():
    _, choice, _ = params_for(method="local_variance")
    assert choice.name == "local_variance" and choice.warning is None
    assert "ideal" not in _chip.calibration_note(choice)


def test_ideal_needs_the_clements_mesh(tmp_path):
    # the 6-mode example with its columns in another order: the analytic decomposition does not apply
    shutil.copytree(PACKS / DEMO, tmp_path / "other")
    f = tmp_path / "other" / "design.yaml"
    data = yaml.safe_load(f.read_text(encoding="utf-8"))
    data["mesh"]["columns"] = [[list(p) for p in col] for col in reversed(mesh.clements_columns(6))]
    f.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    with pytest.raises(_run.MissingInput, match="Clements"):
        params_for("other", tmp_path)


def test_a_missing_split_is_a_missing_input(tmp_path):
    shutil.copytree(PACKS / DEMO, tmp_path / "x")
    f = tmp_path / "x" / "profile.yaml"
    data = yaml.safe_load(f.read_text(encoding="utf-8"))
    del data["optics"]["mmi_split_pct"]
    f.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")
    with pytest.raises(_run.MissingInput, match="mmi_split_pct"):
        params_for("x", tmp_path)


# --------------------------------------------------------------------------- one virtual chip


def test_ideal_calibration_knows_the_chip_exactly():
    p, _, _ = params_for()
    chip = _chip.calibrate_chip(1000, p)
    t, m = chip.truth, chip.model
    assert np.array_equal(m.kappa, t.kappa) and np.array_equal(m.phi0, t.phi0) and np.array_equal(m.p_pi, t.p_pi)
    assert np.array_equal(chip.x_used, chip.x)
    assert chip.report.success and chip.report.readings == 0
    assert chip.method.name == "ideal"


def test_a_seed_gives_the_same_chip_whatever_the_method():
    p, _, _ = params_for()
    a = _chip.calibrate_chip(1001, p)
    b = _chip.calibrate_chip(1001, {**p, "method": "local_variance", "options": {"grid": 8, "samples": 3}})
    assert np.array_equal(a.truth.kappa, b.truth.kappa) and np.array_equal(a.truth.phi0, b.truth.phi0)
    assert np.array_equal(a.x_est, b.x_est)
    assert b.method.name == "local_variance" and b.report.readings > 0


def test_ideal_programs_a_target_to_the_coupler_error():
    # with every coupler at 50 % ideal calibration programs any target to the read-out noise
    p, _, _ = params_for()
    p.update(kappa0=0.5, spread=0.0)
    chip = _chip.calibrate_chip(1002, p)
    u = _chip.haar_targets(chip.modes, 2)
    power = np.array([chip.program(x) for x in u])
    a, b = _chip.scores(chip, chip.measure(power), u)
    assert a.max() < 1e-4 and b.max() < 1e-2
    t = chip.transfer(power[:1])[0]
    assert 1 - classical.fidelity_u(u[0], t) < 1e-9


def test_recalibration_after_drift_tracks_the_drifted_chip():
    p, _, _ = params_for()
    chip = _chip.calibrate_chip(1003, p)
    off = np.full(len(chip.truth.phi0), 0.3)
    model = chip.recalibrate(chip.model, chip.rng.uniform(0, 2, (4, len(off))) * chip.model.p_pi, off)
    assert np.allclose(model.phi0, chip.truth.phi0 + off)
    # the offset reads as a drifted φ0: the same power matrices either way
    pw = chip.rng.uniform(0, 1, (2, len(off))) * chip.model.p_pi
    drifted = calibration.model_powers(chip.modes, chip.pairs, model, chip.x, pw)
    assert np.allclose(drifted, _chip.true_powers(chip, pw, off))


def test_run_chips_inline_reports_progress(tmp_path):
    root = {"state": "running"}
    seen = []
    rows = _chip.run_chips(tmp_path, root, _square, [1, 2, 3], workers=1, unit="seeds",
                           log=lambda r: seen.append(r["x"]))
    assert sorted(r["x"] for r in rows) == [1, 4, 9] and sorted(seen) == [1, 4, 9]
    assert root["progress"] == "3 of 3 seeds"


def _square(x):
    return {"x": x * x}


def test_run_chips_marks_a_failed_run(tmp_path):
    h5py = pytest.importorskip("h5py")
    root = {"state": "running"}
    with pytest.raises(ZeroDivisionError):
        _chip.run_chips(tmp_path, root, _fail, [1, 0], workers=1, unit="seeds")
    with h5py.File(tmp_path / "results.h5") as f:
        assert f.attrs["state"] == "failed" and f.attrs["progress"].startswith("stopped after 1 of 2")


def _fail(x):
    return {"x": 1 / x}


# --------------------------------------------------------------------------- helpers the studies share


def test_extinction_follows_the_split():
    assert mesh.extinction_db(np.array([[0.48, 0.52]]))[0] == pytest.approx(27.96, abs=0.01)
    line = _chip.extinction_line({"kappa0": 0.48, "spread": 0.02})
    assert "46.0%" in line and "offset" in line
    assert "offset" not in _chip.extinction_line({"kappa0": 0.5, "spread": 0.015})


def test_gate_numbers_and_percent():
    assert _run.gate_numbers("< 1 % mean; < 3 % max") == [1.0, 3.0]
    assert _run.pct(0) == "0 %" and _run.pct(0.0123) == "1.23 %" and _run.pct(2e-6).endswith("e-04 %")


def test_yield_verdict():
    assert [_run.yield_verdict(y).value for y in (0.95, 0.9, 0.6, 0.2)] == ["PASS", "PASS", "AT RISK", "FAIL"]


def test_settle_time_interpolates():
    err = np.where(_chip.SETTLE_GRID < 2, 1.0, 0.0)
    assert 1.9 < _chip.settle_time(err, 0.5) <= 2.0
    assert _chip.settle_time(np.zeros_like(err), 0.5) == 0.0
    assert _chip.settle_time(np.ones_like(err), 0.5) == float("inf")


def test_settling_line_by_heater_variant():
    assert _chip.settling_line_ms("< 1 ms (standard heater); < 3 ms (undercut)", "undercut") == (3.0, "undercut")
    assert _chip.settling_line_ms("≤ 2 ms", "undercut") == (2.0, None)


# --------------------------------------------------------------------------- which gate asks for what (D-B-12 (1))


@pytest.mark.parametrize(("study", "name", "metric", "quantity"), [
    ("S-2", "calibration error", "amplitude error, mean", _run.CALIBRATION_ERROR),
    ("S-2", "worst MZI extinction", "", _run.EXTINCTION),
    ("S-3", "HOM visibility", "visibility", _run.HOM_VISIBILITY),
    ("S-4", "CNOT", "truth-table fidelity", _run.GATE_FIDELITY),
    ("S-5", "settling time", "heater settling", _run.SETTLING),
    ("S-5", "switch time", "", _run.SETTLING),
    ("S-5", "error after drift", "30 min", _run.DRIFT_ERROR),
    ("S-5", "phase drift rate", "", _run.DRIFT_RATE),
    ("S-3", "loss", "", None),
])
def test_quantity_of(study, name, metric, quantity):
    assert _run.quantity_of(Gate(id="X", threshold="t", name=name, metric=metric), study) == quantity


def test_gate_for_finds_a_gate_of_another_study():
    gates = [Gate(id="A", threshold="< 1 %", name="calibration error", study="S-2"),
             Gate(id="B", threshold="≤ 4 dB", name="fibre-to-fibre loss", study="S-1, S-2")]
    assert _run.gate_for(gates, "S-2", _run.CALIBRATION_ERROR).id == "A"
    assert _run.gate_for(gates, "S-1", _run.FIBRE_TO_FIBRE).id == "B"
    assert _run.gate_for(gates, "S-5", _run.SETTLING) is None
