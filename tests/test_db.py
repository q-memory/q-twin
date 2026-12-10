"""The database: schema `engine` with its own migration history, and the tables of workflow data. Needs PostgreSQL."""
import pytest
import sqlalchemy
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from conftest import REPO
from sqlalchemy.exc import DBAPIError, IntegrityError, ProgrammingError

from engine.db import SCHEMA, metadata
from engine.tables import job, pack_version, project, run, usage_event, worker

TENANT = "0b6f3d0e-5a51-4f0c-9d0e-3c1b2a4d5e6f"
OTHER = "7c2e9a41-1d3b-4e8f-a6c5-9b0d2f4e6a81"
PROJECTS = {"project", "pack_version"}
JOBS = {"job", "run", "usage_event", "worker"}
FILES = {name: f"{name} text" for name in ("readme", "design", "pdk", "profile", "bench", "gates")}


def config():
    return Config(str(REPO / "alembic.ini"))


def tables(db, schema):
    return set(sqlalchemy.inspect(db).get_table_names(schema=schema))


def columns(db, table):
    return {column["name"] for column in sqlalchemy.inspect(db).get_columns(table, schema=SCHEMA)}


def test_migrating_creates_the_schema_with_its_own_history(empty_database):
    command.upgrade(config(), "head")
    assert SCHEMA in sqlalchemy.inspect(empty_database).get_schema_names()
    assert "alembic_version" in tables(empty_database, SCHEMA)
    assert "alembic_version" not in tables(empty_database, "public")


def test_migrating_twice_changes_nothing(empty_database):
    command.upgrade(config(), "head")
    before = tables(empty_database, SCHEMA)
    command.upgrade(config(), "head")
    with empty_database.connect() as connection:
        versions = connection.execute(sqlalchemy.text(f"SELECT version_num FROM {SCHEMA}.alembic_version")).all()
    assert len(versions) == 1
    assert tables(empty_database, SCHEMA) == before


def test_migrating_an_empty_schema_creates_every_table(empty_database):
    command.upgrade(config(), "head")
    assert tables(empty_database, SCHEMA) == PROJECTS | JOBS | {"alembic_version"}


def test_the_tables_in_code_are_the_tables_the_migrations_make(empty_database):
    command.upgrade(config(), "head")

    def ours(name, kind, parent_names):
        if kind == "schema":
            return name == SCHEMA
        return kind != "table" or name != "alembic_version"

    with empty_database.connect() as connection:
        context = MigrationContext.configure(connection, opts={"include_schemas": True, "include_name": ours})
        assert compare_metadata(context, metadata) == []


def test_each_migration_downgrades(empty_database):
    command.upgrade(config(), "head")
    assert "idempotency_key" in columns(empty_database, "pack_version")
    command.downgrade(config(), "0005")
    assert "idempotency_key" not in columns(empty_database, "pack_version")
    assert "attributes" in columns(empty_database, "run")
    command.downgrade(config(), "0004")
    assert "attributes" not in columns(empty_database, "run")
    assert "workspace_deleted" in columns(empty_database, "project")
    command.downgrade(config(), "0003")
    assert "workspace_deleted" not in columns(empty_database, "project")
    assert tables(empty_database, SCHEMA) == PROJECTS | JOBS | {"alembic_version"}
    command.downgrade(config(), "0002")
    assert tables(empty_database, SCHEMA) == PROJECTS | {"alembic_version"}
    command.downgrade(config(), "0001")
    assert tables(empty_database, SCHEMA) == {"alembic_version"}
    command.upgrade(config(), "head")
    assert tables(empty_database, SCHEMA) == PROJECTS | JOBS | {"alembic_version"}


# The rules the tables keep themselves.

def add_project(connection, project_id="p1", tenant=TENANT, key="key-1", **more):
    connection.execute(project.insert().values(id=project_id, tenant=tenant, name="chip", created_from="blank",
                                               idempotency_key=key, **more))


def add_version(connection, project_id="p1", n=1):
    connection.execute(pack_version.insert().values(project_id=project_id, n=n, files=FILES, form_state={"step": 2},
                                                    validate={"ok": True}, worst_label="target"))


def add_job(connection, job_id="j1", tenant=TENANT, key="run-1", **more):
    values = {"id": job_id, "tenant": tenant, "project": "p1", "pack_version": 1, "idempotency_key": key,
              "study": "S-2", "corner": "nominal", "seeds": 50, "limits": {"run_max_s": 600}}
    values.update(more)
    connection.execute(job.insert().values(**values))


def refused(database, write, error=IntegrityError, match=None):
    with pytest.raises(error, match=match), database.begin() as connection:
        write(connection)


def test_a_project_key_is_unique_within_a_tenant_among_projects_not_deleted(database):
    with database.begin() as connection:
        add_project(connection)
        add_project(connection, "p2", tenant=OTHER)
    refused(database, lambda connection: add_project(connection, "p3"))
    with database.begin() as connection:
        connection.execute(project.update().where(project.c.id == "p1").values(deleted=sqlalchemy.func.now()))
        add_project(connection, "p3")


def test_a_project_starts_without_a_version_and_with_its_times(database):
    with database.begin() as connection:
        add_project(connection)
        row = connection.execute(sqlalchemy.select(project)).one()
    assert row.current_version is None and row.deleted is None
    assert row.created.tzinfo is not None and row.updated == row.created


@pytest.mark.parametrize("bad", ["a/b", "..", ".", "", "a b", "é", "a" * 129, "a\n"])
def test_an_id_the_engine_issues_is_safe_as_one_path_segment(database, bad):
    refused(database, lambda connection: add_project(connection, bad), DBAPIError)


def test_an_id_may_use_letters_digits_dots_underscores_and_dashes(database):
    with database.begin() as connection:
        add_project(connection, "Ab9._-x")


def test_a_saved_version_never_changes(database):
    with database.begin() as connection:
        add_project(connection)
        add_version(connection)
    refused(database, lambda connection: add_version(connection))
    refused(database, lambda connection: connection.execute(
        pack_version.update().values(worst_label="measured")), ProgrammingError, "never changes")
    with database.connect() as connection:
        row = connection.execute(sqlalchemy.select(pack_version)).one()
    assert (row.files, row.form_state, row.validate, row.worst_label) == (FILES, {"step": 2}, {"ok": True}, "target")


def test_a_version_belongs_to_a_project(database):
    refused(database, lambda connection: add_version(connection, "nowhere"))


def test_a_job_key_is_unique_within_a_tenant(database):
    with database.begin() as connection:
        add_project(connection)
        add_version(connection)
        add_job(connection)
        add_job(connection, "j2", tenant=OTHER)
    refused(database, lambda connection: add_job(connection, "j3"))


def test_a_job_names_a_saved_version(database):
    with database.begin() as connection:
        add_project(connection)
    refused(database, lambda connection: add_job(connection))


def test_a_new_job_is_queued(database):
    with database.begin() as connection:
        add_project(connection)
        add_version(connection)
        add_job(connection)
        row = connection.execute(sqlalchemy.select(job)).one()
    assert (row.state, row.cancel_requested, row.options, row.started, row.run_id) == ("queued", False, {}, None, None)
    assert row.changed == row.created


@pytest.mark.parametrize("change", [{"state": "waiting"}, {"corner": "worst"}, {"seeds": 0},
                                    {"reason": "tired"}, {"id": "j/1"}])
def test_a_job_keeps_its_values_in_range(database, change):
    with database.begin() as connection:
        add_project(connection)
        add_version(connection)
    refused(database, lambda connection: add_job(connection, **change))


def test_a_state_change_writes_changed(database):
    with database.begin() as connection:
        add_project(connection)
        add_version(connection)
        add_job(connection)
    with database.begin() as connection:
        connection.execute(job.update().values(progress=0.5))
        first = connection.execute(sqlalchemy.select(job.c.created, job.c.changed)).one()
    with database.begin() as connection:
        connection.execute(job.update().values(state="running", started=sqlalchemy.func.now()))
        second = connection.execute(sqlalchemy.select(job.c.changed)).scalar_one()
    assert first.changed == first.created
    assert second > first.changed


def test_a_run_id_is_unique_within_a_tenant(database):
    def add_run(connection, tenant=TENANT):
        connection.execute(run.insert().values(run_id="2026-11-24T10-12_s2_chip_nominal", tenant=tenant,
                                               project="p1", job_id="j1", study="S-2", corner="nominal",
                                               pack_version=1, verdict="PASS", evidence_label="target", bytes=10))

    with database.begin() as connection:
        add_run(connection)
        add_run(connection, OTHER)
    refused(database, add_run)


def test_a_run_keeps_its_root_attributes_as_json(database):
    with database.begin() as connection:
        connection.execute(run.insert().values(run_id="r1", tenant=TENANT, project="p1", study="S-2", corner="all",
                                               pack_version=1))
        connection.execute(run.insert().values(run_id="r2", tenant=TENANT, project="p1", study="S-2", corner="all",
                                               pack_version=1, attributes={"seeds": "1000:50", "rung": "none"}))
        rows = {row.run_id: row.attributes for row in connection.execute(sqlalchemy.select(run))}
    assert rows == {"r1": {}, "r2": {"seeds": "1000:50", "rung": "none"}}


def test_runs_are_indexed_by_tenant_project_and_created(database):
    indexes = sqlalchemy.inspect(database).get_indexes("run", schema=SCHEMA)
    assert ["tenant", "project", "created"] in [index["column_names"] for index in indexes]


def test_usage_events_and_workers_are_written(database):
    with database.begin() as connection:
        connection.execute(usage_event.insert().values(tenant=TENANT, project="p1", job_id="j1", run_s=190))
        connection.execute(worker.insert().values(id="w1", state="idle"))
        event = connection.execute(sqlalchemy.select(usage_event)).one()
        idle = connection.execute(sqlalchemy.select(worker)).one()
    assert event.id >= 1 and event.created is not None
    assert idle.job_id is None and idle.heartbeat is not None and idle.since is not None
    refused(database, lambda connection: connection.execute(worker.insert().values(id="w2", state="asleep")))
