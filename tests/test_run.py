"""``studies/_run.py``: the shared command line, the root attributes and the helpers the studies import.

The exit test of C-08 runs ``tests/tiny_study.py`` (a study with no physics that uses the shared
parser and writers) on a copy of the made-up pack placed outside the repository.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import h5py
import pytest
import tiny_study

from qmemory_sim import calibration, pdk
from qmemory_sim.labels import EvidenceLabel, Verdict
from qmemory_sim.packs import load_pack
from qmemory_sim.pdk import PdkValue
from studies import _run
from studies._run import (
    CORNERS,
    Inputs,
    corners_of,
    git_commit,
    number,
    parse_study_args,
    root_attrs,
    study_parser,
    verdict_le,
    worst_verdict,
)

REPO = Path(__file__).resolve().parent.parent
PACKS = REPO / "tests" / "packs"
NAME = "tiny-mesh-4"
COMMIT = "c0ffee1"


@pytest.fixture
def outside(tmp_path):
    """A copy of the made-up pack in a folder outside the repository."""
    dest = tmp_path / "upload" / NAME
    shutil.copytree(PACKS / NAME, dest)
    return dest


@pytest.fixture
def no_env(monkeypatch):
    monkeypatch.delenv("QTWIN_GIT_COMMIT", raising=False)
    monkeypatch.delenv(pdk.ENV_VAR, raising=False)


def parse(argv, **kw):
    return parse_study_args(study_parser("S-0", "Test", **kw), argv)


def root_attributes(run: Path) -> dict:
    with h5py.File(run / "results.h5", "r") as f:
        return {k: (v.decode() if isinstance(v, bytes) else v) for k, v in f.attrs.items()}


# --------------------------------------------------------------------------- the command line


def test_pack_dir_gives_the_folder_and_its_name(outside, tmp_path):
    args = parse(["--pack-dir", str(outside), "--results-root", str(tmp_path / "res")])
    assert (args.pack_root, args.pack_name) == (outside.parent, NAME)
    assert args.results == tmp_path / "res"


def test_the_old_command_line_keeps_working(tmp_path):
    args = parse(["--design", NAME, "--designs", str(PACKS), "--results", str(tmp_path / "res")])
    assert (args.pack_root, args.pack_name, args.results) == (PACKS, NAME, tmp_path / "res")


def test_the_old_defaults_are_the_repository_folders():
    args = parse(["--design", NAME])
    assert (args.pack_root, args.results) == (REPO / "designs", REPO / "results")
    assert (args.corner, args.seeds, args.workers, args.pdk) == ("nominal", None, 4, None)


def test_results_root_and_results_name_the_same_folder(tmp_path):
    a = parse(["--design", NAME, "--results-root", str(tmp_path)])
    b = parse(["--design", NAME, "--results", str(tmp_path)])
    assert a.results == b.results == tmp_path


@pytest.mark.parametrize("argv", [
    [],                                                       # no pack
    ["--design", NAME, "--pack-dir", "."],                    # two packs
])
def test_one_pack_is_named(argv, capsys):
    with pytest.raises(SystemExit) as e:
        parse(argv)
    assert e.value.code == 2
    assert "--design" in capsys.readouterr().err


def test_designs_does_not_go_with_pack_dir(outside, capsys):
    with pytest.raises(SystemExit):
        parse(["--pack-dir", str(outside), "--designs", str(PACKS)])
    assert "--designs" in capsys.readouterr().err


def test_a_pack_dir_that_is_not_a_folder_is_refused(tmp_path, capsys):
    with pytest.raises(SystemExit):
        parse(["--pack-dir", str(tmp_path / "missing")])
    assert "not a folder" in capsys.readouterr().err


def test_the_worker_command_line_parses(outside, tmp_path):
    args = parse(["--pack-dir", str(outside), "--results-root", str(tmp_path), "--corner", "weak",
                  "--seeds", "1000:5", "--workers", "2"], seeds="1000:50")
    assert (args.corner, args.seeds, args.workers) == ("weak", "1000:5", 2)
    assert parse(["--design", NAME], seeds="1000:50").seeds == "1000:50"


def test_corner_all_means_three_and_a_study_may_refuse_it(capsys):
    assert corners_of(parse(["--design", NAME, "--corner", "all"])) == list(CORNERS)
    assert corners_of(parse(["--design", NAME, "--corner", "best"])) == ["best"]
    with pytest.raises(SystemExit):
        parse(["--design", NAME, "--corner", "all"], corner_all=False)


def test_the_pdk_argument_has_no_built_in_default():
    parser = study_parser("S-0", "Test")
    action = next(a for a in parser._actions if "--pdk" in a.option_strings)
    assert action.default is None
    assert set(action.choices) == {*pdk.adapter_names(), pdk.PACK}
    for words in ("QTWIN_PDK", "run_pdk", "adapter", "pack"):
        assert words in action.help
    assert "default:" not in action.help.lower()


def test_the_help_names_the_new_and_the_old_arguments():
    text = study_parser("S-0", "Test").format_help()
    for arg in ("--pack-dir", "--results-root", "--design", "--designs", "--results", "--corner", "--seeds",
                "--workers", "--pdk"):
        assert arg in text


# --------------------------------------------------------------------------- git commit


def test_git_commit_reads_the_environment_first(monkeypatch):
    monkeypatch.setenv("QTWIN_GIT_COMMIT", COMMIT)
    monkeypatch.setattr(_run.subprocess, "run", lambda *a, **k: pytest.fail("git must not run"))
    assert git_commit() == COMMIT


def test_git_commit_runs_no_git_outside_a_source_checkout(monkeypatch, tmp_path, no_env):
    monkeypatch.setattr(_run, "REPO", tmp_path)   # an installed copy: no .git beside the code
    monkeypatch.setattr(_run.subprocess, "run", lambda *a, **k: pytest.fail("git must not run"))
    assert git_commit() == "—"


def test_git_commit_asks_git_in_a_source_checkout(monkeypatch, tmp_path, no_env):
    (tmp_path / ".git").mkdir()
    monkeypatch.setattr(_run, "REPO", tmp_path)
    calls = []

    def fake(cmd, **kw):
        calls.append((cmd, kw["cwd"]))
        out = "abc1234\n" if "rev-parse" in cmd else " M x.py\n"
        return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr="")

    monkeypatch.setattr(_run.subprocess, "run", fake)
    assert git_commit() == "abc1234+dirty"
    assert all(cwd == tmp_path for _, cwd in calls)


def test_git_commit_without_git_installed(monkeypatch, tmp_path, no_env):
    (tmp_path / ".git").mkdir()
    monkeypatch.setattr(_run, "REPO", tmp_path)

    def missing(*a, **k):
        raise FileNotFoundError("git")

    monkeypatch.setattr(_run.subprocess, "run", missing)
    assert git_commit() == "—"


# --------------------------------------------------------------------------- root attributes


def _attrs(**kw):
    pack = load_pack(PACKS, NAME)
    adapter = pdk.get_adapter("generic_specs")
    inp = Inputs(pack, "nominal", adapter)
    inp.value("optics", "loss_per_mzi_db")
    label = inp.worst()
    return root_attrs(pack, adapter, "nominal", label, "1000:3", 0.0, datetime(2026, 12, 10, 9, 30), **kw)


def test_root_attributes_without_a_source_or_calibration(monkeypatch):
    monkeypatch.setenv("QTWIN_GIT_COMMIT", COMMIT)
    a = _attrs()
    assert {k: a[k] for k in ("source_id", "source_version", "source_commit")} == dict.fromkeys(
        ("source_id", "source_version", "source_commit"), "")
    assert (a["calibration_method"], a["calibration_requested"]) == ("", "")
    assert (a["pack_version"], a["pack_name"], a["pack_release"], a["project"]) == (1, NAME, "0.1", NAME)
    assert (a["adapter"], a["pdk_version"], a["pack_adapter"]) == ("generic_specs", "pack values only", "generic_specs")
    assert (a["seeds"], a["seed_base"], a["corner"], a["git_commit"], a["rung"]) == (3, 1000, "nominal", COMMIT, "none")


def test_root_attributes_carry_the_run_header_web_reads():
    a = _attrs(study="S-0", run_id="2026-12-10T09-30_s0_x_nominal", meta=_run.RunMeta("proj-1", 4))
    assert (a["study"], a["run_id"], a["project"], a["pack_version"]) == ("S-0", "2026-12-10T09-30_s0_x_nominal", "proj-1", 4)
    assert a["evidence_label"] == "literature"
    assert datetime.fromisoformat(a["created"]).tzinfo is not None and isinstance(a["wall_time"], float)
    root = _run.finish_root({**a, "progress": "0 of 1 steps"}, 0.0, Verdict.INFO, "one line")
    assert (root["state"], root["verdict"], root["summary"], root["progress"]) == ("done", "N/A", "one line", "1 of 1 steps")
    assert [_run.root_verdict(v) for v in Verdict] == ["PASS", "FAIL", "AT RISK", "N/A", "N/A", "N/A"]


def test_report_text_helpers_write_commonmark():
    assert (_run.tag("target"), _run.tag("target", True), _run.tag("literature+calculated+inference")) == (
        "target", "target + inference", "literature + calculated + inference")
    assert "\n".join(_run.footer(EvidenceLabel("target", True))) == (
        "\n---\n\nWorst evidence label: **target + inference**. Nothing here is measured.\n")


def test_chart_and_summary():
    c = _run.chart("line", [0, 1.5], title="t", x_label="x", y_label="y", unit="%", threshold=1, better="lower")
    assert set(c) == set(_run.CHART_KEYS) and c["x"] == [0, 1.5] and (c["threshold"], c["y_max"]) == (1.0, None)
    assert _run.chart("bars", [1, "b"], title="t", x_label="x", y_label="y")["x"] == ["1", "b"]
    with pytest.raises(ValueError):
        _run.chart("pie", [1], title="t", x_label="x", y_label="y")
    s = _run.summary_attrs("line", EvidenceLabel("target", True), [1, 2], c)
    assert (s["status"], s["spark"]) == ("target + inference", [1.0, 2.0])
    for spark in ([1], [1, float("nan")]):
        with pytest.raises(ValueError):
            _run.summary_attrs("line", "target", spark, c)
    assert _run.thin(5) == [0, 1, 2, 3, 4] and len(_run.thin(61, 31)) == 31 and _run.thin(61, 31)[-1] == 60


def test_write_h5_writes_null_a_subgroup_and_an_empty_list(tmp_path):
    c = _run.chart("bars", [], title="t", x_label="x", y_label="y")
    _run.write_h5(tmp_path / "r.h5", {"a": None}, [{"gate": "G1", "status": "calculated+inference"}],
                  summary=_run.summary_attrs("l", "target", [], c))
    with h5py.File(tmp_path / "r.h5", "r") as f:
        assert isinstance(f.attrs["a"], h5py.Empty) and f["gates/000"].attrs["status"] == "calculated + inference"
        assert f["summary/chart"].attrs["kind"] == "bars" and isinstance(f["summary/chart"].attrs["threshold"], h5py.Empty)
        assert f["summary"].attrs["spark"].tolist() == [] and f["summary/chart"].attrs["x"].tolist() == []


def test_root_attributes_record_the_source():
    a = _attrs(source_id="made-up-source", source_version="3", source_commit="abc")
    assert (a["source_id"], a["source_version"], a["source_commit"]) == ("made-up-source", "3", "abc")


def test_root_attributes_record_the_method_that_ran_and_the_one_asked_for():
    a = _attrs(calibration=calibration.choose("ideal"))
    assert (a["calibration_method"], a["calibration_requested"]) == ("ideal", "ideal")
    fallback = calibration.choose("miller")          # known, not installed here: ideal runs instead
    a = _attrs(calibration=fallback)
    assert (a["calibration_method"], a["calibration_requested"]) == ("ideal", "miller")


# --------------------------------------------------------------------------- helpers


class _Kit:
    name, version = "made_up_kit", "1"

    def element(self, kind, **geom):
        return PdkValue(0.7, "dB", "made-up kit") if kind == "mmi" else None

    def heater(self, kind):
        return None

    def netlist(self, design):
        return None


def test_value_or_pdk_takes_the_pack_value_first_and_records_both():
    inp = Inputs(load_pack(PACKS, NAME), "nominal", _Kit())
    assert inp.value_or_pdk("Loss per MZI", "optics", "loss_per_mzi_db", "mmi") == 0.3
    c = inp.compared[-1]
    assert (c.used, c.pack_value, c.pdk.value) == ("pack", 0.3, 0.7)
    assert [leaf.key for leaf, _ in inp.used] == ["loss_per_mzi_db"]


def test_value_or_pdk_falls_back_to_the_pdk_and_then_says_neither():
    inp = Inputs(load_pack(PACKS, NAME), "nominal", _Kit())
    assert inp.value_or_pdk("MMI loss", "optics", "mmi_excess_loss_db", "mmi") == 0.7
    assert inp.compared[-1].used == "pdk" and inp.pdk_used[-1].value == 0.7
    with pytest.raises(KeyError, match="neither"):
        inp.value_or_pdk("Crossing", "optics", "crossing_db", "crossing")
    assert inp.compared[-1].used == "none"


def test_inputs_record_the_keys_a_study_read_and_their_worst_label():
    inp = Inputs(load_pack(PACKS, NAME), "best", None)
    assert inp.value("optics", "edge_coupler_db") == 0.8          # corner override
    assert inp.value("heaters", "p_pi_mW") == 25
    assert [(leaf.section, leaf.key) for leaf, _ in inp.used] == [("optics", "edge_coupler_db"), ("heaters", "p_pi_mW")]
    assert "+".join(inp.worst().tags()) == "target+inference"
    assert inp.spread_frac("heaters", "p_pi_mW") == pytest.approx(0.05)


def test_number_verdict_le_and_worst_verdict():
    assert (number("≤ 5 dB"), number(0.1), number("< 20")) == (5.0, 0.1, 20.0)
    with pytest.raises(ValueError):
        number("1–2")
    assert (verdict_le(4.0, 5.0), verdict_le(4.9, 5.0), verdict_le(5.1, 5.0)) == (Verdict.PASS, Verdict.AT_RISK, Verdict.FAIL)
    assert worst_verdict([Verdict.PASS, Verdict.AT_RISK]) == Verdict.AT_RISK
    assert worst_verdict([]) == Verdict.NOT_RUN


# --------------------------------------------------------------------------- exit: a study runs from a pack folder outside the repository


def test_a_study_runs_from_a_pack_folder_outside_the_repository(outside, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("QTWIN_GIT_COMMIT", COMMIT)
    monkeypatch.delenv(pdk.ENV_VAR, raising=False)
    results = tmp_path / "data" / "results"
    assert tiny_study.main(["--pack-dir", str(outside), "--results-root", str(results), "--corner", "nominal",
                            "--seeds", "1000:3", "--workers", "1"]) == 0
    [run] = (results / "s0").iterdir()
    assert run.name.endswith(f"_s0_{NAME}_nominal")
    assert capsys.readouterr().out.strip() == str(run)
    assert {p.name for p in run.iterdir()} == {"report.md", "results.h5"}
    a = root_attributes(run)
    assert (a["pack_version"], a["pack_date"], a["corner"], a["seeds"]) == (1, "2026-12-10", "nominal", 3)
    assert (a["adapter"], a["pdk_version"], a["git_commit"]) == ("generic_specs", "pack values only", COMMIT)
    assert (a["source_id"], a["source_version"], a["source_commit"]) == ("", "", "")
    assert (a["calibration_method"], a["calibration_requested"]) == ("ideal", "ideal")
    assert (a["state"], a["verdict"], a["evidence_label"]) == ("done", "PASS", "literature")
    with h5py.File(run / "results.h5", "r") as f:
        assert f["gates/000"].attrs["gate"] == "G1"
    assert not (REPO / "results" / "s0").exists()


def test_corner_all_writes_one_run_whose_corner_is_all(outside, tmp_path):
    """J-10: `--corner all` is one run, in one folder, whose corner is `all`."""
    assert tiny_study.main(["--pack-dir", str(outside), "--results-root", str(tmp_path), "--corner", "all"]) == 0
    [run] = (tmp_path / "s0").iterdir()
    assert run.name.endswith(f"_s0_{NAME}_all")
    assert root_attributes(run)["corner"] == "all"
    with h5py.File(run / "results.h5", "r") as f:
        assert [f["gates"][k].attrs["corner"] for k in f["gates"]] == ["all"]   # the same value at every corner


def test_the_run_records_the_fallback_when_the_method_cannot_run(outside, tmp_path):
    design = outside / "design.yaml"
    design.write_text(design.read_text().replace("method: ideal", "method: miller"))
    assert tiny_study.main(["--pack-dir", str(outside), "--results-root", str(tmp_path)]) == 0
    [run] = (tmp_path / "s0").iterdir()
    a = root_attributes(run)
    assert (a["calibration_method"], a["calibration_requested"]) == ("ideal", "miller")


def test_the_old_command_line_runs_the_study(tmp_path):
    designs = tmp_path / "designs"
    shutil.copytree(PACKS / NAME, designs / NAME)
    assert tiny_study.main(["--design", NAME, "--designs", str(designs), "--results", str(tmp_path / "res")]) == 0
    [run] = (tmp_path / "res" / "s0").iterdir()
    assert (root_attributes(run)["pack_version"], root_attributes(run)["pack_name"]) == (1, NAME)


def test_the_study_runs_as_its_own_process_outside_the_repository(outside, tmp_path):
    env = {k: v for k, v in os.environ.items() if k != pdk.ENV_VAR}
    env["QTWIN_GIT_COMMIT"] = COMMIT
    done = subprocess.run(
        [sys.executable, str(REPO / "tests" / "tiny_study.py"), "--pack-dir", str(outside),
         "--results-root", str(tmp_path / "res"), "--corner", "best"],
        cwd=tmp_path, env=env, capture_output=True, text=True, check=False, timeout=120,
    )
    assert done.returncode == 0, done.stderr
    run = Path(done.stdout.strip())
    assert run.parent == tmp_path / "res" / "s0"
    a = root_attributes(run)
    assert (a["corner"], a["git_commit"]) == ("best", COMMIT)


def test_a_pack_that_does_not_load_ends_the_study(outside, tmp_path):
    (outside / "gates.yaml").unlink()
    with pytest.raises(Exception, match="gates.yaml"):
        tiny_study.main(["--pack-dir", str(outside), "--results-root", str(tmp_path)])


# --------------------------------------------------------------------------- --run-id: the worker names the run (J-07)

RUN_ID = f"2026-12-10T09-00_s0_{NAME}_nominal-2"


@pytest.fixture
def run_id_reset(monkeypatch):
    """The run id a parse leaves for ``run_dir`` is put back after the test."""
    monkeypatch.setattr(_run, "_RUN_ID", None)


def test_run_id_is_optional_and_parsed(outside, tmp_path, run_id_reset):
    assert parse(["--pack-dir", str(outside)]).run_id is None
    assert parse(["--pack-dir", str(outside), "--run-id", RUN_ID]).run_id == RUN_ID


@pytest.mark.parametrize("bad", ["", ".", "..", "a/b", "a..b", "with space", "x" * 129, "ü"])
def test_a_run_id_that_is_not_one_safe_path_segment_is_refused(outside, bad, capsys, run_id_reset):
    with pytest.raises(SystemExit) as stop:
        parse(["--pack-dir", str(outside), "--run-id", bad])
    assert stop.value.code == _run.EXIT_USAGE
    assert "--run-id" in capsys.readouterr().err


def test_corner_all_takes_a_run_id_of_corner_all(outside, capsys, run_id_reset):
    parse(["--pack-dir", str(outside), "--corner", "all", "--run-id", f"2026-12-10T09-00_s0_{NAME}_all-3"])
    with pytest.raises(SystemExit):
        parse(["--pack-dir", str(outside), "--corner", "all", "--run-id", RUN_ID])
    assert "--run-id" in capsys.readouterr().err


def test_the_run_id_names_the_run_folder(outside, tmp_path, run_id_reset):
    assert tiny_study.main(["--pack-dir", str(outside), "--results-root", str(tmp_path), "--run-id", RUN_ID]) == 0
    assert [p.name for p in (tmp_path / "s0").iterdir()] == [RUN_ID]
    assert {p.name for p in (tmp_path / "s0" / RUN_ID).iterdir()} == {"report.md", "results.h5"}


def test_with_a_run_id_two_runs_in_one_minute_do_not_collide(outside, tmp_path, run_id_reset):
    first = f"2026-12-10T09-00_s0_{NAME}_nominal"
    for run_id in (first, RUN_ID):
        assert tiny_study.main(["--pack-dir", str(outside), "--results-root", str(tmp_path), "--run-id", run_id]) == 0
    assert sorted(p.name for p in (tmp_path / "s0").iterdir()) == [first, RUN_ID]


def test_a_run_id_whose_folder_exists_is_refused(outside, tmp_path, run_id_reset):
    (tmp_path / "s0" / RUN_ID).mkdir(parents=True)
    with pytest.raises(FileExistsError):
        tiny_study.main(["--pack-dir", str(outside), "--results-root", str(tmp_path), "--run-id", RUN_ID])


# F9: run_dir makes its folders one at a time below the results root, never through a link.


def plant_link(link: Path, target: Path) -> None:
    link.parent.mkdir(parents=True, exist_ok=True)
    target.mkdir(parents=True, exist_ok=True)
    os.symlink(target, link)


@pytest.mark.parametrize("hop", ["s0", f"s0/{RUN_ID}"])
def test_run_dir_never_makes_a_folder_through_a_link_below_the_results_root(tmp_path, run_id_reset, hop):
    results = tmp_path / "results"
    plant_link(results / hop, tmp_path / "elsewhere")
    _run._RUN_ID = RUN_ID
    with pytest.raises(OSError):
        _run.run_dir(results, 0, NAME, "nominal", datetime.now())
    assert list((tmp_path / "elsewhere").iterdir()) == []


def test_a_corner_of_an_all_run_is_never_made_through_a_link(tmp_path, run_id_reset, monkeypatch):
    results = tmp_path / "results"
    top = results / "s0" / ALL_ID
    top.mkdir(parents=True)
    plant_link(top / _run.STAGING, tmp_path / "elsewhere")
    monkeypatch.setattr(_run, "_ALL_RUN", _run._AllRun(top=top))
    with pytest.raises(OSError):
        _run.run_dir(results, 0, NAME, "weak", datetime.now())
    assert list((tmp_path / "elsewhere").iterdir()) == []


def test_the_results_root_itself_may_be_a_link_the_callers_choice(tmp_path, run_id_reset):
    plant_link(tmp_path / "results", tmp_path / "disk")
    _run._RUN_ID = RUN_ID
    d = _run.run_dir(tmp_path / "results", 0, NAME, "nominal", datetime.now())
    assert d == tmp_path / "results" / "s0" / RUN_ID and (tmp_path / "disk" / "s0" / RUN_ID).is_dir()


def test_run_dir_makes_a_missing_results_root_and_refuses_an_existing_run_folder(tmp_path, run_id_reset):
    _run._RUN_ID = RUN_ID
    d = _run.run_dir(tmp_path / "a" / "b", 0, NAME, "nominal", datetime.now())
    assert d.is_dir() and d == tmp_path / "a" / "b" / "s0" / RUN_ID
    with pytest.raises(FileExistsError):
        _run.run_dir(tmp_path / "a" / "b", 0, NAME, "nominal", datetime.now())


def test_corner_all_with_a_run_id_writes_one_folder_of_that_name(outside, tmp_path, run_id_reset):
    """J-10: the run id of an `all` job names its one run folder."""
    run_id = f"2026-12-10T09-00_s0_{NAME}_all-2"
    assert tiny_study.main(["--pack-dir", str(outside), "--results-root", str(tmp_path), "--corner", "all",
                            "--run-id", run_id]) == 0
    assert [p.name for p in (tmp_path / "s0").iterdir()] == [run_id]
    assert root_attributes(tmp_path / "s0" / run_id)["run_id"] == run_id


def test_without_a_run_id_a_study_names_its_folder_as_before(outside, tmp_path, run_id_reset):
    parse(["--pack-dir", str(outside), "--run-id", RUN_ID])
    assert tiny_study.main(["--pack-dir", str(outside), "--results-root", str(tmp_path)]) == 0
    [run] = (tmp_path / "s0").iterdir()
    assert run.name != RUN_ID and run.name.endswith(f"_s0_{NAME}_nominal")


def test_the_study_takes_the_run_id_as_its_own_process(outside, tmp_path):
    env = {k: v for k, v in os.environ.items() if k != pdk.ENV_VAR}
    done = subprocess.run(
        [sys.executable, str(REPO / "tests" / "tiny_study.py"), "--pack-dir", str(outside),
         "--results-root", str(tmp_path / "res"), "--run-id", RUN_ID],
        cwd=tmp_path, env=env, capture_output=True, text=True, check=False, timeout=120,
    )
    assert done.returncode == 0, done.stderr
    assert Path(done.stdout.strip()) == tmp_path / "res" / "s0" / RUN_ID


# --------------------------------------------------------------------------- corner `all`: one run of three corners (J-10)

ALL_ID = f"2026-12-10T09-00_s0_{NAME}_all"


def fake_corner(results: Path, corner: str, *, fail_at: str | None = None, measured: bool = False) -> Path:
    """One corner of a made-up study: two seeds with progress, gate G1 the same at every corner and G2 not, a
    figure, a CSV, a log and a report in the studies' form."""
    from studies._run import chart, finish_root, footer, start_progress, summary_attrs, write_h5

    started = time.monotonic()
    d = _run.run_dir(results, 0, NAME, corner, datetime.now())
    root = {"run_id": d.name, "project": "p1", "study": "S-0", "corner": corner, "pack_version": 3, "seeds": 2,
            "evidence_label": "calculated" if corner == "weak" else "target + inference", "adapter": "generic_specs",
            "pack_date": "2026-12-10", "pdk_version": "pack values only", "git_commit": "c0ffee1", "rung": "none",
            "tau_ms": {"nominal": 1.0, "weak": 2.0, "best": 0.5}[corner], "same_everywhere": "x"}
    start_progress(d / "results.h5", root, 2, "seeds")
    for done in (1, 2):
        if corner == fail_at:
            raise _run.MissingInput(f"{NAME} profile.yaml has no heaters.tau at {corner}")
        root["progress"] = f"{done} of 2 seeds"
        write_h5(d / "results.h5", root, [])
    predicted = {"nominal": "3.10 dB", "weak": "4.20 dB", "best": "2.90 dB"}[corner]
    gates = [{"gate": "G1", "pack": NAME, "corner": corner, "predicted": "6 MZIs", "threshold": "≤ 8 MZIs",
              "verdict": "PASS", "status": "target"},
             {"gate": "G2", "pack": NAME, "corner": corner, "predicted": predicted, "threshold": "≤ 4 dB",
              "verdict": "FAIL" if corner == "weak" else "PASS", "status": "calculated"}]
    (d / "fig_loss.svg").write_text(f"<svg>{corner}</svg>", encoding="utf-8")
    (d / "results.csv").write_text(f"quantity,value\nloss,{predicted.split()[0]}\n", encoding="utf-8")
    (d / "run.log").write_text(f"{corner} seed 1000\n", encoding="utf-8")
    report = [f"# S-0 · Tiny, {NAME}", "", f"Loss at the {corner} corner.", "", "## Question", "", "Is the loss low?",
              "", "## Result", "", "![Figure 1](fig_loss.svg)", "", "| Element | dB | Status |", "|---|---|---|",
              f"| Total | {predicted} | calculated |", "", "### Detail", "", "A note.",
              *footer(_run.parse_label(root["evidence_label"]), measured=measured)]
    (d / "report.md").write_text("\n".join(report), encoding="utf-8")
    verdict = Verdict.FAIL if corner == "weak" else Verdict.PASS
    finish_root(root, started, verdict, f"{predicted} fibre to fibre at {corner}.")
    figure = chart("bars", ["Total"], title="Loss", x_label="element", y_label="loss", unit="dB", threshold=4.0)
    write_h5(d / "results.h5", root, gates, summary=summary_attrs(root["summary"], root["evidence_label"],
                                                                   [float(predicted.split()[0])], figure))
    return d


def h5_tree(path: Path) -> tuple[dict, list[dict], dict]:
    def decode(v):
        v = v.decode() if isinstance(v, bytes) else v
        return v.tolist() if hasattr(v, "tolist") else v

    def group(g):
        out = {k: decode(v) for k, v in g.attrs.items()}
        out.update({k: group(v) for k, v in g.items()})
        return out

    with h5py.File(path, "r") as f:
        root = {k: decode(v) for k, v in f.attrs.items()}
        gates = [group(f["gates"][k]) for k in sorted(f["gates"])]
        return root, gates, {k: group(f[k]) for k in f if k != "gates"}


@pytest.fixture
def top_writes(monkeypatch):
    """Every `progress` written into an `all` run's own results.h5 (not a corner's), in order."""
    seen: list[str] = []
    real = _run.write_h5

    def spy(path, root, gates, summary=None):
        real(path, root, gates, summary)
        if Path(path).parent.name.endswith("_all") and "progress" in root:
            seen.append(f"{root.get('state')}: {root['progress']}")

    monkeypatch.setattr(_run, "write_h5", spy)
    return seen


def test_all_joins_the_three_corners_into_one_run(tmp_path, run_id_reset, top_writes):
    from run_checks import check_report

    _run._RUN_ID = ALL_ID
    d = _run.run_all(lambda corner: fake_corner(tmp_path, corner))
    assert d == tmp_path / "s0" / ALL_ID and [p.name for p in (tmp_path / "s0").iterdir()] == [ALL_ID]
    assert sorted(p.name for p in d.iterdir()) == sorted(
        ["results.h5", "report.md", "results.csv", "run.log", "fig_loss_nominal.svg", "fig_loss_weak.svg",
         "fig_loss_best.svg"])                                   # the corners' own folders are gone
    assert (d / "fig_loss_weak.svg").read_text() == "<svg>weak</svg>"
    assert (d / "results.csv").read_text().splitlines() == [
        "corner,quantity,value", "nominal,loss,3.10", "weak,loss,4.20", "best,loss,2.90"]
    assert (d / "run.log").read_text().splitlines() == [
        "== nominal ==", "nominal seed 1000", "== weak ==", "weak seed 1000", "== best ==", "best seed 1000"]

    root, gates, groups = h5_tree(d / "results.h5")
    assert (root["run_id"], root["corner"], root["state"], root["progress"]) == (ALL_ID, "all", "done", "6 of 6 seeds")
    assert root["verdict"] == "FAIL" and root["evidence_label"] == "target + inference"   # the worst of three
    assert root["same_everywhere"] == "x" and "tau_ms" not in root                  # each corner's own: below
    assert root["summary"].startswith("Nominal PASS, weak FAIL, best PASS. At nominal: ") and "3.10 dB" in root["summary"]
    # One row for a value that holds at every corner; one per corner otherwise.
    assert [(g["gate"], g["corner"], g["predicted"]) for g in gates] == [
        ("G1", "all", "6 MZIs"), ("G2", "nominal", "3.10 dB"), ("G2", "weak", "4.20 dB"), ("G2", "best", "2.90 dB")]
    corners = groups["corners"]
    assert sorted(corners) == ["best", "nominal", "weak"]
    assert (corners["weak"]["tau_ms"], corners["weak"]["verdict"], corners["weak"]["run_id"]) == (2.0, "FAIL", ALL_ID)
    assert corners["best"]["summary"]["spark"] == [2.9]
    summary = groups["summary"]
    assert summary["line"] == root["summary"] and summary["status"] == "target + inference"
    assert summary["spark"] == [3.1] and "nominal" in summary["chart"]["title"]

    report = (d / "report.md").read_text()
    check_report(report)
    assert report.startswith(f"# S-0 · Tiny, {NAME}, every corner\n")
    for corner in CORNERS:
        assert f"## {corner.capitalize()} corner" in report and f"](fig_loss_{corner}.svg)" in report
    assert "### Question" in report and "#### Detail" in report and "\n## Question" not in report
    assert report.count("Worst evidence label:") == 1
    assert report.endswith("Worst evidence label: **target + inference**. Nothing here is measured.\n")

    # Progress across the three corners, in the one file the worker reads, never going back.
    counts = [int(w.split(": ")[1].split()[0]) for w in top_writes]
    assert top_writes[0] == "running: 0 of 6 seeds" and top_writes[-1] == "done: 6 of 6 seeds"
    assert counts == sorted(counts) and {2, 4} <= set(counts)
    assert all(w.startswith("running") for w in top_writes[:-1])


def test_all_says_measured_when_one_corner_is(tmp_path, run_id_reset):
    d = _run.run_all(lambda corner: fake_corner(tmp_path, corner, measured=corner == "best"))
    assert (d / "report.md").read_text().rstrip().endswith("Worst evidence label: **target + inference**.")


def test_all_without_a_run_id_names_its_folder_for_the_corner_all(tmp_path, run_id_reset):
    d = _run.run_all(lambda corner: fake_corner(tmp_path, corner))
    assert d.name.endswith(f"_s0_{NAME}_all") and d.parent == tmp_path / "s0"


def test_a_corner_that_fails_ends_the_all_run_as_failed(tmp_path, run_id_reset):
    _run._RUN_ID = ALL_ID
    with pytest.raises(_run.MissingInput):
        _run.run_all(lambda corner: fake_corner(tmp_path, corner, fail_at="weak"))
    root, _, _ = h5_tree(tmp_path / "s0" / ALL_ID / "results.h5")
    assert root["state"] == "failed" and root["corner"] == "all"
    assert not (tmp_path / "s0" / ALL_ID / "report.md").exists()
    assert _run._ALL_RUN is None                      # the next run of this process is an ordinary one
    _run._RUN_ID = None
    assert _run.run_dir(tmp_path, 0, NAME, "nominal", datetime.now()).parent == tmp_path / "s0"


def test_run_corners_runs_all_as_one_run_and_prints_its_folder(tmp_path, run_id_reset, capsys):
    args = parse(["--design", NAME, "--corner", "all"])
    assert _run.run_corners(args, lambda corner: fake_corner(tmp_path, corner), "S-0") == _run.EXIT_OK
    [d] = (tmp_path / "s0").iterdir()
    assert capsys.readouterr().out.split() == [str(d)]
    args = parse(["--design", NAME, "--corner", "all"])
    assert _run.run_corners(args, lambda corner: fake_corner(tmp_path / "again", corner, fail_at="best"),
                            "S-0") == _run.EXIT_INPUT
    assert "cannot run on this pack" in capsys.readouterr().err
