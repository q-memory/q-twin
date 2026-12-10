"""What web reads from a run (C-11, B§3.5, M§3, M§5), checked on a run folder a study wrote.

``check_run`` reads the folder as the engine does (``engine.readers.read_run``), validates the answer
against the contract's ``Run`` schema and checks what the schema leaves open: every root attribute
of B§3.5, a root verdict web knows, a status on every gate row, a summary with a chart web can draw,
``progress`` readable from ``results.h5``, and the three rules of ``report_md``.

``check_report`` applies web's own checks of ``report_md`` (its ``web/render.py``: Markdown parsed
as CommonMark with tables, a number row needs a ``Status`` cell, the closing footer is cut by the
same pattern), and refuses what web would show as text: raw HTML, attribute chips such as
``[x]{.tag .x}`` and YAML front matter.
"""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

import jsonschema
from contract_tools import CONTRACT
from markdown_it import MarkdownIt

from engine import readers
from engine.storage import Storage

#: The root attributes B§3.5 lists for a run header; web needs each of them.
ROOT_KEYS = ("run_id", "project", "study", "corner", "pack_version", "pack_date", "adapter", "pdk_version", "seeds",
             "git_commit", "evidence_label", "rung", "created", "wall_time", "verdict", "summary")
GATE_KEYS = ("gate", "corner", "predicted", "threshold", "verdict", "status")
CHART_KEYS = ("kind", "x", "title", "x_label", "y_label", "unit", "threshold", "threshold_label", "better", "y_max")
CORNERS = ("nominal", "weak", "best", "all")
#: The study's own word, as B§3.5 allows it.
VERDICTS = ("PASS", "AT RISK", "FAIL", "N/A")

#: web's pattern for the study's closing footer (`web/render.py` FOOTER), cut from the end before rendering.
FOOTER = re.compile(r"\n(?:-{3,}|\*{3,})\s*\n+\s*Worst evidence label:.*\Z", re.DOTALL)
_MD = MarkdownIt("commonmark", {"html": True}).enable("table")


#: A made-up workspace id (a tenant id is a UUID).
TENANT = "00000000-0000-4000-8000-000000000c11"


def run_root(data: Path, tenant: str = TENANT, project: str = "p1") -> Path:
    """The results folder of one project under a data root, as the worker gives it to a study."""
    return data / "tenants" / tenant / "projects" / project / "results"


def progress_writes(monkeypatch) -> list[str]:
    """Every ``progress`` a study writes into ``results.h5``, in order: what the worker reads while it runs."""
    from studies import _run

    seen: list[str] = []
    real = _run._set

    def spy(obj, key, value):
        if key == "progress" and getattr(obj, "name", None) == "/":
            seen.append(str(value))
        real(obj, key, value)

    monkeypatch.setattr(_run, "_set", spy)
    return seen


def meta_argv(data: Path, *, project: str = "p1", version: int = 3) -> list[str]:
    """What the worker adds to a study's command line: the results folder, the project and the pack version."""
    return ["--results-root", str(run_root(data, project=project)), "--project", project, "--pack-version", str(version)]


def check_run(run_dir: Path, data: Path, *, study: str, project: str, pack_version: int, corner: str,
              unit: str | None = None) -> dict:
    """Read one run as the engine serves it and check all of C-11 on it; the run as read."""
    storage = Storage(data)
    run = readers.read_run(storage, run_dir)
    schema = {**CONTRACT["components"]["schemas"]["Run"], "components": CONTRACT["components"]}
    jsonschema.Draft202012Validator(schema).validate(run)

    a = run["attributes"]
    missing = [k for k in ROOT_KEYS if k not in a]
    assert not missing, f"root attributes missing: {missing}"
    assert (a["run_id"], a["study"], a["project"], a["pack_version"], a["corner"]) == (
        run_dir.name, study, project, pack_version, corner)
    assert a["state"] == "done" and a["verdict"] in VERDICTS, a["verdict"]
    assert isinstance(a["seeds"], int) and a["seeds"] >= 1
    assert isinstance(a["wall_time"], (int, float)) and a["wall_time"] >= 0
    assert datetime.fromisoformat(a["created"]).tzinfo is not None, a["created"]
    for k in ("evidence_label", "adapter", "summary", "pack_date", "git_commit", "rung"):
        assert isinstance(a[k], str) and a[k].strip(), k
    assert "+" not in a["evidence_label"].replace(" + ", ""), a["evidence_label"]

    for g in run["gates"]:
        assert all(k in g for k in GATE_KEYS), g
        assert g["status"].strip() and g["verdict"].strip(), g
        # a run of corner `all` (J-10) names each row's corner, or `all` for a value that holds at every corner
        assert g["corner"] in (CORNERS if corner == "all" else (corner,)), g

    s = run["summary"]
    assert isinstance(s.get("line"), str) and s["line"].strip()
    assert isinstance(s.get("status"), str) and s["status"].strip()
    assert all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in s["spark"]), s["spark"]
    chart = s["chart"]
    assert set(chart) == set(CHART_KEYS), sorted(chart)
    assert len(chart["x"]) == len(s["spark"]) and chart["kind"] in ("line", "bars") and chart["better"] in ("higher", "lower")
    if chart["kind"] == "line":
        assert all(isinstance(x, (int, float)) for x in chart["x"]), chart["x"]
    assert chart["threshold"] is None or isinstance(chart["threshold"], (int, float))

    progress = readers.read_progress(storage, run_dir)
    m = re.fullmatch(r"(\d+) of (\d+) (.+)", progress or "")
    assert m and m[1] == m[2], progress
    if unit:
        assert m[3] == unit, progress

    names = {f["name"] for f in run["files"]}
    assert "results.h5" in names and any(n.startswith("fig_") for n in names) or study == "S-8", names
    check_report(run["report_md"])
    return run


def check_report(md: str) -> None:
    """The three rules of B§3.5 for ``report_md``, as web checks them."""
    assert md.strip(), "no report text"
    # rule 1: CommonMark with tables, no raw HTML, nothing web would print as markup
    assert not md.lstrip().startswith("---"), "front matter is not CommonMark: it renders as a rule and a heading"
    assert not re.search(r"\]\{|\{\.", md), "attribute chips ([x]{.tag .x}) are not CommonMark"
    tokens = _MD.parse(md)
    html = [t for t in _walk(tokens) if t.type in ("html_block", "html_inline")]
    assert not html, f"raw HTML: {html[0].content!r}"
    # rule 3: the footer is a `---` line, then a paragraph that starts `Worst evidence label:`, at the very end
    m = FOOTER.search(md)
    assert m, "the report does not end with a `---` line and a `Worst evidence label:` paragraph"
    body = md[:m.start()] + "\n"
    assert "Worst evidence label" not in body, "the worst evidence label is written twice"
    tail = _MD.parse(md[m.start():])
    assert [t.type for t in tail[:2]] == ["hr", "paragraph_open"], [t.type for t in tail[:3]]
    assert tail[2].content.startswith("Worst evidence label:")
    # rule 2: every table row with a number has a Status cell
    _check_tables(_MD.parse(body))


def _walk(tokens):
    for t in tokens:
        yield t
        yield from _walk(t.children or [])


def _check_tables(tokens: list) -> None:
    """web's rule 2 (`web/render.py` `_check_tables`): a body row with a digit in any cell after the first
    needs a non-empty cell in a column headed `Status`."""
    header: list[str] = []
    row: list[str] = []
    in_head = False
    for i, tok in enumerate(tokens):
        if tok.type == "thead_open":
            header, in_head = [], True
        elif tok.type == "thead_close":
            in_head = False
        elif tok.type == "tr_open":
            row = []
        elif tok.type in ("th_open", "td_open"):
            (header if in_head else row).append(tokens[i + 1].content.strip())
        elif tok.type == "tr_close" and not in_head:
            status = next((n for n, h in enumerate(header) if h.lower() == "status"), None)
            numeric = any(re.search(r"\d", c) for n, c in enumerate(row) if n > 0 and n != status)
            assert not (numeric and (status is None or status >= len(row) or not row[status])), (
                f"a table row with a number has no status: {' | '.join(row)}")
