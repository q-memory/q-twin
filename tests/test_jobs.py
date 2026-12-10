"""The job calls (J-02, BACKEND.md §3.4): queue a job, list the tenant's jobs, read one, cancel one.

Needs PostgreSQL. Every answer is checked against the contract. The cases follow the reference fake's
`test_job_lifecycle`, `test_queue_positions`, `test_create_job_idempotent`, `test_cancel_queued`, `test_cancel_running`,
`test_cancel_finished_answers_409`, `test_study_not_ready_answers_422`, `test_missing_version_answers_404`,
`test_bad_seeds_answers_400`, `test_list_jobs_filters` and `test_list_jobs_changed_since_keeps_unfinished`, on the
engine's own clock (the worker is not started: a test moves a job by claiming it or by writing its row). Another
tenant's project, version or job answers 404 exactly as one that never existed, on every call; so does a deleted
project's. S-8 names the other projects it compares in `compare` (D-B-5, a placeholder for W-01).
"""
import contextlib
import importlib
import io
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from functools import cache
from pathlib import Path

import contract_tools
import pytest
import sqlalchemy as sa
from conftest import dev_settings
from fastapi.testclient import TestClient

from engine import queue
from engine.api import jobs as job_calls
from engine.api.packs import validate_files
from engine.app import create_app
from engine.tables import job, pack_version, project
from engine.worker import study_module
from qmemory_sim.packs import TEXT_FILES, load_pack_texts
from studies import registry

A = "0b6f3d0e-5a51-4f0c-9d0e-3c1b2a4d5e6f"
B = "7c2e9a41-1d3b-4e8f-a6c5-9b0d2f4e6a81"
EXAMPLES = "_examples"
PACKS = Path(__file__).resolve().parent / "packs"
JOBS, ONE, CANCEL = "/v1/jobs", "/v1/jobs/{job_id}", "/v1/jobs/{job_id}/cancel"
NOT_FOUND = {"error": {"code": "not_found", "message": "Not found"}}
FIELDS = {"job_id", "tenant", "project", "study", "corner", "seeds", "pack_version", "state", "position", "progress",
          "eta_s", "run_s", "run_id", "reason", "log_tail", "created", "started", "finished", "compare", "cancel_requested"}


@cache
def texts(name: str = "demo-mesh-6") -> dict[str, str]:
    files = {key: (PACKS / name / file).read_text(encoding="utf-8") for key, file in TEXT_FILES.items()}
    if name == "demo-mesh-6":   # ideal calibration is installed: no warning
        files["design"] = re.sub(r"(?m)^calibration:.*$", "calibration: {method: ideal}", files["design"])
    return files


@cache
def validated(name: str) -> dict:
    answer = validate_files(texts(name))
    assert answer["ok"], answer["errors"]
    return answer


@pytest.fixture
def client(database, database_url, auth):
    app = create_app(dev_settings(QTWIN_ENGINE_DATABASE_URL=database_url))
    return TestClient(app, headers=auth)


def add_project(database, tenant=A, pack="demo-mesh-6", versions=1, name="mesh") -> str:
    """A project with saved versions, written straight to the database (the version calls are tested elsewhere)."""
    project_id = "p_" + uuid.uuid4().hex
    with database.begin() as connection:
        connection.execute(project.insert().values(id=project_id, tenant=tenant, name=name, created_from="blank",
                                                   current_version=versions))
        for n in range(1, versions + 1):
            connection.execute(pack_version.insert().values(project_id=project_id, n=n, files=texts(pack),
                                                            validate=validated(pack),
                                                            worst_label=validated(pack)["worst_label"]))
    return project_id


def body(project_id, key="k-j", tenant=A, study="S-1", corner="nominal", seeds=20, version=1, run_max_s=600,
         **more) -> dict:
    return {"tenant": tenant, "project": project_id, "pack_version": version, "idempotency_key": key,
            "study": study, "corner": corner, "seeds": seeds, "options": {}, "limits": {"run_max_s": run_max_s},
            **more}


def create(client, project_id, **more):
    answer = client.post(JOBS, json=body(project_id, **more))
    contract_tools.check("POST", JOBS, answer)
    return answer


def queued(client, project_id, **more) -> str:
    answer = create(client, project_id, **more)
    assert answer.status_code == 201, answer.text
    return answer.json()["job_id"]


def get(client, job_id, tenant=A):
    answer = client.get(f"/v1/jobs/{job_id}", params={"tenant": tenant})
    contract_tools.check("GET", ONE, answer)
    return answer


def listed(client, tenant=A, **filters):
    answer = client.get(JOBS, params={"tenant": tenant, **filters})
    contract_tools.check("GET", JOBS, answer)
    return answer


def ids(answer) -> list[str]:
    assert answer.status_code == 200, answer.text
    return [item["job_id"] for item in answer.json()]


def cancel(client, job_id, tenant=A):
    answer = client.post(f"/v1/jobs/{job_id}/cancel", json={"tenant": tenant})
    contract_tools.check("POST", CANCEL, answer)
    return answer


def row(database, job_id):
    with database.connect() as connection:
        return connection.execute(sa.select(job).where(job.c.id == job_id)).one()


def count(database) -> int:
    with database.connect() as connection:
        return connection.execute(sa.select(sa.func.count()).select_from(job)).scalar_one()


def claim(database, worker="w1"):
    with database.begin() as connection:
        return queue.claim(connection, worker)


def end(database, job_id, state, **values):
    values.setdefault("finished", sa.func.now())
    with database.begin() as connection:
        connection.execute(job.update().where(job.c.id == job_id).values(state=state, **values))


def delete_project(database, project_id):
    with database.begin() as connection:
        connection.execute(project.update().where(project.c.id == project_id).values(deleted=sa.func.now()))


# ---------- create


def test_a_new_job_is_queued_with_its_place_in_the_queue(client, database):
    p = add_project(database)
    first = create(client, p, key="j1")
    assert first.status_code == 201
    assert first.json()["state"] == "queued" and first.json()["position"] == 1
    assert set(first.json()) == {"job_id", "state", "position"}
    second = create(client, p, key="j2", study="S-2")
    assert second.json()["position"] == 2
    assert get(client, first.json()["job_id"]).json()["position"] == 1
    stored = row(database, second.json()["job_id"])
    assert (stored.tenant, stored.project, stored.pack_version, stored.study, stored.corner, stored.seeds,
            stored.limits, stored.options, stored.idempotency_key) == (A, p, 1, "S-2", "nominal", 20,
                                                                        {"run_max_s": 600}, {}, "j2")


def test_a_queued_job_is_the_job_object_of_the_contract(client, database):
    p = add_project(database)
    job_id = queued(client, p, corner="all", seeds=7)
    answer = get(client, job_id)
    assert answer.status_code == 200
    shown = answer.json()
    assert set(shown) == FIELDS
    assert {k: shown[k] for k in ("job_id", "tenant", "project", "study", "corner", "seeds", "pack_version", "state",
                                  "position")} == {"job_id": job_id, "tenant": A, "project": p, "study": "S-1",
                                                   "corner": "all", "seeds": 7, "pack_version": 1, "state": "queued",
                                                   "position": 1}
    assert all(shown[k] is None for k in ("progress", "eta_s", "run_s", "run_id", "reason", "log_tail", "started",
                                          "finished", "compare"))
    assert shown["cancel_requested"] is False
    assert datetime.fromisoformat(shown["created"]).tzinfo is not None


def test_a_repeated_key_returns_the_first_job_and_queues_nothing(client, database):
    p = add_project(database)
    first = create(client, p, key="k-j")
    again = create(client, p, key="k-j", study="S-2", corner="weak", seeds=5, run_max_s=60)
    assert again.status_code == 201 and again.json() == first.json()
    assert count(database) == 1
    assert ids(listed(client)) == [first.json()["job_id"]]


def test_a_repeated_key_still_answers_queued_with_a_position_after_the_job_started(client, database):
    p = add_project(database)
    first = create(client, p, key="k-j").json()
    claim(database)
    again = create(client, p, key="k-j")
    assert again.status_code == 201 and again.json() == first


def test_a_key_is_the_tenants_own(client, database):
    a, b = add_project(database, A), add_project(database, B)
    mine = create(client, a, key="same").json()
    theirs = create(client, b, key="same", tenant=B).json()
    assert mine["job_id"] != theirs["job_id"] and count(database) == 2


def test_two_requests_with_one_key_at_once_queue_one_job(client, database):
    p = add_project(database)
    with ThreadPoolExecutor(4) as pool:
        answers = list(pool.map(lambda _: client.post(JOBS, json=body(p, key="race")), range(4)))
    assert {a.status_code for a in answers} == {201}
    assert len({a.json()["job_id"] for a in answers}) == 1
    assert count(database) == 1


@pytest.mark.parametrize(("change", "path"), [({"seeds": 0}, "seeds"), ({"run_max_s": 0}, "limits.run_max_s"),
                                              ({"seeds": -3}, "seeds")])
def test_seeds_or_a_time_limit_under_one_is_a_bad_request(client, database, change, path):
    p = add_project(database)
    answer = create(client, p, **change)
    assert answer.status_code == 400 and answer.json()["error"]["code"] == "bad_request"
    assert path in [d["path"] for d in answer.json()["error"]["details"]]
    assert count(database) == 0


def test_a_job_without_limits_is_a_bad_request(client, database):
    p = add_project(database)
    sent = body(p)
    del sent["limits"]
    answer = client.post(JOBS, json=sent)
    contract_tools.check("POST", JOBS, answer)
    assert answer.status_code == 400 and count(database) == 0


@pytest.mark.parametrize(("change", "path"), [({"study": "S-99"}, "study"), ({"study": "s-1"}, "study"),
                                              ({"corner": "worst"}, "corner"), ({"corner": "ALL"}, "corner"),
                                              ({"study": "S-7", "corner": "all"}, "corner")])
def test_an_unknown_study_or_corner_is_a_bad_request(client, database, change, path):
    p = add_project(database)
    answer = create(client, p, **change)
    assert answer.status_code == 400 and answer.json()["error"]["code"] == "bad_request"
    assert [d["path"] for d in answer.json()["error"]["details"]] == [path]
    assert count(database) == 0


def test_the_studies_that_refuse_corner_all_are_the_ones_whose_command_line_refuses_it():
    refusing = set()
    for s in registry.STUDIES:
        module = importlib.import_module(study_module(s.id))
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            try:
                code = module.main(["--corner", "all", "--help"])
            except SystemExit as stopped:
                code = stopped.code
        if code != 0:
            refusing.add(s.id)
    assert refusing == set(job_calls.ONE_CORNER_STUDIES)


def test_an_unknown_project_or_version_answers_404(client, database):
    p = add_project(database, versions=1)
    blank = "p_" + uuid.uuid4().hex
    with database.begin() as connection:
        connection.execute(project.insert().values(id=blank, tenant=A, name="blank", created_from="blank"))
    for answer in (create(client, p, key="k1", version=2), create(client, blank, key="k4"),
                   create(client, "p_never-existed", key="k5")):
        assert answer.status_code == 404 and answer.json() == NOT_FOUND
    assert count(database) == 0


@pytest.mark.parametrize("version", [0, -1, 2**31, 2**40])
def test_a_version_number_outside_1_to_int_max_is_a_bad_request_as_on_get_version(client, database, version):
    p = add_project(database)
    answer = create(client, p, version=version)
    assert answer.status_code == 400 and answer.json()["error"]["code"] == "bad_request"
    assert [d["path"] for d in answer.json()["error"]["details"]] == ["pack_version"]
    got = client.get(f"/v1/projects/{p}/versions/{version}", params={"tenant": A})
    assert got.status_code == 400
    assert count(database) == 0


@pytest.mark.parametrize("version", [0, -1, 2**31])
def test_a_compared_version_number_outside_1_to_int_max_is_a_bad_request(client, database, version):
    own, other = add_project(database), add_project(database)
    answer = create(client, own, study="S-8", compare=[{"project": other, "version": 1},
                                                       {"project": other, "version": version}])
    assert answer.status_code == 400 and answer.json()["error"]["code"] == "bad_request"
    assert [d["path"] for d in answer.json()["error"]["details"]] == ["compare.1.version"]
    assert count(database) == 0


def test_another_tenants_project_answers_404_and_reveals_nothing(client, database):
    theirs = add_project(database, B)
    answer = create(client, theirs)
    assert answer.status_code == 404 and answer.json() == NOT_FOUND
    assert answer.json() == create(client, "p_never-existed", key="k2").json()
    assert count(database) == 0


def test_a_deleted_project_answers_404(client, database):
    p = add_project(database)
    delete_project(database, p)
    answer = create(client, p)
    assert answer.status_code == 404 and answer.json() == NOT_FOUND
    assert count(database) == 0


def test_a_study_not_ready_answers_422_naming_the_missing_keys(client, database):
    p = add_project(database, pack="tiny-mesh-4")
    answer = create(client, p, study="S-1")
    assert answer.status_code == 422 and answer.json()["error"]["code"] == "study_not_ready"
    problems = registry.readiness(load_pack_texts(texts("tiny-mesh-4")).pack)["S-1"].problems
    assert answer.json()["error"]["details"] == [problem.as_dict() for problem in problems]
    named = {f"{d['file'].removesuffix('.yaml')}.{d['path']}" for d in answer.json()["error"]["details"]}
    assert set(validated("tiny-mesh-4")["studies"]["S-1"]["missing"]) <= named
    assert count(database) == 0


def test_s6_is_not_ready_for_any_pack(client, database):
    p = add_project(database)
    answer = create(client, p, study="S-6")
    assert answer.status_code == 422 and answer.json()["error"]["code"] == "study_not_ready"
    assert answer.json()["error"]["details"][0]["path"] == "study"
    assert count(database) == 0


def test_the_examples_are_read_only(client, database):
    p = add_project(database, EXAMPLES, name="demo-mesh-6")
    answer = create(client, p, tenant=EXAMPLES)
    assert answer.status_code == 400 and answer.json()["error"]["code"] == "bad_request"
    assert count(database) == 0


def test_a_bad_tenant_is_a_bad_request(client, database):
    p = add_project(database)
    answer = create(client, p, tenant="someone")
    assert answer.status_code == 400 and "tenant" in answer.json()["error"]["message"]


# ---------- read and list


def test_a_running_job_shows_its_run_time_progress_and_run_id(client, database):
    p = add_project(database)
    job_id = queued(client, p)
    claim(database)
    with database.begin() as connection:
        connection.execute(job.update().where(job.c.id == job_id).values(
            started=sa.func.now() - timedelta(seconds=100), progress=0.25, run_id="2026-12-10T10-00_s1_mesh_nominal"))
    shown = get(client, job_id).json()
    assert shown["state"] == "running" and shown["position"] is None and shown["started"] is not None
    assert 100 <= shown["run_s"] <= 105 and shown["progress"] == 0.25
    assert 290 <= shown["eta_s"] <= 320
    assert shown["run_id"] == "2026-12-10T10-00_s1_mesh_nominal" and shown["finished"] is None


def test_a_finished_job_shows_how_it_ended(client, database):
    p = add_project(database)
    job_id = queued(client, p)
    claim(database)
    end(database, job_id, "failed", reason="memory", log_tail="killed", run_s=42, progress=0.5)
    shown = get(client, job_id).json()
    assert (shown["state"], shown["reason"], shown["log_tail"], shown["run_s"]) == ("failed", "memory", "killed", 42)
    assert shown["finished"] is not None and shown["eta_s"] is None and shown["position"] is None


def test_another_tenants_job_answers_404_and_reveals_nothing(client, database):
    theirs = queued(client, add_project(database, B), tenant=B)
    for answer in (get(client, theirs), get(client, "j_never-existed")):
        assert answer.status_code == 404 and answer.json() == NOT_FOUND
    assert get(client, theirs, tenant=B).status_code == 200


def test_a_job_of_a_deleted_project_is_not_found_and_not_listed(client, database):
    p, other = add_project(database), add_project(database)
    job_id = queued(client, p, key="j1")
    kept = queued(client, other, key="j2")
    claim(database)                           # a running job keeps its row until its worker ends it
    delete_project(database, p)
    assert get(client, job_id).status_code == 404
    assert cancel(client, job_id).status_code == 404
    assert ids(listed(client)) == [kept]
    assert ids(listed(client, project=p)) == []


def test_jobs_are_listed_newest_first_with_their_positions(client, database):
    p = add_project(database)
    first = queued(client, p, key="j1")
    second = queued(client, p, key="j2")
    third = queued(client, p, key="j3")
    answer = listed(client)
    assert ids(answer) == [third, second, first]
    assert [item["position"] for item in answer.json()] == [3, 2, 1]
    assert all(set(item) == FIELDS for item in answer.json())


def test_the_list_holds_only_the_tenants_own_jobs(client, database):
    mine = queued(client, add_project(database, A))
    queued(client, add_project(database, B), tenant=B)
    assert ids(listed(client)) == [mine]
    assert ids(listed(client, tenant=EXAMPLES)) == []


def test_the_list_filters_by_project_and_state(client, database):
    p1, p2 = add_project(database), add_project(database)
    j1 = queued(client, p1, key="j1")
    j2 = queued(client, p2, key="j2")
    j3 = queued(client, p2, key="j3")
    assert ids(listed(client, project=p1)) == [j1]
    assert ids(listed(client, project=p2)) == [j3, j2]
    claim(database)
    end(database, j1, "done", run_s=3)
    claim(database)
    assert ids(listed(client, state="done")) == [j1]
    assert ids(listed(client, state="running")) == [j2]
    assert ids(listed(client, state="queued")) == [j3]
    assert ids(listed(client, state="failed")) == []
    assert ids(listed(client, project=p2, state="running")) == [j2]
    assert ids(listed(client, project="p_never-existed")) == []


def test_an_unknown_state_or_time_is_a_bad_request(client, database):
    for answer in (listed(client, state="finished"), listed(client, changed_since="yesterday")):
        assert answer.status_code == 400 and answer.json()["error"]["code"] == "bad_request"


def test_changed_since_lists_jobs_created_started_or_finished_since_and_keeps_unfinished(client, database):
    p = add_project(database)
    old_done, old_failed, waiting, running = (queued(client, p, key=f"j{i}") for i in range(4))
    hour_ago = datetime.now(UTC) - timedelta(hours=1)
    with database.begin() as connection:
        for job_id in (old_done, old_failed, waiting, running):
            connection.execute(job.update().where(job.c.id == job_id).values(created=hour_ago))
    claim(database), claim(database)
    end(database, old_done, "done", started=hour_ago, finished=hour_ago + timedelta(minutes=1))
    end(database, old_failed, "failed", reason="study_error", started=hour_ago)          # finished now
    claim(database)
    since = (datetime.now(UTC) - timedelta(minutes=5)).isoformat()
    assert set(ids(listed(client, changed_since=since))) == {old_failed, waiting, running}
    later = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    assert set(ids(listed(client, changed_since=later))) == {waiting, running}
    assert set(ids(listed(client, changed_since=(hour_ago - timedelta(seconds=1)).isoformat()))) == {
        old_done, old_failed, waiting, running}


def test_changed_since_keeps_a_queued_and_a_running_job(client, database):
    p = add_project(database)
    job_id = queued(client, p)
    later = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    assert ids(listed(client, changed_since=later)) == [job_id]
    claim(database)
    assert ids(listed(client, changed_since=later)) == [job_id]


# ---------- cancel


def test_a_queued_job_is_cancelled_at_once_and_never_started(client, database):
    p = add_project(database)
    job_id = queued(client, p)
    answer = cancel(client, job_id)
    assert answer.status_code == 200
    shown = answer.json()
    assert set(shown) == FIELDS
    assert shown["state"] == "cancelled" and shown["started"] is None and shown["run_s"] is None
    assert shown["finished"] is not None and shown["position"] is None
    assert row(database, job_id).cancel_requested is False
    assert claim(database) is None
    assert get(client, job_id).json()["state"] == "cancelled"


def test_a_running_job_is_asked_to_stop(client, database):
    p = add_project(database)
    job_id = queued(client, p)
    claim(database)
    assert get(client, job_id).json()["cancel_requested"] is False
    shown = cancel(client, job_id).json()
    assert shown["state"] == "running" and shown["started"] is not None and shown["cancel_requested"] is True
    assert row(database, job_id).cancel_requested is True
    assert get(client, job_id).json()["cancel_requested"] is True             # web shows it is being stopped
    assert listed(client).json()[0]["cancel_requested"] is True
    assert cancel(client, job_id).status_code == 200          # asking twice is fine
    end(database, job_id, "cancelled", run_s=5)
    assert get(client, job_id).json()["state"] == "cancelled"


def test_a_cancel_that_meets_a_claim_asks_the_running_job_to_stop(client, database):
    p = add_project(database)
    job_id = queued(client, p)
    started = threading.Event()
    with database.connect() as connection, ThreadPoolExecutor(1) as pool:
        assert queue.claim(connection, "w1").id == job_id             # the claim holds the row until it commits
        waiting = pool.submit(lambda: (started.set(), cancel(client, job_id))[1])
        started.wait()
        time.sleep(0.3)
        assert not waiting.done()
        connection.commit()
        answer = waiting.result(timeout=10)
    assert answer.status_code == 200 and answer.json()["state"] == "running"
    stored = row(database, job_id)
    assert stored.state == "running" and stored.cancel_requested is True


@pytest.mark.parametrize("state", ["done", "failed", "cancelled"])
def test_cancelling_a_finished_job_answers_409(client, database, state):
    p = add_project(database)
    job_id = queued(client, p)
    if state == "cancelled":
        cancel(client, job_id)
    else:
        claim(database)
        end(database, job_id, state, reason="memory" if state == "failed" else None)
    answer = cancel(client, job_id)
    assert answer.status_code == 409 and answer.json()["error"]["code"] == "finished"
    assert get(client, job_id).json()["state"] == state


def test_cancelling_another_tenants_job_answers_404_and_changes_nothing(client, database):
    theirs = queued(client, add_project(database, B), tenant=B)
    answer = cancel(client, theirs)
    assert answer.status_code == 404 and answer.json() == NOT_FOUND
    assert cancel(client, "j_never-existed").json() == NOT_FOUND
    assert row(database, theirs).state == "queued"


def test_the_examples_jobs_cannot_be_cancelled(client, database):
    answer = cancel(client, "j_any", tenant=EXAMPLES)
    assert answer.status_code == 400 and answer.json()["error"]["code"] == "bad_request"


# ---------- S-8 (D-B-5): the other projects it compares, all of the job's own tenant


def test_s8_names_the_projects_it_compares(client, database):
    own, other = add_project(database, versions=2), add_project(database, name="other")
    compared = [{"project": other, "version": 1}, {"project": own, "version": 2}]
    job_id = queued(client, own, study="S-8", compare=compared)
    assert row(database, job_id).compare == compared
    assert get(client, job_id).json()["compare"] == compared
    assert listed(client).json()[0]["compare"] == compared


def test_s8_needs_another_project_or_version_to_compare(client, database):
    own = add_project(database)
    for change in ({}, {"compare": []}, {"compare": [{"project": own, "version": 1}]}):
        answer = create(client, own, study="S-8", **change)
        assert answer.status_code == 400 and answer.json()["error"]["details"][0]["path"].startswith("compare")
    assert count(database) == 0


def test_a_pack_named_twice_is_a_bad_request(client, database):
    own, other = add_project(database), add_project(database)
    twice = [{"project": other, "version": 1}, {"project": other, "version": 1}]
    answer = create(client, own, study="S-8", compare=twice)
    assert answer.status_code == 400 and answer.json()["error"]["details"][0]["path"] == "compare.1"


@pytest.mark.parametrize("compare", [[{"project": "p_other", "version": 1}], []])
def test_only_s8_compares(client, database, compare):
    own, other = add_project(database), add_project(database)
    compare = [{**item, "project": other} for item in compare]
    answer = create(client, own, study="S-1", compare=compare)       # an empty list too
    assert answer.status_code == 400 and answer.json()["error"]["details"][0]["path"] == "compare"
    assert count(database) == 0


def test_compare_null_is_no_compare(client, database):
    own = add_project(database)
    job_id = queued(client, own, study="S-1", compare=None)
    assert get(client, job_id).json()["compare"] is None


def test_s8_refuses_corner_all(client, database):
    own, other = add_project(database), add_project(database)
    answer = create(client, own, study="S-8", corner="all", compare=[{"project": other, "version": 1}])
    assert answer.status_code == 400 and count(database) == 0


def test_s8_compares_only_the_tenants_own_projects(client, database):
    own, theirs = add_project(database), add_project(database, B)
    gone, short = add_project(database), add_project(database)
    delete_project(database, gone)
    for item in ({"project": theirs, "version": 1}, {"project": gone, "version": 1},
                 {"project": short, "version": 2}, {"project": "p_never-existed", "version": 1}):
        answer = create(client, own, study="S-8", compare=[item])
        assert answer.status_code == 404 and answer.json() == NOT_FOUND
    assert count(database) == 0
