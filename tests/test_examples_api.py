"""GET /v1/examples, GET /v1/examples/{name}, and a project started from an example (X-04, B§3.6, B§3.3).

The list is `[{name, version, modes, adapter, worst_label}]`, one an example: `version` is the README's version, as
web's mock gives it. One example is `{name, files, runs: [run header]}`: the six texts of its newest version and the
runs of the index, newest first. Web reads both on every visit to My projects, so they come from the database and
the index and open no result file. `POST /v1/projects` with `from: example:<name>` saves the example's newest texts
as version 1 of a new project of the caller's workspace; an unknown example is a 400. Needs PostgreSQL.
"""
import os
import shutil
from datetime import timedelta
from pathlib import Path

import contract_tools
import pytest
import sqlalchemy as sa
from conftest import dev_settings
from fastapi.testclient import TestClient
from test_runs import WHEN, index, write_run

from engine import examples, readers
from engine.app import create_app
from engine.storage import Storage
from engine.tables import pack_version, project
from qmemory_sim.packs import TEXT_FILES

A = "0b6f3d0e-5a51-4f0c-9d0e-3c1b2a4d5e6f"
B = "7c2e9a41-1d3b-4e8f-a6c5-9b0d2f4e6a81"
EXAMPLES = "_examples"
MASTERS = Path(__file__).resolve().parent.parent / "fixtures" / "engine" / "examples"
NAMES = ["demo-mesh-16", "demo-mesh-6"]
LIST, ONE, CREATE = "/v1/examples", "/v1/examples/{name}", "/v1/projects"


def texts(folder: Path) -> dict[str, str]:
    return {key: (folder / file).read_text(encoding="utf-8") for key, file in TEXT_FILES.items()}


@pytest.fixture
def folder(tmp_path) -> Path:
    copy = tmp_path / "examples"
    for name in NAMES:
        shutil.copytree(MASTERS / name, copy / name)
    return copy


@pytest.fixture
def storage(tmp_path):
    return Storage(tmp_path / "data")


@pytest.fixture
def client(database, database_url, auth, storage):
    app = create_app(dev_settings(QTWIN_ENGINE_DATABASE_URL=database_url, QTWIN_DATA=str(storage.root)))
    app.state.db = database
    return TestClient(app, headers=auth)


@pytest.fixture
def loaded(database, folder):
    assert all(item.outcome == "saved" for item in examples.load(database, folder))
    return folder


def listed(client):
    answer = client.get(LIST)
    contract_tools.check("GET", LIST, answer)
    assert answer.status_code == 200
    return answer.json()


def one(client, name):
    answer = client.get(ONE.format(name=name))
    contract_tools.check("GET", ONE, answer)
    return answer


def create(client, source, tenant=A, key="k-1", name="my-mesh"):
    answer = client.post(CREATE, json={"tenant": tenant, "idempotency_key": key, "name": name, "from": source})
    contract_tools.check("POST", CREATE, answer)
    return answer


def example_run(database, storage, run_id, created=WHEN, version=1):
    write_run(storage, run_id, "demo-mesh-6", EXAMPLES)
    index(database, storage, run_id, "demo-mesh-6", EXAMPLES, created=created, version=version)


def no_file_read(monkeypatch):
    def refused(*args, **kwargs):
        raise AssertionError("a result file was read")

    for owner, name in ((Storage, "entries"), (Storage, "tree_bytes"), (Storage, "open_file"), (readers, "read_header"),
                        (readers, "read_run"), (readers, "list_files"), (os, "listdir"), (os, "scandir")):
        monkeypatch.setattr(owner, name, refused)


# ---------- GET /v1/examples


def test_no_example_is_listed_before_any_is_loaded(client):
    assert listed(client) == []


def test_the_examples_are_listed_by_name_with_their_newest_versions_facts(client, loaded):
    assert listed(client) == [
        {"name": "demo-mesh-16", "version": "1.0", "modes": 16, "adapter": "generic_specs",
         "worst_label": "target + inference"},
        {"name": "demo-mesh-6", "version": "1.0", "modes": 6, "adapter": "generic_specs",
         "worst_label": "target + inference"}]


def test_the_list_follows_the_newest_version(client, database, loaded):
    readme = loaded / "demo-mesh-6" / "README.md"
    readme.write_text(readme.read_text(encoding="utf-8").replace('version: "1.0"', 'version: "1.1"'),
                      encoding="utf-8")
    examples.load(database, loaded)
    assert [e["version"] for e in listed(client)] == ["1.0", "1.1"]


def test_a_workspace_project_is_never_an_example(client, loaded):
    assert create(client, "blank").status_code == 201
    assert [e["name"] for e in listed(client)] == NAMES


# ---------- GET /v1/examples/{name}


def test_one_example_gives_its_newest_six_texts_and_no_run_yet(client, database, loaded):
    for name in NAMES:
        answer = one(client, name)
        assert answer.status_code == 200
        assert answer.json() == {"name": name, "files": texts(loaded / name), "runs": []}
    readme = loaded / "demo-mesh-6" / "README.md"
    readme.write_text(readme.read_text(encoding="utf-8") + "\nOne more line.\n", encoding="utf-8")
    examples.load(database, loaded)
    assert one(client, "demo-mesh-6").json()["files"] == texts(loaded / "demo-mesh-6")


def test_one_example_gives_its_runs_newest_first_as_the_index_holds_them(client, database, storage, loaded):
    older, newer = "2026-12-10T09-00_s2_demo-mesh-6_nominal", "2026-12-10T09-00_s1_demo-mesh-6_weak"
    example_run(database, storage, older, created=WHEN)
    example_run(database, storage, newer, created=WHEN + timedelta(minutes=5), version=1)
    runs = one(client, "demo-mesh-6").json()["runs"]
    assert [r["run_id"] for r in runs] == [newer, older]
    assert runs == client.get("/v1/runs", params={"tenant": EXAMPLES, "project": "demo-mesh-6"}).json()
    assert one(client, "demo-mesh-16").json()["runs"] == []


def test_an_unknown_example_answers_404(client, loaded):
    for name in ("nope", "p_0", "DEMO-MESH-6", "..", "demo-mesh-6 "):
        answer = one(client, name)
        assert answer.status_code == 404 and answer.json()["error"]["code"] == "not_found"


def test_a_workspace_project_is_not_an_example_by_its_id(client, loaded):
    project_id = create(client, "blank").json()["project_id"]
    assert one(client, project_id).status_code == 404


def test_both_calls_open_no_result_file(client, database, storage, loaded, monkeypatch):
    example_run(database, storage, "2026-12-10T09-00_s2_demo-mesh-6_nominal")
    no_file_read(monkeypatch)
    assert len(listed(client)) == 2
    assert len(one(client, "demo-mesh-6").json()["runs"]) == 1


def test_both_calls_need_the_token(database, database_url, loaded):
    bare = TestClient(create_app(dev_settings(QTWIN_ENGINE_DATABASE_URL=database_url)))
    assert bare.get(LIST).status_code == 401
    assert bare.get(ONE.format(name="demo-mesh-6")).status_code == 401


# ---------- a project from an example


def test_a_project_from_an_example_starts_with_its_newest_texts_as_version_1(client, database, loaded):
    answer = create(client, "example:demo-mesh-6")
    assert answer.status_code == 201
    made = answer.json()
    assert made["project_id"].startswith("p_") and made["name"] == "my-mesh"
    assert made["created_from"] == "example:demo-mesh-6" and made["current_version"] == 1
    assert [v["n"] for v in made["versions"]] == [1] and made["worst_label"] == "target + inference"
    version = client.get(f"/v1/projects/{made['project_id']}/versions/1", params={"tenant": A}).json()
    assert version["files"] == texts(loaded / "demo-mesh-6") and version["form_state"] is None
    with database.connect() as connection:
        row = connection.execute(sa.select(pack_version).where(pack_version.c.project_id == made["project_id"])).one()
    assert row.idempotency_key is None and row.worst_label == "target + inference"


def test_a_copy_of_an_example_validates_and_is_ready_for_the_same_studies(client, database, loaded):
    for name in NAMES:
        copy = create(client, f"example:{name}", key=f"k-{name}").json()["project_id"]
        mine = client.get(f"/v1/projects/{copy}/versions/1", params={"tenant": A}).json()["validate"]
        theirs = client.get(f"/v1/projects/{name}/versions/1", params={"tenant": EXAMPLES}).json()["validate"]
        assert mine["ok"] and mine == theirs
        assert {s for s, v in mine["studies"].items() if v["ready"]} == {
            "S-1", "S-2", "S-3", "S-4", "S-5", "S-7", "S-8"}
    # and the ordinary queue takes a job on the copy
    job = client.post("/v1/jobs", json={"tenant": A, "project": copy, "pack_version": 1, "idempotency_key": "k-job",
                                        "study": "S-1", "corner": "all", "seeds": 5,
                                        "limits": {"run_max_s": 600}})
    assert job.status_code == 201, job.text


def test_a_copy_takes_the_newest_version_of_the_example(client, database, loaded):
    profile = loaded / "demo-mesh-6" / "profile.yaml"
    profile.write_text(profile.read_text(encoding="utf-8") + "\n# a made-up comment\n", encoding="utf-8")
    examples.load(database, loaded)
    copy = create(client, "example:demo-mesh-6").json()
    assert copy["current_version"] == 1
    files = client.get(f"/v1/projects/{copy['project_id']}/versions/1", params={"tenant": A}).json()["files"]
    assert files == texts(loaded / "demo-mesh-6")


def test_the_copy_is_the_workspaces_and_the_example_does_not_change(client, database, loaded):
    copy = create(client, "example:demo-mesh-6").json()["project_id"]
    assert client.patch(f"/v1/projects/{copy}", json={"tenant": A, "name": "renamed"}).status_code == 200
    save = client.post(f"/v1/projects/{copy}/versions", json={"tenant": A, "idempotency_key": "k-v2",
                                                               "files": texts(loaded / "demo-mesh-16")})
    assert save.status_code == 201 and save.json()["n"] == 2
    example = client.get("/v1/projects/demo-mesh-6", params={"tenant": EXAMPLES}).json()
    assert (example["name"], [v["n"] for v in example["versions"]]) == ("demo-mesh-6", [1])
    assert one(client, "demo-mesh-6").json()["files"] == texts(loaded / "demo-mesh-6")
    assert client.get(f"/v1/projects/{copy}", params={"tenant": B}).status_code == 404


def test_an_existing_copy_is_unchanged_after_its_example_is_loaded_again(client, database, storage, loaded):
    copy = create(client, "example:demo-mesh-6").json()["project_id"]
    run_id = "2026-12-10T09-00_s2_demo-mesh-6_nominal"
    write_run(storage, run_id, copy, A)
    index(database, storage, run_id, copy, A)

    def seen():
        return (client.get(f"/v1/projects/{copy}", params={"tenant": A}).json(),
                client.get(f"/v1/projects/{copy}/versions/1", params={"tenant": A}).json(),
                client.get("/v1/runs", params={"tenant": A, "project": copy}).json(),
                client.get(f"/v1/runs/{run_id}", params={"tenant": A}).json())

    before = seen()
    assert before[0]["current_version"] == 1 and [r["run_id"] for r in before[2]] == [run_id]
    # a corrected number in the example: loading it again saves the example's version 2
    profile = loaded / "demo-mesh-6" / "profile.yaml"
    old = "crosstalk_neighbour_pct: {label: \"Heater crosstalk, neighbour\", value: 3,"
    assert old in profile.read_text(encoding="utf-8")
    profile.write_text(profile.read_text(encoding="utf-8").replace(old, old.replace("value: 3,", "value: 4,")),
                       encoding="utf-8")
    assert [item.outcome for item in examples.load(database, loaded) if item.name == "demo-mesh-6"] == ["saved"]
    example = client.get("/v1/projects/demo-mesh-6", params={"tenant": EXAMPLES}).json()
    assert [v["n"] for v in example["versions"]] == [1, 2]
    assert seen() == before
    assert before[1]["files"]["profile"] != texts(loaded / "demo-mesh-6")["profile"]


def test_a_repeated_key_returns_the_first_copy_and_saves_nothing_more(client, database, loaded):
    first = create(client, "example:demo-mesh-6").json()
    again = create(client, "example:demo-mesh-6")
    assert again.status_code == 201 and again.json() == first
    with database.connect() as connection:
        assert connection.execute(sa.select(sa.func.count()).select_from(project)
                                  .where(project.c.tenant == A)).scalar() == 1
        assert connection.execute(sa.select(sa.func.count()).select_from(pack_version)
                                  .where(pack_version.c.project_id == first["project_id"])).scalar() == 1


@pytest.mark.parametrize("source", ["example:nope", "example:p-0", "example:demo-mesh-7"])
def test_an_unknown_example_answers_400_and_creates_nothing(client, database, loaded, source):
    answer = create(client, source)
    assert answer.status_code == 400
    assert answer.json()["error"]["details"][0]["path"] == "from"
    assert "no example" in answer.json()["error"]["message"]
    with database.connect() as connection:
        assert connection.execute(sa.select(sa.func.count()).select_from(project)
                                  .where(project.c.tenant == A)).scalar() == 0


def test_a_workspace_project_cannot_be_copied_as_an_example(client, loaded):
    mine = create(client, "example:demo-mesh-6").json()["project_id"]
    other = create(client, "blank", tenant=B, key="k-b", name="theirs").json()["project_id"]
    for name in (mine, other):
        assert create(client, f"example:{name}", key="k-2").status_code == 400


def test_an_example_with_files_answers_400(client, loaded):
    answer = client.post(CREATE, json={"tenant": A, "idempotency_key": "k", "name": "m", "from": "example:demo-mesh-6",
                                       "files": texts(loaded / "demo-mesh-6")})
    assert answer.status_code == 400 and answer.json()["error"]["details"][0]["path"] == "files"


def test_a_copy_needs_no_example_run(client, database, loaded):
    copy = create(client, "example:demo-mesh-16").json()
    assert copy["last_run"] is None
    assert client.get("/v1/runs", params={"tenant": A, "project": copy["project_id"]}).json() == []
