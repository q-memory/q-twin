"""W-02: web's own cases, run over HTTP against the engine (BACKEND.md §10, "Web's cases").

Web keeps two test files for its engine client: one that checks every answer of its mock against the contract, and
one that checks the mock's behaviour. Each case of either that is about the engine's behaviour is written here once,
under the same name, against the app on the test database, with a real `Worker` (`run_once`) where a run is needed
and the made-up packs (`fixtures/engine/examples/`, `tests/packs/`). Every answer is checked against
`contract/openapi.yaml` by the client itself (`Checked`), whatever its status.

Where the engine differs from web's mock on purpose (the "For W-02" notes of the board), a case is written to the
engine's behaviour and the line carries a comment `# web: <what web must change>`, so the list for web is here in
the code. A case that only tests the mock itself (its clock knob, its store file, its in-memory objects, its
`fake_outcome` option, its answer templates) is not repeated: `SKIPPED` says why for each, and
`test_every_reference_case_is_here_or_skipped` keeps the two lists honest.

Studies the tests need to hold still are stand-ins chosen through the worker's `study_argv` seam:
`tests/worker_study.py` (`wait`: runs until stopped; `fail`: exits with an error) and `tests/web_case_study.py`
(waits twice, then runs the real study). Needs PostgreSQL. Every worker made here is stopped after its test, which
stops any study it started; every stand-in also ends by itself.
"""
from __future__ import annotations

import io
import re
import shutil
import sys
import threading
import time
import uuid
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import contract_tools
import jsonschema
import pytest
import sqlalchemy as sa
from conftest import TOKEN, dev_settings
from route_tools import operations
from test_contract_step3 import NOT_FOUND, Checked

from engine import examples
from engine.api.jobs import ID_PREFIX as JOB_PREFIX
from engine.app import create_app
from engine.storage import RUN_FILE, Storage
from engine.tables import job
from engine.worker import Worker, study_argv, study_module
from qmemory_sim.packs import TEXT_FILES

A = "0b6f3d0e-5a51-4f0c-9d0e-3c1b2a4d5e6f"
B = "7c2e9a41-1d3b-4e8f-a6c5-9b0d2f4e6a81"
EXAMPLES = "_examples"
TESTS = Path(__file__).resolve().parent
PACKS = TESTS / "packs"
MASTERS = TESTS.parent / "fixtures" / "engine" / "examples"
NAMES = ["demo-mesh-16", "demo-mesh-6"]
WAIT = 30

#: The two calls the engine does not serve before product version 0.0.2 (F-04).
SOURCES = {("GET", "/v1/sources"), ("GET", "/v1/sources/{id}/versions/{version}")}

#: The cases of web's two reference files that are not repeated here, and why: each tests the mock itself.
SKIPPED = {
    # test_engine_contract.py
    "test_every_study_has_a_run_template_the_fake_can_fill":
        "the mock's own answer templates (fixtures/engine/runs/); the engine's runs are written by the studies",
    # test_engine_fake.py
    "test_answers_are_copies": "the mock's in-memory objects; over HTTP every answer is a new copy",
    "test_files_passed_in_are_copied": "the mock's in-memory objects; over HTTP a request is a copy",
    "test_form_state_passed_in_is_copied": "the mock's in-memory objects; over HTTP a request is a copy",
    "test_fake_outcome_cancelled_never_finishes": "the mock's `fake_outcome` option; cancelling a running job is "
                                                  "test_cancel_running",
    "test_store_file_is_shared": "the mock's store file; the engine's state is its database",
    "test_store_from_before_gets_its_examples": "the mock's store file; the engine's examples are loaded by the "
                                                "operator (`python -m engine.examples load`)",
}

#: Every case of the two reference files, by name.
REFERENCE_CASES = [
    # test_engine_contract.py
    "test_every_schema_of_the_contract_is_valid", "test_service_fixtures_match_the_contract",
    "test_validate_fixtures_match_the_contract", "test_example_fixtures_match_the_contract",
    "test_source_versions_are_keyed_by_a_listed_source", "test_every_study_has_a_run_template_the_fake_can_fill",
    "test_every_fake_answer_matches_the_contract", "test_every_engine_call_has_a_contract_check",
    # test_engine_fake.py
    "test_wrong_tenant_answers_404", "test_run_of_another_project_answers_404", "test_saved_versions_never_change",
    "test_answers_are_copies", "test_files_passed_in_are_copied", "test_form_state_is_kept",
    "test_form_state_passed_in_is_copied", "test_create_project_idempotent", "test_save_version_idempotent",
    "test_invalid_save_is_not_remembered", "test_create_job_idempotent", "test_validation_rule",
    "test_validate_refuses_wrong_file_set", "test_project_sources", "test_rename_project", "test_job_lifecycle",
    "test_queue_positions", "test_done_run_detail", "test_gates_match_study_lists",
    "test_every_ready_study_report_is_filled_in", "test_job_s_zero_finishes_at_once", "test_cancel_queued",
    "test_cancel_running", "test_cancel_finished_answers_409", "test_fake_outcome_cancelled_never_finishes",
    "test_failed_with_reason", "test_unknown_failure_reason_is_study_error", "test_study_not_ready_answers_422",
    "test_missing_version_answers_404", "test_bad_seeds_answers_400", "test_list_jobs_filters",
    "test_list_jobs_changed_since_keeps_unfinished", "test_examples", "test_examples_tenant_serves_runs",
    "test_examples_have_two_versions_corner_verdicts_and_jobs", "test_usage", "test_archive", "test_delete_project",
    "test_delete_tenant", "test_store_file_is_shared", "test_store_from_before_gets_its_examples",
    "test_create_project_key_after_delete", "test_a_run_is_stopped_at_run_max_s",
    "test_a_copy_of_an_example_runs_with_the_examples_gate_values",
]


# --------------------------------------------------------------------------- studies through the worker's seam


def real(study: str) -> list[str]:
    return study_argv(study)


def waits(study: str) -> list[str]:
    """Runs until the worker stops it (or 30 s)."""
    return [sys.executable, str(TESTS / "worker_study.py"), "--mode", "wait"]


def fails(study: str) -> list[str]:
    """Prints some lines and exits with 3."""
    return [sys.executable, str(TESTS / "worker_study.py"), "--mode", "fail"]


def held(study: str) -> list[str]:
    """Waits for `go-1`, shows progress 0.5 and waits for `go-2`, then runs the real study."""
    return [sys.executable, str(TESTS / "web_case_study.py"), "--then", study_module(study)]


# --------------------------------------------------------------------------- fixtures


@pytest.fixture
def storage(tmp_path):
    return Storage(tmp_path / "data")


@pytest.fixture
def api(database, database_url, storage):
    app = create_app(dev_settings(QTWIN_ENGINE_DATABASE_URL=database_url, QTWIN_DATA=str(storage.root)))
    app.state.db = database
    return Checked(app, headers={"Authorization": f"Bearer {TOKEN}"})


@pytest.fixture
def loaded(database):
    """The two made-up examples loaded as the operator loads them."""
    assert [item.outcome for item in examples.load(database, MASTERS)] == ["saved", "saved"]
    return MASTERS


@pytest.fixture
def worker(database, database_url, storage):
    """Make worker slots on the test database and the app's data folder; `background` runs one job in a thread.
    Every worker is stopped after the test (which stops its study) and every thread joined."""
    made: list[Worker] = []
    threads: list[threading.Thread] = []

    def make(argv=real):
        settings = dev_settings(QTWIN_ENGINE_DATABASE_URL=database_url, QTWIN_DATA=str(storage.root),
                                QTWIN_WORKER_SLOTS="1", QTWIN_WORKER_CORES="1", QTWIN_WORKER_HEARTBEAT_S="1",
                                QTWIN_WORKER_LOST_S="5")
        w = Worker(settings, database, storage, study_argv=argv, host="webcases", pid=6100 + len(made),
                   poll_s=0.05, progress_s=0.05, stop_grace_s=1, memory_events=None)
        w.register()
        made.append(w)
        return w

    def background(argv=held) -> threading.Thread:
        thread = threading.Thread(target=make(argv).run_once, args=(0,), daemon=True)
        thread.start()
        threads.append(thread)
        return thread

    make.background = background
    yield make
    for each in made:
        each.stop()
    for thread in threads:
        thread.join(WAIT)
        assert not thread.is_alive()


# --------------------------------------------------------------------------- made-up packs


def example_files(name: str = "demo-mesh-6") -> dict[str, str]:
    return {key: (MASTERS / name / file).read_text(encoding="utf-8") for key, file in TEXT_FILES.items()}


def with_readme(extra: str, name: str = "demo-mesh-6") -> dict[str, str]:
    files = example_files(name)
    files["readme"] += f"\n{extra}\n"
    return files


def good() -> dict[str, str]:
    """demo-mesh-6 asking for ideal calibration, which is installed: no warning."""
    files = example_files()
    files["design"] = re.sub(r"(?m)^calibration:.*$", "calibration: {method: ideal}", files["design"])
    return files


def pack(name: str) -> dict[str, str]:
    return {key: (PACKS / name / file).read_text(encoding="utf-8") for key, file in TEXT_FILES.items()}


#: A pack with an error: gates.yaml does not parse.
WITH_ERRORS = {**good(), "gates": "gates: [unclosed\n"}


# --------------------------------------------------------------------------- the calls, as web's client names them


def ok(answer, status=200):
    assert answer.status_code == status, (answer.status_code, answer.text)
    return answer.json() if answer.content else None


def create_project(api, tenant, key, name, source, files=None):
    body = {"tenant": tenant, "idempotency_key": key, "name": name, "from": source}
    if files is not None:
        body["files"] = files
    return api.post("/v1/projects", json=body)


def new_project(api, tenant=A, key="k-p", source="example:demo-mesh-6", name="demo", files=None) -> str:
    return ok(create_project(api, tenant, key, name, source, files), 201)["project_id"]


def get_project(api, tenant, project):
    return api.get(f"/v1/projects/{project}", params={"tenant": tenant})


def list_projects(api, tenant):
    return ok(api.get("/v1/projects", params={"tenant": tenant}))


def rename_project(api, tenant, project, name):
    return api.patch(f"/v1/projects/{project}", json={"tenant": tenant, "name": name})


def get_version(api, tenant, project, n):
    return api.get(f"/v1/projects/{project}/versions/{n}", params={"tenant": tenant})


def save_version(api, tenant, project, key, files, form_state=None):
    body = {"tenant": tenant, "idempotency_key": key, "files": files}
    if form_state is not None:
        body["form_state"] = form_state
    return api.post(f"/v1/projects/{project}/versions", json=body)


def validate(api, files):
    return api.post("/v1/packs/validate", json={"files": files})


def create_job(api, tenant, project, version, key, study, corner, seeds, run_max_s, **more):
    return api.post("/v1/jobs", json={"tenant": tenant, "project": project, "pack_version": version,
                                      "idempotency_key": key, "study": study, "corner": corner, "seeds": seeds,
                                      "options": {}, "limits": {"run_max_s": run_max_s}, **more})


def queue(api, tenant, project, key="k-j", study="S-1", version=1, seeds=1, corner="nominal", run_max_s=600,
          **more) -> str:
    """The reference's `queue`, with one seed by default (the reference's 20 would only make the runs longer)."""
    return ok(create_job(api, tenant, project, version, key, study, corner, seeds, run_max_s, **more), 201)["job_id"]


def get_job(api, tenant, job_id):
    return api.get(f"/v1/jobs/{job_id}", params={"tenant": tenant})


def cancel_job(api, tenant, job_id):
    return api.post(f"/v1/jobs/{job_id}/cancel", json={"tenant": tenant})


def list_jobs(api, tenant, **filters):
    return ok(api.get("/v1/jobs", params={"tenant": tenant, **filters}))


def list_runs(api, tenant, **filters):
    return ok(api.get("/v1/runs", params={"tenant": tenant, **filters}))


def get_run(api, tenant, project, run_id):
    return api.get(f"/v1/runs/{run_id}", params={"tenant": tenant, "project": project})


def run_file(api, tenant, project, run_id, name):
    return api.get(f"/v1/runs/{run_id}/files/{name}", params={"tenant": tenant, "project": project})


def usage(api, tenant, **dates):
    return ok(api.get(f"/v1/tenants/{tenant}/usage", params=dates))


def archive(api, tenant, project):
    return api.get(f"/v1/tenants/{tenant}/projects/{project}/archive")


def delete_project(api, tenant, project):
    return api.delete(f"/v1/tenants/{tenant}/projects/{project}")


def delete_tenant(api, tenant):
    return api.delete(f"/v1/tenants/{tenant}")


# --------------------------------------------------------------------------- running jobs


def run(worker, job_id, argv=real) -> None:
    """Run the next job with a new worker slot; it must be `job_id`."""
    assert worker(argv).run_once(0) == job_id


def done_run(api, worker, tenant, project, **more) -> tuple[str, str]:
    """Queue a job, run it for real, and return its job id and run id."""
    job_id = queue(api, tenant, project, **more)
    run(worker, job_id)
    finished = ok(get_job(api, tenant, job_id))
    assert finished["state"] == "done", finished["log_tail"]
    return job_id, finished["run_id"]


def wait_for(check, what, timeout=WAIT):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        found = check()
        if found:
            return found
        time.sleep(0.05)
    pytest.fail(f"waited {timeout} s for {what}")


def job_when(api, tenant, job_id, check, what):
    """Read the job until `check` holds for it, and return it."""
    def found():
        now = ok(get_job(api, tenant, job_id))
        return now if check(now) else None

    return wait_for(found, what)


def go(storage, job_id, step: int) -> None:
    """Let the held study (`tests/web_case_study.py`) of a job past its wait `step`."""
    (storage.root / "jobs" / job_id / f"go-{step}").write_text("")


#: A template placeholder left unfilled, as `{pack}` or `{run_id}`.
UNFILLED = re.compile(r"\{[a-z_]+\}")


def a_figure(run: dict) -> str:
    return next(f["name"] for f in run["files"] if f["name"].startswith("fig_"))


def utc(text: str) -> datetime:
    return datetime.fromisoformat(text)


def insert_example_job(database, study="S-1", corner="nominal", version=1, project="demo-mesh-6") -> str:
    """An example's job as `python -m engine.examples run` writes it (`POST /v1/jobs` refuses `_examples`)."""
    job_id = JOB_PREFIX + uuid.uuid4().hex
    with database.begin() as connection:
        connection.execute(job.insert().values(id=job_id, tenant=EXAMPLES, project=project, pack_version=version,
                                               study=study, corner=corner, seeds=1, limits={"run_max_s": 600},
                                               created=sa.func.clock_timestamp()))
    return job_id


# --------------------------------------------------------------------------- the checklist


def test_every_reference_case_is_here_or_skipped():
    here = {name for name, value in globals().items() if name.startswith("test_") and callable(value)}
    assert set(REFERENCE_CASES) - set(SKIPPED) <= here
    assert set(SKIPPED) <= set(REFERENCE_CASES) and not set(SKIPPED) & here
    assert len(REFERENCE_CASES) == len(set(REFERENCE_CASES)) == 8 + 44


# =========================================================================== test_engine_contract.py


def test_every_schema_of_the_contract_is_valid():
    contract = contract_tools.CONTRACT
    for item in contract["paths"].values():
        for method, op in item.items():
            if method not in contract_tools.METHODS:
                continue
            for answer in op["responses"].values():
                if "$ref" in answer:
                    answer = contract["components"]["responses"][answer["$ref"].rsplit("/", 1)[-1]]
                for content in answer.get("content", {}).values():
                    jsonschema.Draft202012Validator.check_schema({"components": contract["components"],
                                                                  **content["schema"]})


@pytest.mark.parametrize("path", ["/v1/health", "/v1/workers", "/v1/registry"])
def test_service_fixtures_match_the_contract(api, worker, path):
    # web: GET /v1/sources is not served before product version 0.0.2 (F-04): do not call it in 0.0.1
    worker()                                                        # one worker row, so the list is not empty
    answer = ok(api.get(path))
    if path == "/v1/workers":
        assert answer and set(answer[0]) == {"id", "state", "job_id", "since"}


@pytest.mark.parametrize("name", ["ok", "warnings", "errors", "draft"])
def test_validate_fixtures_match_the_contract(api, name):
    # web: the engine's answers are computed from the texts; the mock's `fake-validate:` README lines mean nothing
    files = {"ok": good(), "warnings": example_files(),                 # demo-mesh-6 asks for `miller`
             "errors": WITH_ERRORS, "draft": {**good(), "pdk": ""}}[name]
    answer = ok(validate(api, files))
    assert answer["ok"] == (name in ("ok", "warnings"))
    assert bool(answer["warnings"]) == (name == "warnings")


@pytest.mark.parametrize("name", NAMES)
def test_example_fixtures_match_the_contract(api, loaded, name):
    summary = next(e for e in ok(api.get("/v1/examples")) if e["name"] == name)
    # web: `version` is the README front matter's version string
    assert summary["version"] == "1.0"
    assert ok(api.get(f"/v1/examples/{name}"))["files"] == example_files(name)


def test_source_versions_are_keyed_by_a_listed_source(api):
    # web: the two sources calls are in the contract but not served before product version 0.0.2 (F-04)
    served = set(operations(api.app))
    assert SOURCES <= contract_tools.calls() and not SOURCES & served


def operation_ids() -> dict[tuple[str, str], str]:
    return {(m.upper(), path): op["operationId"] for path, item in contract_tools.CONTRACT["paths"].items()
            for m, op in item.items() if m in contract_tools.METHODS}


def walk(api, worker, storage) -> set[tuple[str, str, int]]:
    """The reference's `run_scenario`, call by call, against the engine. Returns every (method, path, status)."""
    ws, other = A, B
    t0 = datetime.now(UTC) - timedelta(minutes=1)

    # 3.1 service, 3.2 registry
    ok(api.get("/v1/health"))
    ok(api.get("/v1/workers"))
    ok(api.get("/v1/registry"))

    # 3.3 projects and packs
    assert list_projects(api, ws) == []
    blank = ok(create_project(api, ws, "k-blank", "blank", "blank"), 201)
    assert blank["current_version"] is None and blank["versions"] == []
    project = ok(create_project(api, ws, "k-ex", "mesh", "example:demo-mesh-6"), 201)
    assert project["current_version"] == 1
    # web: `from: import` is 400 in product version 0.0.1 (when built: 422 `pack_invalid`, nothing created)
    assert create_project(api, ws, "k-imp", "imported", "import", example_files()).status_code == 400
    assert create_project(api, ws, "k-bad", "bad", "nowhere").status_code == 400
    pid = project["project_id"]
    ok(get_project(api, ws, pid))
    assert get_project(api, other, pid).status_code == 404
    # web: a name is a slug (`ProjectName`): "Mesh 6" is 400
    assert rename_project(api, ws, pid, "Mesh 6").status_code == 400
    assert ok(rename_project(api, ws, pid, "mesh-6"))["name"] == "mesh-6"
    assert rename_project(api, other, pid, "x").status_code == 404
    ok(get_version(api, ws, pid, 1))
    assert get_version(api, ws, pid, 99).status_code == 404
    assert ok(save_version(api, ws, pid, "k-v2", example_files(), {"step": 2}), 201)["n"] == 2
    unsaved = ok(save_version(api, ws, pid, "k-v3", {**example_files(), "gates": " "}))
    assert unsaved["saved"] is False and unsaved["validate"]["ok"] is False
    list_projects(api, ws)
    for kind, files in {"ok": good(), "draft": {**good(), "pdk": ""}, "errors": WITH_ERRORS,
                        "warnings": example_files()}.items():
        assert ok(validate(api, files))["ok"] == (kind in ("ok", "warnings")), kind

    # 3.4 jobs
    # web: S-4 is ready on demo-mesh-6 since X-05 (gate G5); S-6 is never ready (422, path `study`)
    assert create_job(api, ws, pid, 2, "k-s6", "S-6", "nominal", 10, 600).status_code == 422
    job_id = queue(api, ws, pid, "k-s1", "S-1", version=2)
    # web: there is no `fake_outcome` option: a job fails for real, here at its time limit
    failing = queue(api, ws, pid, "k-fail", "S-2", version=2, run_max_s=1)
    to_cancel = queue(api, ws, pid, "k-cancel", "S-3", version=2, corner="weak", seeds=5)
    assert ok(get_job(api, ws, job_id))["state"] == "queued"
    assert get_job(api, other, job_id).status_code == 404
    ok(api.get("/v1/health"))
    assert ok(cancel_job(api, ws, to_cancel))["state"] == "cancelled"
    list_jobs(api, ws)
    usage(api, ws)
    run(worker, job_id)
    run(worker, failing, waits)
    done = ok(get_job(api, ws, job_id))
    assert done["state"] == "done" and done["run_id"]
    failed = ok(get_job(api, ws, failing))
    assert failed["state"] == "failed" and failed["reason"] == "time_limit"
    assert cancel_job(api, ws, job_id).status_code == 409
    assert cancel_job(api, ws, to_cancel).status_code == 409
    jobs = list_jobs(api, ws, project=pid, changed_since=t0.isoformat())
    assert {j["state"] for j in jobs} == {"done", "failed", "cancelled"}
    list_jobs(api, ws, state="done")

    # 3.5 runs
    assert [r["run_id"] for r in list_runs(api, ws, project=pid)] == [done["run_id"]]
    detail = ok(get_run(api, ws, pid, done["run_id"]))
    assert "{" not in detail["report_md"]
    assert get_run(api, other, pid, done["run_id"]).status_code == 404
    for f in detail["files"]:
        # web: the run-file name pattern is in the parameter's description now, not `schema.pattern`
        assert RUN_FILE.fullmatch(f["name"]), f["name"]
        body = run_file(api, ws, pid, done["run_id"], f["name"])
        assert body.status_code == 200 and len(body.content) == f["bytes"]
    content = contract_tools.CONTRACT["paths"]["/v1/runs/{run_id}/files/{name}"]["get"]["responses"]["200"]["content"]
    # web: the 200 lists the content types the engine sends, not application/octet-stream
    assert "application/octet-stream" not in content and "image/svg+xml" in content
    # web: the engine serves results.h5 (the mock answers 404)
    assert run_file(api, ws, pid, done["run_id"], "results.h5").status_code == 200

    # 3.6 examples
    listed = ok(api.get("/v1/examples"))
    assert {e["name"] for e in listed} == {"demo-mesh-6", "demo-mesh-16"}
    for e in listed:
        # web: an example has runs only once the operator has run it (`python -m engine.examples run`)
        assert ok(api.get(f"/v1/examples/{e['name']}"))["runs"] == []

    # 3.7 sources: not served before product version 0.0.2 (F-04)

    # 3.8 tenants
    today = datetime.now(UTC).date()
    counted = usage(api, ws, **{"from": str(today - timedelta(days=1)), "to": str(today + timedelta(days=1))})
    # web: usage counts jobs by `started`: the job cancelled while queued never started (the mock counts 3)
    assert counted["runs"] == 2
    zip_answer = archive(api, ws, pid)
    assert zip_answer.status_code == 200
    with zipfile.ZipFile(io.BytesIO(zip_answer.content)) as z:
        assert z.testzip() is None
        assert any(n.endswith("/report.md") for n in z.namelist())
    assert delete_project(api, ws, pid).status_code == 204
    assert get_project(api, ws, pid).status_code == 404
    assert delete_tenant(api, ws).status_code == 204
    assert delete_tenant(api, ws).status_code == 204                 # safe to repeat
    assert list_projects(api, ws) == []
    return api.seen


def test_every_fake_answer_matches_the_contract(api, loaded, worker, storage):
    seen = walk(api, worker, storage)
    assert seen and all(contract_tools.calls() >= {(m, p)} for m, p, _ in seen)


def test_every_engine_call_has_a_contract_check(api, loaded, worker, storage):
    """Every call of the contract but the two sources calls is checked by the walk."""
    seen = {(m, p) for m, p, _ in walk(api, worker, storage)}
    names = operation_ids()
    assert len(names) == 25
    assert {names[c] for c in seen} == {names[c] for c in contract_tools.calls() - SOURCES}


# =========================================================================== test_engine_fake.py: tenancy


def test_wrong_tenant_answers_404(api, loaded, worker):
    p = new_project(api)
    job_id, run_id = done_run(api, worker, A, p)
    figure = a_figure(ok(get_run(api, A, p, run_id)))   # web: figure names come from the study (`files`)
    calls = [
        lambda: get_project(api, B, p),
        lambda: get_version(api, B, p, 1),
        lambda: rename_project(api, B, p, "stolen"),
        lambda: save_version(api, B, p, "k-v", example_files()),
        lambda: create_job(api, B, p, 1, "k-jb", "S-1", "nominal", 20, 600),
        lambda: get_job(api, B, job_id),
        lambda: cancel_job(api, B, job_id),
        lambda: get_run(api, B, p, run_id),
        lambda: run_file(api, B, p, run_id, figure),
        lambda: archive(api, B, p),
    ]
    for call in calls:
        answer = call()
        assert answer.status_code == 404 and answer.json() == NOT_FOUND
    assert list_projects(api, B) == []
    assert list_jobs(api, B) == []
    assert list_runs(api, B) == []
    assert ok(get_project(api, A, p))["name"] == "demo"          # the rename under B changed nothing


def test_run_of_another_project_answers_404(api, loaded, worker):
    p1 = new_project(api, key="k1")
    p2 = new_project(api, key="k2")
    _, run_id = done_run(api, worker, A, p1)
    assert get_run(api, A, p2, run_id).status_code == 404
    assert run_file(api, A, p2, run_id, "results.h5").status_code == 404
    # web: the engine serves results.h5 of the run's own project (the mock answers 404)
    assert run_file(api, A, p1, run_id, "results.h5").status_code == 200


# =========================================================================== immutable versions, form_state


def test_saved_versions_never_change(api, loaded):
    p = new_project(api)
    v1 = ok(get_version(api, A, p, 1))
    changed = with_readme("A second version.")
    assert ok(save_version(api, A, p, "k-v2", changed), 201)["n"] == 2
    assert ok(get_version(api, A, p, 1))["files"] == v1["files"] == example_files()
    assert ok(get_version(api, A, p, 2))["files"] == changed
    assert [v["n"] for v in ok(get_project(api, A, p))["versions"]] == [1, 2]
    assert ok(get_project(api, A, p))["current_version"] == 2
    assert get_version(api, A, p, 3).status_code == 404


def test_form_state_is_kept(api):
    p = new_project(api, source="blank")
    form = {"step": 3, "fields": {"modes": 6, "notes": ["a", "b"]}}
    ok(save_version(api, A, p, "k-v1", example_files(), form_state=form), 201)
    assert ok(get_version(api, A, p, 1))["form_state"] == {"step": 3, "fields": {"modes": 6, "notes": ["a", "b"]}}
    ok(save_version(api, A, p, "k-v2", example_files()), 201)
    assert ok(get_version(api, A, p, 2))["form_state"] is None


# =========================================================================== idempotency


def test_create_project_idempotent(api, loaded):
    first = ok(create_project(api, A, "same", "one", "example:demo-mesh-6"), 201)
    again = ok(create_project(api, A, "same", "other name", "blank"), 201)
    assert again == first
    assert len(list_projects(api, A)) == 1
    # the same key under another tenant is a different request
    assert ok(create_project(api, B, "same", "one", "blank"), 201)["project_id"] != first["project_id"]


def test_save_version_idempotent(api, loaded):
    p = new_project(api)
    first = ok(save_version(api, A, p, "k-v", with_readme("v2")), 201)
    again = ok(save_version(api, A, p, "k-v", with_readme("something else")), 201)
    assert again == first == {"n": 2, "validate": first["validate"]}
    assert len(ok(get_project(api, A, p))["versions"]) == 2
    assert ok(get_version(api, A, p, 2))["files"] == with_readme("v2")


def test_invalid_save_is_not_remembered(api, loaded):
    p = new_project(api)
    # web: a pack with a real error (here gates.yaml does not parse), not the mock's `fake-validate: errors` line
    bad = ok(save_version(api, A, p, "k-v", WITH_ERRORS))
    assert bad["saved"] is False and bad["validate"]["ok"] is False
    assert len(ok(get_project(api, A, p))["versions"]) == 1
    fixed = ok(save_version(api, A, p, "k-v", with_readme("fixed")), 201)
    assert fixed["n"] == 2 and fixed["validate"]["ok"] is True


def test_create_job_idempotent(api, loaded):
    p = new_project(api)
    first = ok(create_job(api, A, p, 1, "k-j", "S-1", "nominal", 20, 600), 201)
    again = ok(create_job(api, A, p, 1, "k-j", "S-2", "weak", 5, 60), 201)
    assert again == first
    assert first["state"] == "queued" and first["position"] >= 1
    assert len(list_jobs(api, A)) == 1


# =========================================================================== validation rule and project sources


def test_validation_rule(api):
    draft = ok(validate(api, {**good(), "bench": "   \n"}))
    # web: an empty file is one error naming the file (the mock gives four)
    assert draft["ok"] is False and len(draft["errors"]) == 1 and draft["errors"][0]["file"] == "bench.yaml"

    errors = ok(validate(api, WITH_ERRORS))   # web: a real error, not the mock's `fake-validate: errors` line
    assert errors["ok"] is False and errors["errors"]

    warnings = ok(validate(api, example_files()))   # web: a real warning (`miller` is not installed)
    assert warnings["ok"] is True and warnings["warnings"] and not warnings["errors"]

    good_answer = ok(validate(api, good()))
    assert good_answer["ok"] is True and not good_answer["errors"] and not good_answer["warnings"]


def test_validate_refuses_wrong_file_set(api):
    files = example_files()
    del files["gates"]
    assert validate(api, files).status_code == 400
    assert validate(api, {**example_files(), "extra": "x"}).status_code == 400
    assert validate(api, {**example_files(), "design": "x" * (256 * 1024 + 1)}).status_code == 400


def test_project_sources(api, loaded):
    from_example = ok(create_project(api, A, "k1", "ex", "example:demo-mesh-6"), 201)
    assert from_example["current_version"] == 1 and from_example["created_from"] == "example:demo-mesh-6"
    assert ok(get_version(api, A, from_example["project_id"], 1))["files"] == example_files()

    blank = ok(create_project(api, A, "k2", "bl", "blank"), 201)
    assert blank["current_version"] is None and blank["versions"] == []

    # web: `from: import` is 400 in product version 0.0.1 and creates nothing (the mock creates the project)
    assert create_project(api, A, "k3", "imp", "import", WITH_ERRORS).status_code == 400
    assert create_project(api, A, "k4", "imp2", "import", example_files("demo-mesh-16")).status_code == 400

    assert create_project(api, A, "k5", "x", "example:no-such-pack").status_code == 400
    assert create_project(api, A, "k6", "x", "somewhere").status_code == 400
    assert create_project(api, A, "k7", "x", "import").status_code == 400
    assert len(list_projects(api, A)) == 2                         # web: 2, as no import is created (the mock: 4)


def test_rename_project(api, loaded):
    p = new_project(api)
    before = utc(ok(get_project(api, A, p))["updated"])
    renamed = ok(rename_project(api, A, p, "renamed"))
    # web: `updated` is the engine's clock at the rename
    assert renamed["name"] == "renamed" and utc(renamed["updated"]) > before
    assert list_projects(api, A)[0]["name"] == "renamed"


# =========================================================================== job lifecycle


def test_job_lifecycle(api, loaded, worker, storage):
    p = new_project(api)
    job_id = queue(api, A, p)

    queued = ok(get_job(api, A, job_id))
    # web: `eta_s` is null while queued (estimated from progress while running only, D-B-23 (3))
    assert queued["state"] == "queued" and queued["position"] == 1 and queued["eta_s"] is None
    assert queued["started"] is None and queued["run_id"] is None

    worker.background(held)
    running = job_when(api, A, job_id, lambda j: j["state"] == "running" and j["run_id"], "the study to start")
    # web: `progress` is null until the study writes its first result, and so is `eta_s`
    assert running["progress"] is None and running["eta_s"] is None and running["position"] is None
    assert utc(running["started"]) >= utc(running["created"]) and isinstance(running["run_s"], int)
    # web: `run_id` is held from the study's start; the run is readable only once the state is `done`
    assert running["run_id"]
    assert get_run(api, A, p, running["run_id"]).status_code == 404

    go(storage, job_id, 1)
    mid = job_when(api, A, job_id, lambda j: j["progress"] == 0.5, "the study's progress")
    assert mid["state"] == "running" and 0 < mid["progress"] < 1 and isinstance(mid["eta_s"], int)
    assert list_runs(api, A) == []

    go(storage, job_id, 2)
    done = job_when(api, A, job_id, lambda j: j["state"] != "running", "the job to end")
    assert done["state"] == "done" and done["run_id"] == running["run_id"] and done["progress"] == 1.0
    assert utc(done["finished"]) >= utc(done["started"]) and isinstance(done["run_s"], int)
    assert done["reason"] is None and done["log_tail"] is None and done["eta_s"] is None
    assert ok(get_job(api, A, job_id))["run_id"] == done["run_id"]       # the run is written once
    assert [r["run_id"] for r in list_runs(api, A)] == [done["run_id"]]


def test_queue_positions(api, loaded):
    p = new_project(api)
    first = queue(api, A, p, key="j1")
    second = ok(create_job(api, A, p, 1, "j2", "S-2", "nominal", 20, 600), 201)
    assert second["position"] == 2
    assert ok(get_job(api, A, first))["position"] == 1
    assert ok(api.get("/v1/health"))["queue_length"] == 2


def test_done_run_detail(api, loaded, worker, storage):
    p = new_project(api, name="mesh-a")
    _, run_id = done_run(api, worker, A, p, study="S-1", seeds=7)

    listed = list_runs(api, A, project=p)
    assert [r["run_id"] for r in listed] == [run_id]
    assert list_runs(api, A, study="S-2") == [] and list_runs(api, A, corner="weak") == []

    run = ok(get_run(api, A, p, run_id))
    attrs = run["attributes"]
    assert attrs["run_id"] == run_id and attrs["project"] == p and attrs["study"] == "S-1"
    assert attrs["evidence_label"] == "target + inference"
    # web: S-1 is deterministic and records `seeds: 1` (the mock echoes the job's 7)
    assert attrs["pack_version"] == 1 and attrs["corner"] == "nominal" and attrs["seeds"] == 1
    assert attrs["adapter"] == "generic_specs"
    assert [g["gate"] for g in run["gates"]] == ["G1"]      # demo-mesh-6 gates.yaml: only G1 is for S-1
    # web: a gate's `pack` is the project's name (the job's pack takes it), not the example's
    assert run["gates"][0]["threshold"] == "≤ 4 dB" and run["gates"][0]["pack"] == "mesh-a"

    md = run["report_md"]
    assert "Worst evidence label: **target + inference**" in md
    # web: the report names the project ("mesh-a v1.0") and the adapter ("PDK for this run | generic_specs, ...")
    assert "mesh-a v1.0" in md and "| PDK for this run | generic_specs" in md
    # web: the report does not name the run id (the run's attributes do)
    assert run_id not in md
    assert "{" not in md and "}" not in md

    # web: the files are the study's own: its figure name, results.h5 too (the mock: fig_S-1.svg, results.csv, run.log)
    names = {f["name"] for f in run["files"]}
    assert names == {"fig_loss.svg", "results.csv", "results.h5", "run.log"}
    svg = run_file(api, A, p, run_id, "fig_loss.svg").content
    assert svg == (storage.run_dir(A, p, "s1", run_id) / "fig_loss.svg").read_bytes() and b"<svg" in svg
    sizes = {f["name"]: f["bytes"] for f in run["files"]}
    assert sizes["fig_loss.svg"] == len(svg)
    assert run_file(api, A, p, run_id, "fig_S-2.svg").status_code == 404


def test_gates_match_study_lists(api, loaded, worker):
    p = new_project(api, source="example:demo-mesh-16")
    _, run_id = done_run(api, worker, A, p, study="S-2")
    gates = ok(get_run(api, A, p, run_id))["gates"]
    # web: demo-mesh-16's gates changed in X-05: G1 and G2 are S-2; G3 is S-1 now (take the new gates.yaml)
    assert [g["gate"] for g in gates if g["verdict"] != "INFO"] == ["G1", "G2"]
    # web: S-2 adds rows a gate's study reports but does not score, verdict INFO, as `G1-perm` (D-B-16 (2))
    assert {g["gate"] for g in gates if g["verdict"] == "INFO"} <= {"G1-perm", "G1-lv", "G2-perm", "G2-lv"}


@pytest.mark.parametrize("study", ["S-1", "S-2", "S-3", "S-5", "S-7", "S-8"])
def test_every_ready_study_report_is_filled_in(api, loaded, worker, study):
    p = new_project(api)
    more = {}
    if study == "S-8":
        # web: S-8 compares the job's pack with others of the workspace, named in `compare` (D-B-5)
        other = new_project(api, key="k-other", name="other")
        done_run(api, worker, A, p, key="k-s1")
        done_run(api, worker, A, other, key="k-s1-other")
        more = {"compare": [{"project": other, "version": 1}]}
    _, run_id = done_run(api, worker, A, p, key="k-study", study=study, **more)
    run = ok(get_run(api, A, p, run_id))
    md = run["report_md"]
    assert f"Worst evidence label: **{run['attributes']['evidence_label']}**" in md
    # web: a report may hold braces in its prose (S-5: "f ∈ {1, 1.5, 2, 3}"): look for a `{name}` left unfilled
    assert not UNFILLED.search(md)
    figures = [f["name"] for f in run["files"] if f["name"].startswith("fig_")]
    # web: figure names come from the study (`files`), not fig_<study>.svg; S-8 writes no figure
    assert (figures == []) == (study == "S-8")
    for name in figures:
        assert run_file(api, A, p, run_id, name).content.startswith(b"<")


def test_job_s_zero_finishes_at_once(api, loaded, worker):
    # web: the engine has no `job_s`; a job ends when its worker has run it
    p = new_project(api)
    created = ok(create_job(api, A, p, 1, "k", "S-1", "nominal", 20, 600), 201)
    assert created["state"] == "queued"                           # the POST answer is always queued
    run(worker, created["job_id"])
    job_now = ok(get_job(api, A, created["job_id"]))
    assert job_now["state"] == "done"
    assert ok(get_run(api, A, p, job_now["run_id"]))["attributes"]["state"] == "done"


# =========================================================================== cancel


def test_cancel_queued(api, loaded):
    p = new_project(api)
    job_id = queue(api, A, p)
    cancelled = ok(cancel_job(api, A, job_id))
    assert cancelled["state"] == "cancelled" and cancelled["started"] is None and cancelled["run_s"] is None
    assert utc(cancelled["finished"]) >= utc(cancelled["created"])
    assert ok(get_job(api, A, job_id))["state"] == "cancelled"
    assert list_runs(api, A) == []


def test_cancel_running(api, loaded, worker):
    p = new_project(api)
    job_id = queue(api, A, p)
    thread = worker.background(held)
    job_when(api, A, job_id, lambda j: j["state"] == "running", "the job to start")
    answer = ok(cancel_job(api, A, job_id))
    # web: a running job stays `running` until its worker has stopped the study (the mock cancels it at once)
    assert answer["state"] == "running"
    thread.join(WAIT)
    cancelled = ok(get_job(api, A, job_id))
    assert cancelled["state"] == "cancelled" and cancelled["started"] and isinstance(cancelled["run_s"], int)
    assert cancelled["run_id"] is None and cancelled["reason"] is None
    assert list_runs(api, A) == []


def test_cancel_finished_answers_409(api, loaded, worker):
    p = new_project(api)
    done = queue(api, A, p, key="j1")
    # web: there is no `fake_outcome`: this job fails for real, at its time limit
    failed = queue(api, A, p, key="j2", run_max_s=1)
    cancelled = queue(api, A, p, key="j3")
    ok(cancel_job(api, A, cancelled))
    run(worker, done)
    run(worker, failed, waits)
    assert [ok(get_job(api, A, j))["state"] for j in (done, failed, cancelled)] == ["done", "failed", "cancelled"]
    for job_id in (done, failed, cancelled):
        answer = cancel_job(api, A, job_id)
        assert answer.status_code == 409 and answer.json()["error"]["code"] == "finished"


# =========================================================================== failure


def test_failed_with_reason(api, loaded, worker):
    # web: there is no `fake_outcome`: the job fails for real, here at its time limit
    p = new_project(api)
    job_id = queue(api, A, p, run_max_s=1)
    worker.background(waits)
    job_when(api, A, job_id, lambda j: j["state"] == "running", "the job to start")
    failed = job_when(api, A, job_id, lambda j: j["state"] != "running", "the job to end")
    assert failed["state"] == "failed" and failed["reason"] == "time_limit"
    assert failed["log_tail"] and failed["run_id"] is None and failed["finished"]
    assert list_runs(api, A) == []


def test_unknown_failure_reason_is_study_error(api, loaded, worker):
    # web: the mock's cases are its `fake_outcome` strings; the engine's study_error is a study that exits with an
    # error, and its last lines are the log_tail
    p = new_project(api)
    job_id = queue(api, A, p)
    run(worker, job_id, fails)
    failed = ok(get_job(api, A, job_id))
    assert failed["state"] == "failed" and failed["reason"] == "study_error" and failed["log_tail"]
    assert failed["run_id"] is None and list_runs(api, A) == []


# =========================================================================== refusals


def test_study_not_ready_answers_422(api, loaded):
    # web: S-4 is ready on demo-mesh-6 since X-05; a pack that lacks S-1's keys (tiny-mesh-4) shows the 422
    p = new_project(api, source="blank")
    ok(save_version(api, A, p, "k-v1", pack("tiny-mesh-4")), 201)
    answer = create_job(api, A, p, 1, "k-j", "S-1", "nominal", 20, 600)
    assert answer.status_code == 422 and answer.json()["error"]["code"] == "study_not_ready"
    details = answer.json()["error"]["details"]
    assert details and all(set(d) == {"file", "path", "message"} for d in details)
    # web: an unknown study is 400, not 422 (D-B-23 (4))
    assert create_job(api, A, p, 1, "k2", "S-99", "nominal", 20, 600).status_code == 400
    assert list_jobs(api, A) == []


def test_missing_version_answers_404(api, loaded):
    p = new_project(api)
    assert create_job(api, A, p, 2, "k-j", "S-1", "nominal", 20, 600).status_code == 404
    blank = new_project(api, key="k-blank", source="blank")
    assert create_job(api, A, blank, 1, "k2", "S-1", "nominal", 20, 600).status_code == 404
    assert create_job(api, A, "p-99999", 1, "k3", "S-1", "nominal", 20, 600).status_code == 404


def test_bad_seeds_answers_400(api, loaded):
    p = new_project(api)
    assert create_job(api, A, p, 1, "k-j", "S-1", "nominal", 0, 600).status_code == 400


# =========================================================================== list_jobs


def test_list_jobs_filters(api, loaded, worker, storage):
    p1 = new_project(api, key="k1")
    p2 = new_project(api, key="k2")
    j1 = queue(api, A, p1, key="j1")
    j2 = queue(api, A, p2, key="j2")
    assert [j["job_id"] for j in list_jobs(api, A)] == [j2, j1]       # newest first
    assert [j["job_id"] for j in list_jobs(api, A, project=p1)] == [j1]

    run(worker, j1)                                                   # j1 done; j2 held running
    worker.background(held)
    job_when(api, A, j2, lambda j: j["state"] == "running", "j2 to start")
    assert [j["job_id"] for j in list_jobs(api, A, state="done")] == [j1]
    assert [j["job_id"] for j in list_jobs(api, A, state="running")] == [j2]
    assert list_jobs(api, A, state="failed") == []

    go(storage, j2, 1)
    go(storage, j2, 2)
    job_when(api, A, j2, lambda j: j["state"] == "done", "j2 to end")
    since = (utc(ok(get_job(api, A, j1))["finished"]) + timedelta(microseconds=1)).isoformat()
    assert [j["job_id"] for j in list_jobs(api, A, changed_since=since)] == [j2]
    early = (utc(ok(get_job(api, A, j1))["created"]) - timedelta(seconds=1)).isoformat()
    assert {j["job_id"] for j in list_jobs(api, A, changed_since=early)} == {j1, j2}


def test_list_jobs_changed_since_keeps_unfinished(api, loaded, worker):
    p = new_project(api)
    j = queue(api, A, p)
    later = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    assert [x["job_id"] for x in list_jobs(api, A, changed_since=later)] == [j]     # queued
    thread = worker.background(held)
    job_when(api, A, j, lambda x: x["state"] == "running", "the job to start")
    assert [x["job_id"] for x in list_jobs(api, A, changed_since=later)] == [j]     # running
    ok(cancel_job(api, A, j))
    thread.join(WAIT)


# =========================================================================== examples


def test_examples(api, loaded):
    listed = ok(api.get("/v1/examples"))
    assert [e["name"] for e in listed] == ["demo-mesh-16", "demo-mesh-6"]
    for name in ("demo-mesh-16", "demo-mesh-6"):
        ex = ok(api.get(f"/v1/examples/{name}"))
        assert set(ex["files"]) == {"readme", "design", "pdk", "profile", "bench", "gates"}
        assert ex["files"] == example_files(name)
        # web: an example has no seeded runs: they appear once the operator has run it (`engine.examples run`)
        assert ex["runs"] == []
    assert api.get("/v1/examples/nope").status_code == 404


def test_examples_tenant_serves_runs(api, loaded, worker, database):
    run(worker, insert_example_job(database))       # web: the runs are the ones the operator's `run` made (not 17)
    runs = list_runs(api, EXAMPLES, project="demo-mesh-6")
    assert len(runs) == 1
    for head in runs:
        one = ok(get_run(api, EXAMPLES, "demo-mesh-6", head["run_id"]))
        assert "{" not in one["report_md"]
        assert ok(get_run(api, EXAMPLES, "demo-mesh-6", head["run_id"]))
        assert run_file(api, EXAMPLES, "demo-mesh-6", head["run_id"], a_figure(one)).status_code == 200
    assert [r["run_id"] for r in ok(api.get("/v1/examples/demo-mesh-6"))["runs"]] == [runs[0]["run_id"]]
    assert len(list_runs(api, EXAMPLES)) == 1
    assert get_run(api, A, "demo-mesh-6", runs[0]["run_id"]).status_code == 404

    # web: every write on `_examples` is 400 "The example projects are read-only" (the mock lets it succeed)
    assert delete_tenant(api, EXAMPLES).status_code == 400
    assert len(list_runs(api, EXAMPLES)) == 1
    assert [e["name"] for e in ok(api.get("/v1/examples"))] == ["demo-mesh-16", "demo-mesh-6"]
    assert ok(api.get("/v1/examples/demo-mesh-6"))["files"] == example_files()


def test_examples_have_two_versions_corner_verdicts_and_jobs(api, loaded, worker, database, tmp_path):
    first = ok(get_project(api, EXAMPLES, "demo-mesh-6"))
    # web: an example has one version per load that changed it (the mock seeds two)
    assert [v["n"] for v in first["versions"]] == [1] and first["current_version"] == 1
    folder = tmp_path / "examples"
    shutil.copytree(MASTERS / "demo-mesh-6", folder / "demo-mesh-6")
    profile = folder / "demo-mesh-6" / "profile.yaml"
    profile.write_text(profile.read_text(encoding="utf-8") + "# a second version\n", encoding="utf-8")
    assert [(e.outcome, e.version) for e in examples.load(database, folder)] == [("saved", 2)]

    p = ok(get_project(api, EXAMPLES, "demo-mesh-6"))
    assert [v["n"] for v in p["versions"]] == [1, 2] and p["current_version"] == 2
    v1, v2 = (ok(get_version(api, EXAMPLES, "demo-mesh-6", n))["files"] for n in (1, 2))
    assert v1 == example_files() and v1["profile"] != v2["profile"] and v1["gates"] == v2["gates"]
    # a copy of an example starts from its newest version
    assert ok(get_version(api, A, new_project(api), 1))["files"] == v2

    for corner in ("nominal", "weak", "best"):
        run(worker, insert_example_job(database, corner=corner, version=2))
    s1 = {r["corner"]: r for r in list_runs(api, EXAMPLES, project="demo-mesh-6", study="S-1")
          if r["pack_version"] == 2}
    # web: demo-mesh-6 passes S-1 at every corner since X-05 (take its new bench, gates and profile)
    assert {c: r["verdict"] for c, r in s1.items()} == {"nominal": "PASS", "weak": "PASS", "best": "PASS"}
    weak = ok(get_run(api, EXAMPLES, "demo-mesh-6", s1["weak"]["run_id"]))
    # web: `predicted` is the study's own text ("3.50 dB"; the mock: "fibre to fibre 5.1 dB")
    assert weak["gates"][0]["predicted"].endswith(" dB") and weak["summary"]["spark"]
    assert "| G1 | " in weak["report_md"] and "| PASS |" in weak["report_md"]

    jobs = list_jobs(api, EXAMPLES, project="demo-mesh-6")
    # web: the engine keeps only the jobs the operator queued (no seeded failed or cancelled history)
    assert {j["state"] for j in jobs} == {"done"} and len(jobs) == 3
    assert all(j["run_id"] for j in jobs if j["state"] == "done")


# =========================================================================== 3.8 tenants


def test_usage(api, loaded, worker, storage):
    p = new_project(api)
    empty = usage(api, B)
    assert empty == {"runs": 0, "run_s": 0, "storage_bytes": 0, "by_project": []}

    before = usage(api, A)
    pack_bytes = sum(len(v.encode()) for v in example_files().values())
    assert before["runs"] == 0 and before["storage_bytes"] == pack_bytes

    _, run_id = done_run(api, worker, A, p, key="j1")
    j2 = queue(api, A, p, key="j2", run_max_s=1)     # a failed job that started counts as well
    run(worker, j2, waits)
    queue(api, A, p, key="j3")                       # still queued: not counted
    after = usage(api, A)
    run_s = sum(j["run_s"] for j in list_jobs(api, A) if j["started"])
    # web: usage counts jobs by `started` (U-01)
    assert after["runs"] == 2 and after["run_s"] == run_s
    folder = storage.run_dir(A, p, "s1", run_id)
    run_bytes = sum(f.stat().st_size for f in folder.rglob("*") if f.is_file())
    assert after["storage_bytes"] == pack_bytes + run_bytes
    assert after["by_project"] == [{"project": p, "runs": 2, "run_s": run_s, "storage_bytes": after["storage_bytes"]}]
    next_year = datetime.now(UTC).date().replace(month=1, day=1).replace(year=datetime.now(UTC).year + 1)
    assert usage(api, A, **{"from": str(next_year)})["runs"] == 0


def test_archive(api, loaded, worker):
    p = new_project(api, name="mesh-a")
    ok(save_version(api, A, p, "k-v2", with_readme("v2")), 201)
    _, run_id = done_run(api, worker, A, p)
    answer = archive(api, A, p)
    assert answer.status_code == 200
    z = zipfile.ZipFile(io.BytesIO(answer.content))
    names = set(z.namelist())
    for n in (1, 2):
        for f in ("README.md", "design.yaml", "pdk.yaml", "profile.yaml", "bench.yaml", "gates.yaml"):
            assert f"mesh-a/v{n}/{f}" in names
    assert z.read("mesh-a/v1/README.md").decode() == example_files()["readme"]
    assert z.read("mesh-a/v2/README.md").decode() == with_readme("v2")["readme"]
    # web: the figure is the study's own (`fig_loss.svg` for S-1), not fig_S-1.svg
    assert f"mesh-a/runs/{run_id}/report.md" in names and f"mesh-a/runs/{run_id}/fig_loss.svg" in names


def test_delete_project(api, loaded, worker):
    p = new_project(api, key="k1")
    keep = new_project(api, key="k2")
    done_run(api, worker, A, p, key="j1")
    kept_job, _ = done_run(api, worker, A, keep, key="j2")
    assert delete_project(api, A, p).status_code == 204
    assert get_project(api, A, p).status_code == 404
    assert [j["job_id"] for j in list_jobs(api, A)] == [kept_job]
    assert {r["project"] for r in list_runs(api, A)} == {keep}
    # web: a repeated delete answers 404, which web counts as done (the mock answers success)
    assert delete_project(api, A, p).status_code == 404


def test_delete_tenant(api, loaded, worker):
    p = new_project(api)
    done_run(api, worker, A, p)
    new_project(api, tenant=B)
    assert delete_tenant(api, A).status_code == 204
    assert list_projects(api, A) == [] and list_jobs(api, A) == [] and list_runs(api, A) == []
    assert len(list_projects(api, B)) == 1
    assert delete_tenant(api, A).status_code == 204
    # web: a tenant is a workspace UUID: "never-existed" is 400; a UUID that never held anything is 204
    assert delete_tenant(api, "never-existed").status_code == 400
    assert delete_tenant(api, str(uuid.uuid4())).status_code == 204


def test_create_project_key_after_delete(api):
    p = new_project(api, key="k-same", source="blank")
    assert delete_project(api, A, p).status_code == 204
    again = ok(create_project(api, A, "k-same", "demo", "blank"), 201)
    assert again["project_id"] != p


def test_a_run_is_stopped_at_run_max_s(api, loaded, worker):
    """The engine stops a run at its run_max_s (BACKEND.md §3.4): reason time_limit, no run written. Here a study
    that would run on, stopped at 1 s."""
    p = new_project(api)
    job_id = queue(api, A, p, key="k-limit", run_max_s=1)
    worker.background(waits)
    assert job_when(api, A, job_id, lambda j: j["state"] == "running", "the job to start")["run_s"] <= 1
    job_now = job_when(api, A, job_id, lambda j: j["state"] != "running", "the job to end")
    assert (job_now["state"], job_now["reason"], job_now["run_s"]) == ("failed", "time_limit", 1)
    # web: the log's words are "the time limit of 1 s" (the mock: "reached the limit")
    assert "time limit of 1 s" in job_now["log_tail"] and list_runs(api, A, project=p) == []


def test_a_copy_of_an_example_runs_with_the_examples_gate_values(api, loaded, worker):
    p = new_project(api)
    # web: demo-mesh-6 passes S-1 at every corner since X-05, `all` included (the mock: FAIL at all)
    for corner, verdict in (("best", "PASS"), ("all", "PASS")):
        _, run_id = done_run(api, worker, A, p, key=f"k-{corner}", corner=corner)
        one = ok(get_run(api, A, p, run_id))
        assert one["gates"][0]["verdict"] == verdict and one["summary"]["chart"]["kind"] == "bars"
        # web: `corner: all` is one run whose corner is `all` (J-10)
        assert one["attributes"]["corner"] == corner
