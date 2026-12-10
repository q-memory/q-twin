"""S-5 drift and recalibration, on the made-up packs of ``tests/packs``.

The exit test of C-10 for S-5: it runs on the 6-mode example with no plug-in installed, and its
report says ideal calibration was used. Small seed and target counts throughout.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import h5py
import numpy as np
import pytest
import yaml
from run_checks import check_run, meta_argv, progress_writes, run_root

from qmemory_sim import pdk
from studies import _run
from studies.s5_drift import main, refit_intervals, run, tracking_table

REPO = Path(__file__).resolve().parent.parent
PACKS = REPO / "tests" / "packs"
DEMO = "demo-mesh-6"
SMALL = {"seeds": "1000:2", "targets": 3, "workers": 1}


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


def test_runs_on_the_6_mode_example_with_ideal_calibration(tmp_path):
    d = run(DEMO, "nominal", PACKS, tmp_path, **SMALL)
    root, gates = h5(d)
    assert root["state"] == "done" and root["progress"] == "2 of 2 seeds"
    assert (root["calibration_method"], root["calibration_requested"]) == ("ideal", "miller")
    assert set(gates) == {"G4"} and gates["G4"]["threshold"] == "≤ 2 ms"
    assert "worst switch" in gates["G4"]["predicted"] and root["verdict"] == gates["G4"]["verdict"]
    assert root["heater_variant"] == "undercut" and root["settling_judged_on"] == "single heaters"
    assert root["tau_max_settling_ms"] > 0
    report = (d / "report.md").read_text(encoding="utf-8")
    assert "**Ideal calibration was used.**" in report and "\n---\n\nWorst evidence label: " in report
    assert "designs/" not in report and "spec " not in report
    assert (d / "fig_drift.svg").is_file() and (d / "drift_curves.csv").is_file()
    head = (d / "results.csv").read_text(encoding="utf-8").splitlines()[0]
    assert "recal_cal_lin_min" in head and "settle_a3_worst_tau_f0" in head


def test_drift_and_rate_gates(tmp_path):
    folder = copy_pack(tmp_path)

    def gates(g):
        g["gates"] += [
            {"id": "D1", "name": "error after drift", "threshold": "< 2 % over 30 min", "study": "S-5", "status": "target",
             "source": "made-up test"},
            {"id": "D2", "name": "phase drift rate", "threshold": "≤ 10 mrad/min", "study": "S-5", "status": "target",
             "source": "made-up test"},
            {"id": "D9", "name": "photon number", "threshold": "≥ 2", "study": "S-5", "status": "target", "source": "made-up test"},
        ]
    edit_yaml(folder / "gates.yaml", gates)
    d = run(DEMO, "nominal", folder.parent, tmp_path / "out", **{**SMALL, "seeds": "1000:1"})
    _, rows = h5(d)
    assert set(rows) == {"G4", "D1", "D2"}
    assert rows["D1"]["verdict"] in ("PASS", "AT RISK", "FAIL") and "at 30 min" in rows["D1"]["predicted"]
    assert rows["D2"]["verdict"] == "INFO"
    assert "**D9**" in (d / "report.md").read_text(encoding="utf-8")


def test_tracking_with_recalibration(tmp_path):
    d = run(DEMO, "nominal", PACKS, tmp_path, **{**SMALL, "seeds": "1000:1"}, refit_min="10,30")
    head = (d / "results.csv").read_text(encoding="utf-8").splitlines()[0]
    assert "track_max_r5_n10" in head and "track_max_r20_n30" in head
    assert "Drift tracking" in (d / "report.md").read_text(encoding="utf-8")


def test_differential_heaters_are_judged_on_the_pair(tmp_path):
    folder = copy_pack(tmp_path)
    edit_yaml(folder / "design.yaml", lambda x: x.update(differential_theta=True))
    d = run(DEMO, "nominal", folder.parent, tmp_path / "out", **{**SMALL, "seeds": "1000:1"})
    root, gates = h5(d)
    assert root["settling_judged_on"] == "differential theta pair"
    assert gates["G4"]["predicted"].startswith("differential θ pair")


def test_a_missing_response_time_ends_with_exit_5(tmp_path, capsys):
    folder = copy_pack(tmp_path)
    edit_yaml(folder / "profile.yaml", lambda p: p["heaters"].pop("response_undercut_ms"))
    code = main(["--pack-dir", str(folder), "--results-root", str(tmp_path / "out"), "--seeds", "1000:1", "--workers", "1"])
    assert code == _run.EXIT_INPUT and "response" in capsys.readouterr().err


def test_command_line(tmp_path):
    assert main(["--pack-dir", str(PACKS / DEMO), "--results-root", str(tmp_path), "--seeds", "1000:1", "--targets", "2",
                 "--workers", "1"]) == _run.EXIT_OK


def test_refit_intervals():
    assert refit_intervals("0") == () and refit_intervals(0) == () and refit_intervals("") == ()
    assert refit_intervals(10) == (10,) and refit_intervals("30,5,10,5") == (5, 10, 30)


def test_tracking_table_scaling():
    arr = {f"track_max_r{r:g}_n{n}": np.full(3, (r * n / 1000) ** 2) for r in (5.0, 6.4, 10.0, 15.0, 20.0) for n in (5, 10, 30)}
    t = tracking_table(arr, (5, 10, 30), 0.01)
    assert t["ref"] == 10
    assert t["rates"][5.0]["longest"] == 10 and t["rates"][15.0]["longest"] == 5 and t["rates"][20.0]["longest"] is None


# --------------------------------------------------------------------------- C-11: what web reads


def test_c11_the_run_holds_what_web_reads(tmp_path, monkeypatch):
    seen = progress_writes(monkeypatch)
    data = tmp_path / "data"
    assert main(["--pack-dir", str(PACKS / DEMO), "--seeds", "1000:1", "--workers", "1", "--targets", "3",
                 *meta_argv(data)]) == 0
    [d] = (run_root(data) / "s5").iterdir()
    r = check_run(d, data, study="S-5", project="p1", pack_version=3, corner="nominal", unit="seeds")
    s = r["summary"]
    assert seen[0] == "0 of 1 seeds"
    chart = s["chart"]
    assert (chart["kind"], chart["unit"], chart["better"]) == ("line", "%", "lower")
    assert chart["x"][0] == 0 and chart["x"][-1] == 60 and len(s["spark"]) <= 40
    assert [g["status"] for g in r["gates"]] == ["calculated + inference"]


def test_c11_a_run_with_only_info_rows_says_n_a(tmp_path):
    folder = copy_pack(tmp_path)
    edit_yaml(folder / "gates.yaml", lambda g: g.update(gates=[
        {"id": "D2", "name": "drift rate", "threshold": "< 5 mrad/min", "study": "S-5", "status": "target", "source": "made-up test"}]))
    d = run(DEMO, "nominal", folder.parent, tmp_path / "out", **{**SMALL, "seeds": "1000:1"})
    root, rows = h5(d)
    assert rows["D2"]["verdict"] == "INFO" and root["verdict"] == "N/A"
