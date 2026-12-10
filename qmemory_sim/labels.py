"""Verdict words and evidence labels: the single definition.

The studies, the reports and any viewer import from here, so the words written
into ``results.h5`` are the words a reader sees.

* Worst-label order: measured, then literature, calculated, target. ``target`` is
  the weakest evidence. ``inference`` is a flag appended to a label, not a fifth
  level.
* Verdict words: PASS, FAIL, AT RISK, NOT RUN, INFO, N/A.
"""

from __future__ import annotations

from collections.abc import Iterable
from enum import Enum


class Status(str, Enum):
    """Evidence status of a value in a pack. Strongest first."""

    MEASURED = "measured"
    LITERATURE = "literature"
    CALCULATED = "calculated"
    TARGET = "target"


#: Strongest to weakest. Index is the rank; a higher index is worse evidence.
STATUS_ORDER: tuple[Status, ...] = (
    Status.MEASURED,
    Status.LITERATURE,
    Status.CALCULATED,
    Status.TARGET,
)

INFERENCE = "inference"
"""Flag appended to a status when the value rests on our own reasoning."""


class Verdict(str, Enum):
    PASS = "PASS"
    FAIL = "FAIL"
    AT_RISK = "AT RISK"
    NOT_RUN = "NOT RUN"
    INFO = "INFO"
    NA = "N/A"


#: CSS modifier used by the report style sheet (``.verdict.pass`` etc.). INFO has none.
VERDICT_CSS: dict[Verdict, str] = {
    Verdict.PASS: "pass",
    Verdict.FAIL: "fail",
    Verdict.AT_RISK: "risk",
    Verdict.NOT_RUN: "none",
    Verdict.INFO: "",
    Verdict.NA: "none",
}


class EvidenceLabel(tuple):
    """``(status, inference)``; renders as e.g. ``target + inference``."""

    __slots__ = ()

    def __new__(cls, status: Status, inference: bool = False):
        return super().__new__(cls, (Status(status), bool(inference)))

    @property
    def status(self) -> Status:
        return self[0]

    @property
    def inference(self) -> bool:
        return self[1]

    def tags(self) -> list[str]:
        """Tag words in display order: the status, then ``inference`` if set."""
        return [self.status.value] + ([INFERENCE] if self.inference else [])

    def __str__(self) -> str:
        return " + ".join(self.tags())


def parse_label(text: str) -> EvidenceLabel:
    """Parse ``"target"``, ``"target+inference"``, ``"target inference"`` or ``"target, inference"``."""
    parts = [p for p in text.replace("+", " ").replace(",", " ").split() if p]
    if not parts:
        raise ValueError("empty evidence label")
    inference = INFERENCE in parts
    statuses = [p for p in parts if p != INFERENCE]
    if len(statuses) != 1:
        raise ValueError(f"evidence label needs exactly one status: {text!r}")
    return EvidenceLabel(Status(statuses[0]), inference)


def split_tags(text: str) -> list[str]:
    """Tags for display, e.g. a gate's input statuses ``"literature+target"``.

    Unlike :func:`parse_label`, several statuses are allowed: this lists the evidence
    behind a value, it is not a worst label. Every word must be a status or ``inference``;
    statuses come first in the order given, ``inference`` last.
    """
    words = [p for p in text.replace("+", " ").replace(",", " ").split() if p]
    for w in words:
        if w != INFERENCE:
            Status(w)  # raises ValueError on an unknown word
    statuses = [w for w in words if w != INFERENCE]
    return statuses + ([INFERENCE] if INFERENCE in words else [])


def rank(status: Status | str) -> int:
    return STATUS_ORDER.index(Status(status))


def worst_label(labels: Iterable[EvidenceLabel | str]) -> EvidenceLabel:
    """Worst status among the inputs; inference is set if any input carries it (the worst-label rule)."""
    parsed = [l if isinstance(l, EvidenceLabel) else parse_label(l) for l in labels]
    if not parsed:
        raise ValueError("worst_label needs at least one label")
    worst = max(parsed, key=lambda l: rank(l.status)).status
    return EvidenceLabel(worst, any(l.inference for l in parsed))


def verdict_css(verdict: Verdict | str) -> str:
    return VERDICT_CSS[Verdict(verdict)]
