"""Verdict words and the evidence-label order are defined once, in qmemory_sim.labels."""

from __future__ import annotations

import pytest

from qmemory_sim.labels import (
    STATUS_ORDER,
    EvidenceLabel,
    Status,
    Verdict,
    parse_label,
    split_tags,
    verdict_css,
    worst_label,
)


def test_status_order_strongest_first():
    assert [s.value for s in STATUS_ORDER] == ["measured", "literature", "calculated", "target"]


def test_verdict_words():
    assert [v.value for v in Verdict] == ["PASS", "FAIL", "AT RISK", "NOT RUN", "INFO", "N/A"]
    assert verdict_css("AT RISK") == "risk" and verdict_css("INFO") == ""


@pytest.mark.parametrize("text", ["target+inference", "target + inference", "target, inference", "target inference"])
def test_parse_label(text):
    assert parse_label(text) == EvidenceLabel(Status.TARGET, True)


def test_worst_label_takes_weakest_status_and_any_inference():
    assert worst_label(["measured", "calculated+inference", "literature"]) == EvidenceLabel(Status.CALCULATED, True)
    assert str(worst_label(["literature", "target"])) == "target"


def test_parse_label_rejects_two_statuses():
    with pytest.raises(ValueError):
        parse_label("target literature")


def test_split_tags_allows_several_statuses_for_display():
    assert split_tags("literature+target") == ["literature", "target"]
    assert split_tags("target, inference") == ["target", "inference"]
    with pytest.raises(ValueError):
        split_tags("target+guess")
