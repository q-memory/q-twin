"""BUG-B01: the estimate of a study's time on a pack, before it runs.

`validate`'s answer (the call, a saved version's answer, a version read back) carries, in each study's entry, an
`estimate: {fixed_s, per_seed_s}`: seconds for one corner on this engine = fixed_s + per_seed_s × seeds. The engine
folds its cores per run and its host factor (`QTWIN_HOST_FACTOR`) into the two numbers. A study, or a size, with no
measured constants carries none. The estimate is worked out when it is served: a version's stored `validate` holds
none. A job keeps its estimate beside `run_s`, and a finished job whose time is off by more than ×2 logs one line.
"""
from __future__ import annotations

import itertools
import math
from pathlib import Path

import pytest
import sqlalchemy as sa
from conftest import dev_settings
from contract_tools import check

from engine import worker as worker_module
from engine.config import ConfigError, load_settings
from engine.tables import job, pack_version
from qmemory_sim.packs import TEXT_FILES
from studies import registry

REPO = Path(__file__).resolve().parent.parent
PACKS = REPO / "tests" / "packs"
TENANT = "0b6f3d0e-5a51-4f0c-9d0e-3c1b2a4d5e6f"
DEV = {"QTWIN_ENGINE_DATABASE_URL": "postgresql+psycopg://qtwin:qtwin@localhost:5432/qtwin",
       "QTWIN_ENGINE_TOKEN": "dev-only-token"}


def files_of(name: str, modes: int | None = None) -> dict[str, str]:
    files = {key: (PACKS / name / file).read_text() for key, file in TEXT_FILES.items()}
    if modes is not None:
        files["design"] = files["design"].replace("modes: 6", f"modes: {modes}", 1)
    return files


# ---------- the table and the arithmetic


def measured(table) -> list[int]:
    return sorted(m for m, (*_, how) in table.items() if how == "measured")


def test_every_constant_is_a_size_of_a_built_study_marked_measured_or_extrapolated():
    built = {s.id for s in registry.STUDIES if s.available}
    assert set(registry.ESTIMATES) <= built - {"S-8"}
    for study, table in registry.ESTIMATES.items():
        assert measured(table)[:2] == [6, 16], study
        for modes, (fixed_s, per_seed_s, how) in table.items():
            assert isinstance(modes, int) and modes >= 2 and fixed_s > 0 and per_seed_s >= 0, (study, modes)
            assert how in ("measured", "extrapolated"), (study, modes)


def test_a_32_mode_pack_has_an_estimate_for_every_study_with_constants():
    for study, table in registry.ESTIMATES.items():
        assert 32 in table, study
        assert registry.estimate(study, 32) is not None, study
    assert registry.ESTIMATES["S-2"][32][2] == "measured"


def test_an_extrapolated_point_is_never_below_the_power_law_of_the_two_measured_below_it():
    """Rounded up, or raised to what a run stopped at its 2 minutes proves (S-7 at 32 modes)."""
    for study, table in registry.ESTIMATES.items():
        for modes, (fixed_s, per_seed_s, how) in table.items():
            if how != "extrapolated":
                continue
            lo, hi = measured(table)[-2:]
            assert modes <= 2 * hi, (study, modes)
            (_, p_lo, _), (f_hi, p_hi, _) = table[lo], table[hi]
            cells = registry._cells
            law = p_hi * (cells(modes) / cells(hi)) ** (math.log(p_hi / p_lo) / math.log(cells(hi) / cells(lo)))
            assert per_seed_s >= law, (study, modes)
            assert fixed_s == f_hi, (study, modes)


def test_a_measured_size_gives_its_constants():
    for study, table in registry.ESTIMATES.items():
        for modes, (fixed_s, per_seed_s, _) in table.items():
            assert registry.estimate(study, modes) == {"fixed_s": fixed_s, "per_seed_s": per_seed_s}, (study, modes)


def test_the_numbers_served_are_rounded_up():
    for study in registry.ESTIMATES:
        for modes in (5, 11, 24, 40):
            found = registry._constants(study, modes)
            if found is None:
                assert registry.estimate(study, modes) is None
                continue
            fixed_s, per_seed_s = found
            e = registry.estimate(study, modes, host_factor=1.37)
            assert fixed_s * 1.37 <= e["fixed_s"] < fixed_s * 1.37 + 0.1 + 1e-9, (study, modes)
            assert per_seed_s * 1.37 <= e["per_seed_s"] < per_seed_s * 1.37 + 0.01 + 1e-9, (study, modes)


def test_s2_on_32_modes_with_20_seeds_and_a_host_factor_of_1_5_fits_a_600_s_run_time_limit():
    """About 40 s since BUG-B05 (about 320 s after the crosstalk fix; before it the same run needed more than 600 s)."""
    seconds = registry.job_seconds("S-2", 32, 20, "nominal", host_factor=1.5)
    assert 30 < seconds < 60


def test_s5_and_s7_on_32_modes_with_a_host_factor_of_1_5_fit_a_60_minute_run_time_limit():
    """BUG-B05: S-5 with 20 seeds about 19 minutes (27 before), S-7 with 25 seeds about 12.5 (at least 37 before)."""
    s5 = registry.job_seconds("S-5", 32, 20, "nominal", host_factor=1.5)
    s7 = registry.job_seconds("S-7", 32, 25, "nominal", host_factor=1.5)
    assert 1000 < s5 < 1300
    assert 650 < s7 < 850


def test_between_two_sizes_the_time_lies_between_them():
    for study, table in registry.ESTIMATES.items():
        sizes = sorted(table)
        for lo, hi in itertools.pairwise(sizes):
            mid = registry.estimate(study, (lo + hi) // 2)
            a, b = registry.estimate(study, lo), registry.estimate(study, hi)
            for key in ("fixed_s", "per_seed_s"):
                assert min(a[key], b[key]) - 0.01 <= mid[key] <= max(a[key], b[key]) + 0.01, (study, key)


def test_above_twice_the_largest_measured_size_there_is_no_estimate():
    for study, table in registry.ESTIMATES.items():
        top = measured(table)[-1]
        assert registry.estimate(study, 2 * top) is not None, study
        assert registry.estimate(study, 2 * top + 1) is None, study
        beyond = registry.estimate(study, 2 * top)
        assert beyond["per_seed_s"] >= table[top][1], study


def test_below_the_smallest_size_the_smallest_s_constants_are_used():
    for study, table in registry.ESTIMATES.items():
        smallest = min(table)
        if smallest > 2:
            assert registry.estimate(study, smallest - 1) == registry.estimate(study, smallest)


def test_a_study_without_constants_and_a_bad_size_have_none():
    assert registry.estimate("S-6", 6) is None
    assert registry.estimate("S-8", 6) is None
    assert registry.estimate("S-1", None) is None
    assert registry.estimate("S-1", True) is None


def test_the_host_factor_scales_both_numbers_and_cores_share_the_seeds():
    study = next(s for s in registry.ESTIMATES if s in registry.POOLED)
    modes = min(registry.ESTIMATES[study])
    one = registry.estimate(study, modes)
    slow = registry.estimate(study, modes, host_factor=2.0)
    assert math.isclose(slow["fixed_s"], 2 * one["fixed_s"], abs_tol=0.1)
    assert math.isclose(slow["per_seed_s"], 2 * one["per_seed_s"], abs_tol=0.01)
    two = registry.estimate(study, modes, cores=2)
    assert two["fixed_s"] == one["fixed_s"]
    assert math.isclose(two["per_seed_s"], one["per_seed_s"] / 2, abs_tol=0.01)


def test_seconds_for_a_job_count_corner_all_three_times():
    study = next(iter(registry.ESTIMATES))
    modes = min(registry.ESTIMATES[study])
    e = registry.estimate(study, modes)
    assert registry.job_seconds(study, modes, 20, "nominal") == pytest.approx(e["fixed_s"] + 20 * e["per_seed_s"])
    assert registry.job_seconds(study, modes, 20, "all") == pytest.approx(3 * (e["fixed_s"] + 20 * e["per_seed_s"]))
    assert registry.job_seconds("S-8", modes, 20, "nominal") is None


# ---------- the setting


def test_the_host_factor_is_a_setting_of_one_by_default():
    assert load_settings(DEV).host_factor == 1.0
    assert load_settings({**DEV, "QTWIN_HOST_FACTOR": "1.8"}).host_factor == 1.8
    for bad in ("0", "-1", "fast", "nan", "inf"):
        with pytest.raises(ConfigError, match="QTWIN_HOST_FACTOR"):
            load_settings({**DEV, "QTWIN_HOST_FACTOR": bad})


def test_the_example_file_and_the_readme_name_the_host_factor():
    assert "QTWIN_HOST_FACTOR=1.0" in (REPO / ".env.example").read_text()
    assert "`QTWIN_HOST_FACTOR`" in (REPO / "README.md").read_text()


# ---------- the answers that carry it


def test_validate_carries_the_estimate_of_each_study_that_has_constants(client, auth):
    answer = client.post("/v1/packs/validate", json={"files": files_of("demo-mesh-6")}, headers=auth)
    assert answer.status_code == 200
    body = answer.json()
    check("POST", "/v1/packs/validate", answer)
    for study, entry in body["studies"].items():
        expected = registry.estimate(study, 6)
        assert entry.get("estimate") == expected, study
        if expected is None:
            assert "estimate" not in entry, study
    assert "estimate" in body["studies"]["S-2"]


def test_the_engine_s_cores_and_host_factor_are_folded_in(app, client, auth):
    app.state.settings = dev_settings(QTWIN_WORKER_CORES="2", QTWIN_HOST_FACTOR="1.5")
    body = client.post("/v1/packs/validate", json={"files": files_of("demo-mesh-6")}, headers=auth).json()
    assert body["studies"]["S-2"]["estimate"] == registry.estimate("S-2", 6, cores=2, host_factor=1.5)


def test_a_pack_that_does_not_load_has_no_estimate(client, auth):
    files = {**files_of("demo-mesh-6"), "design": "modes: [unclosed\n"}
    body = client.post("/v1/packs/validate", json={"files": files}, headers=auth).json()
    assert not body["ok"] and all("estimate" not in e for e in body["studies"].values())


@pytest.fixture
def project_client(database, database_url, monkeypatch):
    from fastapi.testclient import TestClient

    from engine.app import create_app

    app = create_app(dev_settings(QTWIN_ENGINE_DATABASE_URL=database_url))
    with TestClient(app) as client:
        yield client


def test_a_saved_version_s_answer_and_the_version_read_back_carry_it_and_the_stored_one_does_not(
        project_client, auth, database):
    made = project_client.post("/v1/projects", headers=auth, json={
        "tenant": TENANT, "idempotency_key": "b01-p", "name": "b01", "from": "blank"}).json()
    project_id = made["project_id"]
    saved = project_client.post(f"/v1/projects/{project_id}/versions", headers=auth, json={
        "tenant": TENANT, "idempotency_key": "b01-v1", "files": files_of("demo-mesh-6")})
    assert saved.status_code == 201
    assert saved.json()["validate"]["studies"]["S-2"]["estimate"] == registry.estimate("S-2", 6)
    again = project_client.post(f"/v1/projects/{project_id}/versions", headers=auth, json={
        "tenant": TENANT, "idempotency_key": "b01-v1", "files": files_of("demo-mesh-6")})
    assert again.json()["validate"]["studies"]["S-2"]["estimate"] == registry.estimate("S-2", 6)
    read = project_client.get(f"/v1/projects/{project_id}/versions/1", headers=auth, params={"tenant": TENANT})
    assert read.json()["validate"]["studies"]["S-2"]["estimate"] == registry.estimate("S-2", 6)
    with database.connect() as connection:
        stored = connection.execute(sa.select(pack_version.c.validate)
                                    .where(pack_version.c.project_id == project_id)).scalar_one()
    assert all("estimate" not in entry for entry in stored["studies"].values())


def test_a_job_keeps_its_estimate_beside_its_run_time(project_client, auth, database):
    made = project_client.post("/v1/projects", headers=auth, json={
        "tenant": TENANT, "idempotency_key": "b01-pj", "name": "b01j", "from": "blank"}).json()
    project_id = made["project_id"]
    project_client.post(f"/v1/projects/{project_id}/versions", headers=auth, json={
        "tenant": TENANT, "idempotency_key": "b01-vj", "files": files_of("demo-mesh-6")})
    for key, study, corner in (("j1", "S-2", "nominal"), ("j2", "S-2", "all")):
        answer = project_client.post("/v1/jobs", headers=auth, json={
            "tenant": TENANT, "project": project_id, "pack_version": 1, "idempotency_key": key, "study": study,
            "corner": corner, "seeds": 7, "limits": {"run_max_s": 600}})
        assert answer.status_code in (201, 202), answer.text
        with database.connect() as connection:
            stored = connection.execute(sa.select(job.c.estimate_s).where(job.c.id == answer.json()["job_id"])).scalar_one()
        assert stored == pytest.approx(registry.job_seconds("S-2", 6, 7, corner), abs=0.05)


@pytest.mark.parametrize(("estimate_s", "run_s", "logged"), [(100.0, 210, True), (100.0, 49, True), (100.0, 190, False),
                                                              (100.0, 51, False), (None, 999, False)])
def test_a_finished_job_far_from_its_estimate_logs_one_line(monkeypatch, estimate_s, run_s, logged):
    lines = []
    monkeypatch.setattr(worker_module.log, "warning", lambda event, **kw: lines.append((event, kw)))
    worker_module.note_estimate("j_x", "S-2", estimate_s, run_s)
    assert [event for event, _ in lines] == (["estimate_off"] if logged else [])
    if logged:
        assert lines[0][1] == {"job": "j_x", "study": "S-2", "estimate_s": estimate_s, "run_s": run_s}
