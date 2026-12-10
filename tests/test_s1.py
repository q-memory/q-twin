"""S-1 drive envelope and loss, on the made-up packs of ``tests/packs``.

The exit test of C-09: S-1 runs on the 6-mode example at each corner with no plug-in installed.
S-1 scores the gates that ``gates.yaml`` gives it by ``study:``, whatever their ids; it loads no
other pack, and it asks an adapter for a grating coupler only when the adapter says it supplies one.
"""

from __future__ import annotations

import math
import re
import shutil
import subprocess
import sys
from pathlib import Path

import h5py
import pytest
import yaml
from run_checks import check_run, meta_argv, progress_writes, run_root

from qmemory_sim import mesh, pdk, thermal
from qmemory_sim.packs import load_pack
from qmemory_sim.pdk import PdkValue
from studies import _run, s1_drive
from studies.s1_drive import main, phase_turns, quantity_of, run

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
    """Rewrite one pack file: ``change`` gets the parsed YAML and edits it in place."""
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    change(data)
    path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")


def leaf(value, unit, status="target", **more):
    return {"value": value, "unit": unit, "status": status, "source": "made-up test", **more}


@pytest.fixture
def path_pack(tmp_path):
    """The 6-mode example with a per-element path, a driver and a heater limit, so every part of S-1 runs.

    Nominal: 2 × 1.0 dB facets + 0.5 dB/cm × 2 cm + 6 MZIs × 2 × 0.05 dB + 0.3 dB pigtails = 3.9 dB.
    """
    folder = copy_pack(tmp_path)

    def profile(p):
        p["optics"].update({
            "propagation_db_per_cm": leaf(0.5, "dB/cm"),
            "path_length_cm": leaf(2, "cm"),
            "mmi_excess_loss_db": leaf(0.05, "dB"),
            "pigtails_db": leaf(0.3, "dB"),
        })
        p["heaters"]["safe_power_undercut_mW"] = leaf(20, "mW", "literature")

    def bench(b):
        b["driver"] = {"i_max_mA": leaf(10, "mA"), "v_max_V": leaf(10, "V"), "dac_bits": leaf(16, "bits")}

    def gates(g):
        g["gates"] = [
            {"id": "LOSS-A", "name": "fibre-to-fibre loss", "threshold": "≤ 4 dB (stretch 3)", "study": "S-1",
             "status": "target", "source": "made-up test"},
            {"id": "MZI-B", "name": "loss per MZI", "threshold": "≤ 0.15 dB per MZI", "study": "S-1, S-2",
             "status": "target", "source": "made-up test"},
            {"id": "PH-C", "name": "phase range", "threshold": "every heater reaches 2π", "study": "S-1",
             "status": "target", "source": "made-up test"},
            {"id": "EXT-D", "name": "extinction", "threshold": "> 25 dB", "study": "S-1, S-2",
             "status": "target", "source": "made-up test"},
            {"id": "CAL-E", "name": "calibration error", "threshold": "< 1 %", "study": "S-2",
             "status": "target", "source": "made-up test"},
        ]

    edit_yaml(folder / "profile.yaml", profile)
    edit_yaml(folder / "bench.yaml", bench)
    edit_yaml(folder / "gates.yaml", gates)
    return folder


def attrs(run_dir: Path) -> dict:
    with h5py.File(run_dir / "results.h5", "r") as f:
        return {k: (v.decode() if isinstance(v, bytes) else v) for k, v in f.attrs.items()}


def gate_rows(run_dir: Path) -> dict[str, dict]:
    with h5py.File(run_dir / "results.h5", "r") as f:
        rows = [{k: (v.decode() if isinstance(v, bytes) else v) for k, v in f["gates"][k2].attrs.items()}
                for k2 in sorted(f["gates"])]
    return {r["gate"]: r for r in rows}


def one_run(folder: Path, results: Path, corner: str = "nominal", pdk_name: str | None = None) -> Path:
    return run(folder.name, corner, folder.parent, results, pdk_name)


# --------------------------------------------------------------------------- the pieces S-1 uses


@pytest.mark.parametrize("n", [4, 6, 12, 16])
def test_clements_count_and_depth(n):
    cols = mesh.clements_columns(n)
    assert len(cols) == n and mesh.mzi_count(cols) == n * (n - 1) // 2
    assert mesh.longest_path_mzis(n, cols) == n


def test_the_6_mode_example_columns_and_longest_path():
    cols = mesh.columns_for(load_pack(PACKS, DEMO).design)
    assert mesh.mzi_count(cols) == 15 and mesh.longest_path_mzis(6, cols) == 6


def test_resistance_window():
    lo, hi = thermal.resistance_window_ohm(0.060, 0.065, 20.0)
    assert lo == pytest.approx(0.060 / 0.065**2) and hi == pytest.approx(400 / 0.060)
    assert thermal.max_power_W(lo, 0.065, 20.0) == pytest.approx(0.060)
    assert thermal.resistance_window_ohm(10.0, 0.065, 20.0) is None


def test_phase_step_full_scale():
    r = 0.060 / 0.065**2
    assert thermal.phase_step_rad(2 * math.pi, 0.030, r, 0.065, 16) == pytest.approx(4 * math.pi / 2**16)


# --------------------------------------------------------------------------- exit: the 6-mode example at each corner


def test_no_plug_in_is_installed():
    assert pdk.adapter_names() == ("generic_specs",)


def test_s1_runs_on_the_6_mode_example_at_each_corner(tmp_path, capsys):
    folder = copy_pack(tmp_path)
    results = tmp_path / "results"
    for corner in ("nominal", "weak", "best"):
        assert main(["--pack-dir", str(folder), "--results-root", str(results / corner), "--corner", corner]) == 0
        [r] = (results / corner / "s1").iterdir()
        assert capsys.readouterr().out.split() == [str(r)]
        assert {p.name for p in r.iterdir()} == {"report.md", "results.h5", "results.csv", "fig_loss.svg"}
        a = attrs(r)
        assert (a["state"], a["adapter"], a["pdk_version"], a["seeds"]) == ("done", "generic_specs", "pack values only", 1)
        assert (a["pack_version"], a["pack_name"], a["pack_release"], a["calibration_method"]) == (1, "demo-mesh-6", "1.0", "")
        rows = gate_rows(r)
        assert set(rows) == {"G1"}                         # G2 to G4 are other studies' gates
        g = rows["G1"]
        # the pack states its own budget and no path length: 1.0 + 1.2 + 1.0 + 0.3 dB, at every corner
        assert (g["predicted"], g["verdict"], g["threshold"], g["corner"]) == ("3.50 dB", "PASS", "≤ 4 dB", corner)
        assert g["status"]
        assert a["verdict"] == "PASS" and "3.50 dB fibre to fibre" in a["summary"] and "meets G1" in a["summary"]
        text = (r / "report.md").read_text(encoding="utf-8")
        assert "states its own loss budget" in text
        assert corner != "weak" or "has corners its `loss_budget` does not carry" in text


def test_s1_corner_all_is_one_run_of_the_three_corners(tmp_path, capsys):
    """J-10: one run whose corner is `all`; G1 holds the same value at every corner, so it is one row `all`."""
    data = tmp_path / "data"
    assert main(["--pack-dir", str(PACKS / DEMO), "--corner", "all", *meta_argv(data)]) == 0
    [r] = (run_root(data) / "s1").iterdir()
    assert r.name.endswith(f"_s1_{DEMO}_all") and capsys.readouterr().out.split() == [str(r)]
    assert {p.name for p in r.iterdir()} == {"report.md", "results.h5", "results.csv", "fig_loss_nominal.svg",
                                             "fig_loss_weak.svg", "fig_loss_best.svg"}
    run = check_run(r, data, study="S-1", project="p1", pack_version=3, corner="all", unit="steps")
    a = run["attributes"]
    assert (a["corner"], a["verdict"], a["progress"], a["seeds"]) == ("all", "PASS", "3 of 3 steps", 1)
    assert [(g["gate"], g["corner"], g["predicted"], g["verdict"]) for g in run["gates"]] == [
        ("G1", "all", "3.50 dB", "PASS")]
    assert a["summary"].startswith("Nominal PASS, weak PASS, best PASS. At nominal: ") and "3.50 dB fibre to fibre" in a["summary"]
    report = run["report_md"]
    assert report.startswith(f"# S-1 · Drive envelope and loss, {DEMO}, every corner")
    assert "## Weak corner" in report and "has corners its `loss_budget` does not carry" in report
    assert (r / "results.csv").read_text(encoding="utf-8").splitlines()[0] == "corner,quantity,value,unit"


def test_s1_runs_as_its_own_process(tmp_path):
    folder = copy_pack(tmp_path)
    env = {"PATH": "/usr/bin:/bin", "QTWIN_GIT_COMMIT": "c0ffee1", "MPLCONFIGDIR": str(tmp_path / "mpl")}
    done = subprocess.run([sys.executable, "-m", "studies.s1_drive", "--pack-dir", str(folder),
                           "--results-root", str(tmp_path / "res"), "--corner", "best", "--seeds", "1:2", "--workers", "1"],
                          cwd=REPO, env=env, capture_output=True, text=True, check=False, timeout=120)
    assert done.returncode == 0, done.stderr
    assert Path(done.stdout.strip()).parent == tmp_path / "res" / "s1"


def test_the_readme_says_how_to_run_s1_on_the_example():
    readme = (REPO / "README.md").read_text(encoding="utf-8")
    section = readme.split("## Running a study from the command line", 1)[1].split("\n## ", 1)[0]
    assert "Not yet" not in section
    assert "python -m studies.s1_drive --pack-dir tests/packs/demo-mesh-6" in section
    for code in ("EXIT_PDK", "EXIT_PACK", "EXIT_INPUT", "EXIT_NOT_AVAILABLE"):
        assert f"| {getattr(_run, code)} |" in section, code


# --------------------------------------------------------------------------- gates by `study:`, not by id


def test_a_gate_is_given_to_s1_by_its_study_field():
    from qmemory_sim.packs import Gate

    gates = load_pack(PACKS, "demo-mesh-16").gates
    assert [g.id for g in _run.study_gates(gates, "S-1")] == ["G3"]
    assert [g.id for g in _run.study_gates(gates, "S-2")] == ["G1", "G2"]
    both = [*gates, Gate(id="G9", threshold="≤ 0.2 dB", name="loss per MZI", study="S-1, S-2")]
    assert [g.id for g in _run.study_gates(both, "S-1")] == ["G3", "G9"]
    assert [g.id for g in _run.study_gates(both, "S-2")] == ["G1", "G2", "G9"]
    assert [g.id for g in _run.study_gates(both, "S-12")] == []


@pytest.mark.parametrize("name, metric, quantity", [
    ("fibre-to-fibre loss", "", s1_drive.FIBRE_TO_FIBRE),
    ("loss", "fibre to fibre", s1_drive.FIBRE_TO_FIBRE),
    ("insertion loss", "longest path", s1_drive.FIBRE_TO_FIBRE),
    ("loss per MZI", "S-2 yield", s1_drive.LOSS_PER_MZI),
    ("phase range", "", s1_drive.PHASE_RANGE),
    ("heaters", "phase vs power", s1_drive.PHASE_RANGE),
    ("extinction", "power ratio", None),
])
def test_what_a_gate_asks_of_s1_is_read_from_its_name_and_metric(name, metric, quantity):
    from qmemory_sim.packs import Gate

    assert quantity_of(Gate(id="X", threshold="t", name=name, metric=metric)) == quantity


def test_every_gate_s1_is_given_is_scored_or_listed_whatever_its_id(path_pack, tmp_path):
    d = one_run(path_pack, tmp_path / "res")
    rows = gate_rows(d)
    assert set(rows) == {"LOSS-A", "MZI-B", "PH-C"}
    assert rows["LOSS-A"]["predicted"] == "3.90 dB" and rows["LOSS-A"]["verdict"] == "AT RISK"   # inside 5 % of 4 dB
    assert rows["MZI-B"]["predicted"].startswith("0.10 dB per MZI") and rows["MZI-B"]["verdict"] == "PASS"
    assert rows["PH-C"]["verdict"] == "INFO" and rows["PH-C"]["predicted"].startswith("2π for R 70 Ω – 14.29 kΩ")
    assert "7 mW on the worst heater against a 20 mW destructive limit (0.35×)" in rows["PH-C"]["predicted"]
    assert "literature" in rows["PH-C"]["status"]
    text = (d / "report.md").read_text(encoding="utf-8")
    assert "EXT-D" in text and "CAL-E" not in text                           # listed as not scored; not S-1's gate
    assert attrs(d)["verdict"] == "AT RISK"


@pytest.mark.parametrize("corner, total, verdict", [("best", "3.30 dB", "PASS"), ("weak", "5.50 dB", "FAIL")])
def test_the_edge_coupler_corner_moves_the_loss_verdict(path_pack, tmp_path, corner, total, verdict):
    d = one_run(path_pack, tmp_path / "res", corner)
    g = gate_rows(d)["LOSS-A"]
    assert (g["predicted"], g["verdict"]) == (total, verdict)
    assert f"At the {corner} corner the edge coupler is" in (d / "report.md").read_text(encoding="utf-8")


def test_a_heater_over_its_limit_fails_the_phase_gate(path_pack, tmp_path):
    edit_yaml(path_pack / "profile.yaml", lambda p: p["heaters"]["safe_power_undercut_mW"].update(value=6))
    g = gate_rows(one_run(path_pack, tmp_path / "res"))["PH-C"]
    assert g["verdict"] == "FAIL" and "(1.17×)" in g["predicted"]


def test_without_a_driver_the_phase_gate_is_info(path_pack, tmp_path):
    edit_yaml(path_pack / "bench.yaml", lambda b: b.pop("driver"))
    edit_yaml(path_pack / "profile.yaml", lambda p: p["heaters"].pop("safe_power_undercut_mW"))
    g = gate_rows(one_run(path_pack, tmp_path / "res"))["PH-C"]
    assert g["verdict"] == "INFO" and g["predicted"].startswith("no driver channel")


def test_the_phase_turns_are_read_per_heater_variant():
    line = "all reach 2π (undercut); all reach π on θ, φ ∈ [0, π] (standard)"
    assert (phase_turns(line, "undercut"), phase_turns(line, "standard")) == (2, 1)
    assert phase_turns("every heater reaches 2π", "standard") == 2 and phase_turns(None, "standard") == 2


def test_a_pack_with_no_scorable_gate_quotes_no_other_pack(tmp_path):
    folder = copy_pack(tmp_path, "demo-mesh-16")
    # without a path length the pack's own loss budget is summed, which gives no per-MZI loss for its G3
    edit_yaml(folder / "profile.yaml", lambda p: p["optics"].pop("path_length_cm"))
    d = one_run(folder, tmp_path / "res")
    assert gate_rows(d) == {}
    a = attrs(d)
    assert a["verdict"] == "N/A" and "6.58 dB fibre to fibre" in a["summary"] and "no loss gate" in a["summary"]
    text = (d / "report.md").read_text(encoding="utf-8")
    assert "G3" in text and "no per-element path" in text                    # given to S-1, not scorable here
    assert "-ref" not in text and "for reference" not in text


def test_s1_source_loads_one_pack_and_names_no_pack():
    source = (REPO / "studies" / "s1_drive.py").read_text(encoding="utf-8")
    assert source.count("load_pack(") == 1
    assert not re.search(r'_gate\(pack, "[A-Z]+\d*"\)', source)
    assert not re.search(r"\.name\s*[!=]=\s*[\"']", source)                  # no adapter is tested by name


# --------------------------------------------------------------------------- the adapter's capability, not its name


class MadeUpKit:
    """A kit with a grating-coupler model and no edge-coupler model."""

    name = "made_up_kit"
    version = "made-up kit 0"
    capabilities = frozenset({"grating_coupler"})

    def element(self, kind, **geom):
        return PdkValue(3.0, "dB", "made-up kit") if kind == "grating_coupler" else None

    def heater(self, kind):
        return None

    def netlist(self, design):
        return None


class SilentKit(MadeUpKit):
    """Says it supplies nothing; asking it for a grating coupler is a mistake."""

    name = "silent_kit"
    capabilities = frozenset()

    def element(self, kind, **geom):
        assert kind != "grating_coupler", "S-1 asked an adapter for a kind it does not supply"


def test_supplies_reads_the_capabilities_an_adapter_declares():
    assert pdk.supplies(MadeUpKit(), "grating_coupler")
    assert not pdk.supplies(SilentKit(), "grating_coupler")
    assert not pdk.supplies(pdk.get_adapter("generic_specs"), "grating_coupler")

    class Old:                                  # an adapter that declares nothing supplies nothing
        name, version = "old", "0"

    assert not pdk.supplies(Old(), "grating_coupler")


@pytest.mark.parametrize("kit, note", [(MadeUpKit, "no edge-coupler model; grating coupler 3 dB"), (SilentKit, None)])
def test_s1_asks_for_a_grating_coupler_only_when_the_adapter_supplies_one(path_pack, tmp_path, monkeypatch, kit, note):
    monkeypatch.setitem(pdk.BUILTINS, kit.name, kit)
    d = one_run(path_pack, tmp_path / "res", pdk_name=kit.name)
    assert attrs(d)["adapter"] == kit.name
    text = (d / "report.md").read_text(encoding="utf-8")
    assert (note in text) if note else ("grating coupler" not in text)
    assert gate_rows(d)["LOSS-A"]["predicted"] == "3.90 dB"                  # pack values win


# --------------------------------------------------------------------------- refusals


def test_a_pack_that_does_not_load_ends_s1_with_its_errors(tmp_path, capsys):
    folder = copy_pack(tmp_path, "broken-7-no-threshold")
    assert main(["--pack-dir", str(folder), "--results-root", str(tmp_path / "res")]) == _run.EXIT_PACK
    err = capsys.readouterr().err
    assert "broken-7-no-threshold" in err and "gates.yaml" in err and "rule 7" in err
    assert not (tmp_path / "res").exists()


def test_no_pack_is_loaded_by_default(tmp_path, capsys):
    assert main(["--design", "no-such-pack", "--designs", str(tmp_path), "--results", str(tmp_path / "res")]) == _run.EXIT_PACK
    assert "no-such-pack" in capsys.readouterr().err


def test_a_pack_without_a_value_s1_needs_ends_s1_naming_it(tmp_path, capsys):
    folder = copy_pack(tmp_path, "tiny-mesh-4")                             # an edge coupler, no budget, no propagation
    assert main(["--pack-dir", str(folder), "--results-root", str(tmp_path / "res")]) == _run.EXIT_INPUT
    assert "propagation_db_per_cm" in capsys.readouterr().err


@pytest.mark.parametrize("family", ["reck", "multiport", "custom"])
def test_a_mesh_without_columns_ends_s1_with_exit_5_not_a_traceback(path_pack, tmp_path, capsys, family):
    edit_yaml(path_pack / "design.yaml", lambda d: d.__setitem__("mesh", {"family": family}))
    assert main(["--pack-dir", str(path_pack), "--results-root", str(tmp_path / "res")]) == _run.EXIT_INPUT
    err = capsys.readouterr().err
    assert "S-1 cannot run on this pack" in err and family in err and "Traceback" not in err
    assert not list((tmp_path / "res").rglob("results.h5"))


def test_an_adapter_that_is_not_installed_ends_s1(path_pack, tmp_path, capsys, monkeypatch):
    monkeypatch.setenv(pdk.ENV_VAR, "no_such_kit")
    assert main(["--pack-dir", str(path_pack), "--results-root", str(tmp_path / "res")]) == _run.EXIT_PDK
    assert "no_such_kit" in capsys.readouterr().err


# --------------------------------------------------------------------------- the report


def test_the_report_cites_no_internal_document_and_tags_every_number_row(path_pack, tmp_path):
    for corner in ("nominal", "weak"):
        text = (one_run(path_pack, tmp_path / corner, corner) / "report.md").read_text(encoding="utf-8")
        assert "§" not in text and not re.search(r"\bTD-\d|\bDT-|\bD\d\b", text) and "designs/" not in text
        assert "made-up example" in text                                     # the pack's own sources are quoted
        tables = [b.splitlines() for b in text.split("\n\n") if b.startswith("| ")]
        assert tables
        for header, _rule, *rows in tables:
            column = [c.strip() for c in header.split("|")].index("Status")
            for row in rows:
                assert row.split("|")[column].strip(), row


def test_the_report_repeats_the_pack_load_warnings(tmp_path):
    d = one_run(copy_pack(tmp_path), tmp_path / "res")
    assert "miller" in (d / "report.md").read_text(encoding="utf-8")


# --------------------------------------------------------------------------- C-11: what web reads


def test_c11_the_run_holds_what_web_reads(tmp_path, monkeypatch):
    seen = progress_writes(monkeypatch)
    data = tmp_path / "data"
    assert main(["--pack-dir", str(PACKS / DEMO), "--seeds", "1000:50", "--workers", "1", *meta_argv(data)]) == 0
    [d] = (run_root(data) / "s1").iterdir()
    r = check_run(d, data, study="S-1", project="p1", pack_version=3, corner="nominal", unit="steps")
    a, s = r["attributes"], r["summary"]
    assert seen[0] == "0 of 1 steps"                                      # readable while the study runs
    assert a["seeds"] == 1 and a["verdict"] == "PASS" and a["pack_name"] == DEMO and a["pack_release"] == "1.0"
    assert a["summary"] == s["line"] and s["status"] == a["evidence_label"]
    chart = s["chart"]
    assert (chart["kind"], chart["unit"], chart["better"], chart["threshold"]) == ("bars", "dB", "lower", 4.0)
    assert s["spark"][-1] == pytest.approx(3.5) and chart["x"][-1] == "Fibre to fibre"
    assert [g["status"] for g in r["gates"]] == ["literature + target"]
    assert r["report_md"].startswith("# S-1 · Drive envelope and loss, demo-mesh-6")


def test_c11_without_a_project_the_run_names_the_pack_and_version_1(tmp_path):
    data = tmp_path / "data"
    assert main(["--pack-dir", str(PACKS / DEMO), "--results-root", str(run_root(data, project=DEMO))]) == 0
    [d] = (run_root(data, project=DEMO) / "s1").iterdir()
    check_run(d, data, study="S-1", project=DEMO, pack_version=1, corner="nominal")


@pytest.mark.parametrize("bad", ["0", "-1", "two"])
def test_c11_a_pack_version_is_a_whole_number_from_1(tmp_path, bad, capsys):
    with pytest.raises(SystemExit) as exc:
        main(["--pack-dir", str(PACKS / DEMO), "--results-root", str(tmp_path), "--pack-version", bad])
    assert exc.value.code == _run.EXIT_USAGE and "--pack-version" in capsys.readouterr().err
