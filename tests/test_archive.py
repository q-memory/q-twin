"""The project archive (B§3.8, U-02): GET /v1/tenants/{tenant}/projects/{project}/archive.

A `.zip`, streamed: one folder named after the project, `v<n>/` with the six files of each version, and
`runs/<run_id>/` with `report.md` and the run's files. Another tenant's project, a deleted project and an unknown id
answer 404 with the body of a project that never existed; `_examples` is readable. No link is followed, and every
name inside the zip is a safe relative name. Needs PostgreSQL. The runs are written by hand with made-up values.
"""
import io
import os
import re
import zipfile
from datetime import UTC, datetime, timedelta

import contract_tools
import pytest
import sqlalchemy as sa
from conftest import dev_settings
from fastapi.testclient import TestClient
from test_runs import FIG, REPORT, index, write_run

from engine.api import archive
from engine.app import create_app
from engine.storage import Storage
from engine.tables import pack_version, project, run

A = "0b6f3d0e-5a51-4f0c-9d0e-3c1b2a4d5e6f"
B = "7c2e9a41-1d3b-4e8f-a6c5-9b0d2f4e6a81"
EXAMPLES = "_examples"
PATH = "/v1/tenants/{tenant}/projects/{project}/archive"
FILE_NAMES = {"readme": "README.md", "design": "design.yaml", "pdk": "pdk.yaml", "profile": "profile.yaml",
              "bench": "bench.yaml", "gates": "gates.yaml"}
RUN_1 = "2026-12-10T09-00_s2_chip_nominal"
RUN_2 = "2026-12-10T10-00_s1_chip_weak"
RUN_FILES = ("report.md", "results.h5", "results.csv", "fig_error.svg", "run.log")
WHEN = datetime(2026, 12, 10, 9, 0, tzinfo=UTC)
SAFE_NAME = re.compile(r"[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)*/?")


def texts(mark: str) -> dict:
    """Six made-up texts, different for each version."""
    return {key: f"# {key} of version {mark}\nvalue: {mark}\n" for key in FILE_NAMES}


@pytest.fixture
def storage(tmp_path):
    return Storage(tmp_path / "data")


@pytest.fixture
def client(database, database_url, auth, storage):
    app = create_app(dev_settings(QTWIN_ENGINE_DATABASE_URL=database_url, QTWIN_DATA=str(storage.root)))
    app.state.db = database
    return TestClient(app, headers=auth)


def add_project(db, project_id, tenant=A, name="mesh-a", versions=(1, 2), deleted=False):
    with db.begin() as connection:
        connection.execute(project.insert().values(
            id=project_id, tenant=tenant, name=name, created_from="blank",
            current_version=max(versions) if versions else None, deleted=sa.func.now() if deleted else None))
        if versions:
            connection.execute(pack_version.insert(), [{"project_id": project_id, "n": n, "files": texts(str(n)),
                                                        "validate": {}} for n in versions])


def a_run(db, storage, run_id, project_id, tenant=A, created=WHEN, **options):
    folder = write_run(storage, run_id, project_id, tenant, **options)
    index(db, storage, run_id, project_id, tenant, created=created)
    return folder


def get(client, project_id, tenant=A):
    answer = client.get(PATH.format(tenant=tenant, project=project_id))
    contract_tools.check("GET", PATH, answer)
    return answer


def opened(answer) -> zipfile.ZipFile:
    assert answer.status_code == 200, answer.text
    assert answer.headers["content-type"] == "application/zip"
    z = zipfile.ZipFile(io.BytesIO(answer.content))
    assert z.testzip() is None
    return z


def files_of(z: zipfile.ZipFile) -> set[str]:
    return {name for name in z.namelist() if not name.endswith("/")}


def never_existed(client, tenant=A) -> dict:
    answer = get(client, "p_never-existed", tenant=tenant)
    assert answer.status_code == 404
    return answer.json()


# ---------- what the archive holds ----------


def test_the_archive_holds_every_version_and_every_run(database, client, storage):
    add_project(database, "p_a")
    first = a_run(database, storage, RUN_1, "p_a")
    second = a_run(database, storage, RUN_2, "p_a", created=WHEN + timedelta(hours=1))
    z = opened(get(client, "p_a"))
    expected = ({f"mesh-a/v{n}/{name}" for n in (1, 2) for name in FILE_NAMES.values()}
                | {f"mesh-a/runs/{run_id}/{name}" for run_id in (RUN_1, RUN_2) for name in RUN_FILES})
    assert files_of(z) == expected
    for n in (1, 2):
        for key, name in FILE_NAMES.items():
            assert z.read(f"mesh-a/v{n}/{name}").decode() == texts(str(n))[key]
    for run_id, folder in ((RUN_1, first), (RUN_2, second)):
        for name in RUN_FILES:
            assert z.read(f"mesh-a/runs/{run_id}/{name}") == (folder / name).read_bytes(), (run_id, name)
    assert z.read(f"mesh-a/runs/{RUN_1}/report.md").decode() == REPORT
    assert z.read(f"mesh-a/runs/{RUN_1}/fig_error.svg") == FIG


def test_everything_is_in_one_folder_named_after_the_project(database, client, storage):
    add_project(database, "p_a", name="chip-two")
    a_run(database, storage, RUN_1, "p_a")
    z = opened(get(client, "p_a"))
    assert "chip-two/" in z.namelist()
    assert all(name.startswith("chip-two/") for name in z.namelist())
    assert "chip-two.zip" in get(client, "p_a").headers["content-disposition"]


def test_a_project_with_no_version_and_no_run_is_one_empty_folder(database, client):
    add_project(database, "p_a", versions=())
    assert opened(get(client, "p_a")).namelist() == ["mesh-a/"]


def test_a_run_without_report_or_log_gives_the_files_it_has(database, client, storage):
    add_project(database, "p_a")
    folder = a_run(database, storage, RUN_1, "p_a", log=None)
    (folder / "report.md").unlink()
    names = files_of(opened(get(client, "p_a")))
    assert {n for n in names if "/runs/" in n} == {f"mesh-a/runs/{RUN_1}/{name}"
                                                   for name in ("results.h5", "results.csv", "fig_error.svg")}


def test_only_the_run_files_of_the_contract_and_report_md_are_taken(database, client, storage):
    add_project(database, "p_a")
    folder = a_run(database, storage, RUN_1, "p_a", extra={"notes.txt": b"x", "fig_bad name.svg": b"x"})
    (folder / "sub").mkdir()
    (folder / "sub" / "results.csv").write_text("x\n")
    names = files_of(opened(get(client, "p_a")))
    assert {n for n in names if "/runs/" in n} == {f"mesh-a/runs/{RUN_1}/{name}" for name in RUN_FILES}


def test_the_runs_of_another_project_are_not_in_it(database, client, storage):
    add_project(database, "p_a")
    add_project(database, "p_b", name="other")
    a_run(database, storage, RUN_1, "p_a")
    a_run(database, storage, RUN_2, "p_b")
    names = files_of(opened(get(client, "p_a")))
    assert not any(RUN_2 in name for name in names)


def test_an_indexed_run_whose_folder_is_gone_is_left_out(database, client, storage):
    add_project(database, "p_a")
    a_run(database, storage, RUN_1, "p_a")
    gone = a_run(database, storage, RUN_2, "p_a")
    for item in gone.iterdir():
        item.unlink()
    gone.rmdir()
    names = files_of(opened(get(client, "p_a")))
    assert f"mesh-a/runs/{RUN_1}/report.md" in names and not any(RUN_2 in name for name in names)


def test_a_folder_on_disk_that_is_not_indexed_is_left_out(database, client, storage):
    add_project(database, "p_a")
    write_run(storage, RUN_1, "p_a")
    names = files_of(opened(get(client, "p_a")))
    assert not any("/runs/" in name for name in names)


# ---------- no link followed; safe names ----------


def test_a_file_that_is_a_link_is_not_followed(database, client, storage, tmp_path):
    add_project(database, "p_a")
    folder = a_run(database, storage, RUN_1, "p_a")
    secret = tmp_path / "secret.txt"
    secret.write_text("not the tenant's\n")
    for name in ("results.csv", "report.md"):
        (folder / name).unlink()
        (folder / name).symlink_to(secret)
    z = opened(get(client, "p_a"))
    names = files_of(z)
    assert f"mesh-a/runs/{RUN_1}/results.csv" not in names and f"mesh-a/runs/{RUN_1}/report.md" not in names
    assert all(b"not the tenant's" not in z.read(name) for name in names)


def test_a_file_replaced_by_a_link_after_listing_is_not_followed(database, client, storage, tmp_path, monkeypatch):
    add_project(database, "p_a")
    folder = a_run(database, storage, RUN_1, "p_a")
    listed = archive.readers.list_files(storage, folder)
    secret = tmp_path / "secret.csv"
    secret.write_text("not the tenant's\n")
    (folder / "results.csv").unlink()
    (folder / "results.csv").symlink_to(secret)
    monkeypatch.setattr(archive.readers, "list_files", lambda *_: listed)
    z = opened(get(client, "p_a"))
    assert f"mesh-a/runs/{RUN_1}/results.csv" not in z.namelist()
    assert f"mesh-a/runs/{RUN_1}/results.h5" in z.namelist()


def test_a_run_folder_that_is_a_link_is_not_followed(database, client, storage, tmp_path):
    add_project(database, "p_a")
    folder = a_run(database, storage, RUN_1, "p_a")
    moved = tmp_path / "elsewhere"
    folder.rename(moved)
    folder.symlink_to(moved, target_is_directory=True)
    names = files_of(opened(get(client, "p_a")))
    assert not any("/runs/" in name for name in names)


def test_a_project_folder_that_is_a_link_is_not_followed(database, client, storage, tmp_path):
    add_project(database, "p_a")
    a_run(database, storage, RUN_1, "p_a")
    project_dir = storage.project_dir(A, "p_a")
    moved = tmp_path / "elsewhere"
    project_dir.rename(moved)
    project_dir.symlink_to(moved, target_is_directory=True)
    z = opened(get(client, "p_a"))
    assert not any("/runs/" in name for name in z.namelist())
    assert "mesh-a/v1/README.md" in z.namelist()


@pytest.mark.parametrize("name", ["../up", "/abs", "a/b", "..", ".", "", "Mesh 6", "x" * 64])
def test_a_name_that_is_not_a_safe_folder_gives_the_project_id(database, client, storage, name):
    add_project(database, "p_a", name=name)
    a_run(database, storage, RUN_1, "p_a")
    z = opened(get(client, "p_a"))
    expected = name if re.fullmatch(r"[a-z0-9][a-z0-9-]*", name) else "p_a"
    assert all(n.startswith(f"{expected}/") for n in z.namelist())


def test_every_name_in_the_zip_is_a_safe_relative_name(database, client, storage):
    add_project(database, "p_a")
    a_run(database, storage, RUN_1, "p_a")
    a_run(database, storage, RUN_2, "p_a")
    for info in opened(get(client, "p_a")).infolist():
        assert SAFE_NAME.fullmatch(info.filename), info.filename
        assert ".." not in info.filename.split("/") and "." not in info.filename.split("/")


# ---------- one workspace, one tenant ----------


def test_another_tenants_project_answers_404_like_one_that_never_existed(database, client, storage):
    add_project(database, "p_a", tenant=A)
    a_run(database, storage, RUN_1, "p_a", tenant=A)
    answer = get(client, "p_a", tenant=B)
    assert answer.status_code == 404 and answer.json() == never_existed(client, tenant=B)
    assert b"mesh-a" not in answer.content


def test_a_deleted_project_answers_404(database, client, storage):
    add_project(database, "p_a", deleted=True)
    a_run(database, storage, RUN_1, "p_a")
    answer = get(client, "p_a")
    assert answer.status_code == 404 and answer.json() == never_existed(client)


def test_a_project_deleted_through_the_call_answers_404(database, client, storage):
    add_project(database, "p_a")
    a_run(database, storage, RUN_1, "p_a")
    assert client.delete(f"/v1/tenants/{A}/projects/p_a").status_code == 204
    answer = get(client, "p_a")
    assert answer.status_code == 404 and answer.json() == never_existed(client)


@pytest.mark.parametrize("project_id", ["p_never-existed", "..", "a%2Fb", "x" * 200])
def test_an_unknown_or_unsafe_id_answers_404(database, client, project_id):
    answer = get(client, project_id)
    assert answer.status_code == 404 and answer.json() == never_existed(client)


def test_a_run_row_of_another_tenant_naming_this_project_is_not_in_it(database, client, storage):
    add_project(database, "p_a", tenant=A)
    add_project(database, "p_a2", tenant=B)
    a_run(database, storage, RUN_1, "p_a", tenant=A)
    # B's run, under B's folder, with a row that names A's project id.
    write_run(storage, RUN_2, "p_a", tenant=B)
    with database.begin() as connection:
        connection.execute(run.insert().values(tenant=B, run_id=RUN_2, project="p_a", study="S-1", corner="weak",
                                               pack_version=1, bytes=4))
    names = files_of(opened(get(client, "p_a", tenant=A)))
    assert not any(RUN_2 in name for name in names)
    assert get(client, "p_a", tenant=B).status_code == 404


def test_the_examples_are_readable(database, client, storage):
    add_project(database, "mesh-6", tenant=EXAMPLES, name="mesh-6", versions=(1,))
    a_run(database, storage, RUN_1, "mesh-6", tenant=EXAMPLES)
    names = files_of(opened(get(client, "mesh-6", tenant=EXAMPLES)))
    assert "mesh-6/v1/gates.yaml" in names and f"mesh-6/runs/{RUN_1}/report.md" in names
    assert get(client, "mesh-6", tenant=A).status_code == 404


def test_a_tenant_that_is_not_a_workspace_id_answers_400(client):
    answer = get(client, "p_a", tenant="not-a-uuid")
    assert answer.status_code == 400 and answer.json()["error"]["code"] == "bad_request"


def test_the_tenant_id_is_read_in_lower_case(database, client):
    add_project(database, "p_a")
    assert opened(get(client, "p_a", tenant=A.upper()))


# ---------- streamed ----------


def test_the_zip_is_streamed_a_chunk_at_a_time(tmp_path):
    """A large file goes out in small chunks, and the first leaves before the file is read to its end."""
    size = 4 * 1024 * 1024
    big = tmp_path / "big.bin"
    big.write_bytes(os.urandom(size))  # random bytes do not compress
    handle = open(big, "rb")  # noqa: SIM115 (the stream closes it)
    seen_at = []

    def entries():
        yield archive.Entry("p/big.bin", WHEN, handle=handle)

    chunks = []
    for chunk in archive.zip_stream("p", WHEN, entries()):
        if not seen_at:
            seen_at.append(handle.tell())
        chunks.append(chunk)
    assert handle.closed
    assert seen_at[0] < size
    assert len(chunks) > 8 and max(len(c) for c in chunks) <= 4 * archive.CHUNK
    z = zipfile.ZipFile(io.BytesIO(b"".join(chunks)))
    assert z.read("p/big.bin") == big.read_bytes()


def test_a_file_that_grows_while_it_is_read_is_cut_at_the_size_found_at_open(tmp_path):
    path = tmp_path / "grows.log"
    path.write_bytes(b"a" * 1000)
    handle = open(path, "rb")  # noqa: SIM115 (the stream closes it)

    def entries():
        size = os.fstat(handle.fileno()).st_size
        with open(path, "ab") as more:
            more.write(b"b" * 500)
        yield archive.Entry("p/grows.log", WHEN, handle=handle, size=size)

    z = zipfile.ZipFile(io.BytesIO(b"".join(archive.zip_stream("p", WHEN, entries()))))
    assert z.read("p/grows.log") == b"a" * 1000
