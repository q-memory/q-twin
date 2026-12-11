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
