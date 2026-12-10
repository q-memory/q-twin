"""A study held at two points, for `tests/test_web_cases.py`, then run for real.

The worker starts it as it starts a real study, with the real study's arguments after ``--then <module>``:

    1. it prints a line and waits for the file ``go-1`` in its working folder (the job's folder): the job is
       running and the study has made no run folder yet;
    2. it makes the run folder ``<results>/s<N>/<run id>/`` the worker watches and writes a partial
       ``results.h5`` there with ``progress = "1 of 2 seeds"``, then waits for ``go-2``;
    3. it removes that folder and runs ``<module>`` (the real study) with the same arguments, so the job ends as the
       real study ends it.

Each wait ends by itself after ``WAIT_S`` with exit 4, so a test that goes wrong leaves no process behind for long;
a stopped or cancelled job is killed by the worker at either wait.
"""

from __future__ import annotations

import importlib
import re
import shutil
import sys
import time
from pathlib import Path

from studies._run import write_h5

WAIT_S = 30


def wait_for(name: str) -> bool:
    end = time.monotonic() + WAIT_S
    while time.monotonic() < end:
        if Path(name).exists():
            return True
        time.sleep(0.05)
    return False


def value(argv: list[str], flag: str) -> str:
    return argv[argv.index(flag) + 1]


def main(argv: list[str]) -> int:
    module = value(argv, "--then")
    at = argv.index("--then")
    study_args = argv[:at] + argv[at + 2:]
    number = re.fullmatch(r"studies\.s(\d+)(_\w+)?", module).group(1)
    print("held study waiting at step 1", flush=True)
    if not wait_for("go-1"):
        return 4
    folder = Path(value(study_args, "--results-root")) / f"s{number}" / value(study_args, "--run-id")
    folder.mkdir(parents=True)
    write_h5(folder / "results.h5", {"state": "running", "progress": "1 of 2 seeds"}, [])
    print("held study waiting at step 2", flush=True)
    if not wait_for("go-2"):
        return 4
    shutil.rmtree(folder)
    return importlib.import_module(module).main(study_args)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
