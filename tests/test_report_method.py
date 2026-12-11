"""BUG-B02: a report's `## Method` opens with a short paragraph in plain words, then `### Step by step` on its own
line, then the numbered steps as before. A client may leave the step-by-step part out and show only the summary; the
local command line shows everything.

Each study is run here on a made-up pack with the fewest seeds, and its report is read."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
PACKS = REPO / "tests" / "packs"
STEP_BY_STEP = "### Step by step"


def run_s1(root):
    from studies.s1_drive import run
    return run("demo-mesh-6", "nominal", PACKS, root)


def run_s2(root):
    from studies.s2_calibration import run
    return run("demo-mesh-6", "nominal", PACKS, root, seeds="1000:1", targets=2, perms=2, workers=1)


def run_s3(root):
    from studies.s3_hom import run
    return run("demo-mesh-6", "nominal", PACKS, root, seeds="1000:1", workers=1)


def run_s4(root):
    from studies.s4_gate import run
    return run("demo-mesh-6", "nominal", PACKS, root, seeds="1000:1", workers=1)


def run_s5(root):
    from studies.s5_drift import run
    return run("demo-mesh-6", "nominal", PACKS, root, seeds="1000:1", targets=3, workers=1)


def run_s7(root):
    from studies.s7_sensitivity import run
    return run("demo-mesh-6", "nominal", PACKS, root, seeds="1000:1", targets=3, workers=1)


STUDIES = {"S-1": run_s1, "S-2": run_s2, "S-3": run_s3, "S-4": run_s4, "S-5": run_s5, "S-7": run_s7}
#: Words of the verdict rule each summary must state, with its numbers.
RULE = {"S-1": ("5 %",), "S-2": ("90 %", "50 %"), "S-3": ("90 %", "50 %"), "S-4": ("90 %", "50 %"),
        "S-5": ("90 %", "50 %"), "S-7": ("N/A",)}


def method_of(report: str) -> str:
    found = re.search(r"^## Method\n(.*?)(?=^## )", report, re.MULTILINE | re.DOTALL)
    assert found, "no ## Method section"
    return found.group(1)


@pytest.mark.parametrize("study", sorted(STUDIES))
def test_the_method_opens_with_a_short_summary_then_the_steps(tmp_path, study):
    report = (STUDIES[study](tmp_path) / "report.md").read_text(encoding="utf-8")
    method = method_of(report)
    assert report.count(STEP_BY_STEP) == 1
    summary, steps = method.split(f"\n{STEP_BY_STEP}\n", 1)
    paragraph = summary.strip()
    assert paragraph and "\n" not in paragraph, "one paragraph"
    sentences = re.findall(r"[.!?](?:\s|$)", paragraph)
    assert 2 <= len(sentences) <= 3, paragraph
    assert not re.search(r"[=²√∑∫|]|ε|φ|θ|\*\*|`", paragraph), "plain words, no formula or code"
    for words in RULE[study]:
        assert words in paragraph, (study, words)
    assert steps.startswith("\n1. "), steps[:40]
    assert re.findall(r"^\d+\. ", steps, re.MULTILINE)[:2] == ["1. ", "2. "]


def test_the_comparison_has_no_method_section(tmp_path):
    source = (REPO / "studies" / "s8_compare.py").read_text(encoding="utf-8")
    assert "## Method" not in source and STEP_BY_STEP not in source
