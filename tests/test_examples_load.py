"""`python -m engine.examples load <folder>` (X-01) and `python -m engine.examples run` (X-02), B§6.

`load` reads the example packs of a folder named on the command line, one sub-folder per pack: each becomes a project
of the tenant `_examples` whose `project_id` is its folder's name. A pack that does not validate is refused with its
error list and nothing of it is stored; loading again adds a version only when the files changed. `run` queues every
ready study of each example's newest version at each corner, as `job` rows the worker claims like any other. These
tests show the jobs are queued, not that they run (the worker's tests do that). Needs PostgreSQL.
"""
import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
import sqlalchemy as sa
from conftest import dev_settings
from fastapi.testclient import TestClient

from engine import examples
from engine.api.packs import validate_files
from engine.app import create_app
from engine.tables import job, pack_version, project
from qmemory_sim.packs import TEXT_FILES

A = "0b6f3d0e-5a51-4f0c-9d0e-3c1b2a4d5e6f"
EXAMPLES = "_examples"
REPO = Path(__file__).resolve().parent.parent
MASTERS = REPO / "fixtures" / "engine" / "examples"
PACKS = Path(__file__).resolve().parent / "packs"
NAMES = ["demo-mesh-16", "demo-mesh-6"]
# The studies `run` queues on both made-up packs: every ready one but S-8 (it compares packs, D-B-5); S-6 is not
# available (D-B-4).
QUEUED_STUDIES = ["S-1", "S-2", "S-3", "S-4", "S-5", "S-7"]
CORNERS = ["best", "nominal", "weak"]


def texts(folder: Path) -> dict[str, str]:
    return {key: (folder / file).read_text(encoding="utf-8") for key, file in TEXT_FILES.items()}


@pytest.fixture
def folder(tmp_path) -> Path:
    """A copy of the made-up example packs, so a test can change one."""
    copy = tmp_path / "examples"
    for name in NAMES:
        shutil.copytree(MASTERS / name, copy / name)
    return copy


def rows(db, statement):
    with db.connect() as connection:
        return connection.execute(statement).all()


def versions(db, name):
    return rows(db, sa.select(pack_version).where(pack_version.c.project_id == name).order_by(pack_version.c.n))


def jobs(db):
    return rows(db, sa.select(job).order_by(job.c.project, job.c.study, job.c.corner))


# ---------- load


def test_each_pack_becomes_a_project_of_the_examples_tenant_named_after_its_folder(database, folder):
    loaded = examples.load(database, folder)
    assert [(item.name, item.outcome, item.version) for item in loaded] == [(n, "saved", 1) for n in NAMES]
    made = rows(database, sa.select(project).order_by(project.c.id))
    assert [(p.id, p.tenant, p.name, p.created_from, p.current_version, p.idempotency_key, p.deleted)
            for p in made] == [(n, EXAMPLES, n, f"example:{n}", 1, None, None) for n in NAMES]


def test_a_loaded_version_holds_the_six_texts_and_the_validate_answer(database, folder):
    examples.load(database, folder)
    for name in NAMES:
        (v,) = versions(database, name)
        answer = validate_files(texts(folder / name))
        assert v.files == texts(folder / name)
        assert v.validate == answer and answer["ok"]
        assert v.worst_label == answer["worst_label"] == "target + inference"
        assert v.idempotency_key is None
    # form_state is SQL NULL, not a JSON null
    assert rows(database, sa.select(sa.func.count()).select_from(pack_version)
                .where(pack_version.c.form_state.is_(None)))[0][0] == 2


def test_the_only_warning_is_the_calibration_method(database, folder):
    for item in examples.load(database, folder):
        assert [w["path"] for w in item.warnings] == ["calibration.method"]
        assert "miller" in item.warnings[0]["message"]


def test_loading_again_adds_no_version_when_nothing_changed(database, folder):
    examples.load(database, folder)
    again = examples.load(database, folder)
    assert [(item.outcome, item.version) for item in again] == [("unchanged", 1), ("unchanged", 1)]
    assert [len(versions(database, name)) for name in NAMES] == [1, 1]


def test_loading_again_adds_a_version_only_for_the_pack_that_changed(database, folder):
    examples.load(database, folder)
    readme = folder / "demo-mesh-6" / "README.md"
    readme.write_text(readme.read_text(encoding="utf-8") + "\nOne more line.\n", encoding="utf-8")
    again = {item.name: (item.outcome, item.version) for item in examples.load(database, folder)}
    assert again == {"demo-mesh-16": ("unchanged", 1), "demo-mesh-6": ("saved", 2)}
    (p,) = rows(database, sa.select(project).where(project.c.id == "demo-mesh-6"))
    v1, v2 = versions(database, "demo-mesh-6")
    assert p.current_version == 2 and p.updated == v2.created
    assert v2.files == texts(folder / "demo-mesh-6") and v1.files != v2.files
    # back to the first texts is a change too: a third version
    readme.write_text(v1.files["readme"], encoding="utf-8")
    assert [i.version for i in examples.load(database, folder) if i.name == "demo-mesh-6"] == [3]


def test_a_pack_that_does_not_validate_is_refused_with_its_errors_and_nothing_is_stored(database, folder):
    shutil.copy(PACKS / "broken-7-no-threshold" / "gates.yaml", folder / "demo-mesh-6" / "gates.yaml")
    loaded = {item.name: item for item in examples.load(database, folder)}
    refused = loaded["demo-mesh-6"]
    assert refused.outcome == "refused" and refused.version is None
    assert refused.errors == validate_files(texts(folder / "demo-mesh-6"))["errors"] != []
    assert all(e["file"] == "gates.yaml" for e in refused.errors)
    assert loaded["demo-mesh-16"].outcome == "saved"                      # the other pack is loaded
    assert rows(database, sa.select(project.c.id)) == [("demo-mesh-16",)]
    assert versions(database, "demo-mesh-6") == []


def test_a_refused_pack_keeps_the_versions_it_had(database, folder):
    examples.load(database, folder)
    shutil.copy(PACKS / "broken-7-no-threshold" / "gates.yaml", folder / "demo-mesh-6" / "gates.yaml")
    assert [i.outcome for i in examples.load(database, folder)] == ["unchanged", "refused"]
    assert [v.n for v in versions(database, "demo-mesh-6")] == [1]


def test_a_pack_with_a_missing_file_is_refused_naming_the_file(database, folder):
    (folder / "demo-mesh-6" / "bench.yaml").unlink()
    (item,) = [i for i in examples.load(database, folder) if i.name == "demo-mesh-6"]
    assert item.outcome == "refused"
    assert [e["file"] for e in item.errors] == ["bench.yaml"]


def test_a_text_that_is_not_utf8_is_refused(database, folder):
    (folder / "demo-mesh-6" / "pdk.yaml").write_bytes(b"adapter: \xff\n")
    (item,) = [i for i in examples.load(database, folder) if i.name == "demo-mesh-6"]
    assert item.outcome == "refused" and [e["file"] for e in item.errors] == ["pdk.yaml"]


@pytest.mark.parametrize("name", ["Demo-Mesh", "mesh_6", "-mesh", "mesh.6", "a" * 65, "méš"])
def test_a_folder_name_that_is_not_an_example_name_is_refused(database, folder, name):
    shutil.copytree(folder / "demo-mesh-6", folder / name)
    loaded = {item.name: item for item in examples.load(database, folder)}
    assert loaded[name].outcome == "refused"
    assert [e["path"] for e in loaded[name].errors] == ["name"]
    assert sorted(i for (i,) in rows(database, sa.select(project.c.id))) == NAMES


def test_hidden_folders_and_plain_files_are_not_packs(database, folder):
    (folder / ".git").mkdir()
    (folder / "notes.txt").write_text("not a pack\n", encoding="utf-8")
    assert [item.name for item in examples.load(database, folder)] == NAMES


def test_two_loads_at_once_save_one_version(database, folder):
    with ThreadPoolExecutor(4) as pool:
        outcomes = list(pool.map(lambda _: examples.load(database, folder), range(4)))
    assert sorted(item.outcome for run in outcomes for item in run) == ["saved"] * 2 + ["unchanged"] * 6
    assert [len(versions(database, name)) for name in NAMES] == [1, 1]


def test_an_example_is_read_through_the_ordinary_calls_and_no_workspace_sees_it(database, database_url, auth,
                                                                                  folder):
    examples.load(database, folder)
    client = TestClient(create_app(dev_settings(QTWIN_ENGINE_DATABASE_URL=database_url)), headers=auth)
    one = client.get("/v1/projects/demo-mesh-6", params={"tenant": EXAMPLES}).json()
    assert (one["project_id"], one["current_version"], [v["n"] for v in one["versions"]]) == ("demo-mesh-6", 1, [1])
    assert client.get("/v1/projects", params={"tenant": A}).json() == []
    assert client.get("/v1/projects/demo-mesh-6", params={"tenant": A}).status_code == 404


# ---------- the command line


def test_the_command_line_loads_the_folder_it_is_given(database, folder, capsys):
    assert examples.main(["load", str(folder)]) == 0
    out = capsys.readouterr().out
    assert "demo-mesh-16: version 1 saved" in out and "demo-mesh-6: version 1 saved" in out
    assert "miller" in out                                                 # the warning is shown
    assert examples.main(["load", str(folder)]) == 0
    assert "demo-mesh-6: unchanged, version 1" in capsys.readouterr().out


def test_the_command_line_names_each_error_of_a_refused_pack_and_ends_1(database, folder, capsys):
    shutil.copy(PACKS / "broken-7-no-threshold" / "gates.yaml", folder / "demo-mesh-6" / "gates.yaml")
    assert examples.main(["load", str(folder)]) == 1
    captured = capsys.readouterr()
    assert "demo-mesh-6: refused" in captured.err
    for error in validate_files(texts(folder / "demo-mesh-6"))["errors"]:
        assert f"{error['file']}: {error['path']}: {error['message']}" in captured.err


def test_the_command_line_needs_a_folder(database, tmp_path, capsys):
    with pytest.raises(SystemExit) as stopped:
        examples.main(["load"])
    assert stopped.value.code == 2
    assert examples.main(["load", str(tmp_path / "nowhere")]) == 2
    assert "not a folder" in capsys.readouterr().err
    (tmp_path / "empty").mkdir()
    assert examples.main(["load", str(tmp_path / "empty")]) == 2
    assert "no example pack" in capsys.readouterr().err
    assert rows(database, sa.select(project.c.id)) == []


def test_the_command_line_reads_its_database_from_the_settings(database, folder, monkeypatch, capsys):
    monkeypatch.setenv("QTWIN_ENGINE_DATABASE_URL", "")
    assert examples.main(["load", str(folder)]) == 2
    assert "QTWIN_ENGINE_DATABASE_URL must be set" in capsys.readouterr().err
    assert rows(database, sa.select(project.c.id)) == []


# ---------- run


def test_run_queues_every_ready_study_of_each_example_at_each_corner(database, folder):
    examples.load(database, folder)
    queued = examples.queue_runs(database)
    made = jobs(database)
    assert sorted(j.id for j in made) == sorted(q.job_id for q in queued)
    assert [(j.project, j.study, j.corner) for j in made] == [
        (name, study, corner) for name in NAMES for study in QUEUED_STUDIES for corner in CORNERS]
    for j in made:
        assert j.id.startswith("j_") and j.tenant == EXAMPLES and j.pack_version == 1
        assert (j.state, j.idempotency_key, j.first_position, j.compare, j.cancel_requested) == (
            "queued", None, None, None, False)
        assert j.seeds == examples.SEEDS and j.limits == {"run_max_s": examples.RUN_MAX_S} and j.options == {}


def test_run_queues_in_the_order_it_prints(database, folder):
    examples.load(database, folder)
    queued = examples.queue_runs(database)
    in_queue = rows(database, sa.select(job.c.id).order_by(job.c.created, job.c.id))
    assert [i for (i,) in in_queue] == [q.job_id for q in queued]


def test_run_queues_the_newest_version(database, folder):
    examples.load(database, folder)
    readme = folder / "demo-mesh-6" / "README.md"
    readme.write_text(readme.read_text(encoding="utf-8") + "\nOne more line.\n", encoding="utf-8")
    examples.load(database, folder)
    examples.queue_runs(database)
    assert {(j.project, j.pack_version) for j in jobs(database)} == {("demo-mesh-16", 1), ("demo-mesh-6", 2)}


def test_run_skips_a_study_the_stored_validate_says_is_not_ready(database):
    studies = {s: {"ready": True, "missing": []} for s in ("S-1", "S-2", "S-4", "S-5", "S-6", "S-7", "S-8")}
    studies["S-3"] = {"ready": False, "missing": ["profile.source.pair_rate"]}
    with database.begin() as connection:
        connection.execute(project.insert().values(id="made-up", tenant=EXAMPLES, name="made-up",
                                                   created_from="example:made-up", current_version=1))
        connection.execute(pack_version.insert().values(project_id="made-up", n=1, files={},
                                                        validate={"ok": True, "studies": studies}))
    examples.queue_runs(database)
    # S-3 is not ready; S-6 is never queued (not available), S-8 never (it compares packs)
    assert sorted({j.study for j in jobs(database)}) == ["S-1", "S-2", "S-4", "S-5", "S-7"]


def test_run_queues_nothing_for_a_study_and_corner_already_waiting_or_running(database, folder):
    examples.load(database, folder)
    first = examples.queue_runs(database)
    assert examples.queue_runs(database) == []
    with database.begin() as connection:
        connection.execute(job.update().where(job.c.id == first[0].job_id).values(state="running"))
        connection.execute(job.update().where(job.c.id == first[1].job_id).values(state="done"))
        connection.execute(job.update().where(job.c.id == first[2].job_id)
                           .values(state="cancelled", finished=sa.func.now()))
    again = examples.queue_runs(database)
    assert sorted((q.project, q.study, q.corner) for q in again) == sorted(
        (q.project, q.study, q.corner) for q in first[1:3])


def test_run_touches_no_workspace(database, folder):
    with database.begin() as connection:
        connection.execute(project.insert().values(id="p_a", tenant=A, name="mesh", created_from="blank",
                                                   current_version=1))
        connection.execute(pack_version.insert().values(project_id="p_a", n=1, files=texts(folder / "demo-mesh-6"),
                                                        validate=validate_files(texts(folder / "demo-mesh-6"))))
    examples.load(database, folder)
    examples.queue_runs(database)
    assert {j.tenant for j in jobs(database)} == {EXAMPLES}


def test_queued_example_jobs_are_read_through_the_job_calls(database, database_url, auth, folder):
    examples.load(database, folder)
    queued = examples.queue_runs(database)
    client = TestClient(create_app(dev_settings(QTWIN_ENGINE_DATABASE_URL=database_url)), headers=auth)
    listed = client.get("/v1/jobs", params={"tenant": EXAMPLES, "project": "demo-mesh-6"}).json()
    assert len(listed) == len(QUEUED_STUDIES) * len(CORNERS)
    assert sorted(j["position"] for j in client.get("/v1/jobs", params={"tenant": EXAMPLES}).json()) == list(
        range(1, len(queued) + 1))
    assert client.get("/v1/jobs", params={"tenant": A}).json() == []


def test_the_run_command_prints_the_job_ids(database, folder, capsys):
    examples.load(database, folder)
    capsys.readouterr()
    assert examples.main(["run"]) == 0
    printed = [line.split()[0] for line in capsys.readouterr().out.splitlines() if line.startswith("j_")]
    assert sorted(printed) == sorted(j.id for j in jobs(database))
    assert len(printed) == len(NAMES) * len(QUEUED_STUDIES) * len(CORNERS)


def test_the_run_command_takes_seeds_and_a_time_limit(database, folder, capsys):
    examples.load(database, folder)
    assert examples.main(["run", "--seeds", "5", "--run-max-s", "900"]) == 0
    assert {(j.seeds, j.limits["run_max_s"]) for j in jobs(database)} == {(5, 900)}
    with pytest.raises(SystemExit):
        examples.main(["run", "--seeds", "0"])
