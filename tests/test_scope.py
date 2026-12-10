"""The tenant scope of every query on workflow data: an id of another tenant is not found."""
import pytest
import sqlalchemy
from sqlalchemy.dialects import postgresql

from engine.errors import EngineError
from engine.scope import get_one, scoped
from engine.tables import job, pack_version, project, run

TENANT = "0b6f3d0e-5a51-4f0c-9d0e-3c1b2a4d5e6f"
OTHER = "7c2e9a41-1d3b-4e8f-a6c5-9b0d2f4e6a81"
FILES = {name: "" for name in ("readme", "design", "pdk", "profile", "bench", "gates")}


def sql(statement) -> str:
    return str(statement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))


def test_a_select_gets_the_tenant_and_leaves_out_deleted_projects():
    text = sql(scoped(sqlalchemy.select(project), TENANT))
    assert f"engine.project.tenant = '{TENANT}'" in text
    assert "engine.project.deleted IS NULL" in text


def test_deleted_projects_can_be_asked_for():
    assert "deleted" not in sql(scoped(sqlalchemy.select(project.c.id), TENANT, deleted=True)).split("WHERE")[1]


def test_a_table_without_a_tenant_is_scoped_through_its_project():
    statement = sqlalchemy.select(pack_version).select_from(project.join(pack_version))
    assert f"engine.project.tenant = '{TENANT}'" in sql(scoped(statement, TENANT))


def test_a_query_that_reads_no_tenant_is_refused():
    with pytest.raises(ValueError, match="tenant"):
        scoped(sqlalchemy.select(pack_version), TENANT)


def test_a_tenant_only_on_the_optional_side_of_an_outer_join_is_refused():
    statement = sqlalchemy.select(pack_version).select_from(pack_version.outerjoin(project))
    with pytest.raises(ValueError, match="tenant"):
        scoped(statement, TENANT)


def test_an_alias_is_scoped_by_its_own_name():
    other = project.alias("other")
    text = sql(scoped(sqlalchemy.select(other.c.id), TENANT))
    assert f"other.tenant = '{TENANT}'" in text
    assert text.count("engine.project") == 1  # no second, unscoped FROM


def test_an_update_and_a_delete_get_the_tenant():
    assert f"tenant = '{TENANT}'" in sql(scoped(job.update().values(cancel_requested=True), TENANT))
    assert f"tenant = '{TENANT}'" in sql(scoped(job.delete(), TENANT))


def test_the_tenant_is_checked_before_it_is_used():
    with pytest.raises(EngineError) as caught:
        scoped(sqlalchemy.select(project), "' OR 1=1 --")
    assert caught.value.status == 400


# With rows in PostgreSQL.

@pytest.fixture
def two_tenants(database):
    with database.begin() as connection:
        for tenant, project_id in ((TENANT, "mine"), (OTHER, "theirs")):
            connection.execute(project.insert().values(id=project_id, tenant=tenant, name="chip",
                                                       created_from="blank"))
            connection.execute(pack_version.insert().values(project_id=project_id, n=1, files=FILES,
                                                            validate={"ok": True}))
    return database


def one_project(connection, project_id, tenant):
    return get_one(connection, sqlalchemy.select(project).where(project.c.id == project_id), tenant)


def test_a_project_is_found_under_its_own_tenant(two_tenants):
    with two_tenants.connect() as connection:
        assert one_project(connection, "mine", TENANT).tenant == TENANT


def test_a_project_of_another_tenant_is_not_found(two_tenants):
    with two_tenants.connect() as connection, pytest.raises(EngineError) as caught:
        one_project(connection, "theirs", TENANT)
    assert (caught.value.status, caught.value.code) == (404, "not_found")


def test_a_version_of_another_tenants_project_is_not_found(two_tenants):
    statement = (sqlalchemy.select(pack_version).select_from(project.join(pack_version))
                 .where(pack_version.c.project_id == "theirs", pack_version.c.n == 1))
    with two_tenants.connect() as connection:
        assert get_one(connection, statement, OTHER).n == 1
        with pytest.raises(EngineError) as caught:
            get_one(connection, statement, TENANT)
    assert caught.value.status == 404


def test_a_deleted_project_is_not_found(two_tenants):
    with two_tenants.begin() as connection:
        connection.execute(scoped(project.update().values(deleted=sqlalchemy.func.now()), TENANT))
    with two_tenants.connect() as connection, pytest.raises(EngineError):
        one_project(connection, "mine", TENANT)


def test_a_list_holds_only_the_tenants_rows(two_tenants):
    with two_tenants.connect() as connection:
        ids = connection.execute(scoped(sqlalchemy.select(project.c.id), TENANT)).scalars().all()
    assert ids == ["mine"]


def test_an_outer_join_keeps_rows_with_no_match_and_drops_other_tenants_matches(two_tenants):
    with two_tenants.begin() as connection:
        for tenant, project_id in ((TENANT, "mine"), (OTHER, "mine")):
            connection.execute(run.insert().values(tenant=tenant, run_id=f"r-{tenant[:4]}", project=project_id,
                                                   study="S-1", corner="nominal", pack_version=1))
        connection.execute(project.insert().values(id="empty", tenant=TENANT, name="chip", created_from="blank"))
    statement = (sqlalchemy.select(project.c.id, run.c.run_id)
                 .select_from(project.outerjoin(run, run.c.project == project.c.id)).order_by(project.c.id))
    with two_tenants.connect() as connection:
        rows = connection.execute(scoped(statement, TENANT)).all()
    assert [tuple(row) for row in rows] == [("empty", None), ("mine", f"r-{TENANT[:4]}")]


def test_a_write_reaches_only_the_tenants_rows(two_tenants):
    with two_tenants.begin() as connection:
        renamed = connection.execute(scoped(project.update().where(project.c.id == "theirs").values(name="x"),
                                            TENANT))
    assert renamed.rowcount == 0
