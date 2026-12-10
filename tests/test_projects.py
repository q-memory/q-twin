"""The project calls (BACKEND.md §3.3): create, list, read one, rename. Needs PostgreSQL.

Every answer is checked against the contract. Another tenant's project answers 404 with the same body as an id
that never existed, and the tenant `_examples` is read-only.
"""
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import contract_tools
import pytest
import sqlalchemy
from conftest import dev_settings
from fastapi.testclient import TestClient

from engine.app import create_app
from engine.tables import pack_version, project, run

A = "0b6f3d0e-5a51-4f0c-9d0e-3c1b2a4d5e6f"
B = "7c2e9a41-1d3b-4e8f-a6c5-9b0d2f4e6a81"
EXAMPLES = "_examples"
FILES = {name: "" for name in ("readme", "design", "pdk", "profile", "bench", "gates")}
ONE, LIST = "/v1/projects/{project}", "/v1/projects"
NEVER = "p_never-existed"


@pytest.fixture
def client(database, database_url, auth):
    app = create_app(dev_settings(QTWIN_ENGINE_DATABASE_URL=database_url))
    return TestClient(app, headers=auth)


def create(client, tenant=A, key="k-1", name="mesh", source="blank", **more):
    answer = client.post(LIST, json={"tenant": tenant, "idempotency_key": key, "name": name, "from": source, **more})
    contract_tools.check("POST", LIST, answer)
    return answer


def get(client, project_id, tenant=A):
    answer = client.get(f"/v1/projects/{project_id}", params={"tenant": tenant})
    contract_tools.check("GET", ONE, answer)
    return answer


def rename(client, project_id, name, tenant=A):
    answer = client.patch(f"/v1/projects/{project_id}", json={"tenant": tenant, "name": name})
    contract_tools.check("PATCH", ONE, answer)
    return answer


def listed(client, tenant=A):
    answer = client.get(LIST, params={"tenant": tenant})
    contract_tools.check("GET", LIST, answer)
    assert answer.status_code == 200
    return answer.json()


def rows(database, statement):
    with database.connect() as connection:
        return connection.execute(statement).all()


# Create.

def test_a_blank_project_is_created_with_no_version(client):
    answer = create(client)
    assert answer.status_code == 201
    made = answer.json()
    assert made == {"project_id": made["project_id"], "name": "mesh", "created_from": "blank",
                    "current_version": None, "updated": made["updated"], "worst_label": None, "last_run": None,
                    "versions": []}


def test_a_project_id_is_one_safe_path_segment_and_never_an_examples_name(client):
    project_id = create(client).json()["project_id"]
    assert re.fullmatch(r"[A-Za-z0-9._-]{1,128}", project_id)
    # An example's project id is its name, which is `[a-z0-9-]+` (the contract's `from: example:<name>`).
    assert not re.fullmatch(r"[a-z0-9-]+", project_id)


def test_times_are_utc_with_a_zone(client):
    updated = create(client).json()["updated"]
    assert updated.endswith("+00:00")
    assert abs(datetime.fromisoformat(updated) - datetime.now(UTC)) < timedelta(minutes=5)


def test_a_repeated_key_returns_the_first_answer_and_creates_nothing(client):
    first = create(client, key="same", name="one").json()
    again = create(client, key="same", name="other", source="example:demo-mesh-6")
    assert again.status_code == 201 and again.json() == first
    assert len(listed(client)) == 1


def test_the_same_key_under_another_tenant_is_another_request(client):
    first = create(client, key="same").json()
    theirs = create(client, tenant=B, key="same").json()
    assert theirs["project_id"] != first["project_id"]
    assert [p["project_id"] for p in listed(client)] == [first["project_id"]]
    assert [p["project_id"] for p in listed(client, B)] == [theirs["project_id"]]


def test_the_same_key_sent_at_once_creates_one_project(client):
    with ThreadPoolExecutor(8) as pool:
        answers = list(pool.map(lambda _: create(client, key="raced"), range(8)))
    assert {a.status_code for a in answers} == {201}
    assert len({a.json()["project_id"] for a in answers}) == 1
    assert len(listed(client)) == 1


def test_a_deleted_project_frees_its_key(client, database):
    first = create(client, key="k-same").json()["project_id"]
    with database.begin() as connection:  # what DELETE /v1/tenants/{t}/projects/{p} (U-03) will do
        connection.execute(project.update().where(project.c.id == first).values(deleted=sqlalchemy.func.now()))
    again = create(client, key="k-same")
    assert again.status_code == 201 and again.json()["project_id"] != first


def test_from_an_import_is_not_available_yet(client, database):
    """From an example is built (X-04, tests/test_examples_api.py); an import waits for K-09."""
    answer = create(client, source="import")
    assert answer.status_code == 400
    error = answer.json()["error"]
    assert error["code"] == "bad_request" and "not available yet" in error["message"]
    assert rows(database, sqlalchemy.select(project)) == []


@pytest.mark.parametrize("source", ["nowhere", "", "example:", "example:Demo", "blank "])
def test_any_other_from_answers_400(client, database, source):
    answer = create(client, source=source)
    assert answer.status_code == 400
    assert answer.json()["error"]["message"] == "from must be blank, import or example:<name>"
    assert rows(database, sqlalchemy.select(project)) == []


def test_a_blank_project_takes_no_files(client, database):
    answer = create(client, files=FILES)
    assert answer.status_code == 400 and "files" in answer.json()["error"]["message"]
    assert rows(database, sqlalchemy.select(project)) == []


@pytest.mark.parametrize("name", ["Mesh", "mesh 6", "", "-mesh", "mesh_6", "a" * 65, "méš"])
def test_a_name_that_is_not_a_slug_answers_400(client, database, name):
    answer = create(client, name=name)
    assert answer.status_code == 400
    assert answer.json()["error"]["details"][0]["path"] == "name"
    assert rows(database, sqlalchemy.select(project)) == []


@pytest.mark.parametrize("name", ["a", "6", "mesh-6", "a" * 64])
def test_a_slug_is_a_name(client, name):
    assert create(client, name=name).json()["name"] == name


def test_a_name_need_not_be_unique(client):
    create(client, key="k-1", name="mesh")
    create(client, key="k-2", name="mesh")
    assert [p["name"] for p in listed(client)] == ["mesh", "mesh"]


@pytest.mark.parametrize("key", ["", "k" * 129])
def test_an_empty_or_overlong_key_answers_400(client, key):
    assert create(client, key=key).status_code == 400


@pytest.mark.parametrize("missing", ["tenant", "idempotency_key", "name", "from"])
def test_a_missing_field_answers_400(client, missing):
    body = {"tenant": A, "idempotency_key": "k", "name": "mesh", "from": "blank"}
    del body[missing]
    answer = client.post(LIST, json=body)
    contract_tools.check("POST", LIST, answer)
    assert answer.status_code == 400


def test_a_tenant_that_is_not_one_answers_400(client):
    answer = create(client, tenant="someone")
    assert answer.status_code == 400 and "tenant" in answer.json()["error"]["message"]


# List and read.

def test_the_list_is_newest_first_by_updated(client):
    first = create(client, key="k-1", name="first").json()["project_id"]
    second = create(client, key="k-2", name="second").json()["project_id"]
    assert [p["project_id"] for p in listed(client)] == [second, first]
    rename(client, first, "renamed")
    assert [p["project_id"] for p in listed(client)] == [first, second]


def test_a_list_item_is_the_project_without_its_versions(client):
    made = create(client).json()
    (item,) = listed(client)
    assert item == {k: v for k, v in made.items() if k != "versions"}


def test_a_project_is_read_as_the_list_item_plus_its_versions(client):
    made = create(client).json()
    answer = get(client, made["project_id"])
    assert answer.status_code == 200 and answer.json() == made


def save_versions(database, project_id, labels):
    """Versions as K-07 will save them: the rows, then current_version and updated on the project."""
    with database.begin() as connection:
        for n, label in enumerate(labels, start=1):
            connection.execute(pack_version.insert().values(project_id=project_id, n=n, files=FILES,
                                                            validate={"ok": True}, worst_label=label))
        connection.execute(project.update().where(project.c.id == project_id)
                           .values(current_version=len(labels), updated=sqlalchemy.func.now()))


def test_versions_are_listed_oldest_first_and_the_current_ones_label_is_shown(client, database):
    project_id = create(client).json()["project_id"]
    save_versions(database, project_id, ["inference", "target"])
    shown = get(client, project_id).json()
    assert shown["current_version"] == 2 and shown["worst_label"] == "target"
    assert [v["n"] for v in shown["versions"]] == [1, 2]
    assert all(v["created"].endswith("+00:00") for v in shown["versions"])
    assert listed(client)[0]["worst_label"] == "target"


def add_run(database, tenant, project_id, run_id, created):
    with database.begin() as connection:
        connection.execute(run.insert().values(tenant=tenant, run_id=run_id, project=project_id, study="S-1",
                                               corner="nominal", pack_version=1, created=created))


def test_last_run_is_the_newest_run_of_the_project(client, database):
    mine = create(client, key="k-1").json()["project_id"]
    other = create(client, key="k-2").json()["project_id"]
    t0 = datetime(2026, 12, 10, 9, 0, tzinfo=UTC)
    add_run(database, A, mine, "run-old", t0)
    add_run(database, A, mine, "run-new", t0 + timedelta(minutes=5))
    add_run(database, A, other, "run-of-other-project", t0 + timedelta(minutes=9))
    # A run of another tenant that names the same project id is not this project's.
    add_run(database, B, mine, "run-of-another-tenant", t0 + timedelta(minutes=10))
    assert get(client, mine).json()["last_run"] == "run-new"
    assert {p["project_id"]: p["last_run"] for p in listed(client)} == {mine: "run-new",
                                                                         other: "run-of-other-project"}


def test_a_deleted_project_is_not_found_and_not_listed(client, database):
    project_id = create(client).json()["project_id"]
    with database.begin() as connection:
        connection.execute(project.update().values(deleted=sqlalchemy.func.now()))
    assert get(client, project_id).status_code == 404
    assert rename(client, project_id, "x").status_code == 404
    assert listed(client) == []


# Rename.

def test_a_rename_changes_the_name_and_updated(client):
    made = create(client).json()
    renamed = rename(client, made["project_id"], "renamed")
    assert renamed.status_code == 200
    shown = renamed.json()
    assert shown["name"] == "renamed"
    assert datetime.fromisoformat(shown["updated"]) > datetime.fromisoformat(made["updated"])
    assert shown == {**made, "name": "renamed", "updated": shown["updated"]}
    assert listed(client)[0]["name"] == "renamed"


@pytest.mark.parametrize("name", ["Renamed", "", "a b"])
def test_a_rename_to_a_name_that_is_not_a_slug_answers_400(client, name):
    project_id = create(client).json()["project_id"]
    answer = rename(client, project_id, name)
    assert answer.status_code == 400 and answer.json()["error"]["details"][0]["path"] == "name"
    assert get(client, project_id).json()["name"] == "mesh"


def test_a_rename_with_a_tenant_that_is_not_one_answers_400(client):
    project_id = create(client).json()["project_id"]
    answer = client.patch(f"/v1/projects/{project_id}", json={"tenant": "someone"})
    assert answer.status_code == 400 and "tenant" in answer.json()["error"]["message"]


# One workspace, one tenant.

def test_another_tenants_project_answers_404_like_one_that_never_existed(client):
    project_id = create(client).json()["project_id"]
    for call in (lambda pid: get(client, pid, tenant=B), lambda pid: rename(client, pid, "stolen", tenant=B)):
        theirs, never = call(project_id), call(NEVER)
        assert theirs.status_code == never.status_code == 404
        assert theirs.json() == never.json() == {"error": {"code": "not_found", "message": "Not found"}}
        assert theirs.headers.get("content-length") == never.headers.get("content-length")
    assert listed(client, B) == []
    assert get(client, project_id).json()["name"] == "mesh"  # the rename under B changed nothing


def test_the_examples_projects_are_not_another_tenants_to_read(client, database):
    with database.begin() as connection:
        connection.execute(project.insert().values(id="demo-mesh-6", tenant=EXAMPLES, name="demo-mesh-6",
                                                   created_from="example:demo-mesh-6"))
    assert get(client, "demo-mesh-6").status_code == 404
    assert listed(client) == []


# The tenant _examples is read-only (X-03).

def test_the_examples_projects_are_read_as_any_tenants(client, database):
    with database.begin() as connection:
        connection.execute(project.insert().values(id="demo-mesh-6", tenant=EXAMPLES, name="demo-mesh-6",
                                                   created_from="example:demo-mesh-6"))
    shown = get(client, "demo-mesh-6", tenant=EXAMPLES).json()
    assert shown["project_id"] == "demo-mesh-6" and shown["created_from"] == "example:demo-mesh-6"
    assert [p["project_id"] for p in listed(client, EXAMPLES)] == ["demo-mesh-6"]


def test_no_project_can_be_created_under_examples(client, database):
    answer = create(client, tenant=EXAMPLES)
    assert answer.status_code == 400 and "read-only" in answer.json()["error"]["message"]
    assert rows(database, sqlalchemy.select(project)) == []


def test_an_example_cannot_be_renamed(client, database):
    with database.begin() as connection:
        connection.execute(project.insert().values(id="demo-mesh-6", tenant=EXAMPLES, name="demo-mesh-6",
                                                   created_from="example:demo-mesh-6"))
    answer = rename(client, "demo-mesh-6", "renamed", tenant=EXAMPLES)
    assert answer.status_code == 400 and "read-only" in answer.json()["error"]["message"]
    # The same answer for an id that is not there: a write on _examples tells nothing about what it holds.
    assert rename(client, NEVER, "renamed", tenant=EXAMPLES).json() == answer.json()
    assert get(client, "demo-mesh-6", tenant=EXAMPLES).json()["name"] == "demo-mesh-6"
