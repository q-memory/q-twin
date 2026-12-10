"""S-7 sensitivity, on the made-up packs of ``tests/packs``.

The exit test of C-10 for S-7: it runs on the 6-mode example with no plug-in installed, and its
report says ideal calibration was used. Small seed and target counts throughout.
"""

from __future__ import annotations

import csv
import shutil
from pathlib import Path

import h5py
import pytest
import yaml
from run_checks import check_run, meta_argv, progress_writes, run_root

from qmemory_sim import pdk
from qmemory_sim.packs import load_pack
from studies import _run
from studies.s7_sensitivity import _loss_effects, main, run

REPO = Path(__file__).resolve().parent.parent
PACKS = REPO / "tests" / "packs"
DEMO = "demo-mesh-6"
SMALL = {"seeds": "1000:1", "targets": 3, "workers": 1}


@pytest.fixture(autouse=True)
def no_env(monkeypatch):
    monkeypatch.delenv(pdk.ENV_VAR, raising=False)
    monkeypatch.setenv("QTWIN_GIT_COMMIT", "c0ffee1")


def leaf(value, unit, status="target"):
    return {"value": value, "unit": unit, "status": status, "source": "made-up test"}


def root_of(d: Path) -> dict:
    with h5py.File(d / "results.h5") as f:
        assert len(f["gates"]) == 0
        return dict(f.attrs)


def effects_of(d: Path) -> list[dict]:
    with open(d / "effects.csv", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def test_runs_on_the_6_mode_example_with_ideal_calibration(tmp_path):
    d = run(DEMO, "nominal", PACKS, tmp_path, **SMALL)
    root = root_of(d)
    assert root["state"] == "done" and root["verdict"] == "N/A" and root["progress"] == "13 of 13 chip runs"
    assert (root["calibration_method"], root["calibration_requested"]) == ("ideal", "miller")
    assert len(root["top_inputs"]) == 3
    effects = effects_of(d)
    assert {e["gate"] for e in effects} >= {"G2", "G4"}           # the example's calibration and settling gates
    assert not any(e["input"] == "Propagation loss" for e in effects)
    report = (d / "report.md").read_text(encoding="utf-8")
    assert "**Ideal calibration was used.**" in report and "\n---\n\nWorst evidence label: " in report
    assert "no loss input" in report and "designs/" not in report
    assert (d / "fig_tornado.svg").is_file()


def test_loss_inputs_with_a_per_element_path(tmp_path):
    folder = tmp_path / "upload" / DEMO
    shutil.copytree(PACKS / DEMO, folder)
    f = folder / "profile.yaml"
    data = yaml.safe_load(f.read_text(encoding="utf-8"))
    data["optics"].update({"propagation_db_per_cm": leaf(0.5, "dB/cm"), "path_length_cm": leaf(2, "cm"),
                           "mmi_excess_loss_db": leaf(0.05, "dB"), "pigtails_db": leaf(0.3, "dB")})
    f.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")
    d = run(DEMO, "weak", folder.parent, tmp_path / "out", **SMALL)
    loss = [e for e in effects_of(d) if e["gate"] == "G1"]
    assert {e["input"] for e in loss} == {"Edge coupler, per facet", "Propagation loss", "MMI excess loss", "Array pigtails, connectors"}
    edge = next(e for e in loss if e["input"].startswith("Edge"))
    assert edge["low"] == "0.7 dB" and edge["high"] == "1.8 dB"     # the pack's best and weak corners


def test_command_line_refuses_every_corner(tmp_path):
    with pytest.raises(SystemExit) as exc:
        main(["--pack-dir", str(PACKS / DEMO), "--results-root", str(tmp_path), "--corner", "all"])
    assert exc.value.code == _run.EXIT_USAGE
    assert main(["--pack-dir", str(PACKS / DEMO), "--results-root", str(tmp_path), "--seeds", "1000:1", "--targets", "2",
                 "--workers", "1"]) == _run.EXIT_OK


# --------------------------------------------------------------------------- C-11: what web reads


def test_c11_the_run_holds_what_web_reads(tmp_path, monkeypatch):
    seen = progress_writes(monkeypatch)
    data = tmp_path / "data"
    assert main(["--pack-dir", str(PACKS / DEMO), "--seeds", "1000:1", "--targets", "3", "--workers", "1", *meta_argv(data)]) == 0
    [d] = (run_root(data) / "s7").iterdir()
    r = check_run(d, data, study="S-7", project="p1", pack_version=3, corner="nominal", unit="chip runs")
    a, s = r["attributes"], r["summary"]
    assert seen[0] == "0 of 13 chip runs"
    assert a["verdict"] == "N/A" and r["gates"] == []                  # S-7 ranks inputs; it scores no gate of its own
    chart = s["chart"]
    assert (chart["kind"], chart["unit"], chart["better"], chart["threshold"]) == ("bars", "%", "lower", None)
    assert chart["x"] == list(a["top_inputs"]) + chart["x"][3:] and len(s["spark"]) <= 6
    assert s["spark"] == sorted(s["spark"], reverse=True)


# --------------------------------------------------------------------------- a mesh without columns (K-04's finding)


def copy_pack(tmp_path: Path, name: str = DEMO) -> Path:
    dest = tmp_path / "upload" / name
    shutil.copytree(PACKS / name, dest)
    return dest


def edit_yaml(path: Path, change) -> None:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    change(data)
    path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")


@pytest.mark.parametrize("family", ["reck", "multiport", "custom"])
def test_a_mesh_without_columns_ends_s7_with_exit_5_not_a_traceback(tmp_path, capsys, family):
    folder = copy_pack(tmp_path)
    edit_yaml(folder / "design.yaml", lambda d: d.__setitem__("mesh", {"family": family}))
    assert main(["--pack-dir", str(folder), "--results-root", str(tmp_path / "res"), "--seeds", "1000:1", "--targets", "2",
                 "--workers", "1"]) == _run.EXIT_INPUT
    err = capsys.readouterr().err
    assert "S-7 cannot run on this pack" in err and family in err and "Traceback" not in err
    assert not list((tmp_path / "res").rglob("results.h5"))


def test_the_loss_effects_on_a_mesh_without_columns_are_a_missing_input(tmp_path):
    folder = copy_pack(tmp_path, "demo-mesh-16")         # gives the per-element loss path
    edit_yaml(folder / "design.yaml", lambda d: d.__setitem__("mesh", {"family": "reck"}))
    pack = load_pack(folder.parent, "demo-mesh-16")
    with pytest.raises(_run.MissingInput, match="reck"):
        _loss_effects(_run.Inputs(pack, "nominal", _run.open_adapter(None, pack)), 1.0, "G3")
