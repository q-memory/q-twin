"""S-4 two-photon gate, on the made-up packs of ``tests/packs``.

The exit test of C-10 for S-4: it runs on the 6-mode example with no plug-in installed, and its
report says ideal calibration was used.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import h5py
import numpy as np
import pytest
import yaml
from run_checks import check_run, meta_argv, progress_writes, run_root

from qmemory_sim import calibration, mesh, pdk
from studies import _run
from studies.s4_gate import CNOT_TRUTH, GATE_MODES, cnot_unitary, fidelity, main, run, truth_table

REPO = Path(__file__).resolve().parent.parent
PACKS = REPO / "tests" / "packs"
DEMO = "demo-mesh-6"


@pytest.fixture(autouse=True)
def no_env(monkeypatch):
    monkeypatch.delenv(pdk.ENV_VAR, raising=False)
    monkeypatch.setenv("QTWIN_GIT_COMMIT", "c0ffee1")


def copy_pack(tmp_path: Path, name: str = DEMO) -> Path:
    dest = tmp_path / "upload" / name
    shutil.copytree(PACKS / name, dest)
    return dest


def edit_yaml(path: Path, change) -> None:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    change(data)
    path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")


def h5(d: Path) -> tuple[dict, dict]:
    with h5py.File(d / "results.h5") as f:
        return dict(f.attrs), {f["gates"][k].attrs["gate"]: dict(f["gates"][k].attrs) for k in f["gates"]}


def test_the_cnot_is_unitary_and_ideal_photons_give_its_truth_table():
    u = cnot_unitary()
    assert np.allclose(u @ u.conj().T, np.eye(6), atol=1e-12)
    tt, succ = truth_table(u, 1.0)
    assert fidelity(tt) == pytest.approx(1, abs=1e-9) and np.allclose(succ, 1 / 9)
    assert [int(np.argmax(r)) for r in tt] == CNOT_TRUTH


@pytest.mark.parametrize("modes", [6, 7, 16])
def test_on_a_larger_mesh_the_cnot_is_embedded_in_the_identity(modes):
    u = cnot_unitary(modes)
    assert u.shape == (modes, modes) and np.allclose(u @ u.conj().T, np.eye(modes), atol=1e-12)
    g = list(GATE_MODES)
    assert g == list(range(6))
    assert np.allclose(u[np.ix_(g, g)], cnot_unitary()), "the gate acts on the first six modes"
    rest = [m for m in range(modes) if m not in g]
    assert np.allclose(u[np.ix_(rest, rest)], np.eye(len(rest))) and np.allclose(u[np.ix_(g, rest)], 0)
    assert np.allclose(u[np.ix_(rest, g)], 0)
    tt, succ = truth_table(u, 1.0)
    assert fidelity(tt) == pytest.approx(1, abs=1e-9) and np.allclose(succ, 1 / 9)


def test_fewer_than_6_modes_cannot_hold_the_gate():
    with pytest.raises(ValueError, match="6 modes"):
        cnot_unitary(4)


def test_ideal_calibration_programs_the_embedded_cnot_on_16_modes():
    pairs = mesh.mzi_pairs(mesh.clements_columns(16))
    _phases, cost = calibration.get("ideal").match_phases(16, pairs, np.full((len(pairs), 2), 0.5), cnot_unitary(16),
                                                         np.random.default_rng(0))
    assert cost < 1e-20


def test_runs_on_the_16_mode_example_and_says_which_modes_hold_the_gate(tmp_path):
    d = run("demo-mesh-16", "nominal", PACKS, tmp_path, seeds="1000:1", workers=1)
    root, _gates = h5(d)
    assert root["state"] == "done" and root["progress"] == "1 of 1 seeds"
    report = (d / "report.md").read_text(encoding="utf-8")
    assert "modes 0–5 of 16" in report and "identity on modes 6–15" in report
    assert "modes 0–5 of 16" in (d / "run.log").read_text(encoding="utf-8")


def test_on_6_modes_the_report_says_the_gate_fills_the_chip(tmp_path):
    d = run(DEMO, "nominal", PACKS, tmp_path, seeds="1000:1", workers=1)
    report = (d / "report.md").read_text(encoding="utf-8")
    assert "modes 0–5 of 6" in report and "identity on modes" not in report


def test_ideal_calibration_programs_the_cnot_on_50_50_couplers():
    pairs = mesh.mzi_pairs(mesh.clements_columns(6))
    _phases, cost = calibration.get("ideal").match_phases(6, pairs, np.full((len(pairs), 2), 0.5), cnot_unitary(),
                                                         np.random.default_rng(0))
    assert cost < 1e-20


def test_runs_on_the_6_mode_example_with_ideal_calibration(tmp_path):
    d = run(DEMO, "nominal", PACKS, tmp_path, seeds="1000:2", workers=1)
    root, gates = h5(d)
    assert root["state"] == "done" and root["progress"] == "2 of 2 seeds"
    assert (root["calibration_method"], root["calibration_requested"]) == ("ideal", "miller")
    assert set(gates) == {"G5"} and root["verdict"] == gates["G5"]["verdict"] == "PASS"     # ≥ 90 % in the example
    report = (d / "report.md").read_text(encoding="utf-8")
    assert "**Ideal calibration was used.**" in report and "\n---\n\nWorst evidence label: " in report
    assert "designs/" not in report and "spec §" not in report
    assert (d / "fig_gate.svg").is_file()
    rows = (d / "results.csv").read_text(encoding="utf-8").splitlines()
    head = rows[0].split(",")
    assert float(rows[1].split(",")[head.index("fidelity_perfect_photons")]) > 0.99


def test_a_fidelity_gate_is_scored(tmp_path):
    folder = copy_pack(tmp_path)
    edit_yaml(folder / "gates.yaml", lambda g: g["gates"].append(
        {"id": "G5", "name": "CNOT truth-table fidelity", "threshold": "≥ 80 %", "study": "S-4", "status": "target",
         "source": "made-up test"}))
    d = run(DEMO, "nominal", folder.parent, tmp_path / "out", seeds="1000:1", workers=1)
    root, gates = h5(d)
    assert set(gates) == {"G5"} and gates["G5"]["verdict"] in ("PASS", "AT RISK", "FAIL")
    assert "truth-table fidelity" in gates["G5"]["predicted"] and root["verdict"] == gates["G5"]["verdict"]


def test_fewer_than_6_modes_ends_with_exit_5(tmp_path, capsys):
    folder = copy_pack(tmp_path)
    edit_yaml(folder / "design.yaml", lambda x: x.update(modes=4))
    code = main(["--pack-dir", str(folder), "--results-root", str(tmp_path / "out"), "--seeds", "1000:1", "--workers", "1"])
    assert code == _run.EXIT_INPUT and "6 modes" in capsys.readouterr().err


def test_command_line(tmp_path):
    assert main(["--pack-dir", str(PACKS / DEMO), "--results-root", str(tmp_path), "--seeds", "1000:1",
                 "--workers", "1"]) == _run.EXIT_OK


# --------------------------------------------------------------------------- C-11: what web reads


def test_c11_the_run_holds_what_web_reads(tmp_path, monkeypatch):
    folder = copy_pack(tmp_path)          # the example's G5: CNOT fidelity ≥ 90 %
    seen = progress_writes(monkeypatch)
    data = tmp_path / "data"
    assert main(["--pack-dir", str(folder), "--seeds", "1000:2", "--workers", "1", *meta_argv(data)]) == 0
    [d] = (run_root(data) / "s4").iterdir()
    r = check_run(d, data, study="S-4", project="p1", pack_version=3, corner="nominal", unit="seeds")
    s = r["summary"]
    assert seen[0] == "0 of 2 seeds"
    chart = s["chart"]
    assert (chart["kind"], chart["unit"], chart["better"], chart["threshold"], chart["y_max"]) == ("bars", "%", "higher", 90.0, 100.0)
    assert chart["x"][-1] == "I 1" and len(s["spark"]) == 5
    assert [g["status"] for g in r["gates"]] == ["literature + calculated + inference"]
