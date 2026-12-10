"""A tiny study for the tests of ``studies/_run.py``: the shape of a real study, with no physics.

It parses the shared command line, loads the pack, reads one value, scores every gate of
the pack, and writes a run folder with ``report.md`` and ``results.h5``. Run it as a script::

    python tests/tiny_study.py --pack-dir <folder> --results-root <folder> --corner nominal
"""

from __future__ import annotations

import sys
import time
from datetime import datetime

from qmemory_sim import calibration
from qmemory_sim.labels import Verdict
from qmemory_sim.packs import load_pack
from qmemory_sim.pdk import AdapterUnavailable
from studies._run import (
    Inputs,
    corners_of,
    number,
    open_adapter,
    parse_study_args,
    root_attrs,
    run_dir,
    study_parser,
    verdict_le,
    worst_verdict,
    write_h5,
)

STUDY_N = 0
STUDY_ID = "S-0"
TITLE = "Tiny test study"


def run(design, corner, designs, results, pdk=None, seeds="1000:3"):
    started = time.monotonic()
    pack = load_pack(designs, design)
    adapter = open_adapter(pdk, pack)
    choice = calibration.choose(pack.calibration_method)
    inp = Inputs(pack, corner, adapter)
    loss = number(inp.value_or_pdk("Loss per MZI", "optics", "loss_per_mzi_db", "mzi"))
    total = loss * int(pack.design["modes"])
    gates = []
    for g in pack.gates:
        v = verdict_le(total, number(g.threshold))
        gates.append({"gate": g.id, "corner": corner, "predicted": f"{total:.2f} dB",
                      "threshold": g.threshold, "verdict": v.value})
    overall = worst_verdict([Verdict(g["verdict"]) for g in gates])
    now = datetime.now()
    d = run_dir(results, STUDY_N, pack.name, corner, now)
    (d / "report.md").write_text(f"# {STUDY_ID} {TITLE}\n\n{total:.2f} dB\n", encoding="utf-8")
    root = root_attrs(pack, adapter, corner, inp.worst(), seeds, started, now, calibration=choice)
    root.update({"state": "done", "verdict": overall.value, "summary": f"{total:.2f} dB"})
    write_h5(d / "results.h5", root, gates)
    return d


def main(argv=None) -> int:
    parser = study_parser(STUDY_ID, TITLE, seeds="1000:3")
    args = parse_study_args(parser, argv)
    for c in corners_of(args):
        try:
            d = run(args.pack_name, c, args.pack_root, args.results, args.pdk, args.seeds)
        except AdapterUnavailable as exc:
            print(f"PDK not available: {exc}", file=sys.stderr)
            return 2
        print(d)
    return 0


if __name__ == "__main__":
    sys.exit(main())
