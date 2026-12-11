"""The version calls (K-07, BACKEND.md §3.3): read one saved version; validate and, when ok, save version n+1.

Needs PostgreSQL. A saved version never changes; a save that is not `ok` is not saved and does not use up its key;
two saves at once get n and n+1; another tenant's project answers 404 and reveals nothing; `_examples` is read-only.
The cases follow the reference fake's `test_saved_versions_never_change`, `test_save_version_idempotent` and
`test_invalid_save_is_not_remembered`.
"""
import json
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import contract_tools
import pytest
import sqlalchemy
from conftest import dev_settings
from fastapi.testclient import TestClient

from engine.app import create_app
from engine.tables import pack_version, project
from qmemory_sim.packs import TEXT_FILES

A = "0b6f3d0e-5a51-4f0c-9d0e-3c1b2a4d5e6f"
B = "7c2e9a41-1d3b-4e8f-a6c5-9b0d2f4e6a81"
EXAMPLES = "_examples"
NEVER = "p_never-existed"
PACKS = Path(__file__).resolve().parent / "packs"
SAVE, ONE = "/v1/projects/{project}/versions", "/v1/projects/{project}/versions/{n}"
NOT_FOUND = {"error": {"code": "not_found", "message": "Not found"}}


def texts(name: str = "demo-mesh-6") -> dict[str, str]:
    files = {key: (PACKS / name / file).read_text(encoding="utf-8") for key, file in TEXT_FILES.items()}
    if name == "demo-mesh-6":   # ideal calibration is installed: no warning
        files["design"] = re.sub(r"(?m)^calibration:.*$", "calibration: {method: ideal}", files["design"])
    return files


def with_readme(line: str) -> dict[str, str]:
    files = texts()
    return {**files, "readme": files["readme"] + f"\n{line}\n"}


BAD = {**texts(), "gates": (PACKS / "broken-7-no-threshold" / "gates.yaml").read_text(encoding="utf-8")}


@pytest.fixture
def client(database, database_url, auth):
    app = create_app(dev_settings(QTWIN_ENGINE_DATABASE_URL=database_url))
    return TestClient(app, headers=auth)


def new_project(client, tenant=A, key="k-p") -> str:
    answer = client.post("/v1/projects", json={"tenant": tenant, "idempotency_key": key, "name": "mesh",
                                               "from": "blank"})
    assert answer.status_code == 201, answer.text
    return answer.json()["project_id"]


def save(client, project_id, key, files=None, tenant=A, **more):
    body = {"tenant": tenant, "idempotency_key": key, "files": texts() if files is None else files, **more}
    answer = client.post(f"/v1/projects/{project_id}/versions", json=body)
    contract_tools.check("POST", SAVE, answer)
    return answer


def version(client, project_id, n, tenant=A):
    answer = client.get(f"/v1/projects/{project_id}/versions/{n}", params={"tenant": tenant})
    contract_tools.check("GET", ONE, answer)
    return answer


def the_project(client, project_id, tenant=A) -> dict:
    answer = client.get(f"/v1/projects/{project_id}", params={"tenant": tenant})
    assert answer.status_code == 200
    return answer.json()


def stored(database, project_id):
    with database.connect() as connection:
        return connection.execute(sqlalchemy.select(pack_version).where(pack_version.c.project_id == project_id)
                                  .order_by(pack_version.c.n)).all()


def validated(client, files) -> dict:
    return client.post("/v1/packs/validate", json={"files": files}).json()


# Save.

def test_an_ok_pack_is_saved_as_version_1(client, database):
    p = new_project(client)
    answer = save(client, p, "k-v1")
    assert answer.status_code == 201
    assert answer.json() == {"n": 1, "validate": validated(client, texts())}
    got = version(client, p, 1)
    assert got.status_code == 200
    body = got.json()
    assert set(body) == {"n", "files", "form_state", "validate", "created"}
    assert (body["n"], body["files"], body["form_state"]) == (1, texts(), None)
    assert body["validate"] == answer.json()["validate"]


def test_a_save_sets_the_current_version_updated_and_worst_label(client, database):
    p = new_project(client)
    before = the_project(client, p)
    save(client, p, "k-v1")
    after = the_project(client, p)
    assert after["current_version"] == 1
    assert after["worst_label"] == validated(client, texts())["worst_label"] != "none"
    assert after["versions"] == [{"n": 1, "created": after["updated"]}]
    assert after["updated"] > before["updated"]
    [row] = stored(database, p)
    assert row.worst_label == after["worst_label"]


def test_the_whole_validate_answer_is_stored_with_the_studies(client, database):
    p = new_project(client)
    save(client, p, "k-v1", texts("tiny-mesh-4"))
    [row] = stored(database, p)
    served = validated(client, texts("tiny-mesh-4"))
    # stored without the time estimates, which are worked out when an answer is served (BUG-B01)
    served["studies"] = {sid: {k: v for k, v in e.items() if k != "estimate"} for sid, e in served["studies"].items()}
    assert row.validate == served
    assert row.validate["studies"]["S-1"]["ready"] is False and row.validate["studies"]["S-1"]["missing"]


def test_saved_versions_never_change(client, database):
    p = new_project(client)
    save(client, p, "k-v1")
    v1 = version(client, p, 1).json()
    changed = with_readme("A second version.")
    assert save(client, p, "k-v2", changed).json()["n"] == 2
    assert version(client, p, 1).json() == v1
    assert version(client, p, 1).json()["files"] == texts()
    assert version(client, p, 2).json()["files"] == changed
    project_now = the_project(client, p)
    assert [v["n"] for v in project_now["versions"]] == [1, 2] and project_now["current_version"] == 2
    assert version(client, p, 3).status_code == 404


def test_the_database_refuses_to_change_a_saved_version(client, database):
    p = new_project(client)
    save(client, p, "k-v1")
    with pytest.raises(sqlalchemy.exc.DBAPIError), database.begin() as connection:
        connection.execute(pack_version.update().values(files={}))


def test_save_version_idempotent(client, database):
    p = new_project(client)
    save(client, p, "k-v1")
    first = save(client, p, "k-v", with_readme("v2"))
    again = save(client, p, "k-v", with_readme("something else"))
    assert first.status_code == again.status_code == 201
    assert again.json() == first.json() == {"n": 2, "validate": first.json()["validate"]}
    assert len(stored(database, p)) == 2
    assert version(client, p, 2).json()["files"] == with_readme("v2")


def test_a_key_is_unique_within_the_tenant(client, database):
    p, q = new_project(client, key="k-p"), new_project(client, key="k-q")
    first = save(client, p, "k-same")
    assert save(client, q, "k-same").json() == first.json()          # the first answer; nothing is saved in q
    assert stored(database, q) == []
    # the same key under another tenant is another request
    other = new_project(client, tenant=B)
    assert save(client, other, "k-same", tenant=B).status_code == 201
    assert len(stored(database, other)) == 1


def test_invalid_save_is_not_remembered(client, database):
    p = new_project(client)
    save(client, p, "k-v1")
    bad = save(client, p, "k-v", BAD)
    assert bad.status_code == 200
    assert bad.json() == {"saved": False, "validate": validated(client, BAD)}
    assert bad.json()["validate"]["ok"] is False and bad.json()["validate"]["errors"]
    assert len(stored(database, p)) == 1 and the_project(client, p)["current_version"] == 1
    fixed = save(client, p, "k-v", with_readme("fixed"))
    assert fixed.status_code == 201 and fixed.json()["n"] == 2 and fixed.json()["validate"]["ok"] is True


def test_a_pack_with_warnings_is_saved(client, database):
    p = new_project(client)
    answer = save(client, p, "k-v1", texts() | {"design": (PACKS / "demo-mesh-6" / "design.yaml").read_text()})
    assert answer.status_code == 201 and answer.json()["validate"]["warnings"]


# form_state.

def test_form_state_is_kept_and_a_missing_one_is_sql_null(client, database):
    p = new_project(client)
    form = {"step": 3, "fields": {"modes": 6, "notes": ["a", "b"]}}
    save(client, p, "k-v1", form_state=form)
    save(client, p, "k-v2", with_readme("v2"))
    save(client, p, "k-v3", with_readme("v3"), form_state=None)
    assert version(client, p, 1).json()["form_state"] == form
    assert version(client, p, 2).json()["form_state"] is None
    with database.connect() as connection:
        nulls = connection.execute(sqlalchemy.select(pack_version.c.n).where(
            pack_version.c.project_id == p, pack_version.c.form_state.is_(None)).order_by(pack_version.c.n)).scalars()
        assert list(nulls) == [2, 3]                                   # SQL NULL, not the JSON value null


def test_a_form_state_over_256_kb_is_400_and_saves_nothing(client, database):
    p = new_project(client)
    form = {"text": "x" * (256 * 1024)}
    assert len(json.dumps(form).encode()) > 256 * 1024
    answer = save(client, p, "k-v1", form_state=form)
    assert answer.status_code == 400
    assert [(d["file"], d["path"]) for d in answer.json()["error"]["details"]] == [("request", "form_state")]
    assert stored(database, p) == []
    assert save(client, p, "k-v1", form_state={"text": "small"}).status_code == 201   # the key was not used up


@pytest.mark.parametrize("form", [[1, 2], "text", 5])
def test_a_form_state_that_is_not_an_object_is_400(client, database, form):
    p = new_project(client)
    assert save(client, p, "k-v1", form_state=form).status_code == 400
    assert stored(database, p) == []


# Files refused before validation.

def test_a_wrong_file_set_is_400_naming_the_file(client, database):
    p = new_project(client)
    files = texts()
    del files["gates"]
    answer = save(client, p, "k-v1", files)
    assert answer.status_code == 400
    assert [d["file"] for d in answer.json()["error"]["details"]] == ["gates.yaml"]
    over = save(client, p, "k-v1", {**texts(), "bench": "x" * (256 * 1024 + 1)})
    assert over.status_code == 400 and [d["file"] for d in over.json()["error"]["details"]] == ["bench.yaml"]
    assert stored(database, p) == []


@pytest.mark.parametrize("key", ["", "k" * 129])
def test_the_key_is_1_to_128_characters(client, database, key):
    p = new_project(client)
    assert save(client, p, key).status_code == 400


# Two at once.

def test_saves_at_once_get_n_and_n_plus_1(client, database):
    p = new_project(client)
    with ThreadPoolExecutor(8) as pool:
        answers = list(pool.map(lambda i: save(client, p, f"k-{i}", with_readme(f"v{i}")), range(8)))
    assert {a.status_code for a in answers} == {201}
    assert sorted(a.json()["n"] for a in answers) == list(range(1, 9))
    assert the_project(client, p)["current_version"] == 8
    assert [row.n for row in stored(database, p)] == list(range(1, 9))


def test_the_same_key_sent_at_once_saves_once(client, database):
    p = new_project(client)
    with ThreadPoolExecutor(8) as pool:
        answers = list(pool.map(lambda _: save(client, p, "k-raced"), range(8)))
    assert {a.status_code for a in answers} == {201}
    assert {a.json()["n"] for a in answers} == {1}
    assert len(stored(database, p)) == 1


# Tenancy.

def test_examples_are_read_only(client, database):
    for project_id in (NEVER, "demo-mesh-6"):
        answer = save(client, project_id, "k-v1", tenant=EXAMPLES)
        assert answer.status_code == 400
        assert answer.json()["error"] == {"code": "bad_request", "message": "The example projects are read-only"}


def test_another_tenants_project_answers_404_and_reveals_nothing(client, database):
    p = new_project(client)
    save(client, p, "k-v1")
    calls = (lambda pid: version(client, pid, 1, tenant=B),
             lambda pid: save(client, pid, "k-v1", tenant=B),            # A's key under B
             lambda pid: save(client, pid, "k-v9", BAD, tenant=B))
    for call in calls:
        theirs, never = call(p), call(NEVER)
        assert theirs.status_code == never.status_code == 404
        assert theirs.json() == never.json() == NOT_FOUND
        assert theirs.headers.get("content-length") == never.headers.get("content-length")
    assert len(stored(database, p)) == 1 and the_project(client, p)["current_version"] == 1


def test_a_deleted_project_has_no_versions_to_read_or_save(client, database):
    p = new_project(client)
    save(client, p, "k-v1")
    with database.begin() as connection:
        connection.execute(project.update().values(deleted=sqlalchemy.func.now()))
    assert version(client, p, 1).status_code == 404
    assert save(client, p, "k-v2", with_readme("v2")).status_code == 404


def test_the_examples_versions_can_be_read(client, database):
    with database.begin() as connection:
        connection.execute(project.insert().values(id="demo-mesh-6", tenant=EXAMPLES, name="demo-mesh-6",
                                                   created_from="example:demo-mesh-6", current_version=1))
        connection.execute(pack_version.insert().values(project_id="demo-mesh-6", n=1, files=texts(),
                                                        form_state=sqlalchemy.null(),
                                                        validate=validated(client, texts())))
    got = version(client, "demo-mesh-6", 1, tenant=EXAMPLES)
    assert got.status_code == 200 and got.json()["files"] == texts()
    assert version(client, "demo-mesh-6", 1, tenant=A).status_code == 404


@pytest.mark.parametrize("n", ["0", "-1", "one"])
def test_a_version_number_is_a_whole_number_from_1(client, database, n):
    p = new_project(client)
    answer = client.get(f"/v1/projects/{p}/versions/{n}", params={"tenant": A})
    contract_tools.check("GET", ONE, answer)
    assert answer.status_code == 400


def test_a_version_needs_a_tenant(client, database):
    p = new_project(client)
    assert client.get(f"/v1/projects/{p}/versions/1").status_code == 400
    assert client.post(f"/v1/projects/{p}/versions", json={"idempotency_key": "k", "files": texts()}).status_code == 400
