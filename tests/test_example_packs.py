"""X-05: the two made-up example packs run for real.

The packs in ``fixtures/engine/examples/`` are the master copies: the operator copies them to the server's examples
folder (X-01), and web's fixtures hold the same files. ``tests/packs/demo-mesh-*`` are copies the study tests read.

Each fixture pack loads, and every built study runs on it as the worker starts it (small seeds, one process): S-1 to
S-5 with ``--corner all`` (one run of the three corners, J-10), S-7 at nominal, and S-8 comparing the two packs at
each corner. Every run passes ``run_checks.check_run`` (what web reads), and gives a sensible result: each gate the
pack gives a study is scored by it, and no summary holds a number that is not one.
"""

from __future__ import annotations

import math
import re
import shutil
from pathlib import Path

import pytest
from run_checks import check_run, meta_argv, run_root

from qmemory_sim import pdk
from qmemory_sim.packs import load_pack
from studies import _run, s1_drive, s2_calibration, s3_hom, s4_gate, s5_drift, s7_sensitivity, s8_compare

REPO = Path(__file__).resolve().parent.parent
FIXTURES = REPO / "fixtures" / "engine" / "examples"
PACKS = REPO / "tests" / "packs"
EXAMPLES = ("demo-mesh-6", "demo-mesh-16")

#: Each built study that runs on one pack: its module, small arguments and its progress unit.
STUDIES = {
    "S-1": (s1_drive, [], "steps"),
    "S-2": (s2_calibration, ["--seeds", "1000:1", "--targets", "2", "--perms", "2", "--workers", "1"], "seeds"),
    "S-3": (s3_hom, ["--seeds", "1000:1", "--workers", "1"], "seeds"),
    "S-4": (s4_gate, ["--seeds", "1000:1", "--workers", "1"], "seeds"),
    "S-5": (s5_drift, ["--seeds", "1000:1", "--targets", "2", "--workers", "1"], "seeds"),
    "S-7": (s7_sensitivity, ["--seeds", "1000:1", "--targets", "2", "--workers", "1"], "chip runs"),
}
#: S-7 refuses ``--corner all``; the others run the three corners as one run.
CORNER = {study: ("nominal" if study == "S-7" else _run.ALL) for study in STUDIES}
CORNERS = (*_run.CORNERS, _run.ALL)
NOT_A_NUMBER = re.compile(r"\b(nan|inf)\b", re.IGNORECASE)


@pytest.fixture(autouse=True)
def no_env(monkeypatch):
    monkeypatch.delenv(pdk.ENV_VAR, raising=False)
    monkeypatch.setenv("QTWIN_GIT_COMMIT", "c0ffee1")
    monkeypatch.setattr(_run, "_RUN_ID", None)


@pytest.fixture(scope="module")
def examples(tmp_path_factory):
    """The fixture packs copied under the names the worker gives them (the pack name is the folder name)."""
    root = tmp_path_factory.mktemp("examples")
    for name in EXAMPLES:
        shutil.copytree(FIXTURES / name, root / name)
    return root


def run_study(study: str, pack: Path, data: Path, project: str) -> Path:
    module, small, _ = STUDIES[study]
    argv = ["--pack-dir", str(pack), "--corner", CORNER[study], *small, *meta_argv(data, project=project, version=1)]
    assert module.main(argv) == _run.EXIT_OK, f"{study} on {pack.name}"
    [d] = (run_root(data, project=project) / f"s{study.split('-')[1]}").iterdir()
    return d


def gate_ids_for(pack_dir: Path, study: str) -> set[str]:
    """The ids of the pack's gates given to ``study`` (its ``study`` field lists it)."""
    return {g.id for g in _run.study_gates(load_pack(pack_dir.parent, pack_dir.name).gates, study)}


# ---------- the files


@pytest.mark.parametrize("name", EXAMPLES)
def test_the_test_packs_are_copies_of_the_example_fixtures(name):
    fixture, copy = FIXTURES / name, PACKS / name
    assert sorted(p.name for p in copy.iterdir()) == sorted(p.name for p in fixture.iterdir())
    for path in fixture.iterdir():
        assert (copy / path.name).read_bytes() == path.read_bytes(), f"tests/packs/{name}/{path.name} differs"


@pytest.mark.parametrize("name", EXAMPLES)
def test_an_example_pack_loads_and_stays_made_up(name):
    pack = load_pack(FIXTURES, name)
    assert pack.name == name
    readme = (FIXTURES / name / "README.md").read_text(encoding="utf-8")
    assert "made-up example; no real chip, foundry or measurement" in readme
    sources = {leaf.source for leaf in [*pack.profile, *pack.bench]} | {g.source for g in pack.gates}
    assert all(s.startswith("made-up example") for s in sources), sorted(sources)


# ---------- every built study runs on each example


CASES = [pytest.param(name, study, id=f"{name}-{study}") for name in EXAMPLES for study in STUDIES]


@pytest.mark.parametrize(("name", "study"), CASES)
def test_every_built_study_runs_on_an_example_and_gives_a_sensible_result(examples, tmp_path, name, study):
    data = tmp_path / "data"
    d = run_study(study, examples / name, data, project=name)
    run = check_run(d, data, study=study, project=name, pack_version=1, corner=CORNER[study], unit=STUDIES[study][2])
    a = run["attributes"]
    assert not NOT_A_NUMBER.search(a["summary"]), a["summary"]
    assert a["calibration_method"] in ("", "ideal"), a["calibration_method"]
    # every gate the pack gives this study is scored, at every corner the run covers
    scored = {g["gate"] for g in run["gates"]}
    assert gate_ids_for(examples / name, study) <= scored, (gate_ids_for(examples / name, study), run["gates"])
    for g in run["gates"]:
        assert not NOT_A_NUMBER.search(g["predicted"]), g
    if CORNER[study] == _run.ALL:
        assert a["summary"].startswith("Nominal "), a["summary"]


def test_s8_compares_the_two_examples_at_every_corner(examples, tmp_path):
    data = tmp_path / "data"
    for name in EXAMPLES:
        for study in ("S-1", "S-3"):
            run_study(study, examples / name, data, project=name)
    out = run_root(data, project=EXAMPLES[0])
    for corner in _run.CORNERS:
        argv = []
        for name in EXAMPLES:
            argv += ["--pack-dir", str(examples / name), "--runs-root", str(run_root(data, project=name)),
                     "--pack-version", "1"]
        assert s8_compare.main([*argv, "--results-root", str(out), "--project", EXAMPLES[0],
                                "--corner", corner]) == _run.EXIT_OK
    for d in sorted((out / "s8").iterdir()):
        corner = d.name.rsplit("_", 1)[1]
        assert corner in CORNERS
        run = check_run(d, data, study="S-8", project=EXAMPLES[0], pack_version=1, corner=corner, unit="steps")
        compare = run["compare"]
        assert [str(p) for p in compare["packs"]] == list(EXAMPLES), compare
        assert all(v != "not run" for v in compare["hom_scan_apd"]), compare
        assert not any(math.isnan(v) for v in compare["fibre_to_fibre_db"]), compare
        assert compare["fibre_to_fibre_db"][0] < compare["fibre_to_fibre_db"][1], compare
