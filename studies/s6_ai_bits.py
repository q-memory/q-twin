"""S-6 AI effective bits: not built yet.

S-6 is listed with the studies and is not ready for any pack: it takes the shared command line, so
a job's command line is checked as for any study, then ends with ``EXIT_NOT_AVAILABLE`` and a
one-line reason, writing nothing.
"""

from __future__ import annotations

import sys
from collections.abc import Sequence

from ._run import EXIT_NOT_AVAILABLE, parse_study_args, study_parser

STUDY_N = 6
STUDY_ID = "S-6"
TITLE = "AI effective bits"
#: False until the study is built: no pack is ready for it.
AVAILABLE = False


def main(argv: Sequence[str] | None = None) -> int:
    parse_study_args(study_parser(STUDY_ID, TITLE), argv)
    print(f"{STUDY_ID} {TITLE} is not available yet: the study is not built.", file=sys.stderr)
    return EXIT_NOT_AVAILABLE


if __name__ == "__main__":
    sys.exit(main())
