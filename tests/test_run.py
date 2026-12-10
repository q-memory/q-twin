"""``studies/_run.py``: the shared command line, the root attributes and the helpers the studies import.

The exit test of C-08 runs ``tests/tiny_study.py`` (a study with no physics that uses the shared
parser and writers) on a copy of the made-up pack placed outside the repository.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import h5py
import pytest
import tiny_study

from qmemory_sim import calibration, pdk
from qmemory_sim.labels import Verdict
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
    assert a["pack_version"] == f"{NAME} v0.1"
    assert (a["adapter"], a["pdk_version"], a["pack_adapter"]) == ("generic_specs", "pack values only", "generic_specs")
    assert (a["seeds"], a["corner"], a["git_commit"], a["rung"]) == ("1000:3", "nominal", COMMIT, "none")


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
    assert (a["pack_version"], a["pack_date"], a["corner"], a["seeds"]) == (f"{NAME} v0.1", "2026-12-10", "nominal", "1000:3")
    assert (a["adapter"], a["pdk_version"], a["git_commit"]) == ("generic_specs", "pack values only", COMMIT)
    assert (a["source_id"], a["source_version"], a["source_commit"]) == ("", "", "")
    assert (a["calibration_method"], a["calibration_requested"]) == ("ideal", "ideal")
    assert (a["state"], a["verdict"], a["evidence_label"]) == ("done", "PASS", "literature")
    with h5py.File(run / "results.h5", "r") as f:
        assert f["gates/000"].attrs["gate"] == "G1"
    assert not (REPO / "results" / "s0").exists()


def test_corner_all_writes_one_folder_per_corner(outside, tmp_path):
    assert tiny_study.main(["--pack-dir", str(outside), "--results-root", str(tmp_path), "--corner", "all"]) == 0
    assert sorted(p.name.rsplit("_", 1)[1] for p in (tmp_path / "s0").iterdir()) == sorted(CORNERS)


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
    assert root_attributes(run)["pack_version"] == f"{NAME} v0.1"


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
