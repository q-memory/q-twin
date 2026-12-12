"""G-09 (the review's F11): the engine's own ceilings on a job, as settings. Web's plans stay below them; they stop a
caller that asks for more than the server should give. Needs PostgreSQL."""
import pytest
import sqlalchemy as sa
from conftest import dev_settings
from fastapi.testclient import TestClient
from test_jobs import JOBS, add_project, body

from engine.app import create_app
from engine.config import load_settings
from engine.tables import job, pack_version

DEV = {"QTWIN_ENGINE_DATABASE_URL": "postgresql+psycopg://qtwin:qtwin@localhost:1/qtwin",
       "QTWIN_ENGINE_TOKEN": "dev-only-token"}


def test_the_ceilings_are_settings_with_defaults_above_every_plan():
    s = load_settings(DEV)
    assert (s.max_seeds, s.max_run_s, s.max_jobs, s.max_modes) == (1000, 14400, 20, 32)
    assert s.max_seeds >= 250 and s.max_run_s >= 3600        # Pro's seeds and run time (ARCHITECTURE §6.1)
    changed = load_settings({**DEV, "QTWIN_MAX_SEEDS": "300", "QTWIN_MAX_RUN_S": "600", "QTWIN_MAX_JOBS": "3",
                             "QTWIN_MAX_MODES": "16"})
    assert (changed.max_seeds, changed.max_run_s, changed.max_jobs, changed.max_modes) == (300, 600, 3, 16)


@pytest.fixture
def make_client(database, database_url, auth):
    def make(**ceilings):
        app = create_app(dev_settings(QTWIN_ENGINE_DATABASE_URL=database_url, **ceilings))
        app.state.db = database
        return TestClient(app, headers=auth)
    return make


def refused(answer, status, path):
    assert answer.status_code == status, answer.text
    if status == 400:
        assert [d["path"] for d in answer.json()["error"]["details"]] == [path]


def test_seeds_over_the_ceiling_are_refused(make_client, database):
    client = make_client(QTWIN_MAX_SEEDS="100")
    p = add_project(database)
    assert client.post(JOBS, json=body(p, key="k1", seeds=100)).status_code == 201
    refused(client.post(JOBS, json=body(p, key="k2", seeds=101)), 400, "seeds")


def test_a_time_limit_over_the_ceiling_is_refused(make_client, database):
    client = make_client(QTWIN_MAX_RUN_S="600")
    p = add_project(database)
    assert client.post(JOBS, json=body(p, key="k1", run_max_s=600)).status_code == 201
    refused(client.post(JOBS, json=body(p, key="k2", run_max_s=601)), 400, "limits.run_max_s")


def test_options_are_refused_until_the_contract_names_them(make_client, database):
    client = make_client()
    p = add_project(database)
    assert client.post(JOBS, json=body(p, key="k1", options={})).status_code == 201
    refused(client.post(JOBS, json=body(p, key="k2", options={"anything": 1})), 400, "options")


def test_a_workspace_holds_at_most_its_ceiling_of_open_jobs(make_client, database):
    client = make_client(QTWIN_MAX_JOBS="2")
    p = add_project(database)
    assert client.post(JOBS, json=body(p, key="k1")).status_code == 201
    assert client.post(JOBS, json=body(p, key="k2")).status_code == 201
    third = client.post(JOBS, json=body(p, key="k3"))
    assert third.status_code == 409 and third.json()["error"]["code"] == "conflict"
    assert client.post(JOBS, json=body(p, key="k1")).status_code == 201, "a repeated key still answers"
    with database.begin() as connection:
        connection.execute(job.update().where(job.c.idempotency_key == "k1").values(state="done"))
    assert client.post(JOBS, json=body(p, key="k3")).status_code == 201, "a finished job frees its place"


def test_a_pack_with_more_modes_than_the_ceiling_is_refused(make_client, database):
    client = make_client(QTWIN_MAX_MODES="4")
    p = add_project(database)                 # demo-mesh-6: 6 modes
    with database.connect() as connection:
        design = connection.execute(sa.select(pack_version.c.files)).scalar_one()["design"]
    assert "modes: 6" in design
    refused(client.post(JOBS, json=body(p, key="k1")), 400, "pack_version")
    assert make_client(QTWIN_MAX_MODES="6").post(JOBS, json=body(p, key="k2")).status_code == 201


@pytest.mark.parametrize("name", ["QTWIN_MAX_SEEDS", "QTWIN_MAX_RUN_S", "QTWIN_MAX_JOBS", "QTWIN_MAX_MODES"])
def test_a_ceiling_is_at_least_one(name):
    from engine.config import ConfigError
    with pytest.raises(ConfigError, match=name):
        load_settings({**DEV, name: "0"})


# ----- G-12: the contract says what the engine does with `options`


def test_the_contract_allows_only_an_empty_options_as_the_engine_does(make_client, database):
    """The contract's schema for `options` refuses exactly what the engine refuses: any key at all."""
    import jsonschema
    from contract_tools import CONTRACT

    schema = CONTRACT["components"]["schemas"]["JobCreate"]["properties"]["options"]
    assert schema.get("maxProperties") == 0, schema
    client = make_client()
    p = add_project(database)
    for key, options in (("k1", {}), ("k2", {"anything": 1})):
        allowed = jsonschema.Draft202012Validator(schema).is_valid(options)
        answer = client.post(JOBS, json=body(p, key=key, options=options))
        assert (answer.status_code == 201) == allowed, (options, answer.status_code)


# ----- BUG-B12: a pack over the modes ceiling is not valid on this engine, wherever a validate answer is served

VALIDATE, PROJECTS = "/v1/packs/validate", "/v1/projects"


def with_modes(modes: int) -> dict[str, str]:
    from test_jobs import texts
    files = dict(texts())
    assert "modes: 6\n" in files["design"]
    files["design"] = files["design"].replace("modes: 6\n", f"modes: {modes}\n", 1)
    return files


def over_ceiling(answer: dict, modes: int, ceiling: int) -> None:
    """`ok` false, one more error naming both numbers, and every study not ready with its other fields kept."""
    from engine.api.packs import validate_files
    plain = validate_files(with_modes(modes))
    assert plain["ok"], "the pack is valid apart from its modes"
    assert answer["ok"] is False
    assert answer["errors"] == [{"file": "design.yaml", "path": "modes",
                                 "message": f"this engine runs designs of up to {ceiling} modes; this design has "
                                            f"{modes}"}]
    assert set(answer["studies"]) == set(plain["studies"])
    for sid, entry in answer["studies"].items():
        assert entry == {**plain["studies"][sid], "ready": False}, sid
    for key in ("warnings", "evidence", "worst_label"):
        assert answer[key] == plain[key], key


def test_validate_answers_a_pack_over_the_modes_ceiling_as_not_valid(client, auth):
    from contract_tools import check
    answer = client.post(VALIDATE, json={"files": with_modes(64)}, headers=auth)
    assert answer.status_code == 200
    check("POST", VALIDATE, answer)
    over_ceiling(answer.json(), 64, 32)


def test_validate_of_a_pack_at_the_modes_ceiling_is_unchanged(client, auth):
    from engine.api.packs import validate_files, with_estimates
    files = with_modes(32)
    answer = client.post(VALIDATE, json={"files": files}, headers=auth).json()
    assert answer["ok"] and answer["errors"] == []
    assert answer == with_estimates(validate_files(files), files, dev_settings())
    assert answer["studies"]["S-1"]["ready"] is True


def new_project(client, key: str) -> str:
    from test_jobs import A
    made = client.post(PROJECTS, json={"tenant": A, "idempotency_key": key, "name": key, "from": "blank"})
    assert made.status_code == 201, made.text
    return made.json()["project_id"]


def save(client, project_id: str, key: str, files: dict[str, str]):
    from test_jobs import A
    return client.post(f"{PROJECTS}/{project_id}/versions",
                       json={"tenant": A, "idempotency_key": key, "files": files})


def test_a_pack_over_the_modes_ceiling_is_not_saved(make_client, database):
    from contract_tools import check
    client = make_client()
    p = new_project(client, "b12-save")
    answer = save(client, p, "b12-v", with_modes(64))
    assert answer.status_code == 200, answer.text
    check("POST", "/v1/projects/{project}/versions", answer)
    assert answer.json()["saved"] is False
    over_ceiling(answer.json()["validate"], 64, 32)
    with database.connect() as connection:
        assert connection.execute(sa.select(sa.func.count()).select_from(pack_version)
                                  .where(pack_version.c.project_id == p)).scalar_one() == 0
    assert save(client, p, "b12-v", with_modes(32)).status_code == 201, "the key stays free; 32 modes are saved"


def test_a_version_saved_under_a_higher_ceiling_is_served_as_not_valid_and_its_row_is_unchanged(make_client,
                                                                                              database):
    from contract_tools import check
    from test_jobs import A
    p = new_project(make_client(), "b12-read")
    assert save(make_client(QTWIN_MAX_MODES="64"), p, "b12-v", with_modes(64)).status_code == 201
    with database.connect() as connection:
        before = connection.execute(sa.select(pack_version.c.validate).where(pack_version.c.project_id == p)).scalar_one()
    assert before["ok"] is True and all("estimate" not in e for e in before["studies"].values())

    path = f"{PROJECTS}/{p}/versions/1"
    read = make_client().get(path, params={"tenant": A})
    assert read.status_code == 200
    check("GET", "/v1/projects/{project}/versions/{n}", read)
    over_ceiling(read.json()["validate"], 64, 32)
    again = save(make_client(), p, "b12-v", with_modes(64))      # the save's key repeated: its first answer, served now
    assert again.status_code == 201 and again.json()["n"] == 1
    over_ceiling(again.json()["validate"], 64, 32)
    assert make_client(QTWIN_MAX_MODES="64").get(path, params={"tenant": A}).json()["validate"]["ok"] is True
    with database.connect() as connection:
        after = connection.execute(sa.select(pack_version.c.validate).where(pack_version.c.project_id == p)).scalar_one()
    assert after == before


def test_a_job_on_a_version_over_the_modes_ceiling_still_answers_the_400(make_client):
    p = new_project(make_client(), "b12-job")
    assert save(make_client(QTWIN_MAX_MODES="64"), p, "b12-v", with_modes(64)).status_code == 201
    answer = make_client().post(JOBS, json=body(p, key="b12-j"))
    refused(answer, 400, "pack_version")
    assert answer.json()["error"]["message"] == (f"the pack of {p} version 1 has more modes than this engine's "
                                                 "ceiling of 32")
    assert make_client(QTWIN_MAX_MODES="64").post(JOBS, json=body(p, key="b12-j2")).status_code == 201
