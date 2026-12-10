"""Every path under the data root (`QTWIN_DATA`) is built here, from validated ids, in the layout of BACKEND §6:

    tenants/<tenant>/projects/<project>/results/<study>/<run_id>/    a run (the examples under tenant _examples)
    jobs/<job_id>/pack/                                              the six files a job ran with
    sources/<source_id>/<commit>/                                    synced source versions, read-only

No other module joins a path under the data root. An id that is not one safe path segment is a 400. A symlink
anywhere between the root and the path is refused with `UnsafePath`: the engine never follows a link out of
its own folders. The root itself may be a link; that is the operator's choice. A path is only built, never
created: the caller makes the folders it writes.

The check above runs before the path is used, so a link planted between the two would still be followed by an
ordinary `open`. `open_file` and `entries` close that gap for reads: they walk down from the root one folder at
a time, each opened relative to the last with `O_NOFOLLOW`, so a link anywhere below the root fails the open
itself. POSIX only (`O_NOFOLLOW`, `dir_fd`); the engine runs on Linux.
"""
from __future__ import annotations

import errno
import os
import re
import stat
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

    def job_pack_dir(self, job_id: str) -> Path:
        return self._checked(self.root / "jobs" / valid_id(job_id, "job_id") / "pack")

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


def _open_at(folder: int, name: str, flags: int) -> int:
    """Open one name inside an open folder, refusing a link (POSIX `openat` with `O_NOFOLLOW`)."""
    try:
        return os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | flags, dir_fd=folder)
    except OSError as error:
        if error.errno in (errno.ELOOP, errno.ENOTDIR):
            raise UnsafePath("a symlink, or a file where a folder should be, under the data root") from None
        raise
