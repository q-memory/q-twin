"""S-2 calibration yield, on the made-up packs of ``tests/packs``.

The exit test of C-10 for S-2: it runs on the 6-mode example with no plug-in installed, and its
report says ideal calibration was used (the example names `miller`, which is not installed).
Small seed and target counts throughout.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import h5py
import pytest
import yaml
from run_checks import check_run, meta_argv, progress_writes, run_root

from qmemory_sim import pdk
from studies import _chip, _run
from studies.s2_calibration import main, permutation_targets, run

REPO = Path(__file__).resolve().parent.parent
PACKS = REPO / "tests" / "packs"
DEMO = "demo-mesh-6"
SMALL = {"seeds": "1000:2", "targets": 3, "workers": 1, "perms": 2}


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


def gates_of(d: Path) -> dict[str, dict]:
    with h5py.File(d / "results.h5") as f:
        return {f["gates"][k].attrs["gate"]: dict(f["gates"][k].attrs) for k in f["gates"]}


def root_of(d: Path) -> dict:
    with h5py.File(d / "results.h5") as f:
        return dict(f.attrs)


def test_runs_on_the_6_mode_example_with_ideal_calibration(tmp_path):
    d = run(DEMO, "nominal", PACKS, tmp_path, **SMALL)
    root = root_of(d)
    assert root["state"] == "done" and root["progress"] == "2 of 2 seeds"
    assert (root["calibration_method"], root["calibration_requested"]) == ("ideal", "miller")
    assert root["crosstalk"] == "fitted" and root["verdict"] in ("PASS", "AT RISK", "FAIL")
    assert "ideal calibration" in root["summary"]
    gates = gates_of(d)
    assert set(gates) == {"G2", "extinction", "G2-perm"}
    assert "ε_amp" in gates["G2"]["predicted"] and gates["G2"]["threshold"] == "< 1 %"
    assert gates["extinction"]["verdict"] == "INFO" and gates["G2-perm"]["verdict"] == "INFO"
    assert all(set(g) == {"gate", "pack", "corner", "predicted", "threshold", "verdict", "status"} for g in gates.values())
    report = (d / "report.md").read_text(encoding="utf-8")
    assert "**Ideal calibration was used.**" in report and "`miller`" in report
    assert "designs/" not in report and "\n---\n\nWorst evidence label: " in report
    assert (d / "fig_yield.svg").is_file() and (d / "run.log").is_file()
    csv_lines = (d / "results.csv").read_text(encoding="utf-8").splitlines()
    assert len(csv_lines) == 3 and "xt_err_fit" in csv_lines[0]


def test_every_corner_from_the_command_line_is_one_run(tmp_path, capsys):
    """J-10: `--corner all` is one run whose corner is `all`, checked as web reads it."""
    data = tmp_path / "data"
    code = main(["--pack-dir", str(PACKS / DEMO), "--corner", "all", "--seeds", "1000:2", "--targets", "2",
                 "--perms", "0", "--workers", "1", *meta_argv(data)])
    assert code == _run.EXIT_OK
    [d] = (run_root(data) / "s2").iterdir()
    assert capsys.readouterr().out.splitlines() == [str(d)]
    r = check_run(d, data, study="S-2", project="p1", pack_version=3, corner="all", unit="seeds")
    a = r["attributes"]
    assert (a["corner"], a["progress"], a["seeds"], a["calibration_method"]) == ("all", "6 of 6 seeds", 2, "ideal")
    corners = {g["corner"] for g in r["gates"]}
    assert corners <= {"nominal", "weak", "best", "all"} and {g["gate"] for g in r["gates"]} == {"G2", "extinction"}
    assert {"fig_yield_nominal.svg", "fig_yield_weak.svg", "fig_yield_best.svg", "results.csv", "run.log"} <= {
        f["name"] for f in r["files"]}
    with h5py.File(d / "results.h5") as f:
        assert sorted(f["corners"]) == ["best", "nominal", "weak"]
        assert f["corners/weak"].attrs["corner"] == "weak"
    assert "**Ideal calibration was used.**" in r["report_md"] and "## Best corner" in r["report_md"]
    rows = (d / "results.csv").read_text(encoding="utf-8").splitlines()
    assert rows[0].startswith("corner,") and len(rows) == 1 + 3 * 2


def test_fixed_crosstalk_is_recorded(tmp_path):
    d = run(DEMO, "nominal", PACKS, tmp_path, **{**SMALL, "perms": 0}, fit_xt=False)
    assert root_of(d)["crosstalk"] == "fixed"
    assert "G2-perm" not in gates_of(d)


def test_local_variance_beside_the_packs_method(tmp_path):
    d = run(DEMO, "nominal", PACKS, tmp_path, **{**SMALL, "seeds": "1000:1", "perms": 0}, lv=True)
    gates = gates_of(d)
    assert gates["G2-lv"]["verdict"] == "INFO" and "readings" in gates["G2-lv"]["predicted"]
    assert gates["G2-lvnx"]["verdict"] == "INFO"
    assert "arXiv:2607.14759" in (d / "report.md").read_text(encoding="utf-8")


def test_a_pack_that_names_a_built_in_method_runs_it(tmp_path):
    folder = copy_pack(tmp_path)
    edit_yaml(folder / "design.yaml", lambda x: x.update(calibration={"method": "local_variance"}))
    d = run(DEMO, "nominal", folder.parent, tmp_path / "out", **{**SMALL, "seeds": "1000:1", "perms": 0})
    root = root_of(d)
    assert (root["calibration_method"], root["calibration_requested"]) == ("local_variance", "local_variance")
    assert "Ideal calibration was used" not in (d / "report.md").read_text(encoding="utf-8")


def test_extinction_gate_and_unscored_gate(tmp_path):
    folder = copy_pack(tmp_path)

    def gates(g):
        g["gates"] = [
            {"id": "EX", "name": "worst MZI extinction", "threshold": "> 20 dB", "study": "S-2", "status": "target",
             "source": "made-up test"},
            {"id": "ODD", "name": "photon number", "threshold": "≥ 2", "study": "S-1, S-2", "status": "target",
             "source": "made-up test"},
        ]
    edit_yaml(folder / "gates.yaml", gates)
    d = run(DEMO, "nominal", folder.parent, tmp_path / "out", **{**SMALL, "perms": 0})
    rows = gates_of(d)
    assert set(rows) == {"EX"} and rows["EX"]["verdict"] in ("PASS", "AT RISK", "FAIL")
    report = (d / "report.md").read_text(encoding="utf-8")
    assert "**ODD**" in report and "not scored" in report


def test_no_gate_is_na(tmp_path):
    folder = copy_pack(tmp_path)
    edit_yaml(folder / "gates.yaml", lambda g: g.update(gates=[g["gates"][0]]))
    d = run(DEMO, "nominal", folder.parent, tmp_path / "out", **{**SMALL, "perms": 0})
    assert root_of(d)["verdict"] == "N/A"


def test_a_missing_value_ends_with_exit_5(tmp_path, capsys):
    folder = copy_pack(tmp_path)
    edit_yaml(folder / "profile.yaml", lambda p: p["heaters"].pop("crosstalk_neighbour_pct"))
    code = main(["--pack-dir", str(folder), "--results-root", str(tmp_path / "out"), "--seeds", "1000:1", "--workers", "1"])
    assert code == _run.EXIT_INPUT
    assert "crosstalk_neighbour_pct" in capsys.readouterr().err
    assert not (tmp_path / "out").exists()


def test_bad_seeds_is_a_command_line_error(tmp_path):
    with pytest.raises(SystemExit) as exc:
        main(["--pack-dir", str(PACKS / DEMO), "--results-root", str(tmp_path), "--seeds", "many"])
    assert exc.value.code == _run.EXIT_USAGE


def test_permutation_targets():
    four = permutation_targets(4, 720)
    assert len(four) == 24 and four[0] == (0, 1, 2, 3) and len(set(four)) == 24
    assert len(permutation_targets(6, 720)) == 720
    assert len(permutation_targets(6, 100)) == 100
    eight = permutation_targets(8, 50)
    assert len(eight) == 50 and eight[0] == tuple(range(8)) and eight[1] == tuple(range(7, -1, -1))
    assert permutation_targets(6, 0) == []


# --------------------------------------------------------------------------- C-11: what web reads


def test_c11_the_run_holds_what_web_reads(tmp_path, monkeypatch):
    seen = progress_writes(monkeypatch)
    data = tmp_path / "data"
    assert main(["--pack-dir", str(PACKS / DEMO), "--seeds", "1000:2", "--workers", "1", "--targets", "3", "--perms", "2",
                 *meta_argv(data)]) == 0
    [d] = (run_root(data) / "s2").iterdir()
    r = check_run(d, data, study="S-2", project="p1", pack_version=3, corner="nominal", unit="seeds")
    a, s = r["attributes"], r["summary"]
    assert seen[0] == "0 of 2 seeds" and seen[-1] == "2 of 2 seeds"
    assert (a["seeds"], a["seed_base"], a["targets_seed"], a["crosstalk"]) == (2, 1000, _chip.TARGET_SEED, "fitted")
    assert s["status"] == a["evidence_label"] == "target + inference"
    chart = s["chart"]
    assert (chart["kind"], chart["unit"], chart["better"], chart["threshold"]) == ("line", "%", "lower", 1.0)
    assert chart["x"] == [1, 2] and s["spark"] == sorted(s["spark"])
    assert {g["status"] for g in r["gates"]} == {"calculated + inference"}


def test_the_figure_holds_every_chip_beyond_40(tmp_path):
    # the figure once kept 40 evenly spread chips of 50 and said nothing of the ones left out
    d = run(DEMO, "nominal", PACKS, tmp_path, seeds="1000:50", targets=1, workers=1, perms=2)
    with h5py.File(d / "results.h5") as f:
        spark, x = f["summary"].attrs["spark"].tolist(), f["summary/chart"].attrs["x"].tolist()
    assert x == list(range(1, 51)) and len(spark) == 50 and spark == sorted(spark)
