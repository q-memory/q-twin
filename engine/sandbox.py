"""The sandbox around a study (G-06, the security review's F4): the kernel's Landlock, through `ctypes`.

    python -m engine.sandbox [--read <path>]… [--write <path>]… -- <the study's command>

The launcher sets `PR_SET_NO_NEW_PRIVS`, makes one Landlock ruleset, restricts itself, then `execvp`s the study. The
study, and everything it starts, keeps the restriction: no process can undo it, and no root is needed. The worker
puts the launcher in front of every study's command, after `nice` (`engine.worker.study_command`).

What the ruleset handles: every file right the running kernel's Landlock ABI knows (ABI 1: execute, read and
write files, read folders, remove and make every kind of entry; ABI 2: move or link an entry into another folder;
ABI 3: truncate; ABI 5: device ioctls); from ABI 4 TCP bind and TCP connect, with no port rule, so every TCP
connection and every listening TCP port is refused, the database's included; from ABI 6 the scope of abstract unix
sockets and of signals, so a study can neither reach an abstract socket nor signal a process outside its sandbox
(the worker, being outside, still signals the study). UDP is not covered by Landlock: the worker's container has no
route out (`compose.yaml`, an `internal` network).

What a study may reach (found by running S-1 to S-5, S-7 and S-8 on the made-up packs in it and adding only what
one was refused; nothing else is reachable):

    read and execute    Python and its libraries: `sys.prefix`, `sys.base_prefix`, and the folders of the
                        installed packages `studies`, `qmemory_sim` and `theme`; `/usr`, `/lib`, `/lib64`, `/bin`,
                        `/sbin`; `/etc`
    read                `/var/cache/fontconfig` (the system's font cache, where there is one; without it each
                        run builds it again); each `--read` path: the results folder of the job's own project (a
                        study opens it to make its run folder below it without following a link), for S-8 those of
                        the projects it compares, of the same tenant, and a stand-in study's own file (tests)
    read and write      each `--write` path: the job's folder `jobs/<job id>/` (its HOME and working folder, which
                        holds the pack(s) it runs on) and its own study's results folder
                        `tenants/<tenant>/projects/<project>/results/s<N>/`; `/dev/shm` (the process pool's locks)
    devices             `/dev/null` read and write; `/dev/urandom`, `/dev/random` read

A study may not make a link, a socket file, a pipe file or a device in its folders. `/proc` and `/sys` are not
reachable: the studies need neither (refused there: `/proc/stat` and `/sys/devices/system/cpu/`, which glibc and
OpenBLAS read to count the CPUs; they then count them another way, and the runs are the same). Landlock does not
hide names: a study can still `stat` a path it cannot read.

Every number and struct is the kernel's (`linux/landlock.h`, `Documentation/userspace-api/landlock.rst`); the tests
(`tests/test_sandbox.py`) prove them on the running kernel. The launcher fails closed: when the ruleset cannot be
made or applied, it prints why and exits 126 without starting the study. Standard library only.
"""
from __future__ import annotations

import argparse
import ctypes
import importlib.util
import os
import stat
import sys
from collections.abc import Iterable, Sequence
from pathlib import Path

# ---------- the kernel's numbers (linux/landlock.h; the system call numbers are the same on every architecture
# the engine runs on, x86-64 and arm64)

SYS_CREATE_RULESET, SYS_ADD_RULE, SYS_RESTRICT_SELF = 444, 445, 446
PR_SET_NO_NEW_PRIVS = 38
CREATE_RULESET_VERSION = 1 << 0
RULE_PATH_BENEATH = 1

FS_EXECUTE = 1 << 0
FS_WRITE_FILE = 1 << 1
FS_READ_FILE = 1 << 2
FS_READ_DIR = 1 << 3
FS_REMOVE_DIR = 1 << 4
FS_REMOVE_FILE = 1 << 5
FS_MAKE_CHAR = 1 << 6
FS_MAKE_DIR = 1 << 7
FS_MAKE_REG = 1 << 8
FS_MAKE_SOCK = 1 << 9
FS_MAKE_FIFO = 1 << 10
FS_MAKE_BLOCK = 1 << 11
FS_MAKE_SYM = 1 << 12
FS_REFER = 1 << 13        # ABI 2
FS_TRUNCATE = 1 << 14     # ABI 3
FS_IOCTL_DEV = 1 << 15    # ABI 5
NET_BIND_TCP = 1 << 0     # ABI 4
NET_CONNECT_TCP = 1 << 1  # ABI 4
SCOPE_ABSTRACT_UNIX_SOCKET = 1 << 0   # ABI 6
SCOPE_SIGNAL = 1 << 1                 # ABI 6

#: The rights a rule on a file (not a folder) may carry; the others are refused by the kernel there.
FILE_RIGHTS = FS_EXECUTE | FS_WRITE_FILE | FS_READ_FILE | FS_TRUNCATE | FS_IOCTL_DEV
READ = FS_READ_FILE | FS_READ_DIR
READ_EXECUTE = READ | FS_EXECUTE
READ_WRITE = (READ | FS_WRITE_FILE | FS_TRUNCATE | FS_REMOVE_DIR | FS_REMOVE_FILE | FS_MAKE_DIR | FS_MAKE_REG
              | FS_REFER)
DEVICE_RW = FS_READ_FILE | FS_WRITE_FILE | FS_IOCTL_DEV
DEVICE_R = FS_READ_FILE | FS_IOCTL_DEV
#: The lowest ABI that also refuses TCP: production needs it (`engine.worker.use_sandbox`).
MIN_ABI = 4
REFUSED = 126           # the launcher's exit code when it cannot restrict itself


class RulesetAttr(ctypes.Structure):
    """`struct landlock_ruleset_attr` (ABI 6 size; an older kernel takes it when the newer fields are zero)."""
    _fields_ = [("handled_access_fs", ctypes.c_uint64), ("handled_access_net", ctypes.c_uint64),
                ("scoped", ctypes.c_uint64)]


class PathBeneath(ctypes.Structure):
    """`struct landlock_path_beneath_attr`, packed."""
    _pack_ = 1
    _fields_ = [("allowed_access", ctypes.c_uint64), ("parent_fd", ctypes.c_int32)]


class SandboxError(Exception):
    """The sandbox could not be made; the study must not start."""


def _libc() -> ctypes.CDLL:
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long
    return libc


def abi() -> int:
    """The running kernel's Landlock ABI version, or 0 when it has none (too old, or Landlock not enabled)."""
    if not sys.platform.startswith("linux"):
        return 0
    try:
        found = _libc().syscall(ctypes.c_long(SYS_CREATE_RULESET), None, ctypes.c_size_t(0),
                                ctypes.c_uint32(CREATE_RULESET_VERSION))
    except (OSError, AttributeError):
        return 0
    return max(0, int(found))


def handled_fs(version: int) -> int:
    """The file rights an ABI version knows."""
    rights = (1 << 13) - 1
    if version >= 2:
        rights |= FS_REFER
    if version >= 3:
        rights |= FS_TRUNCATE
    if version >= 5:
        rights |= FS_IOCTL_DEV
    return rights


def missing(version: int) -> str | None:
    """Why the sandbox is not whole on this kernel, or None when it is."""
    if version < 1:
        return "this kernel has no Landlock (Linux 5.13 or later, with Landlock among its security modules)"
    if version < MIN_ABI:
        return f"this kernel's Landlock is ABI {version}: TCP is refused only from ABI {MIN_ABI} (Linux 6.7)"
    return None


def _package_folders(names: Iterable[str]) -> list[Path]:
    folders = []
    for name in names:
        spec = importlib.util.find_spec(name)       # found, not imported
        if spec is not None and spec.submodule_search_locations:
            folders += [Path(each) for each in spec.submodule_search_locations]
    return folders


def base_rules() -> list[tuple[Path, int]]:
    """What every study may reach beside its own folders (the module's docstring)."""
    code = [Path(sys.prefix), Path(sys.base_prefix), *_package_folders(("studies", "qmemory_sim", "theme")),
            *(Path(p) for p in ("/usr", "/lib", "/lib64", "/bin", "/sbin", "/etc"))]
    return [*((path, READ_EXECUTE) for path in code), (Path("/var/cache/fontconfig"), READ),
            (Path("/dev/shm"), READ_WRITE),
            (Path("/dev/null"), DEVICE_RW), (Path("/dev/urandom"), DEVICE_R), (Path("/dev/random"), DEVICE_R)]


def _check(result: int, what: str) -> int:
    if result < 0:
        number = ctypes.get_errno()
        raise SandboxError(f"{what}: {os.strerror(number)} (errno {number})")
    return result


def restrict(rules: Sequence[tuple[Path, int]], version: int | None = None) -> int:
    """Restrict this process (one thread: call it before any thread starts) to `rules`, `(path, rights)` each; a
    path that is not there is left out. No TCP from ABI 4, no outside signal or abstract socket from ABI 6. The ABI
    used; a `SandboxError` when the kernel has no Landlock or refuses."""
    version = abi() if version is None else version
    if version < 1:
        raise SandboxError(missing(version))
    fs = handled_fs(version)
    attr = RulesetAttr(handled_access_fs=fs,
                       handled_access_net=NET_BIND_TCP | NET_CONNECT_TCP if version >= 4 else 0,
                       scoped=SCOPE_ABSTRACT_UNIX_SOCKET | SCOPE_SIGNAL if version >= 6 else 0)
    libc = _libc()
    ruleset = _check(libc.syscall(ctypes.c_long(SYS_CREATE_RULESET), ctypes.byref(attr),
                                  ctypes.c_size_t(ctypes.sizeof(attr)), ctypes.c_uint32(0)), "landlock_create_ruleset")
    try:
        for path, rights in rules:
            try:
                fd = os.open(path, os.O_PATH | os.O_CLOEXEC)
            except FileNotFoundError:
                continue
            try:
                allowed = rights & fs
                if not stat.S_ISDIR(os.fstat(fd).st_mode):
                    allowed &= FILE_RIGHTS
                if not allowed:
                    continue
                rule = PathBeneath(allowed_access=allowed, parent_fd=fd)
                _check(libc.syscall(ctypes.c_long(SYS_ADD_RULE), ctypes.c_int(ruleset),
                                    ctypes.c_int(RULE_PATH_BENEATH), ctypes.byref(rule), ctypes.c_uint32(0)),
                       f"landlock_add_rule {path}")
            finally:
                os.close(fd)
        _check(libc.prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0), "prctl(PR_SET_NO_NEW_PRIVS)")
        _check(libc.syscall(ctypes.c_long(SYS_RESTRICT_SELF), ctypes.c_int(ruleset), ctypes.c_uint32(0)),
               "landlock_restrict_self")
    finally:
        os.close(ruleset)
    return version


def launcher(*, write: Sequence[Path], read: Sequence[Path] = ()) -> list[str]:
    """The launcher's command line, up to and including `--`: the study's command follows it."""
    argv = [sys.executable, "-I", "-m", "engine.sandbox"]
    for path in read:
        argv += ["--read", str(path)]
    for path in write:
        argv += ["--write", str(path)]
    return [*argv, "--"]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m engine.sandbox",
                                     description="Run a command in the kernel's Landlock sandbox.")
    parser.add_argument("--read", type=Path, action="append", default=[], help="a path the command may read")
    parser.add_argument("--write", type=Path, action="append", default=[],
                        help="a folder the command may read and write")
    parser.add_argument("command", nargs=argparse.REMAINDER, help="-- then the command")
    args = parser.parse_args(argv)
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("give the command after --")
    for folder in args.write:
        if not folder.is_dir():
            print(f"engine.sandbox: the folder to write {folder} is not there; the study did not start",
                  file=sys.stderr)
            return REFUSED
    rules = [*base_rules(), *((path, READ) for path in args.read), *((path, READ_WRITE) for path in args.write)]
    try:
        restrict(rules)
    except (SandboxError, OSError) as error:
        print(f"engine.sandbox: the sandbox could not be made, so the study did not start: {error}",
              file=sys.stderr)
        return REFUSED
    try:
        os.execvp(command[0], command)
    except OSError as error:
        print(f"engine.sandbox: {command[0]}: {error}", file=sys.stderr)
        return REFUSED
    return REFUSED   # not reached: execvp replaces this process


if __name__ == "__main__":
    sys.exit(main())
