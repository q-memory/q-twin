"""K-08: the contract tests of build step 2 (BACKEND.md §10), and the checklist of where each case lives.

Against the app, with the made-up packs of `tests/packs`, every answer of a step-2 call is checked against
`contract/openapi.yaml` by the client itself (`Checked`), whatever its status. The row's cases:

| Case (K-08 row, reference `test_engine_fake.py`)  | Where                                                    |
|---------------------------------------------------|----------------------------------------------------------|
| every answer validates against the contract       | here: `test_a_walk_through_step_2_answers_as_the_contract_says` |
| a version is saved only when it validates         | here: `test_a_version_is_saved_only_when_it_validates`   |
| a saved version never changes                     | `test_versions`: `test_saved_versions_never_change`, `test_the_database_refuses_to_change_a_saved_version` |
| the same key twice saves once                     | `test_versions`: `test_save_version_idempotent`, `test_the_same_key_sent_at_once_saves_once` |
| a save that was not ok is not remembered          | `test_versions`: `test_invalid_save_is_not_remembered`  |
| wrong tenant 404 on every project and version call| here: `test_wrong_tenant_answers_404`                    |
| `test_create_project_idempotent`                  | `test_projects`: a repeated key, and the same key under another tenant |
| `test_validation_rule`                            | here                                                     |
| `test_validate_refuses_wrong_file_set`            | `test_validate`: a missing file, an extra file, a text over 256 kB |
| `test_rename_project`                             | `test_projects`: `test_a_rename_changes_the_name_and_updated` |

`test_the_checklist_points_at_tests_that_exist` keeps the table honest. The reference's job, run and archive calls
in `test_wrong_tenant_answers_404` belong to later steps and are tested there. Needs PostgreSQL, except the
validate and registry cases.
"""
from __future__ import annotations

import importlib
import re
from pathlib import Path

import contract_tools
import pytest
import sqlalchemy
from conftest import TOKEN, dev_settings
from fastapi.testclient import TestClient

from engine.app import create_app
from engine.tables import pack_version
from qmemory_sim.packs import TEXT_FILES
from studies import registry

A = "0b6f3d0e-5a51-4f0c-9d0e-3c1b2a4d5e6f"
B = "7c2e9a41-1d3b-4e8f-a6c5-9b0d2f4e6a81"
EXAMPLES = "_examples"
NEVER = "p_never-existed"
PACKS = Path(__file__).resolve().parent / "packs"
NOT_FOUND = {"error": {"code": "not_found", "message": "Not found"}}

#: The calls of build step 2.
STEP2 = {
    ("GET", "/v1/registry"),
    ("POST", "/v1/packs/validate"),
    ("GET", "/v1/projects"),
    ("POST", "/v1/projects"),
    ("GET", "/v1/projects/{project}"),
    ("PATCH", "/v1/projects/{project}"),
    ("GET", "/v1/projects/{project}/versions/{n}"),
    ("POST", "/v1/projects/{project}/versions"),
}

#: The checklist: each case of the row and of the reference that another file already covers.
ELSEWHERE = {
    "test_saved_versions_never_change": ["test_versions::test_saved_versions_never_change",
                                         "test_versions::test_the_database_refuses_to_change_a_saved_version"],
    "the same key twice saves once": ["test_versions::test_save_version_idempotent",
                                      "test_versions::test_the_same_key_sent_at_once_saves_once"],
    "test_save_version_idempotent": ["test_versions::test_save_version_idempotent"],
    "test_invalid_save_is_not_remembered": ["test_versions::test_invalid_save_is_not_remembered"],
    "test_create_project_idempotent": ["test_projects::test_a_repeated_key_returns_the_first_answer_and_creates_nothing",
                                       "test_projects::test_the_same_key_under_another_tenant_is_another_request",
                                       "test_projects::test_the_same_key_sent_at_once_creates_one_project"],
    "test_validate_refuses_wrong_file_set": ["test_validate::test_a_missing_file_is_400_naming_it",
                                             "test_validate::test_an_extra_file_is_400_naming_it",
                                             "test_validate::test_a_text_over_256_kb_is_400_naming_its_file"],
    "test_rename_project": ["test_projects::test_a_rename_changes_the_name_and_updated"],
}


# --------------------------------------------------------------------------- a client that checks every answer


def template(method: str, path: str) -> str:
    """The contract's path for a request path: the matching path with the fewest parameters."""
    found = [p for m, p in contract_tools.calls()
             if m == method and re.fullmatch(re.sub(r"\{[^}]+\}", "[^/]+", p), path)]
    assert found, f"{method} {path} is not a call of the contract"
    return min(found, key=lambda p: p.count("{"))


class Checked(TestClient):
    """A test client that checks every answer against the contract and records (method, path, status)."""

    def __init__(self, app, **kw):
        super().__init__(app, **kw)
        self.seen: set[tuple[str, str, int]] = set()

    def send(self, request, **kw):
        answer = super().send(request, **kw)
        path = template(request.method, request.url.path)
        contract_tools.check(request.method, path, answer)
        self.seen.add((request.method, path, answer.status_code))
        return answer


@pytest.fixture
def api(database, database_url):
    return Checked(create_app(dev_settings(QTWIN_ENGINE_DATABASE_URL=database_url)),
                   headers={"Authorization": f"Bearer {TOKEN}"})


@pytest.fixture
def no_db_api():
    """The app with no database: validate and the registry read none."""
    return Checked(create_app(dev_settings()), headers={"Authorization": f"Bearer {TOKEN}"})


# --------------------------------------------------------------------------- made-up packs


def texts(name: str = "demo-mesh-6") -> dict[str, str]:
    return {key: (PACKS / name / file).read_text(encoding="utf-8") for key, file in TEXT_FILES.items()}


def good() -> dict[str, str]:
    """demo-mesh-6 asking for ideal calibration, which is installed: no warning."""
    files = texts()
    files["design"] = re.sub(r"(?m)^calibration:.*$", "calibration: {method: ideal}", files["design"])
    return files


def with_readme(line: str) -> dict[str, str]:
    files = good()
    return {**files, "readme": files["readme"] + f"\n{line}\n"}


def one_file_from(broken: str) -> dict[str, str]:
    """A broken made-up pack: tiny-mesh-4 with one file changed (`tests/packs/broken-*`, see test_packs)."""
    return texts(broken)


BROKEN = sorted(p.name for p in PACKS.iterdir() if p.name.startswith("broken-"))
#: Every pack that must not be saved: each broken made-up pack, and the good pack with one empty file.
NOT_OK = {name: one_file_from(name) for name in BROKEN}
NOT_OK |= {f"empty-{key}": {**good(), key: text}
           for key, text in (("design", "~\n"), ("pdk", "null\n"), ("profile", "# nothing\n"), ("bench", "---\n"),
                             ("gates", ""))}


def create(api, tenant=A, key="k-p", name="mesh", source="blank"):
    return api.post("/v1/projects", json={"tenant": tenant, "idempotency_key": key, "name": name, "from": source})


def save(api, project_id, key, files=None, tenant=A, **more):
    return api.post(f"/v1/projects/{project_id}/versions",
                    json={"tenant": tenant, "idempotency_key": key, "files": good() if files is None else files, **more})


def stored(database, project_id) -> list:
    with database.connect() as connection:
        return connection.execute(sqlalchemy.select(pack_version.c.n).where(pack_version.c.project_id == project_id)
                                  .order_by(pack_version.c.n)).scalars().all()


# --------------------------------------------------------------------------- the checklist


def test_every_step2_call_is_in_the_contract():
    assert contract_tools.calls() >= STEP2


@pytest.mark.parametrize("case", sorted(ELSEWHERE))
def test_the_checklist_points_at_tests_that_exist(case):
    for where in ELSEWHERE[case]:
        module, name = where.split("::")
        assert callable(getattr(importlib.import_module(module), name, None)), where


# --------------------------------------------------------------------------- every answer validates


def test_a_walk_through_step_2_answers_as_the_contract_says(api):
    assert api.get("/v1/registry").status_code == 200
    assert api.get("/v1/registry", headers={"Authorization": "Bearer wrong"}).status_code == 401

    # validate: ok, warnings, errors, an empty file, a wrong file set
    assert api.post("/v1/packs/validate", json={"files": good()}).json()["ok"] is True
    assert api.post("/v1/packs/validate", json={"files": texts()}).json()["warnings"]
    assert api.post("/v1/packs/validate", json={"files": one_file_from("broken-4-modes")}).json()["ok"] is False
    assert api.post("/v1/packs/validate", json={"files": NOT_OK["empty-design"]}).json()["ok"] is False
    assert api.post("/v1/packs/validate", json={"files": {**good(), "extra": "x"}}).status_code == 400
    assert api.post("/v1/packs/validate", json={"files": good()},
                    headers={"Authorization": "Bearer wrong"}).status_code == 401

    # projects: create, the same key again, a name that is not a slug, list, read, rename, one that never existed
    made = create(api)
    assert made.status_code == 201
    p = made.json()["project_id"]
    assert create(api).json() == made.json()
    assert create(api, key="k-q", name="Not A Slug").status_code == 400
    assert [x["project_id"] for x in api.get("/v1/projects", params={"tenant": A}).json()] == [p]
    assert api.get(f"/v1/projects/{p}", params={"tenant": A}).status_code == 200
    assert api.get(f"/v1/projects/{NEVER}", params={"tenant": A}).status_code == 404
    assert api.patch(f"/v1/projects/{p}", json={"tenant": A, "name": "renamed"}).json()["name"] == "renamed"
    assert api.patch(f"/v1/projects/{p}", json={"tenant": A, "name": "Bad Name"}).status_code == 400
    assert api.patch(f"/v1/projects/{NEVER}", json={"tenant": A, "name": "x"}).status_code == 404

    # versions: saved, not saved, the same key again, a form_state too large, read, not there, not a number
    first = save(api, p, "k-v1", form_state={"step": 1})
    assert first.status_code == 201 and first.json()["n"] == 1
    assert save(api, p, "k-v1").json() == first.json()
    assert save(api, p, "k-v2", NOT_OK["broken-7-no-threshold"]).json()["saved"] is False
    assert save(api, p, "k-v2", form_state={"text": "x" * (256 * 1024)}).status_code == 400
    assert save(api, NEVER, "k-v2").status_code == 404
    assert save(api, NEVER, "k-v2", tenant=EXAMPLES).status_code == 400
    got = api.get(f"/v1/projects/{p}/versions/1", params={"tenant": A})
    assert got.status_code == 200 and got.json()["form_state"] == {"step": 1}
    assert api.get(f"/v1/projects/{p}/versions/2", params={"tenant": A}).status_code == 404
    assert api.get(f"/v1/projects/{p}/versions/0", params={"tenant": A}).status_code == 400
    assert api.get(f"/v1/projects/{p}", params={"tenant": A}).json()["current_version"] == 1

    assert {(m, path) for m, path, _ in api.seen} == STEP2
    assert {s for *_, s in api.seen} == {200, 201, 400, 401, 404}


# --------------------------------------------------------------------------- the reference's validation rule


def test_validation_rule(no_db_api):
    """The reference's four cases, on made-up packs. One empty file is one error here (the fake gives four)."""
    def validate(files):
        answer = no_db_api.post("/v1/packs/validate", json={"files": files})
        assert answer.status_code == 200, answer.text
        return answer.json()

    blank = {**good(), "bench": "   \n"}
    draft = validate(blank)
    assert draft["ok"] is False and [(e["file"], e["path"]) for e in draft["errors"]] == [("bench.yaml", "")]
    assert draft["studies"] == registry.not_loaded() and draft["worst_label"] == "none"

    errors = validate(one_file_from("broken-1-no-source"))
    assert errors["ok"] is False and errors["errors"]

    warnings = validate(texts())                 # demo-mesh-6 asks for `miller`, which is not installed
    assert warnings["ok"] is True and warnings["warnings"] and not warnings["errors"]

    ok = validate(good())
    assert ok["ok"] is True and not ok["errors"] and not ok["warnings"]


# --------------------------------------------------------------------------- saved only when it validates


def test_a_version_is_saved_only_when_it_validates(api, database):
    p = create(api).json()["project_id"]
    for name, files in NOT_OK.items():
        answer = save(api, p, "k-one", files)
        assert answer.status_code == 200, (name, answer.text)
        body = answer.json()
        assert body["saved"] is False and body["validate"]["ok"] is False and body["validate"]["errors"], name
        assert body["validate"] == api.post("/v1/packs/validate", json={"files": files}).json(), name
        assert stored(database, p) == [], name
    project_now = api.get(f"/v1/projects/{p}", params={"tenant": A}).json()
    assert project_now["current_version"] is None and project_now["versions"] == []
    # the key was never used up: the fixed pack saves under it as version 1
    fixed = save(api, p, "k-one")
    assert fixed.status_code == 201 and fixed.json()["n"] == 1 and stored(database, p) == [1]


# --------------------------------------------------------------------------- one workspace, one tenant


def test_wrong_tenant_answers_404(api, database):
    """Every project and version call under B on A's project answers as for a project that never existed."""
    p = create(api).json()["project_id"]
    assert save(api, p, "k-v1").status_code == 201
    calls = {
        "read the project": lambda pid: api.get(f"/v1/projects/{pid}", params={"tenant": B}),
        "rename the project": lambda pid: api.patch(f"/v1/projects/{pid}", json={"tenant": B, "name": "stolen"}),
        "read version 1": lambda pid: api.get(f"/v1/projects/{pid}/versions/1", params={"tenant": B}),
        "save a good pack": lambda pid: save(api, pid, "k-b", with_readme("theirs"), tenant=B),
        "save a pack with errors": lambda pid: save(api, pid, "k-b", NOT_OK["broken-4-modes"], tenant=B),
        "save under A's key": lambda pid: save(api, pid, "k-v1", tenant=B),
    }
    for what, call in calls.items():
        theirs, never = call(p), call(NEVER)
        assert theirs.status_code == never.status_code == 404, what
        assert theirs.json() == never.json() == NOT_FOUND, what
        assert theirs.headers.get("content-length") == never.headers.get("content-length"), what
    assert api.get("/v1/projects", params={"tenant": B}).json() == []
    # nothing of A's changed
    mine = api.get(f"/v1/projects/{p}", params={"tenant": A}).json()
    assert (mine["name"], mine["current_version"], [v["n"] for v in mine["versions"]]) == ("mesh", 1, [1])
    assert stored(database, p) == [1]
    assert api.get(f"/v1/projects/{p}/versions/1", params={"tenant": A}).json()["files"] == good()
    # the example tenant is not a way in either
    assert api.get(f"/v1/projects/{p}", params={"tenant": EXAMPLES}).status_code == 404
    assert api.get(f"/v1/projects/{p}/versions/1", params={"tenant": EXAMPLES}).status_code == 404
