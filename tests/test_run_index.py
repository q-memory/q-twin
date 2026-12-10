"""The run ids and the run index (J-07): the worker names each run, a `done` job's run is indexed in the `run` table,
and the index can be rebuilt from the run folders. Needs PostgreSQL.
"""
from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa

from engine import run_index
from engine.storage import Storage, valid_id
from engine.tables import job, pack_version, project, run
from studies._run import write_h5

A = "0b6f3d0e-5a51-4f0c-9d0e-3c1b2a4d5e6f"
B = "7c2e9a41-1d3b-4e8f-a6c5-9b0d2f4e6a81"
NOW = datetime(2026, 12, 10, 9, 0, 41, tzinfo=UTC)
BASE = "2026-12-10T09-00_s2_chip_"
FINISHED = datetime(2026, 12, 10, 9, 7, tzinfo=UTC)
ROOT = {"pack_version": "chip v0.3", "pack_date": "2026-12-01", "adapter": "generic_specs",
        "pdk_version": "pack values only", "seeds": "1000:50", "git_commit": "c0ffee1", "evidence_label": "target",
        "rung": "none", "corner": "nominal", "created": "2026-12-10 09:06:58", "wall_time": "12.0 s",
        "source_id": "", "source_version": "", "source_commit": "", "calibration_method": "ideal",
        "calibration_requested": "ideal", "state": "done", "verdict": "AT RISK", "summary": "0.41 % mean error"}


@pytest.fixture
def storage(tmp_path):
    return Storage(tmp_path / "data")


@pytest.fixture
def db(database):
    for tenant, project_id, name in ((A, "pa", "chip"), (A, "pc", "chip"), (B, "pb", "chip")):
        with database.begin() as connection:
            connection.execute(project.insert().values(id=project_id, tenant=tenant, name=name,
                                                       created_from="blank", current_version=1))
            for n in (1, 2):
                connection.execute(pack_version.insert().values(project_id=project_id, n=n, files={},
                                                                validate={"ok": True}))
    return database


def add_job(db, job_id, tenant=A, project_id="pa", study="S-2", corner="nominal", state="done", run_id=None,
            version=2, **more):
    with db.begin() as connection:
        connection.execute(job.insert().values(
            id=job_id, tenant=tenant, project=project_id, pack_version=version, study=study, corner=corner, seeds=50,
            limits={"run_max_s": 600}, state=state, run_id=run_id, **more))
        return connection.execute(sa.select(job).where(job.c.id == job_id)).one()


def add_run_row(db, run_id, tenant=A, project_id="pa", corner="nominal"):
    with db.begin() as connection:
        connection.execute(run.insert().values(tenant=tenant, run_id=run_id, project=project_id, study="S-2",
                                               corner=corner, pack_version=1))


def write_run(storage, run_id, tenant=A, project_id="pa", study="s2", report=True, h5=True, **root):
    folder = storage.run_dir(tenant, project_id, study, run_id)
    folder.mkdir(parents=True)
    if h5:
        write_h5(folder / "results.h5", {**ROOT, **root}, [{"gate": "G1", "verdict": "AT RISK"}])
    if report:
        (folder / "report.md").write_text("# S-2\n", encoding="utf-8")
    (folder / "results.csv").write_text("seed,error\n1000,0.004\n", encoding="utf-8")
    return folder


def runs_of(db, tenant=A) -> dict:
    with db.connect() as connection:
        return {row.run_id: row for row in connection.execute(sa.select(run).where(run.c.tenant == tenant))}


def choose(db, storage, corner="nominal", tenant=A, project_id="pa", now=NOW, study="S-2", name="chip"):
    with db.begin() as connection:
        return run_index.choose_run_id(connection, storage, tenant=tenant, project=project_id, study=study,
                                       corner=corner, name=name, now=now)


# ---------- the run id ----------


def test_the_run_id_is_the_minute_the_study_project_name_and_corner(db, storage):
    run_id = choose(db, storage)
    assert run_id == BASE + "nominal"
    assert valid_id(run_id, "run_id") == run_id
    assert choose(db, storage, corner="all") == BASE + "all"
    assert choose(db, storage, study="S-10") == "2026-12-10T09-00_s10_chip_nominal"


def test_a_second_run_in_the_same_minute_gets_a_suffix(db, storage):
    add_run_row(db, BASE + "nominal")
    assert choose(db, storage) == BASE + "nominal-2"
    add_run_row(db, BASE + "nominal-2")
    assert choose(db, storage) == BASE + "nominal-3"
    assert choose(db, storage, corner="weak") == BASE + "weak"
    assert choose(db, storage, now=NOW + timedelta(minutes=1)) == "2026-12-10T09-01_s2_chip_nominal"


def test_a_run_id_held_by_a_running_job_or_a_folder_is_taken(db, storage):
    add_job(db, "j1", state="running", run_id=BASE + "nominal")
    assert choose(db, storage) == BASE + "nominal-2"
    storage.run_dir(A, "pa", "s2", BASE + "weak").mkdir(parents=True)     # a folder the index does not hold
    assert choose(db, storage, corner="weak") == BASE + "weak-2"


def test_the_run_id_is_unique_within_the_tenant_across_projects_with_one_name(db, storage):
    add_job(db, "j1", project_id="pc", state="running", run_id=BASE + "nominal")
    assert choose(db, storage, project_id="pa") == BASE + "nominal-2"


def test_another_tenant_s_runs_take_nothing(db, storage):
    add_run_row(db, BASE + "nominal", tenant=B, project_id="pb")
    add_job(db, "jb", tenant=B, project_id="pb", state="running", run_id=BASE + "best")
    assert choose(db, storage) == BASE + "nominal"
    assert choose(db, storage, corner="best") == BASE + "best"


def test_corner_all_is_one_run_id_of_its_own(db, storage):
    """J-10: a job of corner `all` writes one run, named `…_all`; it holds no corner's name."""
    add_run_row(db, BASE + "weak", corner="weak")
    assert choose(db, storage, corner="all") == BASE + "all"
    add_job(db, "j1", corner="all", state="running", run_id=BASE + "all")
    assert choose(db, storage, corner="best") == BASE + "best"
    assert choose(db, storage, corner="nominal") == BASE + "nominal"
    assert choose(db, storage, corner="all") == BASE + "all-2"
    storage.run_dir(A, "pa", "s2", BASE + "all-2").mkdir(parents=True)
    assert choose(db, storage, corner="all") == BASE + "all-3"


def test_a_project_name_with_an_underscore_is_matched_as_written(db, storage):
    add_run_row(db, BASE + "nominal")                 # `_` matches any one character in SQL LIKE
    assert choose(db, storage, name="c_ip") == "2026-12-10T09-00_s2_c_ip_nominal"
    add_run_row(db, "2026-12-10T09-00_s2_c_ip_nominal")
    assert choose(db, storage, name="c_ip") == "2026-12-10T09-00_s2_c_ip_nominal-2"


def test_the_folders_a_run_id_names(storage):
    assert run_index.run_names(BASE + "weak-2", "weak") == [BASE + "weak-2"]
    assert run_index.run_names(BASE + "all-2", "all") == [BASE + "all-2"]          # J-10: one run for `all`


def test_reserving_writes_the_run_id_on_the_running_job_only(db, storage, monkeypatch):
    monkeypatch.setattr(run_index, "run_clock", lambda connection: NOW)
    claimed = add_job(db, "j1", state="running", worker_id="w-1")
    with db.begin() as connection:
        assert run_index.reserve(connection, storage, claimed, "chip") == BASE + "nominal"
    with db.begin() as connection:
        assert connection.execute(sa.select(job.c.run_id).where(job.c.id == "j1")).scalar_one() == BASE + "nominal"
    ended = add_job(db, "j2", state="failed", worker_id="w-1", reason="worker_lost")
    with db.begin() as connection:
        assert run_index.reserve(connection, storage, ended, "chip") is None


def test_the_run_clock_is_the_database_s_in_utc(db):
    with db.connect() as connection:
        clock = run_index.run_clock(connection)
    assert clock.utcoffset() == timedelta(0)
    assert abs(clock - datetime.now(UTC)) < timedelta(minutes=5)


# ---------- indexing a done job's run ----------


def test_a_done_job_s_run_is_indexed_with_its_bytes_and_root_attributes(db, storage):
    claimed = add_job(db, "j1", state="running", run_id=BASE + "nominal")
    folder = write_run(storage, BASE + "nominal")
    (folder / "run.log").write_text("seed 1000 of 50\n", encoding="utf-8")
    total = sum(p.stat().st_size for p in folder.iterdir())
    with db.begin() as connection:
        assert run_index.index_run(storage, connection, claimed, [folder]) == BASE + "nominal"
    row = runs_of(db)[BASE + "nominal"]
    assert (row.project, row.job_id, row.study, row.corner, row.pack_version) == ("pa", "j1", "S-2", "nominal", 2)
    assert (row.verdict, row.evidence_label, row.calibration_method) == ("AT RISK", "target", "ideal")
    assert (row.source_id, row.source_version, row.source_commit) == (None, None, None)
    assert row.bytes == total > 0
    assert row.attributes["summary"] == "0.41 % mean error"
    assert row.attributes["run_id"] == BASE + "nominal" and row.attributes["project"] == "pa"
    assert row.attributes["seeds"] == "1000:50" and row.attributes["state"] == "done"
    assert row.created is not None


def test_corner_all_indexes_one_run_whose_corner_is_all(db, storage):
    """J-10: a job of corner `all` writes one run; it is indexed with corner `all` and the job names it."""
    claimed = add_job(db, "j1", corner="all", state="running", run_id=BASE + "all")
    [folder] = [write_run(storage, name, corner="all") for name in run_index.run_names(BASE + "all", "all")]
    with db.begin() as connection:
        assert run_index.index_run(storage, connection, claimed, [folder]) == BASE + "all"
    [row] = runs_of(db).values()
    assert (row.run_id, row.corner, row.job_id, row.attributes["corner"]) == (BASE + "all", "all", "j1", "all")


def test_indexing_twice_keeps_one_row(db, storage):
    claimed = add_job(db, "j1", state="running", run_id=BASE + "nominal")
    folder = write_run(storage, BASE + "nominal")
    for _ in range(2):
        with db.begin() as connection:
            run_index.index_run(storage, connection, claimed, [folder])
    assert list(runs_of(db)) == [BASE + "nominal"]


def test_odd_attributes_are_stored_safely(db, storage):
    claimed = add_job(db, "j1", state="running")
    folder = write_run(storage, BASE + "nominal", verdict="X" * 40, evidence_label="", wall_time=float("nan"))
    with db.begin() as connection:
        run_index.index_run(storage, connection, claimed, [folder])
    row = runs_of(db)[BASE + "nominal"]
    assert row.verdict == "X" * 16 and row.evidence_label is None
    assert row.attributes["verdict"] == "X" * 40 and row.attributes["wall_time"] is None


def test_json_for_postgresql_drops_what_it_refuses():
    assert run_index._json({"a\x00": ["x\x00y", float("inf"), 1, True, None, 2.5, b"z"]}) == {
        "a": ["xy", None, 1, True, None, 2.5, "b'z'"]}


# ---------- rebuilding the index from the files ----------


def test_the_index_is_rebuilt_from_the_finished_run_folders(db, storage):
    add_job(db, "j1", run_id=BASE + "nominal", finished=FINISHED)
    write_run(storage, BASE + "nominal")
    write_run(storage, BASE + "weak", corner="weak")                      # no job row is left for it
    write_run(storage, "2026-12-10T09-03_s3_chip_best", study="s3", corner="best", project_id="pc")
    write_run(storage, BASE + "best", report=False)                       # a study that never finished
    write_run(storage, BASE + "best-2", h5=False)
    write_run(storage, BASE + "all", state="running")
    storage.run_dir(A, "pa", "s2", "not-a-run-id").mkdir(parents=True)
    (storage.results_dir(A, "pa", "s2") / "2026-12-10T09-05_s2_chip_nominal").write_text("a file")
    (storage.results_dir(A, "pa") / "notes").mkdir()
    add_run_row(db, "2026-01-01T00-00_s2_chip_nominal")                   # a row whose folder is gone
    assert run_index.rebuild(db, storage, A) == sorted(
        [BASE + "nominal", BASE + "weak", "2026-12-10T09-03_s3_chip_best"])
    rows = runs_of(db)
    assert sorted(rows) == sorted([BASE + "nominal", BASE + "weak", "2026-12-10T09-03_s3_chip_best"])
    first = rows[BASE + "nominal"]
    assert (first.job_id, first.pack_version, first.created, first.study) == ("j1", 2, FINISHED, "S-2")
    assert first.bytes > 0 and first.attributes["summary"] == "0.41 % mean error"
    orphan = rows[BASE + "weak"]
    assert (orphan.job_id, orphan.pack_version, orphan.corner) == (None, 0, "weak")
    assert orphan.created == datetime(2026, 12, 10, 9, 6, 58, tzinfo=UTC)     # the study's own `created`
    assert rows["2026-12-10T09-03_s3_chip_best"].project == "pc"


def test_a_rebuilt_run_with_no_job_takes_the_version_and_time_its_header_gives(db, storage):
    write_run(storage, BASE + "nominal", pack_version=3, created="2026-12-10T10:06:58+01:00")
    write_run(storage, BASE + "weak", pack_version=0, created="not a time")
    run_index.rebuild(db, storage, A)
    rows = runs_of(db)
    assert (rows[BASE + "nominal"].pack_version, rows[BASE + "nominal"].created) == (3, FINISHED - timedelta(seconds=2))
    assert (rows[BASE + "weak"].pack_version, rows[BASE + "weak"].created) == (
        run_index.UNKNOWN_VERSION, datetime(2026, 12, 10, 9, 0, tzinfo=UTC))


def test_a_rebuild_finds_the_job_of_a_corner_all_run(db, storage):
    add_job(db, "j1", corner="all", run_id=BASE + "all", finished=FINISHED)
    write_run(storage, BASE + "all", corner="all")
    assert run_index.rebuild(db, storage, A) == [BASE + "all"]
    [row] = runs_of(db).values()
    assert (row.job_id, row.corner, row.created) == ("j1", "all", FINISHED)


def test_a_rebuild_skips_the_folder_of_a_job_still_running(db, storage):
    add_job(db, "j1", state="running", run_id=BASE + "nominal")
    write_run(storage, BASE + "nominal")
    assert run_index.rebuild(db, storage, A) == []


def test_a_rebuild_leaves_another_tenant_and_deleted_projects_alone(db, storage):
    add_run_row(db, BASE + "nominal", tenant=B, project_id="pb")
    write_run(storage, BASE + "weak", tenant=B, project_id="pb")
    write_run(storage, BASE + "best", project_id="pc")
    with db.begin() as connection:
        connection.execute(project.update().where(project.c.id == "pc").values(deleted=sa.func.now()))
    assert run_index.rebuild(db, storage, A) == []
    assert list(runs_of(db, B)) == [BASE + "nominal"]


def test_a_rebuild_twice_gives_the_same_index(db, storage):
    write_run(storage, BASE + "nominal")
    run_index.rebuild(db, storage, A)
    before = {k: (v.bytes, v.attributes) for k, v in runs_of(db).items()}
    run_index.rebuild(db, storage, A)
    assert {k: (v.bytes, v.attributes) for k, v in runs_of(db).items()} == before


def test_a_rebuild_skips_a_results_file_it_cannot_read(db, storage):
    folder = write_run(storage, BASE + "nominal")
    (folder / "results.h5").write_bytes(b"not hdf5")
    assert run_index.rebuild(db, storage, A) == []
