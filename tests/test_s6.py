"""S-6 AI effective bits is not built: listed, and it refuses to run cleanly (D-B-4 (a))."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

from studies import _run, s6_ai_bits

REPO = Path(__file__).resolve().parent.parent
PACK = REPO / "tests" / "packs" / "demo-mesh-16"


def test_s6_says_it_is_not_available():
    assert s6_ai_bits.AVAILABLE is False
    assert (s6_ai_bits.STUDY_ID, s6_ai_bits.TITLE) == ("S-6", "AI effective bits")


def test_s6_refuses_to_run_and_writes_nothing(tmp_path, capsys):
    results = tmp_path / "res"
    code = s6_ai_bits.main(["--pack-dir", str(PACK), "--results-root", str(results), "--corner", "all",
                            "--seeds", "1000:2", "--workers", "1"])
    assert code == _run.EXIT_NOT_AVAILABLE
    err = capsys.readouterr().err
    assert "S-6" in err and "not available yet" in err
    assert not results.exists()


def test_s6_refuses_as_its_own_process_without_a_traceback(tmp_path):
    pack = tmp_path / "demo-mesh-16"
    shutil.copytree(PACK, pack)
    done = subprocess.run([sys.executable, "-m", "studies.s6_ai_bits", "--pack-dir", str(pack),
                           "--results-root", str(tmp_path / "res")],
                          cwd=REPO, capture_output=True, text=True, check=False, timeout=120)
    assert done.returncode == _run.EXIT_NOT_AVAILABLE
    assert "not available yet" in done.stderr and "Traceback" not in done.stderr
    assert done.stdout == ""


def test_s6_still_checks_its_command_line(capsys):
    try:
        s6_ai_bits.main(["--corner", "nominal"])
    except SystemExit as exc:
        assert exc.code == 2
    else:
        raise AssertionError("a command line without a pack was accepted")
