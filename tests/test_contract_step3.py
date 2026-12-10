"""J-12: the contract tests of build step 3 (BACKEND.md §10), and the checklist of where each case lives.

Against the app and a real worker on one test database and one data folder: a job is queued through
`POST /v1/jobs`, run by `Worker.run_once` (the real S-1 on the made-up `demo-mesh-6`, or a stand-in where a study
must outlast its limit), then read back through the job, run and file calls. Every answer here is checked against
`contract/openapi.yaml` by the client itself (`Checked`), whatever its status. The row's cases:

| Case (J-12 row, reference `test_engine_fake.py`)   | Where                                                    |
|----------------------------------------------------|----------------------------------------------------------|
| every answer validates against the contract        | here: `test_a_walk_through_step_3_answers_as_the_contract_says`; `test_jobs` and `test_runs` check every answer too |
| `test_job_lifecycle`                               | here, with a real worker; `test_jobs` on the engine's clock |
| `test_queue_positions`                             | `test_jobs`                                              |
| `test_create_job_idempotent`                       | `test_jobs`                                              |
| `test_cancel_queued`                               | `test_jobs`                                              |
| `test_cancel_running`                              | `test_jobs` (the call), `test_worker` (the worker kills the study) |
| `test_cancel_finished_answers_409`                 | `test_jobs`                                              |
| `test_study_not_ready_answers_422`                 | `test_jobs`                                              |
| `test_missing_version_answers_404`                 | `test_jobs`                                              |
| `test_bad_seeds_answers_400`                       | `test_jobs`                                              |
| `test_list_jobs_filters`                           | `test_jobs`                                              |
| `test_list_jobs_changed_since_keeps_unfinished`    | `test_jobs`                                              |
| `test_done_run_detail`                             | here                                                     |
| `test_run_of_another_project_answers_404`          | here                                                     |
| `test_a_run_is_stopped_at_run_max_s`               | here                                                     |
| wrong tenant 404 on every job, run and file call   | here: `test_wrong_tenant_answers_404`                    |

`test_the_checklist_points_at_tests_that_exist` keeps the table honest. Needs PostgreSQL. Every worker made here is
stopped after its test, which stops any study it started.
"""
from __future__ import annotations

import importlib
import re
import sys
from pathlib import Path

import contract_tools
import pytest
from conftest import TOKEN, dev_settings
from fastapi.testclient import TestClient

from engine.app import create_app
from engine.storage import Storage
from engine.worker import Worker, study_argv
from qmemory_sim.packs import TEXT_FILES

A = "0b6f3d0e-5a51-4f0c-9d0e-3c1b2a4d5e6f"
B = "7c2e9a41-1d3b-4e8f-a6c5-9b0d2f4e6a81"
TESTS = Path(__file__).resolve().parent
PACKS = TESTS / "packs"
NOT_FOUND = {"error": {"code": "not_found", "message": "Not found"}}
NEVER_JOB = "j_" + "0" * 32
NEVER_RUN = "2026-01-01T00-00_s1_nothing_nominal"
NEVER_PROJECT = "p_never-existed"

#: The calls of build step 3.
STEP3 = {
    ("POST", "/v1/jobs"),
    ("GET", "/v1/jobs"),
    ("GET", "/v1/jobs/{job_id}"),
    ("POST", "/v1/jobs/{job_id}/cancel"),
    ("GET", "/v1/runs"),
    ("GET", "/v1/runs/{run_id}"),
    ("GET", "/v1/runs/{run_id}/files/{name}"),
}

#: The checklist: each case of the row and of the reference that another file already covers.
ELSEWHERE = {
    "test_job_lifecycle": ["test_jobs::test_a_new_job_is_queued_with_its_place_in_the_queue",
                           "test_jobs::test_a_running_job_shows_its_run_time_progress_and_run_id",
                           "test_jobs::test_a_finished_job_shows_how_it_ended",
                           "test_contract_step3::test_job_lifecycle"],
    "test_queue_positions": ["test_jobs::test_a_new_job_is_queued_with_its_place_in_the_queue",
                             "test_jobs::test_jobs_are_listed_newest_first_with_their_positions"],
    "test_create_job_idempotent": ["test_jobs::test_a_repeated_key_returns_the_first_job_and_queues_nothing",
                                   "test_jobs::test_a_repeated_key_still_answers_queued_with_a_position_after_the_job_started",
                                   "test_jobs::test_two_requests_with_one_key_at_once_queue_one_job"],
    "test_cancel_queued": ["test_jobs::test_a_queued_job_is_cancelled_at_once_and_never_started"],
    "test_cancel_running": ["test_jobs::test_a_running_job_is_asked_to_stop",
                            "test_worker::test_cancel_requested_kills_the_whole_group_and_ends_cancelled_with_no_run_folder"],
    "test_cancel_finished_answers_409": ["test_jobs::test_cancelling_a_finished_job_answers_409"],
    "test_study_not_ready_answers_422": ["test_jobs::test_a_study_not_ready_answers_422_naming_the_missing_keys"],
    "test_missing_version_answers_404": ["test_jobs::test_an_unknown_project_or_version_answers_404"],
    "test_bad_seeds_answers_400": ["test_jobs::test_seeds_or_a_time_limit_under_one_is_a_bad_request"],
    "test_list_jobs_filters": ["test_jobs::test_the_list_filters_by_project_and_state"],
    "test_list_jobs_changed_since_keeps_unfinished": [
        "test_jobs::test_changed_since_lists_jobs_created_started_or_finished_since_and_keeps_unfinished",
        "test_jobs::test_changed_since_keeps_a_queued_and_a_running_job"],
    "test_done_run_detail": ["test_contract_step3::test_done_run_detail"],
    "test_run_of_another_project_answers_404": ["test_contract_step3::test_run_of_another_project_answers_404"],
    "test_a_run_is_stopped_at_run_max_s": ["test_contract_step3::test_a_run_is_stopped_at_run_max_s"],
    "wrong tenant 404 on every job, run and file call": ["test_contract_step3::test_wrong_tenant_answers_404"],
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
def storage(tmp_path):
    return Storage(tmp_path / "data")


@pytest.fixture
def api(database, database_url, storage):
    app = create_app(dev_settings(QTWIN_ENGINE_DATABASE_URL=database_url, QTWIN_DATA=str(storage.root)))
    app.state.db = database
    return Checked(app, headers={"Authorization": f"Bearer {TOKEN}"})


#: A study that runs until it is stopped (`tests/worker_study.py`, mode `wait`: it ends by itself after 30 s).
SLOW = [sys.executable, str(TESTS / "worker_study.py"), "--mode", "wait"]


@pytest.fixture
def worker(database, database_url, storage):
    """One worker slot on the test database and the app's data folder, stopped after the test. `slow` makes every
    study the stand-in that waits."""
    made = []

    def make(slow=False):
        settings = dev_settings(QTWIN_ENGINE_DATABASE_URL=database_url, QTWIN_DATA=str(storage.root),
                                QTWIN_WORKER_SLOTS="1", QTWIN_WORKER_CORES="1", QTWIN_WORKER_HEARTBEAT_S="1",
                                QTWIN_WORKER_LOST_S="5")
        w = Worker(settings, database, storage, study_argv=(lambda study: SLOW) if slow else study_argv,
                   host="testhost", pid=4343, poll_s=0.05, progress_s=0.05, stop_grace_s=1, memory_events=None)
        w.register()
        made.append(w)
        return w

    yield make
    for each in made:
        each.stop()


# --------------------------------------------------------------------------- made-up packs and the calls


def good() -> dict[str, str]:
    """demo-mesh-6 asking for ideal calibration, which is installed: no warning."""
    files = {key: (PACKS / "demo-mesh-6" / file).read_text(encoding="utf-8") for key, file in TEXT_FILES.items()}
    files["design"] = re.sub(r"(?m)^calibration:.*$", "calibration: {method: ideal}", files["design"])
    return files


def a_project(api, tenant=A, key="k-p", name="mesh") -> str:
    """A project with version 1 saved, through the calls of step 2."""
    made = api.post("/v1/projects", json={"tenant": tenant, "idempotency_key": key, "name": name, "from": "blank"})
    assert made.status_code == 201, made.text
    project_id = made.json()["project_id"]
    saved = api.post(f"/v1/projects/{project_id}/versions",
                     json={"tenant": tenant, "idempotency_key": key + "-v1", "files": good()})
    assert saved.status_code == 201, saved.text
    return project_id


def job_body(project_id, key="k-j", tenant=A, study="S-1", corner="nominal", seeds=7, run_max_s=600, **more):
    return {"tenant": tenant, "project": project_id, "pack_version": 1, "idempotency_key": key, "study": study,
            "corner": corner, "seeds": seeds, "options": {}, "limits": {"run_max_s": run_max_s}, **more}


def queue(api, project_id, **more) -> str:
    answer = api.post("/v1/jobs", json=job_body(project_id, **more))
    assert answer.status_code == 201, answer.text
    return answer.json()["job_id"]


def get_job(api, job_id, tenant=A):
    return api.get(f"/v1/jobs/{job_id}", params={"tenant": tenant})


def runs(api, tenant=A, **filters):
    return api.get("/v1/runs", params={"tenant": tenant, **filters})


def get_run(api, run_id, project_id, tenant=A):
    return api.get(f"/v1/runs/{run_id}", params={"tenant": tenant, "project": project_id})


def run_file(api, run_id, project_id, name, tenant=A):
    return api.get(f"/v1/runs/{run_id}/files/{name}", params={"tenant": tenant, "project": project_id})


def a_done_run(api, worker, project_id, **more) -> tuple[str, str]:
    """Queue a job on the project, run it with the worker, and return its job id and run id."""
    job_id = queue(api, project_id, **more)
    assert worker().run_once(0) == job_id
    done = get_job(api, job_id).json()
    assert done["state"] == "done", done["log_tail"]
    return job_id, done["run_id"]


def same_as_never(answer, never, what):
    assert answer.status_code == never.status_code == 404, (what, answer.status_code, never.status_code)
    assert answer.json() == never.json() == NOT_FOUND, what
    assert answer.headers.get("content-length") == never.headers.get("content-length"), what


# --------------------------------------------------------------------------- the checklist


def test_every_step3_call_is_in_the_contract():
    assert contract_tools.calls() >= STEP3


@pytest.mark.parametrize("case", sorted(ELSEWHERE))
def test_the_checklist_points_at_tests_that_exist(case):
    for where in ELSEWHERE[case]:
        module, name = where.split("::")
        assert callable(getattr(importlib.import_module(module), name, None)), where


# --------------------------------------------------------------------------- every answer validates


def test_a_walk_through_step_3_answers_as_the_contract_says(api, worker):
    p = a_project(api)
    assert api.post("/v1/jobs", json=job_body(p, seeds=0)).status_code == 400
    assert api.post("/v1/jobs", json=job_body(NEVER_PROJECT)).status_code == 404
    assert api.post("/v1/jobs", json=job_body(p, study="S-6")).status_code == 422
    assert api.post("/v1/jobs", json=job_body(p), headers={"Authorization": "Bearer wrong"}).status_code == 401
    job_id, run_id = a_done_run(api, worker, p)
    assert get_job(api, job_id).status_code == 200
    assert get_job(api, NEVER_JOB).status_code == 404
    assert [j["job_id"] for j in api.get("/v1/jobs", params={"tenant": A}).json()] == [job_id]
    assert api.get("/v1/jobs", params={"tenant": A, "state": "nothing"}).status_code == 400
    assert api.post(f"/v1/jobs/{job_id}/cancel", json={"tenant": A}).status_code == 409
    waiting = queue(api, p, key="k-2")
    assert api.post(f"/v1/jobs/{waiting}/cancel", json={"tenant": A}).json()["state"] == "cancelled"
    assert api.post(f"/v1/jobs/{NEVER_JOB}/cancel", json={"tenant": A}).status_code == 404

    assert [r["run_id"] for r in runs(api, project=p).json()] == [run_id]
    assert runs(api, tenant="not a tenant").status_code == 400
    detail = get_run(api, run_id, p)
    assert detail.status_code == 200
    assert api.get(f"/v1/runs/{run_id}", params={"tenant": A}).status_code == 400       # project is required
    assert get_run(api, NEVER_RUN, p).status_code == 404
    for item in detail.json()["files"]:
        assert run_file(api, run_id, p, item["name"]).status_code == 200
    assert run_file(api, run_id, p, "fig_none.svg").status_code == 404

    assert {(m, path) for m, path, _ in api.seen} >= STEP3
    assert {s for m, path, s in api.seen if (m, path) in STEP3} == {200, 201, 400, 401, 404, 409, 422}


# --------------------------------------------------------------------------- the reference's cases


def test_job_lifecycle(api, worker):
    """Queued with its place, then done with a run id, a run time and no reason; the run is listed once."""
    p = a_project(api)
    job_id = queue(api, p)
    queued = get_job(api, job_id).json()
    assert (queued["state"], queued["position"], queued["started"], queued["finished"]) == ("queued", 1, None, None)
    assert runs(api).json() == []
    assert worker().run_once(0) == job_id
    done = get_job(api, job_id).json()
    assert (done["state"], done["progress"], done["reason"], done["log_tail"]) == ("done", 1.0, None, None)
    assert done["run_id"] and done["started"] and done["finished"] and isinstance(done["run_s"], int)
    assert done["position"] is None and done["eta_s"] is None
    assert [r["run_id"] for r in runs(api).json()] == [done["run_id"]]
    assert get_job(api, job_id).json()["run_id"] == done["run_id"]          # written once


def test_done_run_detail(api, worker, storage):
    """S-1 on the made-up 6-mode pack, through the worker; the run read back through the run and file calls."""
    p = a_project(api, name="mesh-a")
    _, run_id = a_done_run(api, worker, p, seeds=7)

    assert [r["run_id"] for r in runs(api, project=p).json()] == [run_id]
    assert runs(api, study="S-2").json() == [] and runs(api, corner="weak").json() == []

    run = get_run(api, run_id, p).json()
    attrs = run["attributes"]
    assert (attrs["run_id"], attrs["project"], attrs["study"], attrs["corner"]) == (run_id, p, "S-1", "nominal")
    # S-1 is deterministic: it ignores `--seeds` and writes 1 (the reference's fake echoes the job's 7)
    assert attrs["pack_version"] == 1 and attrs["seeds"] == 1 and attrs["adapter"] == "generic_specs"
    assert attrs["evidence_label"] and attrs["state"] == "done"
    assert [g["gate"] for g in run["gates"]] == ["G1"]           # demo-mesh-6 gates.yaml: only G1 is for S-1
    # the pack is named after the project (C-08: the job's pack folder takes the project's name)
    assert run["gates"][0]["pack"] == "mesh-a" and run["gates"][0]["status"]
    assert run["compare"] is None and run["summary"]["chart"]["kind"] == "bars"

    md = run["report_md"]
    assert f"Worst evidence label: **{attrs['evidence_label']}**" in md
    assert "mesh-a" in md and "<" not in md and "{" not in md

    names = {f["name"] for f in run["files"]}
    assert {"results.csv", "results.h5", "run.log"} <= names and any(n.startswith("fig_") for n in names)
    folder = storage.run_dir(A, p, "s1", run_id)
    for item in run["files"]:
        answer = run_file(api, run_id, p, item["name"])
        assert answer.status_code == 200 and answer.content == (folder / item["name"]).read_bytes()
        assert len(answer.content) == item["bytes"]
    svg = next(n for n in names if n.endswith(".svg"))
    assert b"<svg" in run_file(api, run_id, p, svg).content
    assert run_file(api, run_id, p, "fig_S-2.svg").status_code == 404


def test_run_of_another_project_answers_404(api, worker):
    p1 = a_project(api, key="k1")
    p2 = a_project(api, key="k2")
    _, run_id = a_done_run(api, worker, p1)
    for name in ("results.h5", "results.csv", "run.log"):
        assert run_file(api, run_id, p1, name).status_code == 200
        same_as_never(run_file(api, run_id, p2, name), run_file(api, NEVER_RUN, p2, name), name)
    same_as_never(get_run(api, run_id, p2), get_run(api, NEVER_RUN, p2), "the run")
    assert runs(api, project=p2).json() == []


def test_a_run_is_stopped_at_run_max_s(api, worker, storage):
    """The engine stops a run at its run_max_s (B§3.4): failed, time_limit, run_s is the limit, the log says so,
    and no run is written (here a study that would run on, stopped at 1 s)."""
    p = a_project(api)
    job_id = queue(api, p, key="k-limit", run_max_s=1)
    assert worker(slow=True).run_once(0) == job_id
    job = get_job(api, job_id).json()
    assert (job["state"], job["reason"], job["run_s"], job["run_id"]) == ("failed", "time_limit", 1, None)
    assert "time limit of 1 s" in job["log_tail"]
    assert runs(api, project=p).json() == []
    assert not (storage.results_dir(A, p) / "s1").exists() or not list((storage.results_dir(A, p) / "s1").iterdir())


def test_an_s8_run_compares_two_projects_through_the_calls(api, worker):
    """S-8 (D-B-5, J-02): queued through the call with `compare`, run by the worker, read back with its `compare`."""
    p1 = a_project(api, key="k1", name="mesh-a")
    p2 = a_project(api, key="k2", name="mesh-b")
    _, first = a_done_run(api, worker, p1, key="k-s1-a")
    _, second = a_done_run(api, worker, p2, key="k-s1-b")
    job_id, run_id = a_done_run(api, worker, p1, key="k-s8", study="S-8",
                                compare=[{"project": p2, "version": 1}])
    assert get_job(api, job_id).json()["compare"] == [{"project": p2, "version": 1}]
    run = get_run(api, run_id, p1).json()
    assert run["attributes"]["study"] == "S-8" and run["compare"]["packs"] == ["mesh-a", "mesh-b"]
    assert all(isinstance(db, float) for db in run["compare"]["fibre_to_fibre_db"])
    assert {row["pack"] for row in run["gates"]} == {"mesh-a", "mesh-b"}
    assert [r["run_id"] for r in runs(api, study="S-8").json()] == [run_id]
    assert {first, second} <= set(run["attributes"]["source_runs"])


# --------------------------------------------------------------------------- one workspace, one tenant


def test_wrong_tenant_answers_404(api, worker, database):
    """Every job, run and file call under B on A's job, project or run answers as for one that never existed;
    B's lists are empty; nothing of A's changes."""
    p = a_project(api)
    done_job, run_id = a_done_run(api, worker, p)
    waiting = queue(api, p, key="k-wait")
    own = a_project(api, tenant=B, key="k-b")              # B's own project, to name A's in a comparison
    files = [f["name"] for f in get_run(api, run_id, p).json()["files"]]

    by_id = {
        "read a done job": lambda j: get_job(api, j, tenant=B),
        "cancel a done job": lambda j: api.post(f"/v1/jobs/{j}/cancel", json={"tenant": B}),
    }
    for what, call in by_id.items():
        same_as_never(call(done_job), call(NEVER_JOB), what)
    for what, call in {"read a queued job": by_id["read a done job"],
                       "cancel a queued job": by_id["cancel a done job"]}.items():
        same_as_never(call(waiting), call(NEVER_JOB), what)

    on_project = {
        "queue a job on A's project": lambda pid: api.post("/v1/jobs", json=job_body(pid, tenant=B, key="k-x")),
        "queue under A's key": lambda pid: api.post("/v1/jobs", json=job_body(pid, tenant=B)),
        "compare A's project from B's": lambda pid: api.post("/v1/jobs", json=job_body(
            own, tenant=B, key="k-c", study="S-8", compare=[{"project": pid, "version": 1}])),
        "read A's run": lambda pid: get_run(api, run_id, pid, tenant=B),
        **{f"read {name}": (lambda pid, name=name: run_file(api, run_id, pid, name, tenant=B)) for name in files},
    }
    for what, call in on_project.items():
        same_as_never(call(p), call(NEVER_PROJECT), what)
    # B naming its own project cannot reach A's run either
    same_as_never(get_run(api, run_id, own, tenant=B), get_run(api, NEVER_RUN, own, tenant=B), "A's run, B's project")
    for name in files:
        same_as_never(run_file(api, run_id, own, name, tenant=B), run_file(api, NEVER_RUN, own, name, tenant=B), name)

    assert api.get("/v1/jobs", params={"tenant": B}).json() == []
    assert api.get("/v1/jobs", params={"tenant": B, "project": p}).json() == []
    assert runs(api, tenant=B).json() == [] and runs(api, tenant=B, project=p).json() == []

    # nothing of A's changed
    assert get_job(api, waiting).json()["state"] == "queued" and not get_job(api, waiting).json()["started"]
    assert get_job(api, done_job).json()["state"] == "done"
    assert [r["run_id"] for r in runs(api).json()] == [run_id]
    assert {j["job_id"] for j in api.get("/v1/jobs", params={"tenant": A}).json()} == {done_job, waiting}
    assert {(m, path) for m, path, s in api.seen if s == 404} == STEP3 - {("GET", "/v1/jobs"), ("GET", "/v1/runs")}
