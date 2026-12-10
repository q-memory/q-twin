"""Storage paths: every path under the data root is built from validated ids, in the layout of BACKEND §6."""
import os

import pytest
from conftest import dev_settings

from engine.errors import EngineError
from engine.storage import ID_MAX, RUN_FILE, Storage, UnsafePath, valid_id
from engine.tenancy import EXAMPLES

WORKSPACE = "0b6f3d0e-5a51-4f0c-9d0e-3c1b2a4d5e6f"
RUN = "2026-12-10T1200_s1_demo_nominal"
BAD_IDS = ["", ".", "..", "a..b", "../x", "a/b", "a\\b", "/abs", "/", "x\x00y", "a b", "ä", "a\n",
           "x" * (ID_MAX + 1)]


@pytest.fixture
def storage(tmp_path):
    return Storage(tmp_path / "data")


def refused(call, *args):
    with pytest.raises(EngineError) as caught:
        call(*args)
    return caught.value


# ----- ids


@pytest.mark.parametrize("good", ["s1", "demo-mesh-6", "a.b", "A_b-9", "x" * ID_MAX, "abc1234", ".hidden"])
def test_an_id_of_letters_digits_dot_underscore_and_dash_is_valid(good):
    assert valid_id(good, "project") == good


@pytest.mark.parametrize("bad", BAD_IDS)
def test_any_other_id_is_a_bad_request_that_names_it(bad):
    error = refused(valid_id, bad, "project")
    assert (error.status, error.code) == (400, "bad_request")
    assert "project" in error.message
    assert not isinstance(error, UnsafePath)


# ----- the layout


def test_the_paths_follow_the_layout(storage, tmp_path):
    root = (tmp_path / "data").absolute()
    assert storage.root == root
    assert storage.project_dir(WORKSPACE, "p1") == root / "tenants" / WORKSPACE / "projects" / "p1"
    assert storage.run_dir(WORKSPACE, "p1", "s1", RUN) == (
        root / "tenants" / WORKSPACE / "projects" / "p1" / "results" / "s1" / RUN)
    assert storage.job_pack_dir("j-42") == root / "jobs" / "j-42" / "pack"
    assert storage.source_dir("src.a", "abc1234") == root / "sources" / "src.a" / "abc1234"


def test_the_examples_tenant_has_the_same_layout(storage):
    assert storage.run_dir(EXAMPLES, "demo-mesh-6", "s1", RUN) == (
        storage.root / "tenants" / "_examples" / "projects" / "demo-mesh-6" / "results" / "s1" / RUN)


def test_the_tenant_is_checked_and_kept_in_lower_case(storage):
    assert storage.project_dir(WORKSPACE.upper(), "p1").parts[-3] == WORKSPACE
    error = refused(storage.project_dir, "someone", "p1")
    assert (error.status, error.code) == (400, "bad_request") and "tenant" in error.message


def test_the_root_comes_from_the_settings(tmp_path):
    settings = dev_settings(QTWIN_DATA=str(tmp_path / "elsewhere"))
    assert Storage.from_settings(settings).root == tmp_path / "elsewhere"


def test_a_relative_root_is_made_absolute(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert Storage("data").root == tmp_path / "data"


@pytest.mark.parametrize("bad", BAD_IDS)
@pytest.mark.parametrize("place", ["project", "study", "run_id"])
def test_a_bad_id_in_a_run_path_is_refused(storage, bad, place):
    ids = {"project": "p1", "study": "s1", "run_id": RUN, place: bad}
    error = refused(storage.run_dir, WORKSPACE, ids["project"], ids["study"], ids["run_id"])
    assert (error.status, error.code) == (400, "bad_request") and place in error.message


@pytest.mark.parametrize("bad", BAD_IDS)
def test_a_bad_job_source_or_commit_id_is_refused(storage, bad):
    assert refused(storage.job_pack_dir, bad).status == 400
    assert refused(storage.source_dir, bad, "abc1234").status == 400
    assert refused(storage.source_dir, "src", bad).status == 400


def test_a_path_is_built_without_creating_anything(storage):
    storage.run_dir(WORKSPACE, "p1", "s1", RUN)
    assert not storage.root.exists()


# ----- symlinks


def plant(link, target):
    link.parent.mkdir(parents=True, exist_ok=True)
    target.mkdir(parents=True, exist_ok=True)
    os.symlink(target, link)


@pytest.mark.parametrize("hop", ["tenants", f"tenants/{WORKSPACE}", f"tenants/{WORKSPACE}/projects/p1",
                                 f"tenants/{WORKSPACE}/projects/p1/results/s1",
                                 f"tenants/{WORKSPACE}/projects/p1/results/s1/{RUN}"])
def test_a_symlink_anywhere_on_the_way_to_a_run_is_refused(storage, tmp_path, hop):
    plant(storage.root / hop, tmp_path / "outside")
    with pytest.raises(UnsafePath) as caught:
        storage.run_dir(WORKSPACE, "p1", "s1", RUN)
    assert caught.value.code != "bad_request"
    assert str(tmp_path / "outside") not in caught.value.message


def test_a_symlinked_job_or_source_folder_is_refused(storage, tmp_path):
    plant(storage.root / "jobs" / "j1", tmp_path / "outside")
    plant(storage.root / "sources" / "src" / "abc1234", tmp_path / "outside2")
    with pytest.raises(UnsafePath):
        storage.job_pack_dir("j1")
    with pytest.raises(UnsafePath):
        storage.source_dir("src", "abc1234")


def test_a_dangling_symlink_is_refused_too(storage, tmp_path):
    (storage.root / "jobs").mkdir(parents=True)
    os.symlink(tmp_path / "nowhere", storage.root / "jobs" / "j1")
    with pytest.raises(UnsafePath):
        storage.job_pack_dir("j1")


def test_real_folders_on_the_way_are_fine(storage):
    run = storage.run_dir(WORKSPACE, "p1", "s1", RUN)
    run.mkdir(parents=True)
    assert storage.run_dir(WORKSPACE, "p1", "s1", RUN) == run


def test_a_symlinked_data_root_is_the_operators_choice(tmp_path):
    (tmp_path / "disk").mkdir()
    os.symlink(tmp_path / "disk", tmp_path / "data")
    assert Storage(tmp_path / "data").job_pack_dir("j1") == tmp_path / "data" / "jobs" / "j1" / "pack"


# ----- run files


@pytest.mark.parametrize("name", ["fig_1.svg", "fig_t2-heater_map.svg", "results.csv", "results.h5", "run.log"])
def test_a_run_file_of_the_contract_pattern_is_inside_the_run_folder(storage, name):
    run = storage.run_dir(WORKSPACE, "p1", "s1", RUN)
    assert RUN_FILE.fullmatch(name)
    assert storage.run_file(run, name) == run / name


@pytest.mark.parametrize("name", ["", "report.md", "fig_.svg", "fig_a.svg/x", "../results.csv", "/etc/passwd",
                                  "fig_a.b.svg", "fig_../x.svg", "results.csv\n", "results.csv.bak", ".run.log",
                                  "sub/run.log", "fig_a\\b.svg", "RUN.LOG"])
def test_any_other_run_file_name_is_not_found(storage, name):
    run = storage.run_dir(WORKSPACE, "p1", "s1", RUN)
    error = refused(storage.run_file, run, name)
    assert (error.status, error.code) == (404, "not_found")


def test_a_symlinked_run_file_is_refused(storage, tmp_path):
    run = storage.run_dir(WORKSPACE, "p1", "s1", RUN)
    run.mkdir(parents=True)
    (tmp_path / "secret").write_text("x")
    os.symlink(tmp_path / "secret", run / "run.log")
    with pytest.raises(UnsafePath):
        storage.run_file(run, "run.log")


def test_a_run_file_below_a_symlinked_folder_is_refused(storage, tmp_path):
    plant(storage.root / "tenants" / WORKSPACE, tmp_path / "outside")
    run = storage.root / "tenants" / WORKSPACE / "projects" / "p1" / "results" / "s1" / RUN
    with pytest.raises(UnsafePath):
        storage.run_file(run, "run.log")


@pytest.mark.parametrize("folder", ["/etc", "{root}/../elsewhere", "{root}/tenants/../../elsewhere", "{root}/jobs/j1/pack",
                                    "{root}/tenants/" + WORKSPACE + "/projects/p1"])
def test_a_folder_that_is_not_a_run_folder_under_the_root_is_refused(storage, folder):
    from pathlib import Path

    with pytest.raises(UnsafePath):
        storage.run_file(Path(folder.format(root=storage.root)), "run.log")


# ----- the results folders and a run folder's ids


def test_the_results_folders_follow_the_layout(storage):
    project = storage.project_dir(WORKSPACE, "p1")
    assert storage.results_dir(WORKSPACE, "p1") == project / "results"
    assert storage.results_dir(WORKSPACE, "p1", "s1") == project / "results" / "s1"
    assert storage.run_dir(WORKSPACE, "p1", "s1", RUN).parent == storage.results_dir(WORKSPACE, "p1", "s1")
    assert refused(storage.results_dir, WORKSPACE, "p1", "../s1").status == 400


def test_a_run_folder_gives_back_its_ids(storage):
    run = storage.run_dir(EXAMPLES, "demo-mesh-6", "s1", RUN)
    assert storage.run_parts(run) == (EXAMPLES, "demo-mesh-6", "s1", RUN)
    assert storage.run_parts(run).project == "demo-mesh-6"


@pytest.mark.parametrize("folder", ["/etc", "{root}/jobs/j1/pack", "{root}/tenants/" + WORKSPACE + "/projects/p1",
                                    "{root}/tenants/someone/projects/p1/results/s1/" + RUN])
def test_a_folder_that_is_not_a_run_folder_has_no_run_ids(storage, folder):
    from pathlib import Path

    with pytest.raises(UnsafePath):
        storage.run_parts(Path(folder.format(root=storage.root)))


# ----- opening without following a link (a link planted between the check and the use)


def a_run_with_a_log(storage):
    run = storage.run_dir(WORKSPACE, "p1", "s1", RUN)
    run.mkdir(parents=True)
    (run / "run.log").write_text("line 1\n")
    return run


def test_a_file_below_the_root_opens(storage):
    run = a_run_with_a_log(storage)
    with storage.open_file(storage.run_file(run, "run.log")) as f:
        assert f.read() == b"line 1\n"


def test_a_missing_file_is_file_not_found(storage):
    run = a_run_with_a_log(storage)
    with pytest.raises(FileNotFoundError):
        storage.open_file(run / "results.csv")
    with pytest.raises(FileNotFoundError):
        storage.open_file(storage.root / "tenants" / "nobody" / "x")


def test_a_file_swapped_for_a_link_after_the_check_is_refused(storage, tmp_path):
    run = a_run_with_a_log(storage)
    checked = storage.run_file(run, "run.log")
    (tmp_path / "secret").write_text("secret")
    (run / "run.log").unlink()
    os.symlink(tmp_path / "secret", run / "run.log")
    with pytest.raises(UnsafePath):
        storage.open_file(checked)


@pytest.mark.parametrize("hop", ["tenants", f"tenants/{WORKSPACE}/projects/p1",
                                 f"tenants/{WORKSPACE}/projects/p1/results/s1/{RUN}"])
def test_a_folder_swapped_for_a_link_after_the_check_is_refused(storage, tmp_path, hop):
    import shutil

    run = a_run_with_a_log(storage)
    checked = storage.run_file(run, "run.log")
    copy = tmp_path / "copy"
    shutil.copytree(storage.root / hop, copy)
    shutil.rmtree(storage.root / hop)
    os.symlink(copy, storage.root / hop)
    assert (run / "run.log").read_text() == "line 1\n"  # an ordinary open would follow the link
    with pytest.raises(UnsafePath):
        storage.open_file(checked)


def test_only_a_regular_file_opens(storage):
    run = a_run_with_a_log(storage)
    (run / "results.csv").mkdir()
    with pytest.raises(UnsafePath):
        storage.open_file(run / "results.csv")


def test_a_fifo_is_refused_without_waiting_for_a_writer(storage):
    run = a_run_with_a_log(storage)
    os.mkfifo(run / "results.csv")
    with pytest.raises(UnsafePath):
        storage.open_file(run / "results.csv")


@pytest.mark.parametrize("path", ["/etc/passwd", "{root}/../outside", "{root}/tenants/../../outside"])
def test_a_file_outside_the_root_is_refused(storage, tmp_path, path):
    from pathlib import Path

    storage.root.mkdir()
    (tmp_path / "outside").write_text("x")
    with pytest.raises(UnsafePath):
        storage.open_file(Path(path.format(root=storage.root)))


def test_a_folder_lists_its_entries_without_following_links(storage, tmp_path):
    import stat

    run = a_run_with_a_log(storage)
    (tmp_path / "big").write_text("x" * 1000)
    os.symlink(tmp_path / "big", run / "results.csv")
    (run / "sub").mkdir()
    found = storage.entries(run)
    assert set(found) == {"run.log", "results.csv", "sub"}
    assert stat.S_ISREG(found["run.log"].st_mode) and found["run.log"].st_size == 7
    assert stat.S_ISLNK(found["results.csv"].st_mode)
    assert stat.S_ISDIR(found["sub"].st_mode)


def test_a_missing_folder_has_no_entries(storage):
    assert storage.entries(storage.results_dir(WORKSPACE, "p1")) == {}


def test_a_linked_folder_has_its_entries_refused(storage, tmp_path):
    plant(storage.root / "tenants" / WORKSPACE, tmp_path / "outside")
    with pytest.raises(UnsafePath):
        storage.entries(storage.root / "tenants" / WORKSPACE / "projects")
