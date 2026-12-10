"""The job queue: a worker claims the next job in the fair order, and `position` tells a tenant where its job is.
Needs PostgreSQL."""
import threading
from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy

from engine.queue import claim, position, positions, queue_length
from engine.tables import job, pack_version, project

A = "0b6f3d0e-5a51-4f0c-9d0e-3c1b2a4d5e6f"
B = "7c2e9a41-1d3b-4e8f-a6c5-9b0d2f4e6a81"
C = "3f8d1c2b-6e4a-4b9c-8d7e-1a2b3c4d5e6f"
TENANTS = {A: "pa", B: "pb", C: "pc"}
FILES = {name: "" for name in ("readme", "design", "pdk", "profile", "bench", "gates")}
START = datetime(2026, 12, 10, 9, 0, tzinfo=UTC)


@pytest.fixture
def db(database):
    with database.begin() as connection:
        for tenant, project_id in TENANTS.items():
            connection.execute(project.insert().values(id=project_id, tenant=tenant, name="chip",
                                                       created_from="blank"))
            connection.execute(pack_version.insert().values(project_id=project_id, n=1, files=FILES,
                                                            validate={"ok": True}))
    return database


def add(db, *jobs: tuple[str, str], state="queued", **more):
    """Queue jobs given as (job id, tenant), one second apart in that order, after the jobs already there."""
    with db.begin() as connection:
        count = connection.execute(sqlalchemy.select(sqlalchemy.func.count()).select_from(job)).scalar_one()
        for offset, (job_id, tenant) in enumerate(jobs, start=count):
            connection.execute(job.insert().values(
                id=job_id, tenant=tenant, project=TENANTS[tenant], pack_version=1, study="S-2", corner="nominal",
                seeds=5, limits={"run_max_s": 600}, state=state, created=START + timedelta(seconds=offset),
                **more))


def claim_one(db, worker="w1"):
    with db.begin() as connection:
        row = claim(connection, worker)
    return None if row is None else row.id


def claim_all(db, worker="w1"):
    order = []
    while (job_id := claim_one(db, worker)) is not None:
        order.append(job_id)
    return order


def all_positions(db, tenants=(A, B, C)):
    found = {}
    with db.connect() as connection:
        for tenant in tenants:
            ids = connection.execute(sqlalchemy.select(job.c.id).where(job.c.tenant == tenant)).scalars().all()
            found.update(positions(connection, tenant, ids))
    return found


def read(db, job_id):
    with db.connect() as connection:
        return connection.execute(sqlalchemy.select(job).where(job.c.id == job_id)).one()


# Claiming.

def test_an_empty_queue_has_nothing_to_claim(db):
    assert claim_one(db) is None


def test_a_claim_takes_the_oldest_job_and_marks_it_running_with_the_worker(db):
    add(db, ("a1", A), ("a2", A))
    before = read(db, "a1")
    assert claim_one(db, "worker-7") == "a1"
    row = read(db, "a1")
    assert (row.state, row.worker_id) == ("running", "worker-7")
    assert row.started is not None and row.changed > before.changed
    assert read(db, "a2").state == "queued"


def test_a_claim_returns_what_the_worker_needs(db):
    add(db, ("a1", A))
    with db.begin() as connection:
        row = claim(connection, "w1")
    assert (row.id, row.tenant, row.project, row.pack_version, row.study, row.corner, row.seeds) == (
        "a1", A, "pa", 1, "S-2", "nominal", 5)
    assert row.limits == {"run_max_s": 600} and row.state == "running"


def test_a_claim_that_is_rolled_back_leaves_the_job_queued(db):
    add(db, ("a1", A))
    with db.connect() as connection:
        assert claim(connection, "w1").id == "a1"
        connection.rollback()
    row = read(db, "a1")
    assert (row.state, row.started, row.worker_id) == ("queued", None, None)


@pytest.mark.parametrize("stopped", [{"state": "cancelled"}, {"cancel_requested": True}])
def test_a_job_cancelled_before_it_starts_is_never_claimed(db, stopped):
    add(db, ("a1", A), **stopped)
    assert claim_one(db) is None
    add(db, ("b1", B))
    assert claim_one(db) == "b1"
    assert read(db, "a1").started is None


@pytest.mark.parametrize("state", ["running", "done", "failed"])
def test_a_job_that_is_not_queued_is_never_claimed(db, state):
    add(db, ("a1", A), state=state)
    assert claim_one(db) is None


# The fair order (D-B-6).

def test_a_tenant_with_a_job_running_waits_while_another_tenants_job_is_queued(db):
    add(db, ("a0", A), state="running")
    add(db, ("a1", A), ("b1", B))
    assert claim_all(db) == ["b1", "a1"]


def test_a_cancel_requested_running_job_still_counts_as_running(db):
    add(db, ("a0", A), state="running", cancel_requested=True)
    add(db, ("a1", A), ("b1", B))
    assert claim_one(db) == "b1"


def test_a_finished_job_does_not_count_as_running(db):
    add(db, ("a0", A), state="done")
    add(db, ("a1", A), ("b1", B))
    assert claim_one(db) == "a1"


def test_each_tenant_gets_its_first_job_before_any_tenant_gets_a_second(db):
    add(db, ("a1", A), ("a2", A), ("a3", A), ("b1", B), ("c1", C))
    assert claim_all(db) == ["a1", "b1", "c1", "a2", "a3"]


def test_when_every_waiting_tenant_has_a_job_running_the_oldest_goes_first(db):
    add(db, ("a0", A), ("b0", B), state="running")
    add(db, ("b1", B), ("a1", A), ("b2", B))
    assert claim_all(db) == ["b1", "a1", "b2"]


def test_a_job_that_ends_lets_its_tenant_back_in_front(db):
    add(db, ("a1", A), ("a2", A), ("b1", B), ("b2", B))
    assert claim_one(db) == "a1"
    with db.begin() as connection:
        connection.execute(job.update().where(job.c.id == "a1").values(state="done"))
    assert claim_all(db) == ["a2", "b1", "b2"]


# Position.

def test_position_counts_from_one_in_the_fair_order(db):
    add(db, ("a0", A), state="running")
    add(db, ("a1", A), ("a2", A), ("b1", B), ("b2", B), ("c1", C))
    assert all_positions(db) == {"b1": 1, "c1": 2, "a1": 3, "a2": 4, "b2": 5}


@pytest.mark.parametrize("scenario", [
    {"running": [], "queued": [("a1", A), ("a2", A), ("b1", B), ("a3", A), ("c1", C), ("b2", B), ("c2", C)]},
    {"running": [("a0", A)], "queued": [("a1", A), ("b1", B), ("a2", A), ("b2", B), ("c1", C)]},
    {"running": [("a0", A), ("b0", B), ("c0", C)], "queued": [("c1", C), ("a1", A), ("b1", B), ("a2", A)]},
    {"running": [("b0", B)], "queued": [("b1", B), ("b2", B), ("a1", A), ("b3", B), ("a2", A)]},
])
def test_position_agrees_with_the_order_in_which_jobs_are_claimed(db, scenario):
    add(db, *scenario["running"], state="running")
    add(db, *scenario["queued"])
    by_position = sorted(all_positions(db).items(), key=lambda item: item[1])
    assert [place for _, place in by_position] == list(range(1, len(scenario["queued"]) + 1))
    assert claim_all(db) == [job_id for job_id, _ in by_position]


def test_position_before_and_after_a_claim(db):
    add(db, ("a1", A), ("a2", A), ("b1", B))
    assert all_positions(db) == {"a1": 1, "b1": 2, "a2": 3}
    assert claim_one(db) == "a1"
    assert all_positions(db) == {"b1": 1, "a2": 2}
    with db.connect() as connection:
        assert position(connection, A, "a1") is None
        assert position(connection, A, "a2") == 2


@pytest.mark.parametrize("state", ["running", "done", "failed", "cancelled"])
def test_a_job_that_is_not_waiting_has_no_position(db, state):
    add(db, ("a1", A), state=state)
    add(db, ("a2", A))
    with db.connect() as connection:
        assert position(connection, A, "a1") is None
        assert position(connection, A, "a2") == 1


def test_a_queued_job_with_cancel_requested_has_no_position_and_holds_no_place(db):
    add(db, ("a1", A), cancel_requested=True)
    add(db, ("b1", B))
    with db.connect() as connection:
        assert positions(connection, A, ["a1"]) == {}
        assert position(connection, B, "b1") == 1


def test_positions_of_many_jobs_take_one_query(db):
    add(db, *[(f"a{n}", A) for n in range(12)])
    statements = []
    with db.connect() as connection:
        sqlalchemy.event.listen(connection, "before_cursor_execute", lambda *args: statements.append(args[2]))
        found = positions(connection, A, [f"a{n}" for n in range(12)])
    assert found == {f"a{n}": n + 1 for n in range(12)}
    assert len(statements) == 1


def test_positions_of_no_jobs_ask_nothing(db):
    statements = []
    with db.connect() as connection:
        sqlalchemy.event.listen(connection, "before_cursor_execute", lambda *args: statements.append(args[2]))
        assert positions(connection, A, []) == {}
    assert statements == []


# One workspace, one tenant: the queue crosses tenants, what it returns does not.

def test_position_answers_only_for_the_tenants_own_jobs(db):
    add(db, ("a1", A), ("b1", B))
    with db.connect() as connection:
        assert position(connection, B, "a1") is None
        assert positions(connection, B, ["a1", "b1"]) == {"b1": 2}
        assert positions(connection, A, ["a1", "b1", "nowhere"]) == {"a1": 1}


def test_position_refuses_a_tenant_that_is_not_one(db):
    from engine.errors import EngineError

    with db.connect() as connection, pytest.raises(EngineError) as caught:
        positions(connection, "' OR 1=1 --", ["a1"])
    assert caught.value.status == 400


def test_the_queue_length_counts_the_jobs_that_wait(db):
    add(db, ("a0", A), state="running")
    add(db, ("a1", A), ("b1", B))
    add(db, ("c1", C), cancel_requested=True)
    with db.connect() as connection:
        assert queue_length(connection) == 2


# Two workers on two connections.

def test_a_claim_skips_a_job_another_connection_has_locked(db):
    add(db, ("a1", A), ("b1", B))
    with db.connect() as holder:
        holder.execute(sqlalchemy.select(job.c.id).where(job.c.id == "a1").with_for_update())
        with db.begin() as connection:
            connection.execute(sqlalchemy.text("SET LOCAL lock_timeout = '2s'"))
            assert claim(connection, "w2").id == "b1"
        holder.rollback()


def test_a_second_claim_waits_for_the_first_and_keeps_the_fair_order(db):
    add(db, ("a1", A), ("a2", A), ("b1", B))
    got = {}

    def second():
        with db.begin() as connection:
            connection.execute(sqlalchemy.text("SET LOCAL lock_timeout = '10s'"))
            got["w2"] = claim(connection, "w2").id

    with db.connect() as first:
        assert claim(first, "w1").id == "a1"
        thread = threading.Thread(target=second)
        thread.start()
        thread.join(timeout=0.5)
        assert thread.is_alive(), "the second claim did not wait for the first to commit"
        first.commit()
    thread.join(timeout=10)
    # Had it not waited, it would have skipped the locked a1 and taken a2 while b1 waited.
    assert got == {"w2": "b1"}


def test_two_workers_never_claim_the_same_job(db):
    jobs = [(f"{name}{n}", tenant) for n in range(15) for name, tenant in (("a", A), ("b", B), ("c", C))]
    add(db, *jobs)
    claimed: dict[str, list[str]] = {"w1": [], "w2": []}
    errors = []
    start = threading.Barrier(2)

    def work(worker):
        try:
            start.wait()
            while True:
                with db.begin() as connection:
                    connection.execute(sqlalchemy.text("SET LOCAL lock_timeout = '10s'"))
                    row = claim(connection, worker)
                if row is None:
                    return
                claimed[worker].append(row.id)
        except Exception as error:  # noqa: BLE001 - reported below, so the test fails rather than hangs
            errors.append(error)

    threads = [threading.Thread(target=work, args=(worker,)) for worker in claimed]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert not errors
    both = claimed["w1"] + claimed["w2"]
    assert len(both) == len(jobs) and set(both) == {job_id for job_id, _ in jobs}
    assert claimed["w1"] and claimed["w2"], "one worker took every job: the test did not run them side by side"
    with db.connect() as connection:
        rows = connection.execute(sqlalchemy.select(job.c.id, job.c.worker_id, job.c.state)).all()
    assert all(row.state == "running" and row.id in claimed[row.worker_id] for row in rows)
