"""The example calls (B§3.6, X-04): GET /v1/examples and GET /v1/examples/{name}.

    GET /v1/examples          [{name, version, modes, adapter, worst_label}], by name
    GET /v1/examples/{name}   {name, files, runs: [run header]}; 404 for a name that is not an example

The examples are the projects of the reserved tenant `_examples` (`python -m engine.examples load`), each named by
its `project_id`. An item of the list describes the example's newest version: `version` is its README's `version`,
`modes` its design's, `adapter` its `pdk.yaml`'s, `worst_label` the label its saved validate answer gave. One example
gives the six texts of its newest version and its runs from the run index (newest first, as `GET /v1/runs` gives
them). Web reads both on every visit to My projects: they read the database only and open no result file.

The calls name no tenant: they read only `_examples`, the one set every workspace may read. `newest_files` serves a
project started from an example (`POST /v1/projects` with `from: example:<name>`).
"""
from __future__ import annotations

import re
from typing import Any

import sqlalchemy as sa
import yaml
from fastapi import APIRouter, Request

from engine.api.runs import _header, _indexed
from engine.errors import EngineError
from engine.scope import get_one, scoped
from engine.tables import pack_version, project, run
from engine.tenancy import EXAMPLES

router = APIRouter()

_FRONT_MATTER = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.DOTALL)


def _newest() -> sa.Select:
    """Each example with its newest version's texts and worst label."""
    current = sa.and_(pack_version.c.project_id == project.c.id, pack_version.c.n == project.c.current_version)
    return (sa.select(project.c.id, pack_version.c.files, pack_version.c.worst_label)
            .select_from(project.join(pack_version, current)))


def newest_files(connection: sa.Connection, name: str) -> dict[str, str] | None:
    """The six texts of the example's newest version, or None when there is no example of that name."""
    row = connection.execute(scoped(_newest().where(project.c.id == name), EXAMPLES)).first()
    return row.files if row is not None else None


def _mapping(text: str) -> dict[str, Any]:
    """A YAML text as a mapping; anything else (it validated when saved, so it should not happen) as empty."""
    try:
        loaded = yaml.safe_load(text)
    except yaml.YAMLError:
        return {}
    return loaded if isinstance(loaded, dict) else {}


def _summary(row: sa.Row) -> dict[str, Any]:
    files = row.files
    front = _FRONT_MATTER.match(files.get("readme", ""))
    meta = _mapping(front.group(1)) if front else {}
    modes = _mapping(files.get("design", "")).get("modes")
    return {"name": row.id, "version": str(meta.get("version", "")),
            "modes": modes if isinstance(modes, int) and not isinstance(modes, bool) else 0,
            "adapter": str(_mapping(files.get("pdk", "")).get("adapter", "")),
            "worst_label": row.worst_label or ""}


@router.get("/examples")
def list_examples(request: Request) -> list[dict[str, Any]]:
    with request.app.state.db.connect() as connection:
        rows = connection.execute(scoped(_newest().order_by(project.c.id), EXAMPLES)).all()
    return [_summary(row) for row in rows]


@router.get("/examples/{name}")
def get_example(name: str, request: Request) -> dict[str, Any]:
    with request.app.state.db.connect() as connection:
        found = get_one(connection, _newest().where(project.c.id == name), EXAMPLES)
        runs = connection.execute(scoped(_indexed().where(run.c.project == name)
                                         .order_by(run.c.created.desc(), run.c.run_id.desc()), EXAMPLES)).all()
    return {"name": found.id, "files": found.files, "runs": [_header(row) for row in runs]}


def unknown(name: str) -> EngineError:
    message = f"There is no example called {name}"
    return EngineError(400, "bad_request", message, [{"file": "request", "path": "from", "message": message}])
