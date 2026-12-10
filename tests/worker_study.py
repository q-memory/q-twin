"""A stand-in study for the worker's tests: the real command line, and a behaviour chosen with ``--mode``.
Each mode runs as its own study number (S-90 to S-99), which names its results folder.

The worker starts it as it starts a real study (``nice``, its own process group, a small environment, the folder
``data/jobs/<job_id>/`` as its working folder). What the test needs to see is written into that folder:

    env       write ``child.json`` (its environment, process group, niceness and command line), then finish
    progress  start a helper process, write a partial ``results.h5`` with ``progress = "3 of 4 seeds"``, wait for
              ``release``, then finish and leave the helper running
    wait      start a second process in its group, write both process ids to ``pids.json``, wait for ``release``,
              then finish and leave the second process running
    fail      print some lines and exit with 3
    killed    print some lines, then end by SIGKILL, as the kernel ends a process when memory runs out
    crash     print a line, wait for ``release``, then exit with 1 (as a study whose pool process was killed)
    partial   write a partial ``results.h5`` in its run folder, then exit with 3
    norun     print a line and exit with 0, having written no run
    corners   run the three corners of `--corner all` as one run (J-10): nominal writes 0, 1, 2 of 2 seeds; weak
              writes 0 and 1 of 2 seeds, waits for ``release``, then finishes; then best
    pool      run one job per seed through the studies' own pool (``studies._chip.run_chips`` with ``--workers``),
              each job holding its process for ``HOLD_S``; write the ids of the processes that ran a job to
              ``pool.json``, then finish (J-11)

Every wait ends by itself after ``WAIT_S``, so a test that goes wrong leaves no process behind for long.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from studies._run import finish_root, footer, parse_study_args, run_all, run_dir, study_parser, write_h5

#: The study number each mode runs as, so the worker finds its folder ``s<N>`` as it finds a real study's.
STUDY_N = {"env": 91, "progress": 92, "wait": 93, "fail": 94, "killed": 95, "crash": 96, "partial": 97,
           "norun": 98, "corners": 99, "pool": 90}
WAIT_S = 30
HOLD_S = 0.4


def wait_for_release() -> bool:
    end = time.monotonic() + WAIT_S
    while time.monotonic() < end:
        if Path("release").exists():
            return True
        time.sleep(0.05)
    return False


def start_helper() -> None:
    """A second process in the study's group, its id and the study's written to ``pids.json``. It is left
    running on purpose: ending the whole group is the worker's work."""
    helper = subprocess.Popen([sys.executable, "-c", f"import time; time.sleep({WAIT_S})"])
    Path("pids.json").write_text(json.dumps([os.getpid(), helper.pid]))


def hold(seed: int) -> dict:
    """One job of the ``pool`` mode, run in a pool process (or in the study's own for ``--workers 1``)."""
    time.sleep(HOLD_S)
    return {"seed": seed, "pid": os.getpid()}


def finish(folder: Path, args) -> None:
    (folder / "report.md").write_text("# stand-in\n", encoding="utf-8")
    write_h5(folder / "results.h5", {"state": "done", "corner": args.corner, "seeds": args.seeds}, [])


def one_corner(args, n: int, corner: str) -> Path:
    """One corner of the ``corners`` mode, in the studies' form: progress as it goes, a report with its footer."""
    from qmemory_sim.labels import EvidenceLabel, Verdict

    started = time.monotonic()
    folder = run_dir(args.results, n, args.pack_name, corner, datetime.now())
    root = {"corner": corner, "seeds": 2, "evidence_label": "target"}
    for done in range(2 if corner == "weak" else 3):
        write_h5(folder / "results.h5", {**root, "state": "running", "progress": f"{done} of 2 seeds"}, [])
    if corner == "weak" and not wait_for_release():
        raise SystemExit(4)
    (folder / "report.md").write_text("\n".join([f"# stand-in, {corner}", "", "Text.", *footer(EvidenceLabel("target"))]),
                                      encoding="utf-8")
    write_h5(folder / "results.h5", finish_root({**root, "progress": "0 of 2 seeds"}, started, Verdict.PASS, corner), [])
    return folder


def main(argv=None) -> int:
    parser = study_parser("S-9x", "Worker stand-in", seeds="1000:1")
    parser.add_argument("--mode", required=True, choices=list(STUDY_N))
    args = parse_study_args(parser, argv)
    print(f"stand-in {args.mode} starting", flush=True)
    n = STUDY_N[args.mode]
    if args.mode == "env":
        Path("child.json").write_text(json.dumps({
            "env": dict(os.environ), "pid": os.getpid(), "pgid": os.getpgid(0), "nice": os.nice(0),
            "argv": sys.argv[1:]}))
        finish(run_dir(args.results, n, args.pack_name, args.corner, datetime.now()), args)
        return 0
    if args.mode == "progress":
        start_helper()
        folder = run_dir(args.results, n, args.pack_name, args.corner, datetime.now())
        write_h5(folder / "results.h5", {"state": "running", "progress": "3 of 4 seeds"}, [])
        if not wait_for_release():
            return 4
        finish(folder, args)
        return 0
    if args.mode == "wait":
        start_helper()
        if not wait_for_release():
            return 4
        finish(run_dir(args.results, n, args.pack_name, args.corner, datetime.now()), args)
        return 0
    if args.mode == "partial":
        folder = run_dir(args.results, n, args.pack_name, args.corner, datetime.now())
        write_h5(folder / "results.h5", {"state": "running", "progress": "1 of 4 seeds"}, [])
        print("the stand-in failed half way", file=sys.stderr)
        return 3
    if args.mode == "pool":
        from studies._chip import run_chips, seed_range

        base, count = seed_range(args.seeds)
        folder = run_dir(args.results, n, args.pack_name, args.corner, datetime.now())
        rows = run_chips(folder, {"state": "running"}, hold, [base + i for i in range(count)], args.workers)
        Path("pool.json").write_text(json.dumps({"study": os.getpid(), "ran": sorted({r["pid"] for r in rows})}))
        finish(folder, args)
        return 0
    if args.mode == "norun":
        return 0
    if args.mode == "corners":
        print(run_all(lambda corner: one_corner(args, n, corner)))
        return 0
    if args.mode == "killed":
        for line in range(30):
            print(f"line {line}", flush=True)
        os.kill(os.getpid(), signal.SIGKILL)
    if args.mode == "crash":
        print("a pool process ended abruptly", flush=True)
        return 1 if wait_for_release() else 4
    for n in range(30):
        print(f"line {n}")
    print("the stand-in failed on purpose", file=sys.stderr)
    return 3


if __name__ == "__main__":
    sys.exit(main())
