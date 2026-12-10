"""W-05, the "Report text" row of B§10: every built study's ``report_md`` keeps the three rules of B§3.5.

One test runs each built study (S-1 to S-5, S-7, S-8) on the made-up 6-mode pack, as the worker starts it, and
checks the run as web reads it (``run_checks.check_run``, which validates it against the contract) and its report
with web's own checks (``run_checks.check_report``), at one corner and, for every study that takes it, at the
corner ``all`` (J-10). S-6 is not built and writes nothing; S-7 refuses ``all``. Small seed and target counts.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from run_checks import check_report, check_run, meta_argv, run_root

from qmemory_sim import pdk
from studies import _run, s1_drive, s2_calibration, s3_hom, s4_gate, s5_drift, s7_sensitivity, s8_compare

REPO = Path(__file__).resolve().parent.parent
PACK = REPO / "tests" / "packs" / "demo-mesh-6"
OTHER = REPO / "tests" / "packs" / "demo-mesh-16"

#: Each built study that runs on one pack: its module, small arguments and its progress unit.
STUDIES = {
    "S-1": (s1_drive, [], "steps"),
    "S-2": (s2_calibration, ["--seeds", "1000:1", "--targets", "2", "--perms", "2", "--workers", "1"], "seeds"),
    "S-3": (s3_hom, ["--seeds", "1000:1", "--workers", "1"], "seeds"),
    "S-4": (s4_gate, ["--seeds", "1000:1", "--workers", "1"], "seeds"),
    "S-5": (s5_drift, ["--seeds", "1000:1", "--targets", "2", "--workers", "1"], "seeds"),
    "S-7": (s7_sensitivity, ["--seeds", "1000:1", "--targets", "2", "--workers", "1"], "chip runs"),
}
#: The studies that accept ``--corner all``: every one but S-7 (and S-8, which compares one corner).
TAKE_ALL = ("S-1", "S-2", "S-3", "S-4", "S-5")


@pytest.fixture(autouse=True)
def no_env(monkeypatch):
    monkeypatch.delenv(pdk.ENV_VAR, raising=False)
    monkeypatch.setenv("QTWIN_GIT_COMMIT", "c0ffee1")
    monkeypatch.setattr(_run, "_RUN_ID", None)


def run_study(study: str, data: Path, corner: str, *, pack: Path = PACK, project: str = "p1") -> Path:
    module, small, _ = STUDIES[study]
    argv = ["--pack-dir", str(pack), "--corner", corner, *small, *meta_argv(data, project=project)]
    assert module.main(argv) == _run.EXIT_OK
    [d] = (run_root(data, project=project) / _run_folder(study)).iterdir()
    return d


def _run_folder(study: str) -> str:
    return "s" + study.split("-")[1]


CASES = [(study, "nominal") for study in STUDIES] + [(study, "all") for study in TAKE_ALL]


@pytest.mark.parametrize(("study", "corner"), CASES, ids=[f"{s}-{c}" for s, c in CASES])
def test_every_built_study_writes_a_report_web_shows(study, corner, tmp_path):
    data = tmp_path / "data"
    d = run_study(study, data, corner)
    run = check_run(d, data, study=study, project="p1", pack_version=3, corner=corner, unit=STUDIES[study][2])
    check_report(run["report_md"])
    assert run["report_md"].startswith(f"# {study} · ")


def test_s7_refuses_the_corner_all(tmp_path):
    with pytest.raises(SystemExit) as stop:
        s7_sensitivity.main(["--pack-dir", str(PACK), "--corner", "all", *meta_argv(tmp_path / "data")])
    assert stop.value.code == _run.EXIT_USAGE


def test_s8_writes_a_report_web_shows_from_runs_of_corner_all(tmp_path):
    """S-8 on two projects of one workspace whose runs were made with `corner: all` (S-3 on the 6-mode pack
    only, to keep the test short; `test_example_packs` runs it on both)."""
    data = tmp_path / "data"
    for project, pack, studies in (("pa", PACK, ("S-1", "S-3")), ("pb", OTHER, ("S-1",))):
        for study in studies:
            run_study(study, data, "all", pack=pack, project=project)
    out = run_root(data, project="pa")
    assert s8_compare.main(["--pack-dir", str(PACK), "--runs-root", str(out), "--pack-version", "3",
                            "--pack-dir", str(OTHER), "--runs-root", str(run_root(data, project="pb")),
                            "--pack-version", "3", "--results-root", str(out), "--project", "pa",
                            "--corner", "weak"]) == _run.EXIT_OK
    [d] = (out / "s8").iterdir()
    run = check_run(d, data, study="S-8", project="pa", pack_version=3, corner="weak", unit="steps")
    check_report(run["report_md"])
    assert run["compare"]["hom_scan_apd"][0] != "not run" and run["compare"]["fibre_to_fibre_db"][0] == 3.5
