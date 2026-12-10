"""S-8 cross-design comparison, on the made-up packs of ``tests/packs`` and made-up runs.

S-8 compares the packs named on its command line and nothing else: no default pack. Each pack's
runs are read from that pack's own runs folder (``--runs-root``, one per ``--pack-dir``), as the
hosted engine keeps one results folder per project; without ``--runs-root`` every pack's runs are
looked for under ``--results-root``. A run belongs to a pack when its ``pack_version`` attribute is
the pack's; the latest finished run per study at the corner is used.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path

import h5py
import pytest
from run_checks import check_run, meta_argv, progress_writes, run_root

from studies import _run, s1_drive
from studies._run import write_h5
from studies.s8_compare import main

REPO = Path(__file__).resolve().parent.parent
PACKS = REPO / "tests" / "packs"


def copy_pack(root: Path, name: str) -> Path:
    shutil.copytree(PACKS / name, root / name)
    return root / name


def fake_run(runs: Path, study: str, run_id: str, pack: str, created: str, summary: str = "",
             gates: list[dict] | None = None, *, corner: str = "nominal", state: str = "done", seeds: int = 50,
             version: int = 1, report: bool = True, **more) -> Path:
    """A made-up run of ``pack`` (``"<name> v<README version>"``) at project version ``version``."""
    d = runs / study / run_id
    d.mkdir(parents=True)
    name, release = pack.rsplit(" v", 1)
    root = {"state": state, "verdict": "PASS", "summary": summary, "seeds": seeds, "seed_base": 1000, "git_commit": "abc1234",
            "adapter": "generic_specs", "pdk_version": "pack values only", "evidence_label": "target + inference",
            "corner": corner, "pack_name": name, "pack_release": release, "pack_version": version, "created": created,
            **more}
    write_h5(d / "results.h5", root, gates or [])
    if report:
        (d / "report.md").write_text("# made-up run\n", encoding="utf-8")
    return d


def gate(gid: str, verdict: str, predicted: str = "p", threshold: str = "t") -> dict:
    return {"gate": gid, "corner": "nominal", "predicted": predicted, "threshold": threshold, "verdict": verdict,
            "status": "target"}


def text_attr(v):
    return v.decode() if isinstance(v, bytes) else v


@pytest.fixture
def workspace(tmp_path):
    """Three packs of one workspace, each with its own runs folder, as the hosted engine keeps them."""
    packs = tmp_path / "packs"
    six, sixteen, four = (copy_pack(packs / str(i), n) for i, n in enumerate(("demo-mesh-6", "demo-mesh-16", "tiny-mesh-4")))
    ra, rb, rc = (tmp_path / "runs" / p for p in ("a", "b", "c"))
    v6, v16 = "demo-mesh-6 v1.0", "demo-mesh-16 v1.0"
    fake_run(ra, "s1", "run-01", v6, "2026-12-01 10:00:00", "old", [gate("G1", "FAIL", "9 dB")], seeds=1)
    fake_run(ra, "s1", "run-02", v6, "2026-12-02 10:00:00", "demo-mesh-6: 3.50 dB fibre to fibre over 6 MZIs at nominal",
             [gate("G1", "PASS", "3.50 dB")], seeds=1)
    fake_run(ra, "s1", "run-03", v6, "2026-12-03 10:00:00", "weak corner", [gate("G1", "FAIL")], corner="weak")
    fake_run(ra, "s1", "run-04", "demo-mesh-6 v0.9", "2026-12-04 10:00:00", "another version", [gate("G1", "FAIL")])
    fake_run(ra, "s1", "run-05", v6, "2026-12-05 10:00:00", "no report yet", [gate("G1", "FAIL")], report=False)
    fake_run(ra, "s2", "run-06", v6, "2026-12-02 11:00:00", "s2", [gate("G2", "PASS")])
    fake_run(ra, "s2", "run-07", v6, "2026-12-02 12:00:00", "running", [gate("G2", "FAIL")], state="running")
    fake_run(ra, "s2", "run-08", v6, "2026-12-02 13:00:00", "crosstalk held", [gate("G2", "PASS")], crosstalk="fixed")
    fake_run(ra, "s3", "run-09", v6, "2026-12-02 14:00:00", "G3 PASS. HOM V 98.67 % raw (APD), scan 1.2 min with the APD",
             [gate("G3", "PASS")])
    # a run of the other pack in this pack's folder is not read for it: each pack reads its own folder
    fake_run(ra, "s1", "run-10", v16, "2026-12-09 10:00:00", "decoy: 1.00 dB fibre to fibre", [gate("DECOY", "PASS")])
    fake_run(rb, "s1", "run-11", v16, "2026-12-02 10:00:00", "demo-mesh-16: 6.60 dB fibre to fibre at nominal",
             [], seeds=1)
    fake_run(rb, "s5", "run-12", "demo-mesh-16-slow v1.0-slow", "2026-12-02 15:00:00", "demo-mesh-16-slow: G4 PASS",
             [gate("G4", "PASS")], variant_of="demo-mesh-16")
    rc.mkdir(parents=True)
    return {"packs": (six, sixteen, four), "runs": (ra, rb, rc), "out": tmp_path / "out"}


def argv_of(ws, *more):
    out = []
    for p, r in zip(ws["packs"], ws["runs"], strict=True):
        out += ["--pack-dir", str(p), "--runs-root", str(r)]
    return [*out, "--results-root", str(ws["out"]), *more]


def test_s8_compares_the_packs_it_is_given_each_against_its_own_gates(workspace, capsys):
    assert main(argv_of(workspace)) == 0
    [d] = (workspace["out"] / "s8").iterdir()
    assert capsys.readouterr().out.strip() == str(d) and d.name.endswith("_s8_compare_nominal")
    text = (d / "report.md").read_text(encoding="utf-8")
    # the latest finished run of the pack's own version at this corner wins
    assert "`run-02`" in text and "`run-01`" not in text and "`run-03`" not in text and "`run-04`" not in text
    assert "`run-05`" not in text                                         # no report: not finished
    assert "`run-06`" in text and "`run-07`" not in text and "`run-08`" not in text
    assert "`run-10`" not in text and "DECOY" not in text                 # another pack's run in this pack's folder
    assert "| demo-mesh-16-slow | demo-mesh-16 | S-5 |" in text
    assert "Not run at this corner:" in text and "demo-mesh-16 S-2" in text
    assert "Not applicable: tiny-mesh-4 S-4" in text                      # four modes
    names = {"demo-mesh-6", "demo-mesh-16", "tiny-mesh-4", "demo-mesh-16-slow"}
    for line in text.splitlines():                                        # every table row names a design
        if line.startswith("| ") and not line.startswith(("| Design", "| Variant", "|---")):
            assert line.split("|")[1].strip() in names, line
    assert "§" not in text and not re.search(r"\bTD-\d|\bDT-", text)
    with h5py.File(d / "results.h5", "r") as f:
        a = {k: text_attr(v) for k, v in f.attrs.items()}
        c = dict(f["compare"].attrs)
        rows = {(text_attr(f["gates"][k].attrs["pack"]), text_attr(f["gates"][k].attrs["gate"])) for k in f["gates"]}
    assert (a["state"], a["verdict"], a["corner"]) == ("done", "N/A", "nominal")
    assert (a["pack_version"], a["pack_versions"].tolist()) == (1, [1, 1, 1])
    assert [text_attr(x) for x in a["packs"]] == ["demo-mesh-6", "demo-mesh-16", "tiny-mesh-4"]   # compare's labels
    assert sorted(text_attr(x) for x in a["source_runs"]) == ["run-02", "run-06", "run-09", "run-11", "run-12"]
    assert "demo-mesh-6 3 of 3 pass/fail gates PASS, 3.50 dB fibre to fibre" in a["summary"]
    assert [text_attr(p) for p in c["packs"]] == ["demo-mesh-6", "demo-mesh-16", "tiny-mesh-4"]
    assert c["fibre_to_fibre_db"][:2].tolist() == [3.5, 6.6]
    assert c["coincidence_gain"][0] == 1.0
    assert c["coincidence_gain"][1] == round((10 ** (-6.6 / 10) / 10 ** (-3.5 / 10)) ** 2, 1)
    assert [text_attr(h) for h in c["hom_scan_apd"]] == ["1.2 min", "not run", "not run"]
    assert rows == {("demo-mesh-6", "G1"), ("demo-mesh-6", "G2"), ("demo-mesh-6", "G3")}
    assert (d / "compare.csv").read_text(encoding="utf-8").startswith("pack,study,gate")


def test_without_runs_folders_every_pack_is_looked_for_under_the_results_root(tmp_path):
    designs = tmp_path / "designs"
    for n in ("demo-mesh-6", "demo-mesh-16"):
        copy_pack(designs, n)
    res = tmp_path / "results"
    fake_run(res, "s1", "a", "demo-mesh-6 v1.0", "2026-12-02 10:00:00", "demo-mesh-6: 3.50 dB fibre to fibre", [gate("G1", "PASS")])
    fake_run(res, "s1", "b", "demo-mesh-16 v1.0", "2026-12-02 10:00:00", "demo-mesh-16: 6.60 dB fibre to fibre")
    assert main(["--design", "demo-mesh-6", "demo-mesh-16", "--designs", str(designs), "--results", str(res)]) == 0
    [d] = (res / "s8").iterdir()
    with h5py.File(d / "results.h5", "r") as f:
        assert f["compare"].attrs["fibre_to_fibre_db"].tolist() == [3.5, 6.6]


@pytest.mark.parametrize("argv", [
    [],                                                                  # no default packs
    ["--pack-dir", "{a}"],                                               # one pack is not a comparison
    ["--pack-dir", "{a}", "--pack-dir", "{b}", "--runs-root", "{r}"],    # one runs folder for two packs
    ["--pack-dir", "{a}", "--design", "x"],
    ["--design", "demo-mesh-6", "demo-mesh-16", "--runs-root", "{r}", "--runs-root", "{r}", "--runs-root", "{r}"],
])
def test_the_command_line_names_two_or_more_packs_and_one_runs_folder_each(tmp_path, argv, capsys):
    a, b = copy_pack(tmp_path / "1", "demo-mesh-6"), copy_pack(tmp_path / "2", "demo-mesh-16")
    argv = [x.format(a=a, b=b, r=tmp_path) for x in argv] + ["--results-root", str(tmp_path / "out")]
    with pytest.raises(SystemExit) as exc:
        main(argv)
    assert exc.value.code == 2
    assert not (tmp_path / "out").exists()


def test_the_same_pack_twice_is_refused(tmp_path, capsys):
    a, b = copy_pack(tmp_path / "1", "demo-mesh-6"), copy_pack(tmp_path / "2", "demo-mesh-6")
    assert main(["--pack-dir", str(a), "--pack-dir", str(b), "--results-root", str(tmp_path / "out")]) == _run.EXIT_USAGE
    assert "demo-mesh-6 v1.0" in capsys.readouterr().err


def test_the_same_pack_twice_with_one_runs_folder_is_refused(tmp_path, capsys):
    a, b = copy_pack(tmp_path / "1", "demo-mesh-6"), copy_pack(tmp_path / "2", "demo-mesh-6")
    runs = tmp_path / "runs"
    assert main(["--pack-dir", str(a), "--runs-root", str(runs), "--pack-dir", str(b), "--runs-root", str(runs / "."),
                 "--results-root", str(tmp_path / "out")]) == _run.EXIT_USAGE
    assert "demo-mesh-6 v1.0" in capsys.readouterr().err


def test_two_projects_of_one_name_and_version_are_told_apart_by_their_runs_folders(tmp_path):
    """J-12's finding: two projects of one workspace may share a name; each reads only its own runs folder."""
    a, b = copy_pack(tmp_path / "1", "demo-mesh-6"), copy_pack(tmp_path / "2", "demo-mesh-6")
    ra, rb = tmp_path / "runs" / "a", tmp_path / "runs" / "b"
    fake_run(ra, "s1", "ra-1", "demo-mesh-6 v1.0", "2026-12-02 10:00:00", "demo-mesh-6: 3.50 dB fibre to fibre",
             [gate("GA", "PASS")], version=3)
    fake_run(rb, "s1", "rb-1", "demo-mesh-6 v1.0", "2026-12-03 10:00:00", "demo-mesh-6: 4.20 dB fibre to fibre",
             [gate("GB", "FAIL")], version=3)
    fake_run(rb, "s5", "rb-2", "demo-mesh-6-slow v1.0-slow", "2026-12-03 11:00:00", "slow: G4 PASS",
             [gate("G4", "PASS")], variant_of="demo-mesh-6")
    out = tmp_path / "out"
    assert main(["--pack-dir", str(a), "--runs-root", str(ra), "--pack-version", "3",
                 "--pack-dir", str(b), "--runs-root", str(rb), "--pack-version", "3", "--results-root", str(out)]) == 0
    [d] = (out / "s8").iterdir()
    labels = ["demo-mesh-6 (pack 1)", "demo-mesh-6 (pack 2)"]
    with h5py.File(d / "results.h5", "r") as f:
        assert [text_attr(p) for p in f["compare"].attrs["packs"]] == labels
        assert [text_attr(p) for p in f.attrs["packs"]] == labels             # the header tells them apart too
        assert f["compare"].attrs["fibre_to_fibre_db"].tolist() == [3.5, 4.2]
        rows = {(text_attr(f["gates"][k].attrs["pack"]), text_attr(f["gates"][k].attrs["gate"])) for k in f["gates"]}
        assert sorted(text_attr(x) for x in f.attrs["source_runs"]) == ["ra-1", "rb-1", "rb-2"]
    assert rows == {(labels[0], "GA"), (labels[1], "GB")}
    text = (d / "report.md").read_text(encoding="utf-8")
    assert f"| {labels[0]} | 3.50 dB |" in text and f"| {labels[1]} | 4.20 dB |" in text
    assert f"| demo-mesh-6-slow | {labels[1]} | S-5 |" in text
    assert "Not run at this corner:" in text and f"{labels[0]} S-2" in text


def test_same_named_projects_at_different_versions_are_labelled_by_version(tmp_path):
    a, b = copy_pack(tmp_path / "1", "demo-mesh-6"), copy_pack(tmp_path / "2", "demo-mesh-6")
    ra, rb = tmp_path / "runs" / "a", tmp_path / "runs" / "b"
    fake_run(ra, "s1", "x", "demo-mesh-6 v1.0", "2026-12-02 10:00:00", "demo-mesh-6: 3.50 dB fibre to fibre", version=1)
    fake_run(rb, "s1", "y", "demo-mesh-6 v1.0", "2026-12-02 10:00:00", "demo-mesh-6: 3.20 dB fibre to fibre", version=2)
    out = tmp_path / "out"
    assert main(["--pack-dir", str(a), "--runs-root", str(ra), "--pack-version", "1",
                 "--pack-dir", str(b), "--runs-root", str(rb), "--pack-version", "2", "--results-root", str(out)]) == 0
    [d] = (out / "s8").iterdir()
    with h5py.File(d / "results.h5", "r") as f:
        labels = ["demo-mesh-6 v1.0 (version 1)", "demo-mesh-6 v1.0 (version 2)"]
        assert [text_attr(p) for p in f["compare"].attrs["packs"]] == labels
        assert [text_attr(p) for p in f.attrs["packs"]] == labels
        assert f["compare"].attrs["fibre_to_fibre_db"].tolist() == [3.5, 3.2]


def test_two_versions_of_one_pack_are_told_apart(tmp_path):
    a, b = copy_pack(tmp_path / "1", "demo-mesh-6"), copy_pack(tmp_path / "2", "demo-mesh-6")
    readme = b / "README.md"
    readme.write_text(readme.read_text(encoding="utf-8").replace('version: "1.0"', 'version: "1.1"'), encoding="utf-8")
    runs = tmp_path / "runs"
    fake_run(runs, "s1", "x", "demo-mesh-6 v1.0", "2026-12-02 10:00:00", "demo-mesh-6: 3.50 dB fibre to fibre")
    fake_run(runs, "s1", "y", "demo-mesh-6 v1.1", "2026-12-02 10:00:00", "demo-mesh-6: 3.20 dB fibre to fibre")
    assert main(["--pack-dir", str(a), "--pack-dir", str(b), "--runs-root", str(runs), "--runs-root", str(runs),
                 "--results-root", str(tmp_path / "out")]) == 0
    [d] = (tmp_path / "out" / "s8").iterdir()
    text = (d / "report.md").read_text(encoding="utf-8")
    assert "| demo-mesh-6 v1.0 |" in text and "| demo-mesh-6 v1.1 |" in text
    with h5py.File(d / "results.h5", "r") as f:
        assert f["compare"].attrs["fibre_to_fibre_db"].tolist() == [3.5, 3.2]
        assert [text_attr(p) for p in f.attrs["packs"]] == ["demo-mesh-6 v1.0", "demo-mesh-6 v1.1"]


def test_a_pack_that_does_not_load_ends_s8_with_its_errors(workspace, tmp_path, capsys):
    broken = copy_pack(tmp_path / "broken", "broken-7-no-threshold")
    argv = ["--pack-dir", str(workspace["packs"][0]), "--pack-dir", str(broken), "--results-root", str(workspace["out"])]
    assert main(argv) == _run.EXIT_PACK
    err = capsys.readouterr().err
    assert "broken-7-no-threshold" in err and "rule 7" in err
    assert not workspace["out"].exists()


def test_a_missing_runs_folder_means_nothing_has_run(workspace, tmp_path):
    argv = ["--pack-dir", str(workspace["packs"][0]), "--runs-root", str(workspace["runs"][0]),
            "--pack-dir", str(workspace["packs"][1]), "--runs-root", str(tmp_path / "nowhere"),
            "--results-root", str(workspace["out"])]
    assert main(argv) == 0
    [d] = (workspace["out"] / "s8").iterdir()
    assert "demo-mesh-16 S-1" in (d / "report.md").read_text(encoding="utf-8")


# --------------------------------------------------------------------------- C-11: what web reads


def test_c11_the_run_holds_what_web_reads(tmp_path, monkeypatch):
    """Two projects of one workspace, each with an S-1 run of its own version, compared as the worker starts S-8."""
    data = tmp_path / "data"
    for project, name, version in (("pa", "demo-mesh-6", 2), ("pb", "demo-mesh-16", 1)):
        assert s1_drive.main(["--pack-dir", str(PACKS / name), *meta_argv(data, project=project, version=version)]) == 0
    seen = progress_writes(monkeypatch)
    assert main(["--pack-dir", str(PACKS / "demo-mesh-6"), "--runs-root", str(run_root(data, project="pa")), "--pack-version", "2",
                 "--pack-dir", str(PACKS / "demo-mesh-16"), "--runs-root", str(run_root(data, project="pb")), "--pack-version", "1",
                 "--results-root", str(run_root(data, project="pa")), "--project", "pa"]) == 0
    [d] = (run_root(data, project="pa") / "s8").iterdir()
    r = check_run(d, data, study="S-8", project="pa", pack_version=2, corner="nominal", unit="steps")
    a, s = r["attributes"], r["summary"]
    assert seen[0] == "0 of 1 steps"
    assert a["verdict"] == "N/A" and a["pack_versions"] == [2, 1] and a["seeds"] == 1
    assert r["compare"]["fibre_to_fibre_db"] == [3.5, 6.58]
    chart = s["chart"]
    assert (chart["kind"], chart["unit"], chart["better"], chart["threshold"]) == ("bars", "dB", "lower", None)
    assert (chart["x"], s["spark"]) == (["demo-mesh-6", "demo-mesh-16"], [3.5, 6.58])
    assert {(g["pack"], g["gate"]) for g in r["gates"]} == {("demo-mesh-6", "G1"), ("demo-mesh-16", "G3")}


def test_c11_a_run_belongs_to_the_pack_version_it_ran(tmp_path):
    a, b = copy_pack(tmp_path / "1", "demo-mesh-6"), copy_pack(tmp_path / "2", "demo-mesh-16")
    ra, rb = tmp_path / "runs" / "a", tmp_path / "runs" / "b"
    fake_run(ra, "s1", "v1", "demo-mesh-6 v1.0", "2026-12-02T10:00:00+00:00", "demo-mesh-6: 3.50 dB fibre to fibre", version=1)
    fake_run(ra, "s1", "v2", "demo-mesh-6 v1.0", "2026-12-01T10:00:00+00:00", "demo-mesh-6: 3.20 dB fibre to fibre", version=2)
    fake_run(rb, "s1", "x", "demo-mesh-16 v1.0", "2026-12-01T10:00:00+00:00", "demo-mesh-16: 6.60 dB fibre to fibre", version=4)
    out = tmp_path / "out"
    assert main(["--pack-dir", str(a), "--runs-root", str(ra), "--pack-version", "2",
                 "--pack-dir", str(b), "--runs-root", str(rb), "--pack-version", "4", "--results-root", str(out)]) == 0
    [d] = (out / "s8").iterdir()
    with h5py.File(d / "results.h5", "r") as f:
        assert f["compare"].attrs["fibre_to_fibre_db"].tolist() == [3.2, 6.6]


def test_c11_one_pack_version_per_pack_or_none(tmp_path):
    a, b = copy_pack(tmp_path / "1", "demo-mesh-6"), copy_pack(tmp_path / "2", "demo-mesh-16")
    with pytest.raises(SystemExit) as exc:
        main(["--pack-dir", str(a), "--pack-dir", str(b), "--pack-version", "2", "--results-root", str(tmp_path / "out")])
    assert exc.value.code == 2


def test_c11_s8_takes_the_run_id_the_worker_gives(tmp_path, monkeypatch):
    monkeypatch.setattr(_run, "_RUN_ID", None)
    a, b = copy_pack(tmp_path / "1", "demo-mesh-6"), copy_pack(tmp_path / "2", "demo-mesh-16")
    run_id = "2026-12-10T09-00_s8_compare_nominal-2"
    assert main(["--pack-dir", str(a), "--pack-dir", str(b), "--results-root", str(tmp_path / "out"), "--run-id", run_id]) == 0
    assert [p.name for p in (tmp_path / "out" / "s8").iterdir()] == [run_id]


# --------------------------------------------------------------------------- J-10: runs of corner `all`


def test_s8_reads_each_corner_of_a_run_of_corner_all(tmp_path, capsys):
    """J-10: a project's runs made with `corner: all` are one run each; S-8 at a corner reads that corner of it."""
    data = tmp_path / "data"
    for project, name in (("pa", "demo-mesh-6"), ("pb", "demo-mesh-16")):
        assert s1_drive.main(["--pack-dir", str(PACKS / name), "--corner", "all",
                              *meta_argv(data, project=project, version=1)]) == 0
    [six] = (run_root(data, project="pa") / "s1").iterdir()
    capsys.readouterr()
    for corner in ("nominal", "weak"):
        out = tmp_path / "out" / corner
        assert main(["--pack-dir", str(PACKS / "demo-mesh-6"), "--runs-root", str(run_root(data, project="pa")),
                     "--pack-dir", str(PACKS / "demo-mesh-16"), "--runs-root", str(run_root(data, project="pb")),
                     "--results-root", str(out), "--corner", corner]) == 0
        [d] = (out / "s8").iterdir()
        with h5py.File(d / "results.h5", "r") as f:
            # demo-mesh-6 states its own budget (the same at every corner); demo-mesh-16's edge coupler has corners
            assert f["compare"].attrs["fibre_to_fibre_db"].tolist() == {"nominal": [3.5, 6.58], "weak": [3.5, 9.06]}[corner]
            rows = [{k: text_attr(v) for k, v in f["gates"][k2].attrs.items()} for k2 in sorted(f["gates"])]
            assert six.name in [text_attr(x) for x in f.attrs["source_runs"]]
        per_mzi = {"nominal": "0.13 dB per MZI", "weak": "0.16 dB per MZI"}[corner]   # demo-mesh-16's MMI loss range
        assert [(r["pack"], r["gate"], r["corner"], r["predicted"]) for r in rows] == [
            ("demo-mesh-6", "G1", corner, "3.50 dB"), ("demo-mesh-16", "G3", corner, per_mzi)]
        text = (d / "report.md").read_text(encoding="utf-8")
        assert f"`{six.name}`" in text and "demo-mesh-6 S-1" not in text.split("Not run at this corner:")[-1]
