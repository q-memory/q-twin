"""The run calls (B§3.5, J-08, J-09): GET /v1/runs, GET /v1/runs/{run_id}, GET /v1/runs/{run_id}/files/{name}.

The list comes from the run index only; one run is read from its folder as the study wrote it, with no verdict
computed. Another tenant's run, a run of another project and a deleted project's run answer 404 with the body of a
run that never existed. Needs PostgreSQL. The run folders are written here by hand in the contract's shape, with
made-up values; one test runs a real study.
"""
from datetime import UTC, datetime, timedelta
from pathlib import Path

import contract_tools
import h5py
import pytest
import sqlalchemy as sa
from conftest import dev_settings
from fastapi.testclient import TestClient
from run_checks import check_run, meta_argv, run_root

from engine import readers, run_index
from engine.app import create_app
from engine.storage import Storage
from engine.tables import pack_version, project, run

A = "0b6f3d0e-5a51-4f0c-9d0e-3c1b2a4d5e6f"
B = "7c2e9a41-1d3b-4e8f-a6c5-9b0d2f4e6a81"
PACKS = Path(__file__).resolve().parent / "packs"
LIST = "/v1/runs"
ONE = "/v1/runs/{run_id}"
FILE = "/v1/runs/{run_id}/files/{name}"
FILES = {name: f"{name}\n" for name in ("readme", "design", "pdk", "profile", "bench", "gates")}
WHEN = datetime(2026, 12, 10, 9, 0, tzinfo=UTC)
RUN = "2026-12-10T09-00_s2_chip_nominal"
CHART = {"kind": "line", "x": [1.0, 2.0, 3.0], "title": "Mean error by seed count", "x_label": "seeds",
         "y_label": "error", "unit": "%", "threshold": 0.5, "threshold_label": "gate G2", "better": "lower",
         "y_max": None}
SUMMARY = {"line": "0.41 % mean error", "status": "calculated + inference", "spark": [0.6, 0.5, 0.41],
           "chart": CHART}
GATES = [{"gate": "G2", "pack": "chip", "corner": "nominal", "predicted": "0.41 %", "threshold": "≤ 0.5 %",
          "verdict": "PASS", "status": "calculated + inference"},
         {"gate": "G3", "pack": "chip", "corner": "nominal", "predicted": "12 dB", "threshold": "≥ 15 dB",
          "verdict": "FAIL", "status": "target + inference"}]
REPORT = ("# S-2 · Calibration, chip\n\n| Gate | Predicted | Status |\n|---|---|---|\n"
          "| G2 | 0.41 % | calculated + inference |\n\n---\n\nWorst evidence label: **target + inference**\n")
FIG = b'<svg xmlns="http://www.w3.org/2000/svg"><rect width="4" height="3"/></svg>\n'


def header(run_id, project_id, corner="nominal", study="S-2", **more):
    """The root attributes of B§3.5, made up."""
    return {"run_id": run_id, "project": project_id, "study": study, "corner": corner, "pack_version": 1,
            "pack_date": "2026-11-30", "adapter": "generic_specs", "pdk_version": "0.1", "seeds": 50,
            "git_commit": "c0ffee1", "evidence_label": "target + inference", "rung": "none",
            "created": "2026-12-10T09:06:58+00:00", "wall_time": 12.5, "verdict": "AT RISK",
            "summary": "0.41 % mean error", "state": "done", **more}


def set_attr(obj, key, value):
    if isinstance(value, dict):
        group = obj.create_group(key)
        for k, v in value.items():
            set_attr(group, k, v)
    elif value is None:
        obj.attrs[key] = h5py.Empty("f8")
    elif isinstance(value, list) and value and all(isinstance(x, str) for x in value):
        obj.attrs[key] = [x.encode() for x in value]
    else:
        obj.attrs[key] = value


@pytest.fixture
def storage(tmp_path):
    return Storage(tmp_path / "data")


@pytest.fixture
def client(database, database_url, auth, storage):
    app = create_app(dev_settings(QTWIN_ENGINE_DATABASE_URL=database_url, QTWIN_DATA=str(storage.root)))
    app.state.db = database
    return TestClient(app, headers=auth)


def add_project(db, project_id, tenant=A, deleted=False):
    with db.begin() as connection:
        connection.execute(project.insert().values(id=project_id, tenant=tenant, name="chip", created_from="blank",
                                                   deleted=sa.func.now() if deleted else None))
        connection.execute(pack_version.insert(), [{"project_id": project_id, "n": n, "files": FILES,
                                                    "validate": {}} for n in (1, 2, 3, 4)])


def write_run(storage, run_id, project_id="pa", tenant=A, *, root=None, gates=GATES, summary=SUMMARY, compare=None,
              report=REPORT, log="seed 1000 of 50\nseed 1049 of 50\n", extra=None):
    """A run folder as a study writes it: results.h5, report.md, results.csv, a figure and run.log."""
    parsed = readers.parse_run_id(run_id)
    folder = storage.run_dir(tenant, project_id, parsed["folder"], run_id)
    folder.mkdir(parents=True)
    with h5py.File(folder / "results.h5", "w") as f:
        for key, value in (root or header(run_id, project_id, parsed["corner"], parsed["study"])).items():
            set_attr(f, key, value)
        group = f.create_group("gates")
        for i, gate in enumerate(gates):
            set_attr(group, f"{i:03d}", gate)
        if summary is not None:
            set_attr(f, "summary", summary)
        if compare is not None:
            set_attr(f, "compare", compare)
    (folder / "report.md").write_text(report, encoding="utf-8")
    (folder / "results.csv").write_text("seeds,error\n50,0.41\n", encoding="utf-8")
    (folder / "fig_error.svg").write_bytes(FIG)
    if log is not None:
        (folder / "run.log").write_text(log, encoding="utf-8")
    for name, data in (extra or {}).items():
        (folder / name).write_bytes(data)
    return folder


def index(db, storage, run_id, project_id="pa", tenant=A, *, created=WHEN, version=1):
    """The `run` row the worker writes when the job ends done (J-07)."""
    parsed = readers.parse_run_id(run_id)
    folder = storage.run_dir(tenant, project_id, parsed["folder"], run_id)
    with db.begin() as connection:
        connection.execute(run.insert().values(
            tenant=tenant, run_id=run_id, project=project_id, study=parsed["study"], corner=parsed["corner"],
            pack_version=version, bytes=storage.tree_bytes(folder), created=created,
            attributes=run_index._json(readers.read_header(storage, folder))))


def a_run(db, storage, run_id=RUN, project_id="pa", tenant=A, **options):
    index_options = {k: options.pop(k) for k in ("created", "version") if k in options}
    folder = write_run(storage, run_id, project_id, tenant, **options)
    index(db, storage, run_id, project_id, tenant, **index_options)
    return folder


def listed(client, tenant=A, **filters):
    answer = client.get(LIST, params={"tenant": tenant, **filters})
    contract_tools.check("GET", LIST, answer)
    return answer


def one(client, run_id=RUN, project_id="pa", tenant=A):
    answer = client.get(ONE.format(run_id=run_id), params={"tenant": tenant, "project": project_id})
    contract_tools.check("GET", ONE, answer)
    return answer


def file(client, name, run_id=RUN, project_id="pa", tenant=A):
    answer = client.get(FILE.format(run_id=run_id, name=name), params={"tenant": tenant, "project": project_id})
    contract_tools.check("GET", FILE, answer)
    return answer


def never_existed(client) -> dict:
    """The body of a run that never existed, for comparison."""
    answer = one(client, run_id="2026-01-01T00-00_s2_nothing_nominal")
    assert answer.status_code == 404
    return answer.json()


@pytest.fixture
def projects(database):
    add_project(database, "pa")
    add_project(database, "pb")
    add_project(database, "pz", tenant=B)
    return database


# ---------- GET /v1/runs ----------


def test_runs_are_listed_newest_first_with_their_headers(projects, client, storage):
    older, newer = "2026-12-10T08-00_s2_chip_nominal", "2026-12-10T08-30_s2_chip_weak"
    a_run(projects, storage, older, created=WHEN - timedelta(hours=1))
    a_run(projects, storage, RUN, created=WHEN)
    a_run(projects, storage, newer, created=WHEN - timedelta(minutes=30))
    answer = listed(client)
    assert answer.status_code == 200
    heads = answer.json()
    assert [h["run_id"] for h in heads] == [RUN, newer, older]
    assert heads[0] == {**header(RUN, "pa"), "pack_version": 1}
    assert heads[1]["corner"] == "weak"


def test_runs_are_filtered_by_project_study_and_corner(projects, client, storage):
    a_run(projects, storage, RUN)
    a_run(projects, storage, "2026-12-10T09-00_s2_chip_weak")
    a_run(projects, storage, "2026-12-10T09-00_s3_chip_nominal")
    a_run(projects, storage, "2026-12-10T09-01_s2_chip_nominal", project_id="pb")

    def ids(**filters):
        return sorted(h["run_id"] for h in listed(client, **filters).json())

    assert len(ids()) == 4
    assert ids(project="pb") == ["2026-12-10T09-01_s2_chip_nominal"]
    assert ids(project="pa", study="S-2") == sorted([RUN, "2026-12-10T09-00_s2_chip_weak"])
    assert ids(project="pa", study="S-2", corner="weak") == ["2026-12-10T09-00_s2_chip_weak"]
    assert ids(corner="nominal", study="S-3") == ["2026-12-10T09-00_s3_chip_nominal"]
    assert ids(project="no-such-project") == [] and ids(study="S-9") == [] and ids(corner="sideways") == []


def test_the_list_opens_no_result_file(projects, client, storage, monkeypatch):
    a_run(projects, storage, RUN)

    def refused(*args, **kwargs):
        raise AssertionError("the list opened a file")

    monkeypatch.setattr(Storage, "open_file", refused)
    monkeypatch.setattr(Storage, "entries", refused)
    assert [h["run_id"] for h in listed(client).json()] == [RUN]


def test_the_header_s_pack_version_is_the_engine_s_version_number(projects, client, storage):
    """The study may not know the project version (a run from the command line writes 1): the index's wins."""
    a_run(projects, storage, RUN, version=4)
    assert listed(client).json()[0]["pack_version"] == 4
    assert one(client).json()["attributes"]["pack_version"] == 4


def test_another_tenant_s_runs_are_never_listed(projects, client, storage):
    a_run(projects, storage, "2026-12-10T09-00_s2_chip_nominal", project_id="pz", tenant=B)
    assert listed(client).json() == []
    assert listed(client, project="pz").json() == []
    assert [h["run_id"] for h in listed(client, tenant=B).json()] == [RUN]


def test_a_deleted_project_s_runs_are_not_listed(database, client, storage):
    add_project(database, "pd", deleted=True)
    a_run(database, storage, RUN, project_id="pd")
    assert listed(client).json() == [] and listed(client, project="pd").json() == []


def test_the_list_needs_a_valid_tenant(projects, client):
    assert listed(client, tenant="not-a-workspace").status_code == 400
    answer = client.get(LIST)
    contract_tools.check("GET", LIST, answer)
    assert answer.status_code == 400


def test_the_examples_runs_are_listed_for_tenant_examples(database, client, storage):
    add_project(database, "demo-mesh-6", tenant="_examples")
    a_run(database, storage, "2026-12-10T09-00_s1_demo-mesh-6_nominal", project_id="demo-mesh-6", tenant="_examples")
    assert [h["project"] for h in listed(client, tenant="_examples").json()] == ["demo-mesh-6"]
    assert listed(client).json() == []


# ---------- GET /v1/runs/{run_id} ----------


def test_one_run_is_returned_as_the_study_wrote_it(projects, client, storage):
    a_run(projects, storage, RUN)
    answer = one(client)
    assert answer.status_code == 200
    got = answer.json()
    assert got["attributes"] == {**header(RUN, "pa"), "pack_version": 1}
    assert got["gates"] == GATES
    assert got["summary"] == SUMMARY
    assert got["compare"] is None
    assert got["report_md"] == REPORT
    folder = storage.run_dir(A, "pa", "s2", RUN)
    assert got["files"] == [
        {"name": "fig_error.svg", "bytes": len(FIG), "type": "image/svg+xml"},
        {"name": "results.csv", "bytes": (folder / "results.csv").stat().st_size, "type": "text/csv"},
        {"name": "results.h5", "bytes": (folder / "results.h5").stat().st_size, "type": "application/x-hdf5"},
        {"name": "run.log", "bytes": (folder / "run.log").stat().st_size, "type": "text/plain"}]


def test_the_engine_computes_no_verdict(projects, client, storage):
    """The study's own words come back, even where they disagree with the numbers."""
    gates = [{**GATES[0], "verdict": "N/A", "predicted": "99 %"}]
    root = header(RUN, "pa", verdict="PASS", evidence_label="measured")
    a_run(projects, storage, RUN, root=root, gates=gates)
    got = one(client).json()
    assert got["attributes"]["verdict"] == "PASS" and got["attributes"]["evidence_label"] == "measured"
    assert got["gates"] == gates


def test_run_log_is_listed_only_when_it_exists(projects, client, storage):
    a_run(projects, storage, RUN, log=None)
    assert "run.log" not in {f["name"] for f in one(client).json()["files"]}


def test_files_lists_only_the_contract_s_names_and_no_link(projects, client, storage, tmp_path):
    folder = a_run(projects, storage, RUN, extra={"notes.txt": b"x", "fig_a.png": b"x", "results.h5.bak": b"x"})
    outside = tmp_path / "secret.svg"
    outside.write_bytes(b"<svg/>")
    (folder / "fig_link.svg").symlink_to(outside)
    (folder / "fig_folder.svg").mkdir()
    names = [f["name"] for f in one(client).json()["files"]]
    assert names == ["fig_error.svg", "results.csv", "results.h5", "run.log"]


def test_compare_is_given_for_s8_only(projects, client, storage):
    s8 = "2026-12-10T09-00_s8_chip_nominal"
    compare = {"packs": ["chip", "chip-b"], "better": "chip-b"}
    a_run(projects, storage, s8, compare=compare)
    a_run(projects, storage, RUN, compare=compare)            # a study that writes one where it should not
    assert one(client, run_id=s8).json()["compare"] == compare
    assert one(client).json()["compare"] is None


def test_a_run_with_no_summary_has_an_empty_one(projects, client, storage):
    a_run(projects, storage, RUN, summary=None)
    assert one(client).json()["summary"] == {}


def test_a_run_of_another_project_answers_404(projects, client, storage):
    a_run(projects, storage, RUN)
    answer = one(client, project_id="pb")
    assert answer.status_code == 404 and answer.json() == never_existed(client)


def test_another_tenant_s_run_answers_404(projects, client, storage):
    a_run(projects, storage, RUN, project_id="pz", tenant=B)
    for project_id in ("pz", "pa"):
        answer = one(client, project_id=project_id)
        assert answer.status_code == 404 and answer.json() == never_existed(client)
    assert one(client, project_id="pz", tenant=B).status_code == 200


def test_a_deleted_project_s_run_answers_404(database, client, storage):
    add_project(database, "pd", deleted=True)
    a_run(database, storage, RUN, project_id="pd")
    answer = one(client, project_id="pd")
    assert answer.status_code == 404 and answer.json() == never_existed(client)


def test_an_indexed_run_whose_folder_is_gone_answers_404(projects, client, storage):
    folder = a_run(projects, storage, RUN)
    for child in folder.iterdir():
        child.unlink()
    folder.rmdir()
    answer = one(client)
    assert answer.status_code == 404 and answer.json() == never_existed(client)


def test_a_run_folder_that_is_a_link_answers_404(projects, client, storage, tmp_path):
    folder = a_run(projects, storage, RUN)
    moved = tmp_path / "moved"
    folder.rename(moved)
    folder.symlink_to(moved)
    answer = one(client)
    assert answer.status_code == 404 and answer.json() == never_existed(client)
    assert file(client, "results.csv").status_code == 404


def test_one_run_needs_a_project(projects, client, storage):
    a_run(projects, storage, RUN)
    answer = client.get(ONE.format(run_id=RUN), params={"tenant": A})
    contract_tools.check("GET", ONE, answer)
    assert answer.status_code == 400


def test_an_unsafe_run_id_answers_404(projects, client):
    for run_id in ("..", "a b", "x" * 200):
        answer = one(client, run_id=run_id)
        assert answer.status_code == 404 and answer.json() == never_existed(client)


# ---------- GET /v1/runs/{run_id}/files/{name} ----------


def test_each_listed_file_is_streamed_with_the_type_its_name_gives(projects, client, storage):
    folder = a_run(projects, storage, RUN)
    for item in one(client).json()["files"]:
        answer = file(client, item["name"])
        assert answer.status_code == 200, item
        assert answer.content == (folder / item["name"]).read_bytes()
        assert answer.headers["content-type"].split(";")[0] == item["type"]
        assert int(answer.headers["content-length"]) == item["bytes"]


def test_a_large_file_comes_whole(projects, client, storage):
    big = bytes(range(256)) * (3 * 4096 + 7)
    a_run(projects, storage, RUN, log=None, extra={"run.log": big})
    assert file(client, "run.log").content == big


def test_a_name_outside_the_pattern_or_not_in_files_answers_404(projects, client, storage):
    a_run(projects, storage, RUN, log=None, extra={"notes.txt": b"x", "fig_a.png": b"x"})
    body = never_existed(client)
    for name in ("report.md", "notes.txt", "fig_a.png", "fig_.svg", "results.h5.bak", "fig_missing.svg", "run.log",
                 "%2e%2e", "fig_..svg", "fig_error.svg%00", "fig_x%2f..%2fresults.csv"):
        answer = file(client, name)
        assert answer.status_code == 404, name
        assert answer.json() == body, name


def test_a_file_that_is_a_link_is_not_followed(projects, client, storage, tmp_path):
    folder = a_run(projects, storage, RUN)
    outside = tmp_path / "secret.csv"
    outside.write_text("secret\n")
    (folder / "results.csv").unlink()
    (folder / "results.csv").symlink_to(outside)
    answer = file(client, "results.csv")
    assert answer.status_code == 404 and b"secret" not in answer.content


def test_files_of_another_tenant_project_or_a_deleted_project_answer_404(projects, client, storage):
    add_project(projects, "pd", deleted=True)
    a_run(projects, storage, RUN, project_id="pz", tenant=B)
    a_run(projects, storage, "2026-12-10T09-05_s2_chip_nominal", project_id="pa")
    a_run(projects, storage, "2026-12-10T09-07_s2_chip_nominal", project_id="pd")
    body = never_existed(client)
    for run_id, project_id in ((RUN, "pz"), (RUN, "pa"), ("2026-12-10T09-05_s2_chip_nominal", "pb"),
                               ("2026-12-10T09-07_s2_chip_nominal", "pd")):
        for name in ("results.csv", "fig_error.svg", "run.log", "results.h5"):
            answer = file(client, name, run_id=run_id, project_id=project_id)
            assert answer.status_code == 404 and answer.json() == body, (run_id, project_id, name)
    assert file(client, "results.csv", project_id="pz", tenant=B).status_code == 200


# ---------- a run a real study wrote ----------


def test_a_run_s1_wrote_is_served_as_the_contract_says(database, client, storage, monkeypatch):
    """S-1 on the made-up 6-mode pack, indexed from its folder (J-07's rebuild), read through every call."""
    from studies import s1_drive

    monkeypatch.setenv("QTWIN_GIT_COMMIT", "c0ffee1")
    add_project(database, "p1")
    run_id = "2026-12-10T09-00_s1_chip_nominal"
    argv = ["--pack-dir", str(PACKS / "demo-mesh-6"), "--seeds", "1000:5", "--workers", "1", "--run-id", run_id,
            *meta_argv(storage.root, project="p1", version=2)]
    argv[argv.index("--results-root") + 1] = str(run_root(storage.root, tenant=A, project="p1"))
    assert s1_drive.main(argv) == 0
    assert run_index.rebuild(database, storage, A) == [run_id]
    check_run(storage.run_dir(A, "p1", "s1", run_id), storage.root, study="S-1", project="p1", pack_version=2,
              corner="nominal")

    heads = listed(client, project="p1").json()
    assert [h["run_id"] for h in heads] == [run_id] and heads[0]["pack_version"] == 2
    got = one(client, run_id=run_id, project_id="p1").json()
    assert got["attributes"]["study"] == "S-1" and got["attributes"]["project"] == "p1"
    assert got["gates"] and all(g["status"] for g in got["gates"])
    assert got["summary"]["chart"]["kind"] in ("line", "bars")
    assert got["compare"] is None and "Worst evidence label:" in got["report_md"]
    for item in got["files"]:
        answer = file(client, item["name"], run_id=run_id, project_id="p1")
        assert answer.status_code == 200 and len(answer.content) == item["bytes"]
