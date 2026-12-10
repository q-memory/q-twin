"""S-3 HOM and timing, on the made-up packs of ``tests/packs``.

The exit test of C-10 for S-3: it runs on the 6-mode example with no plug-in installed, and its
report says ideal calibration was used. S-8 reads the summary's "scan X with the APD".
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path

import h5py
import numpy as np
import pytest
import yaml
from run_checks import check_run, meta_argv, progress_writes, run_root

from qmemory_sim import pdk
from qmemory_sim.packs import load_pack
from studies import _chip, _run
from studies.s3_hom import anchor_ahn, main, run, target_unitary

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


def test_runs_on_the_6_mode_example_with_ideal_calibration(tmp_path):
    d = run(DEMO, "nominal", PACKS, tmp_path, seeds="1000:2", workers=1)
    root, gates = h5(d)
    assert root["state"] == "done" and root["progress"] == "2 of 2 seeds"
    assert (root["calibration_method"], root["calibration_requested"]) == ("ideal", "miller")
    assert set(gates) == {"G3"} and gates["G3"]["verdict"] in ("PASS", "AT RISK", "FAIL")
    assert "raw V" in gates["G3"]["predicted"] and root["verdict"] == gates["G3"]["verdict"]
    assert re.search(r"scan ([\d.]+ \w+) with the APD", root["summary"])           # what S-8 reads
    assert 0.9 < root["indist_zero_delay"] <= 1
    report = (d / "report.md").read_text(encoding="utf-8")
    assert "**Ideal calibration was used.**" in report and "\n---\n\nWorst evidence label: " in report
    assert "designs/" not in report and "spec §" not in report
    assert (d / "fig_hom.svg").is_file() and len((d / "results.csv").read_text(encoding="utf-8").splitlines()) == 3


def test_ideal_calibration_sets_the_splitter_to_50_50(tmp_path):
    d = run(DEMO, "nominal", PACKS, tmp_path, seeds="1000:1", workers=1)
    text = (d / "results.csv").read_text(encoding="utf-8").splitlines()
    row = dict(zip(text[0].split(","), text[1].split(",")))
    assert abs(float(row["split_reflect"]) - 0.5) < 0.02 and float(row["kept_in_modes_01"]) > 0.99
    assert float(row["visibility"]) == pytest.approx(0.95, abs=0.02)                 # the source sets V, not the chip


def test_command_line_and_a_missing_source(tmp_path, capsys):
    assert main(["--pack-dir", str(PACKS / DEMO), "--results-root", str(tmp_path / "a"), "--seeds", "1000:1",
                 "--workers", "1"]) == _run.EXIT_OK
    folder = copy_pack(tmp_path)
    edit_yaml(folder / "bench.yaml", lambda b: b.pop("source"))
    assert main(["--pack-dir", str(folder), "--results-root", str(tmp_path / "b"), "--seeds", "1000:1",
                 "--workers", "1"]) == _run.EXIT_INPUT
    assert "pair_rate_hz" in capsys.readouterr().err


def test_no_gate_is_na(tmp_path):
    folder = copy_pack(tmp_path)
    edit_yaml(folder / "gates.yaml", lambda g: g.update(gates=[g["gates"][0]]))
    d = run(DEMO, "nominal", folder.parent, tmp_path / "out", seeds="1000:1", workers=1)
    root, gates = h5(d)
    assert root["verdict"] == "N/A" and gates == {}


def test_target_and_anchor():
    u = target_unitary(4)
    assert np.allclose(u @ u.conj().T, np.eye(4)) and np.allclose(np.abs(u[:2, :2]) ** 2, 0.5)
    a = anchor_ahn()
    assert 0.95 < a["v_chip_ahn_def"] < 1 and a["reported_chip"] == 0.985


# --------------------------------------------------------------------------- C-11: what web reads


def test_c11_the_run_holds_what_web_reads(tmp_path, monkeypatch):
    seen = progress_writes(monkeypatch)
    data = tmp_path / "data"
    assert main(["--pack-dir", str(PACKS / DEMO), "--seeds", "1000:2", "--workers", "1", *meta_argv(data)]) == 0
    [d] = (run_root(data) / "s3").iterdir()
    r = check_run(d, data, study="S-3", project="p1", pack_version=3, corner="nominal", unit="seeds")
    a, s = r["attributes"], r["summary"]
    assert seen[0] == "0 of 2 seeds"
    assert re.search(r"scan ([\d.]+ \w+) with the APD", a["summary"])            # what S-8 reads
    chart = s["chart"]
    assert (chart["kind"], chart["better"]) == ("line", "lower") and chart["threshold"] == pytest.approx(0.1)
    assert 10 <= len(s["spark"]) <= 40 and chart["x"][0] < 0 < chart["x"][-1]
    assert [g["status"] for g in r["gates"]] == ["literature + calculated + inference"]


# --------------------------------------------------------------------------- a mesh without columns (K-04's finding)


@pytest.mark.parametrize("family", ["reck", "multiport", "custom"])
def test_a_mesh_without_columns_ends_s3_with_exit_5_not_a_traceback(tmp_path, capsys, family):
    folder = copy_pack(tmp_path)
    edit_yaml(folder / "design.yaml", lambda d: d.__setitem__("mesh", {"family": family}))
    assert main(["--pack-dir", str(folder), "--results-root", str(tmp_path / "res"), "--seeds", "1000:1",
                 "--workers", "1"]) == _run.EXIT_INPUT
    err = capsys.readouterr().err
    assert "S-3 cannot run on this pack" in err and family in err and "Traceback" not in err
    assert not list((tmp_path / "res").rglob("results.h5"))


def test_the_chip_loss_on_a_mesh_without_columns_is_a_missing_input(tmp_path):
    folder = copy_pack(tmp_path, "demo-mesh-16")         # gives the per-element loss path
    edit_yaml(folder / "design.yaml", lambda d: d.__setitem__("mesh", {"family": "reck"}))
    pack = load_pack(folder.parent, "demo-mesh-16")
    with pytest.raises(_run.MissingInput, match="reck"):
        _chip.chip_transmission_db(_run.Inputs(pack, "nominal", _run.open_adapter(None, pack)))
