"""Every path under the data root (`QTWIN_DATA`) is built here, from validated ids, in the layout of BACKEND §6:

    tenants/<tenant>/projects/<project>/results/<study>/<run_id>/    a run (the examples under tenant _examples)
    jobs/<job_id>/pack/                                              the six files a job ran with
    jobs/<job_id>/packs/<i>/                                         S-8: the six files of each pack it compares
    sources/<source_id>/<commit>/                                    synced source versions, read-only

No other module joins a path under the data root. An id that is not one safe path segment is a 400. A symlink
anywhere between the root and the path is refused with `UnsafePath`: the engine never follows a link out of
its own folders. The root itself may be a link; that is the operator's choice. A path is mostly only built,
never created: the caller makes the folders it writes. What changes anything: `remove_project`, `remove_job` and
`remove_tenant` delete a project's, a job's or a workspace's folder (U-03, U-04); `write_job_pack`,
`write_compared_pack` (the other packs of an S-8 job, `jobs/<job_id>/packs/<i>/<name>/`), `write_file` and
`create_file` write what the worker writes (J-04), and `make_folders` makes its folders, with no link followed. `tree_bytes` totals a folder's files
(J-07).

The check above runs before the path is used, so a link planted between the two would still be followed by an
ordinary `open`. `open_file` and `entries` close that gap for reads: they walk down from the root one folder at
a time, each opened relative to the last with `O_NOFOLLOW`, so a link anywhere below the root fails the open
itself. POSIX only (`O_NOFOLLOW`, `dir_fd`); the engine runs on Linux.
"""
from __future__ import annotations

import errno
import os
import re
import shutil
import stat
from collections.abc import Mapping
from pathlib import Path
from typing import BinaryIO, NamedTuple

from engine.config import Settings
from engine.errors import EngineError
from engine.tenancy import valid_tenant

ID_MAX = 128
_ID = re.compile(r"[A-Za-z0-9._-]+")
# The run files web may ask for, as the contract's pattern for GET /v1/runs/{run_id}/files/{name}.
RUN_FILE = re.compile(r"fig_[A-Za-z0-9_-]+\.svg|results\.csv|results\.h5|run\.log")


class RunPath(NamedTuple):
    """The ids a run folder was built from."""

    tenant: str
    project: str
    study: str
    run_id: str


class UnsafePath(EngineError):
    """A symlink on the way to a path, or a folder that storage did not build.

    Not the caller's mistake, so it is not a 400; the answer says no more than "Not found" and names no path.
    """

    def __init__(self, reason: str):
        super().__init__(404, "not_found", "Not found")
        self.reason = reason

    def __str__(self) -> str:
        return self.reason


def valid_id(value: str, what: str) -> str:
    """The id, if it is safe as one path segment (BACKEND §3, Ids), or a 400 that names `what`.

    Letters, digits, '.', '_' and '-', at most 128 characters; never '.' and never with '..' in it.
    """
    if len(value) > ID_MAX or not _ID.fullmatch(value) or value == "." or ".." in value:
        raise EngineError(400, "bad_request",
                          f"{what} must be letters, digits, '.', '_' or '-', at most {ID_MAX} characters")
    return value


class Storage:
    """The paths under one data root."""

    def __init__(self, root: Path | str):
        self.root = Path(root).absolute()

    @classmethod
    def from_settings(cls, settings: Settings) -> Storage:
        return cls(settings.data)

    def project_dir(self, tenant: str, project: str) -> Path:
        return self._checked(self._project(tenant, project))

    def results_dir(self, tenant: str, project: str, study: str | None = None) -> Path:
        """A project's results folder, or the folder of one study in it."""
        path = self._project(tenant, project) / "results"
        return self._checked(path if study is None else path / valid_id(study, "study"))

    def run_dir(self, tenant: str, project: str, study: str, run_id: str) -> Path:
        return self._checked(self.results_dir(tenant, project, study) / valid_id(run_id, "run_id"))

    def job_dir(self, job_id: str) -> Path:
        """`jobs/<job_id>/`: the job's pack, its `run.log`, and the study's working folder."""
        return self._checked(self.root / "jobs" / valid_id(job_id, "job_id"))

    def job_pack_dir(self, job_id: str) -> Path:
        return self._checked(self.job_dir(job_id) / "pack")

    def job_log(self, job_id: str) -> Path:
        """`jobs/<job_id>/run.log`: what the study printed while it ran."""
        return self._checked(self.job_dir(job_id) / "run.log")

    def write_job_pack(self, job_id: str, name: str, files: Mapping[str, str]) -> Path:
        """Write a pack's files to `jobs/<job_id>/pack/<name>/` and return that folder. A study given
        `--pack-dir` takes the pack's name from the folder's name. Each file name must be one safe segment."""
        return self._write_pack(self.job_pack_dir(job_id), name, files)

    def job_packs_dir(self, job_id: str, index: int) -> Path:
        """`jobs/<job_id>/packs/<index>/`: the folder of the pack an S-8 job compares at `compare[index]`."""
        if not isinstance(index, int) or isinstance(index, bool) or index < 0:
            raise ValueError("a compared pack's index is a whole number from 0")
        return self._checked(self.job_dir(job_id) / "packs" / str(index))

    def write_compared_pack(self, job_id: str, index: int, name: str, files: Mapping[str, str]) -> Path:
        """Write one pack an S-8 job compares, `compare[index]`, to `jobs/<job_id>/packs/<index>/<name>/` and
        return that folder: each compared pack in a folder of its own, named after the pack, so two packs of one
        name never meet. As `write_job_pack`, no link is followed."""
        return self._write_pack(self.job_packs_dir(job_id, index), name, files)

    def _write_pack(self, parent: Path, name: str, files: Mapping[str, str]) -> Path:
        folder = self._checked(parent / valid_id(name, "pack name"))
        names = {valid_id(file_name, "pack file name"): text for file_name, text in files.items()}
        self.make_folders(folder)
        for file_name, text in names.items():
            self.write_file(folder / file_name, text.encode("utf-8", "surrogatepass"))
        return folder

    def make_folders(self, folder: Path) -> Path:
        """Make a folder below the root and the folders on the way, one at a time, each opened with `O_NOFOLLOW`
        relative to the last, so a link anywhere below the root, even one planted after the path was checked, is
        refused (`UnsafePath`) and nothing is made through it. The root itself may be a link, and is made when
        missing. A folder that exists already is fine. Returns the folder."""
        self.root.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        try:
            for part in folder.relative_to(self.root).parts:
                if part == "..":
                    raise UnsafePath("the path leaves the data root")
                try:
                    os.mkdir(part, 0o755, dir_fd=fd)
                except FileExistsError:
                    pass
                below = _open_at(fd, part, os.O_DIRECTORY)
                os.close(fd)
                fd = below
        finally:
            os.close(fd)
        return folder

    def write_file(self, path: Path, data: bytes) -> None:
        """Write (or replace) a file below the root; a link on the way or as the file is `UnsafePath`."""
        with self.create_file(path) as f:
            f.write(data)

    def create_file(self, path: Path) -> BinaryIO:
        """A file below the root, created or emptied, open for writing; no link followed on the way or as it."""
        path = Path(path)
        folder = self._open_folder(path.parent)
        try:
            fd = _open_at(folder, path.name, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode=0o644)
        finally:
            os.close(folder)
        return os.fdopen(fd, "wb")

    def append_file(self, path: Path, data: bytes) -> None:
        """Add to the end of a file below the root, created when missing; no link followed on the way or as it."""
        path = Path(path)
        folder = self._open_folder(path.parent)
        try:
            fd = _open_at(folder, path.name, os.O_WRONLY | os.O_CREAT | os.O_APPEND, mode=0o644)
        finally:
            os.close(folder)
        with os.fdopen(fd, "ab") as f:
            f.write(data)

    def source_dir(self, source_id: str, commit: str) -> Path:
        return self._checked(self.root / "sources" / valid_id(source_id, "source_id") / valid_id(commit, "commit"))

    def run_file(self, run_dir: Path, name: str) -> Path:
        """A run file inside a run folder that `run_dir` built. The file may not exist yet.

        A name that is not of the contract's pattern is 404, as web is told. A folder that is not a run
        folder under this root, or a link on the way or as the file itself, is `UnsafePath`.
        """
        if not RUN_FILE.fullmatch(name):
            raise EngineError(404, "not_found", "Not found")
        self.run_parts(run_dir)
        return self._checked(Path(run_dir) / name)

    def run_parts(self, run_dir: Path) -> RunPath:
        """The ids of a run folder that `run_dir` built; any other folder is `UnsafePath`."""
        folder = Path(run_dir)
        try:
            parts = folder.relative_to(self.root).parts
        except ValueError:
            raise UnsafePath("the run folder is not under the data root") from None
        if len(parts) != 7 or parts[0:6:2] != ("tenants", "projects", "results"):
            raise UnsafePath("the folder is not a run folder")
        try:
            built = self.run_dir(parts[1], parts[3], parts[5], parts[6])
        except UnsafePath:
            raise
        except EngineError:
            raise UnsafePath("the run folder was not built from valid ids") from None
        if built != folder:
            raise UnsafePath("the run folder was not built from valid ids")
        return RunPath(*built.relative_to(self.root).parts[1:7:2], parts[6])

    def open_file(self, path: Path) -> BinaryIO:
        """A regular file below the root, opened for reading with no link followed on the way or as the file.

        `FileNotFoundError` when it or a folder on the way does not exist; `UnsafePath` for a link, or for
        anything that is not a regular file.
        """
        path = Path(path)
        folder = self._open_folder(path.parent)
        try:
            fd = _open_at(folder, path.name, os.O_NONBLOCK)  # a FIFO opens at once, and is refused below
        finally:
            os.close(folder)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise UnsafePath("not a regular file")
            return os.fdopen(fd, "rb")
        except BaseException:
            os.close(fd)
            raise

    def entries(self, folder: Path) -> dict[str, os.stat_result]:
        """The names in a folder below the root, each with its `lstat` (a link is listed as a link, never
        followed). An empty dict when the folder does not exist; `UnsafePath` for a link on the way."""
        try:
            fd = self._open_folder(Path(folder))
        except FileNotFoundError:
            return {}
        try:
            return {name: os.stat(name, dir_fd=fd, follow_symlinks=False) for name in os.listdir(fd)}
        finally:
            os.close(fd)

    def tree_bytes(self, folder: Path) -> int:
        """The total size of the regular files in a folder below the root and in every folder below it (J-07: a
        run's `bytes`). A link is neither followed nor counted; a link on the way is `UnsafePath`; a folder that is
        not there is 0."""
        try:
            fd = self._open_folder(Path(folder))
        except FileNotFoundError:
            return 0
        return _tree_bytes(fd)

    def remove_project(self, tenant: str, project: str) -> None:
        """Remove a project's folder and everything in it (U-03). Nothing there is fine."""
        self._remove(self._project(tenant, project))

    def remove_job(self, job_id: str) -> None:
        """Remove a job's folder, `jobs/<job_id>/`, with the pack it ran with. Nothing there is fine."""
        self._remove(self.root / "jobs" / valid_id(job_id, "job_id"))

    def remove_run(self, run_dir: Path) -> None:
        """Remove a run folder that `run_dir` built, and everything in it (J-05: a cancelled run, or one stopped at
        its time limit). Any other folder is `UnsafePath`; nothing there is fine."""
        self.run_parts(run_dir)
        self._remove(Path(run_dir))

    def remove_tenant(self, tenant: str) -> None:
        """Remove a workspace's folder, `tenants/<tenant>/`, and everything in it (U-04). Nothing there is fine."""
        self._remove(self.root / "tenants" / valid_tenant(tenant))

    def _remove(self, path: Path) -> None:
        """Remove one file, link or folder tree below the root. No link is followed: a link on the way is
        `UnsafePath` and nothing is removed; a link as the path, or inside the tree, is removed as a link and its
        target is kept (`shutil.rmtree` with `dir_fd` walks by descriptor and never follows one)."""
        try:
            folder = self._open_folder(path.parent)
        except FileNotFoundError:
            return
        try:
            try:
                entry = os.stat(path.name, dir_fd=folder, follow_symlinks=False)
            except FileNotFoundError:
                return
            if stat.S_ISDIR(entry.st_mode):
                shutil.rmtree(path.name, dir_fd=folder)
            else:
                os.unlink(path.name, dir_fd=folder)
        finally:
            os.close(folder)

    def _open_folder(self, folder: Path) -> int:
        """A descriptor of a folder below the root, reached one part at a time with no link followed."""
        try:
            parts = folder.relative_to(self.root).parts
        except ValueError:
            raise UnsafePath("the path is not under the data root") from None
        if ".." in parts:
            raise UnsafePath("the path leaves the data root")
        fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        try:
            for part in parts:
                below = _open_at(fd, part, os.O_DIRECTORY)
                os.close(fd)
                fd = below
        except BaseException:
            os.close(fd)
            raise
        return fd

    def _project(self, tenant: str, project: str) -> Path:
        return self.root / "tenants" / valid_tenant(tenant) / "projects" / valid_id(project, "project")

    def _checked(self, path: Path) -> Path:
        """The path, if no part of it below the root is a symlink. Parts that do not exist yet are fine."""
        current = self.root
        for part in path.relative_to(self.root).parts:
            current = current / part
            if current.is_symlink():
                raise UnsafePath("a symlink on the way under the data root")
            if not os.path.lexists(current):
                break
        return path


def _tree_bytes(fd: int) -> int:
    """The bytes of the regular files below an open folder, which it closes; a link is never followed."""
    total = 0
    try:
        for name in os.listdir(fd):
            try:
                entry = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if stat.S_ISREG(entry.st_mode):
                    total += entry.st_size
                elif stat.S_ISDIR(entry.st_mode):
                    total += _tree_bytes(_open_at(fd, name, os.O_DIRECTORY))
            except (FileNotFoundError, UnsafePath):     # gone meanwhile, or replaced by a link
                continue
    finally:
        os.close(fd)
    return total


def _open_at(folder: int, name: str, flags: int, mode: int = 0o777) -> int:
    """Open one name inside an open folder, refusing a link (POSIX `openat` with `O_NOFOLLOW`). Without
    `O_WRONLY` in `flags` it opens for reading."""
    try:
        return os.open(name, os.O_NOFOLLOW | os.O_CLOEXEC | flags, mode, dir_fd=folder)
    except OSError as error:
        if error.errno in (errno.ELOOP, errno.ENOTDIR):
            raise UnsafePath("a symlink, or a file where a folder should be, under the data root") from None
        raise
