"""The readers on a made-up results tree, written here as the studies write a run (BACKEND §3.5, §6)."""
import json
import os
from datetime import datetime

import h5py
import jsonschema
import numpy as np
import pytest
from contract_tools import CONTRACT

from engine import readers
from engine.errors import EngineError
from engine.storage import Storage, UnsafePath
from engine.tenancy import EXAMPLES

WORKSPACE = "0b6f3d0e-5a51-4f0c-9d0e-3c1b2a4d5e6f"
OTHER_WORKSPACE = "7c2a9e41-1d3b-4f6a-8b5c-2e4f6a8b0c1d"
PROJECT = "demo-mesh-6"
S2_NOM = "2026-11-02T14-21_s2_demo-mesh-6_nominal"
S2_WEAK = "2026-11-02T14-48_s2_demo-mesh-6_weak"
S2_WEAK_AGAIN = "2026-11-02T14-48_s2_demo-mesh-6_weak-2"
S2_RUNNING = "2026-11-02T15-30_s2_demo-mesh-6_nominal"
S3_FAIL = "2026-11-01T16-05_s3_demo-mesh-6_nominal"
S8 = "2026-11-02T16-40_s8_demo-mesh-6_all"
S1_STATED = "2026-11-02T17-05_s1_demo-mesh-6_nominal"
S1_WRITING = "2026-11-02T17-30_s1_demo-mesh-6_best"
LOG = "loading pack demo-mesh-6 v2\nseed 1000 of 200\nstopped: rule 1 in profile.yaml\n"
REPORT = "# S-2 demo-mesh-6\n\n| Gate | Predicted | Status |\n|---|---|---|\n| G1 | 0.41 % | calculated |\n\n" \
         "---\n\nWorst evidence label: target + inference\n"
CHART = {"kind": "line", "x": [0.0, 0.5, 1.0], "title": "Yield against spread", "x_label": "spread", "y_label": "yield",
         "unit": "%", "threshold": 50.0, "threshold_label": "gate G1", "better": "higher", "y_max": None}


def header(corner: str, **more) -> dict:
    """The root attributes of B§3.5 as C-11 writes them."""
    return {"project": PROJECT, "corner": corner, "pack_version": 2, "pack_date": "2026-10-30",
            "adapter": "generic_specs", "pdk_version": "pack values only", "seeds": 200, "git_commit": "abc1234",
            "evidence_label": "target + inference", "rung": "none", "created": "2026-11-02T14:33:08+00:00",
            "wall_time": 702.4, "verdict": "AT RISK", "summary": "G1 passes at nominal with 2.4x margin.",
            "source_id": "", "source_version": "", "source_commit": "", "calibration_method": "ideal", **more}


def put(obj, key: str, value) -> None:
    """One value as a study stores it: a dict is a group, None is an empty attribute, a string list is UTF-8."""
    if isinstance(value, dict):
        group = obj.create_group(key)
        for k, v in value.items():
            put(group, k, v)
    elif value is None:
        obj.attrs[key] = h5py.Empty("f8")
    elif isinstance(value, list) and value and all(isinstance(x, str) for x in value):
        obj.attrs[key] = np.array(value, dtype=h5py.string_dtype("utf-8"))
    else:
        obj.attrs[key] = value


def write_h5(path, root: dict, gates=(), summary=None, compare=None) -> None:
    with h5py.File(path, "w") as f:
        for k, v in root.items():
            put(f, k, v)
        group = f.create_group("gates")
        for i, gate in enumerate(gates):
            put(group, f"{i:03d}", gate)
        if summary is not None:
            put(f, "summary", summary)
        if compare is not None:
            put(f, "compare", compare)


def build(storage: Storage, tenant: str = WORKSPACE, project: str = PROJECT) -> None:
    def run(study: str, run_id: str):
        d = storage.run_dir(tenant, project, study, run_id)
        d.mkdir(parents=True)
        return d

    d = run("s2", S2_NOM)  # done
    write_h5(d / "results.h5", header("nominal"),
             gates=[{"gate": "G1", "corner": "nominal", "predicted": "0.41 %", "threshold": "< 1 %", "verdict": "PASS",
                     "status": "calculated + inference"},
                    {"gate": "G2", "corner": "nominal", "predicted": "3.2 dB", "threshold": "<= 3 dB",
                     "verdict": "FAIL", "status": "target"}],
             summary={"line": "G1 passes at nominal.", "status": "calculated + inference",
                      "spark": [97.0, 88.5, 41.0], "chart": CHART})
    (d / "report.md").write_text(REPORT, encoding="utf-8")
    (d / "fig_yield.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'/>", encoding="utf-8")
    (d / "results.csv").write_text("seed,spread_pct\n1000,2\n", encoding="utf-8")
    (d / "run.log").write_text("done\n", encoding="utf-8")
    (d / "conflicts.csv").write_text("a,b\n", encoding="utf-8")  # a run file outside the contract's pattern

    d = run("s2", S2_WEAK)  # done; its gate row leaves the corner to the run
    write_h5(d / "results.h5", header("weak", verdict="AT RISK"),
             gates=[{"gate": "G1", "predicted": "0.93 %", "threshold": "< 1 %", "verdict": "AT RISK",
                     "status": "calculated"}])
    (d / "report.md").write_text(REPORT, encoding="utf-8")

    d = run("s2", S2_WEAK_AGAIN)  # a second run in the same minute
    write_h5(d / "results.h5", header("weak"))
    (d / "report.md").write_text(REPORT, encoding="utf-8")

    d = run("s2", S2_RUNNING)  # running: a partial results.h5, no report
    write_h5(d / "results.h5", {"project": PROJECT, "corner": "nominal", "progress": "126 of 200 seeds"})

    d = run("s3", S3_FAIL)  # failed: no results.h5
    (d / "run.log").write_text(LOG, encoding="utf-8")

    d = run("s8", S8)  # the comparison
    write_h5(d / "results.h5", header("all", verdict="N/A"),
             compare={"projects": ["demo-mesh-6", "demo-ring-4"], "transmission_pct": [7.0, 39.0]})
    (d / "report.md").write_text(REPORT, encoding="utf-8")

    d = run("s1", S1_STATED)  # the state attribute says done, though there is no report
    write_h5(d / "results.h5", header("nominal", state="done", variant_of="demo-mesh-6-wide", nan_value=float("nan")))

    d = run("s1", S1_WRITING)  # results.h5 cannot be read yet
    (d / "results.h5").write_bytes(b"\x89HDF\r\n\x1a\n" + b"\0" * 40)

    (storage.results_dir(tenant, project, "s2") / "notes").mkdir()  # not a run id: skipped


@pytest.fixture
def storage(tmp_path):
    s = Storage(tmp_path / "data")
    build(s)
    return s


def folder(storage, run_id, tenant=WORKSPACE, project=PROJECT):
    return readers.find_run(storage, tenant, project, run_id)


def json_ready(value):
    return json.loads(json.dumps(value, allow_nan=False))


def schema(name: str) -> jsonschema.Draft202012Validator:
    return jsonschema.Draft202012Validator({"$ref": f"#/components/schemas/{name}", "components": CONTRACT["components"]})


# ----- run ids


def test_a_run_id_gives_its_study_folder_name_corner_and_minute():
    p = readers.parse_run_id(S2_NOM)
    assert p == {"study": "S-2", "folder": "s2", "name": PROJECT, "corner": "nominal",
                 "started": datetime(2026, 11, 2, 14, 21), "again": 1}
    assert readers.parse_run_id(S2_WEAK_AGAIN)["again"] == 2
    assert readers.parse_run_id("2026-11-02T14-21_s12_x_y_best")["study"] == "S-12"
    for bad in ("not-a-run", "notes", "2026-11-02T1421_s2_x_nominal", "2026-11-02T14-21_s2_x_hot", ""):
        assert readers.parse_run_id(bad) is None


# ----- finding a run


def test_a_run_is_found_in_the_folder_storage_builds(storage):
    assert folder(storage, S2_NOM) == storage.run_dir(WORKSPACE, PROJECT, "s2", S2_NOM)


@pytest.mark.parametrize("run_id", ["2026-11-02T14-22_s2_demo-mesh-6_nominal", "notes", "not-a-run",
                                    "2026-11-02T14-21_s3_demo-mesh-6_nominal"])
def test_an_unknown_run_is_not_found(storage, run_id):
    with pytest.raises(EngineError) as caught:
        folder(storage, run_id)
    assert (caught.value.status, caught.value.code) == (404, "not_found")


def test_a_run_of_another_project_or_workspace_is_not_found(storage):
    build(storage, project="demo-ring-4")
    with pytest.raises(EngineError) as caught:
        folder(storage, S2_NOM, project="demo-ring-9")
    assert caught.value.status == 404
    with pytest.raises(EngineError) as caught:
        folder(storage, S2_NOM, tenant=OTHER_WORKSPACE)
    assert caught.value.status == 404 and WORKSPACE not in caught.value.message


def test_a_symlinked_run_folder_is_not_followed(storage, tmp_path):
    target = folder(storage, S2_NOM)
    os.symlink(target, storage.results_dir(WORKSPACE, PROJECT, "s2") / "2026-11-03T09-00_s2_demo-mesh-6_nominal")
    with pytest.raises(UnsafePath):
        folder(storage, "2026-11-03T09-00_s2_demo-mesh-6_nominal")


# ----- scanning a project's runs


def test_the_scan_lists_the_projects_runs_newest_first_with_their_state(storage):
    runs = readers.scan_runs(storage, WORKSPACE, PROJECT)
    assert [r["run_id"] for r in runs] == [S1_WRITING, S1_STATED, S8, S2_RUNNING, S2_WEAK_AGAIN, S2_WEAK, S2_NOM,
                                           S3_FAIL]
    state = {r["run_id"]: r["state"] for r in runs}
    assert state[S2_NOM] == "done" and state[S2_RUNNING] == "running" and state[S3_FAIL] == "failed"
    assert state[S1_STATED] == "done" and state[S1_WRITING] == "running"


def test_the_scan_filters_by_study_and_corner(storage):
    assert [r["run_id"] for r in readers.scan_runs(storage, WORKSPACE, PROJECT, study="S-3")] == [S3_FAIL]
    assert [r["run_id"] for r in readers.scan_runs(storage, WORKSPACE, PROJECT, corner="weak")] == [
        S2_WEAK_AGAIN, S2_WEAK]
    assert [r["run_id"] for r in readers.scan_runs(storage, WORKSPACE, PROJECT, study="S-2", corner="nominal")] == [
        S2_RUNNING, S2_NOM]


def test_the_scan_sees_only_its_own_project_and_workspace(storage):
    build(storage, project="demo-ring-4")
    build(storage, tenant=OTHER_WORKSPACE)
    assert {r["project"] for r in readers.scan_runs(storage, WORKSPACE, PROJECT)} == {PROJECT}
    assert len(readers.scan_runs(storage, WORKSPACE, "demo-ring-4")) == 8
    assert readers.scan_runs(storage, WORKSPACE, "no-such-project") == []
    assert readers.scan_runs(storage, EXAMPLES, PROJECT) == []


def test_the_scan_skips_links_and_names_that_are_not_runs(storage, tmp_path):
    results = storage.results_dir(WORKSPACE, PROJECT)
    os.symlink(results / "s2", results / "s9")
    os.symlink(folder(storage, S2_NOM), results / "s2" / "2026-11-03T09-00_s2_demo-mesh-6_nominal")
    (results / "s2" / "2026-11-03T10-00_s2_demo-mesh-6_nominal").write_text("a file, not a folder")
    assert len(readers.scan_runs(storage, WORKSPACE, PROJECT)) == 8


def test_the_examples_workspace_is_read_the_same_way(storage):
    build(storage, tenant=EXAMPLES)
    assert readers.read_run(storage, folder(storage, S2_NOM, tenant=EXAMPLES))["attributes"]["verdict"] == "AT RISK"


# ----- the run header


def test_the_header_is_the_root_attributes_as_written(storage):
    h = readers.read_header(storage, folder(storage, S2_NOM))
    assert h == {**header("nominal"), "run_id": S2_NOM, "study": "S-2", "state": "done"}
    assert type(h["pack_version"]) is int and type(h["seeds"]) is int and type(h["wall_time"]) is float
    schema("RunHeader").validate(json_ready(h))


def test_run_id_and_project_come_from_the_folder_study_and_corner_from_the_run_id(storage):
    d = folder(storage, S2_RUNNING)
    with h5py.File(d / "results.h5", "a") as f:
        f.attrs["project"] = "someone-elses"
        f.attrs["run_id"] = "another-run"
        del f.attrs["corner"]
    h = readers.read_header(storage, d)
    assert (h["run_id"], h["project"], h["study"], h["corner"]) == (S2_RUNNING, PROJECT, "S-2", "nominal")


def test_the_header_holds_no_verdict_the_study_did_not_write(storage):
    h = readers.read_header(storage, folder(storage, S2_RUNNING))
    assert "verdict" not in h and "evidence_label" not in h
    assert h["progress"] == "126 of 200 seeds"


def test_an_empty_attribute_and_a_nan_are_null(storage):
    h = readers.read_header(storage, folder(storage, S1_STATED))
    assert h["nan_value"] is None
    assert h["variant_of"] == "demo-mesh-6-wide"
    json_ready(h)


def test_a_results_file_being_written_reads_as_running(storage):
    h = readers.read_header(storage, folder(storage, S1_WRITING))
    assert h["state"] == "running" and h["progress"] == "results.h5 is being written"


# ----- one run


def test_a_done_run_has_attributes_gates_summary_files_and_report(storage):
    run = readers.read_run(storage, folder(storage, S2_NOM))

    def size(name):
        return (folder(storage, S2_NOM) / name).stat().st_size

    assert run["attributes"]["run_id"] == S2_NOM
    assert [(g["gate"], g["verdict"], g["status"]) for g in run["gates"]] == [
        ("G1", "PASS", "calculated + inference"), ("G2", "FAIL", "target")]
    assert run["summary"] == {"line": "G1 passes at nominal.", "status": "calculated + inference",
                              "spark": [97.0, 88.5, 41.0], "chart": CHART}
    assert run["compare"] is None
    assert run["files"] == [
        {"name": "fig_yield.svg", "bytes": size("fig_yield.svg"), "type": "image/svg+xml"},
        {"name": "results.csv", "bytes": size("results.csv"), "type": "text/csv"},
        {"name": "results.h5", "bytes": size("results.h5"), "type": "application/x-hdf5"},
        {"name": "run.log", "bytes": 5, "type": "text/plain"},
    ]
    assert run["report_md"] == REPORT
    schema("Run").validate(json_ready(run))


def test_a_gate_row_without_a_corner_takes_the_runs(storage):
    run = readers.read_run(storage, folder(storage, S2_WEAK))
    assert run["gates"] == [{"gate": "G1", "corner": "weak", "predicted": "0.93 %", "threshold": "< 1 %",
                             "verdict": "AT RISK", "status": "calculated"}]
    assert run["summary"] == {}


def test_only_the_comparison_has_compare(storage):
    run = readers.read_run(storage, folder(storage, S8))
    assert run["compare"] == {"projects": ["demo-mesh-6", "demo-ring-4"], "transmission_pct": [7.0, 39.0]}
    schema("Run").validate(json_ready(run))


def test_a_failed_run_keeps_its_log(storage):
    run = readers.read_run(storage, folder(storage, S3_FAIL))
    assert run["attributes"]["state"] == "failed" and run["gates"] == [] and run["report_md"] == ""
    assert [f["name"] for f in run["files"]] == ["run.log"]
    assert readers.log_tail(storage, folder(storage, S3_FAIL)) == LOG.rstrip("\n")
    assert readers.log_tail(storage, folder(storage, S3_FAIL), lines=1) == "stopped: rule 1 in profile.yaml"
    assert readers.log_tail(storage, folder(storage, S2_WEAK)) == ""


def test_the_log_tail_reads_only_the_end_of_a_long_log(storage):
    d = folder(storage, S3_FAIL)
    (d / "run.log").write_text("".join(f"line {i}\n" for i in range(200_000)), encoding="utf-8")
    assert readers.log_tail(storage, d, lines=2) == "line 199998\nline 199999"


def test_the_files_list_no_link_and_nothing_outside_the_pattern(storage, tmp_path):
    d = folder(storage, S2_NOM)
    (tmp_path / "secret.svg").write_text("<svg/>")
    os.symlink(tmp_path / "secret.svg", d / "fig_planted.svg")
    (d / "fig_folder.svg").mkdir()
    names = [f["name"] for f in readers.read_run(storage, d)["files"]]
    assert names == ["fig_yield.svg", "results.csv", "results.h5", "run.log"]


def test_a_planted_report_link_is_not_followed(storage, tmp_path):
    d = folder(storage, S2_WEAK)
    (tmp_path / "secret.md").write_text("secret")
    (d / "report.md").unlink()
    os.symlink(tmp_path / "secret.md", d / "report.md")
    run = readers.read_run(storage, d)
    assert run["report_md"] == "" and "secret" not in json.dumps(run)


def test_a_report_swapped_for_a_link_after_the_listing_is_refused(storage, tmp_path, monkeypatch):
    d = folder(storage, S2_WEAK)
    (tmp_path / "secret.md").write_text("secret")
    listed = readers._files

    def list_then_swap(storage_, run_dir):
        names = listed(storage_, run_dir)
        if "report.md" in names:
            (d / "report.md").unlink()
            os.symlink(tmp_path / "secret.md", d / "report.md")
        return names

    monkeypatch.setattr(readers, "_files", list_then_swap)
    with pytest.raises(UnsafePath):
        readers.read_run(storage, d)


@pytest.mark.parametrize("bad", ["/etc", "{root}/jobs/j1/pack", "{root}/tenants/" + WORKSPACE + "/projects/" + PROJECT])
def test_a_folder_storage_did_not_build_as_a_run_is_refused(storage, bad):
    from pathlib import Path

    for read in (readers.read_run, readers.read_header, readers.read_progress, readers.log_tail):
        with pytest.raises(UnsafePath):
            read(storage, Path(bad.format(root=storage.root)))


# ----- progress, for the worker


def test_progress_is_read_from_a_partial_results_file(storage):
    assert readers.read_progress(storage, folder(storage, S2_RUNNING)) == "126 of 200 seeds"
    assert readers.read_progress(storage, folder(storage, S2_NOM)) is None
    assert readers.read_progress(storage, folder(storage, S1_WRITING)) is None
    assert readers.read_progress(storage, folder(storage, S3_FAIL)) is None


# ----- one file


@pytest.mark.parametrize("name", ["fig_yield.svg", "results.csv", "results.h5", "run.log"])
def test_a_listed_file_opens_as_its_bytes(storage, name):
    d = folder(storage, S2_NOM)
    with readers.open_file(storage, d, name) as f:
        assert f.read() == (d / name).read_bytes()


@pytest.mark.parametrize("name", ["report.md", "conflicts.csv", "fig_missing.svg", "../" + S2_WEAK + "/report.md",
                                  "..", ".run.log", "RUN.LOG"])
def test_any_other_file_is_not_found(storage, name):
    with pytest.raises(EngineError) as caught:
        readers.open_file(storage, folder(storage, S2_NOM), name)
    assert (caught.value.status, caught.value.code) == (404, "not_found")


def test_a_file_swapped_for_a_link_is_refused(storage, tmp_path):
    d = folder(storage, S2_NOM)
    (tmp_path / "secret").write_text("secret")
    (d / "results.csv").unlink()
    os.symlink(tmp_path / "secret", d / "results.csv")
    with pytest.raises(UnsafePath):
        readers.open_file(storage, d, "results.csv")


@pytest.mark.parametrize("name, kind", [("fig_a.svg", "image/svg+xml"), ("results.csv", "text/csv"),
                                        ("results.h5", "application/x-hdf5"), ("run.log", "text/plain"),
                                        ("report.md", "application/octet-stream")])
def test_the_content_type_comes_from_the_name(name, kind):
    assert readers.content_type(name) == kind


# ----- the one path that ignored the settings


def test_the_readers_build_no_path_from_the_repository_folder():
    source = readers.__file__
    with open(source, encoding="utf-8") as f:
        text = f.read()
    assert "__file__" not in text and "designs" not in text


# ---------- J-07: what the run index reads ----------


def test_a_run_is_finished_only_with_both_results_h5_and_report_md(storage):
    assert readers.finished(storage, folder(storage, S2_NOM))
    assert not readers.finished(storage, folder(storage, S2_RUNNING))       # no report yet
    assert not readers.finished(storage, folder(storage, S3_FAIL))          # no results.h5
    assert not readers.finished(storage, folder(storage, S1_STATED))        # done by its attribute, but no report


def test_a_run_s_bytes_are_every_file_of_its_folder(storage):
    run_dir = folder(storage, S2_NOM)
    assert readers.run_bytes(storage, run_dir) == sum(p.stat().st_size for p in run_dir.iterdir())
    with pytest.raises(UnsafePath):
        readers.run_bytes(storage, storage.results_dir(WORKSPACE, PROJECT, "s2"))
