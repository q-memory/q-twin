"""POST /v1/packs/validate: the builder's live check of six texts (K-04, BACKEND.md §3.3). It saves nothing.

    {ok, errors: [{file, path, message}], warnings: [...], evidence: {measured, target, calculated, literature,
     inference}, worst_label, studies: {"S-1": {ready, missing}, ...}}

The texts go through the pack loader (`load_pack_texts`), the one code path a folder also takes. A pack with errors
is a valid request: 200 with `ok: false`. A wrong file set, a text that is not text, or a text over 256 kB is a 400
whose `details` name the file. The answer is what a saved version stores as its `validate` (K-07), so `studies` is
read again before a job is queued (J-02).

It names no tenant and reads no database.

Each study's entry may carry `estimate: {fixed_s, per_seed_s}` (BUG-B01, contract 1.3.0): seconds for one corner on
this engine = fixed_s + per_seed_s × seeds, from the registry's measured constants, this engine's cores per run
and its host factor. It is added when an answer is served (`with_estimates`), never stored with a version, so a new
constant or setting applies at once.

A design of more modes than this engine runs (`QTWIN_MAX_MODES`, BUG-B12) is served as not valid on this engine in
the same place: `ok` false, one more error on `design.yaml`'s `modes`, every study not ready and no estimate. A save
decides with that answer, and a version saved under a higher ceiling is read back with the ceiling in force.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from typing import Any

import yaml
from fastapi import APIRouter, Request
from pydantic import BaseModel

from engine.errors import EngineError
from qmemory_sim import labels
from qmemory_sim.packs import Pack, PackTextsRefused, load_pack_texts
from studies import registry

router = APIRouter()

#: The evidence counts, in the contract's order. `inference` counts the leaves that carry the flag.
EVIDENCE = ("measured", "target", "calculated", "literature", "inference")
#: The worst label of a pack with no leaf (one that does not load). Web's mock answers the same.
NO_LABEL = "none"


class Texts(BaseModel):
    files: Any


def _problems(findings: Iterable[Any]) -> list[dict[str, str]]:
    """The loader's errors or warnings (file, line, key, rule, message) as the contract's `{file, path, message}`."""
    return [{"file": f.file, "path": f.key, "message": f.message} for f in findings]


def _evidence(pack: Pack | None) -> tuple[dict[str, int], str]:
    """The leaves' statuses counted, and their worst label (`labels.worst_label`)."""
    leaves = (pack.profile + pack.bench) if pack is not None else []
    counted = Counter(leaf.status for leaf in leaves)
    evidence = {status: counted[status] for status in EVIDENCE[:-1]}
    evidence["inference"] = sum(1 for leaf in leaves if leaf.inference)
    if not leaves:
        return evidence, NO_LABEL
    worst = labels.worst_label(labels.EvidenceLabel(leaf.status, leaf.inference) for leaf in leaves)
    return evidence, str(worst)


def refused(details: list[dict[str, str]]) -> EngineError:
    first = details[0]
    message = f"{first['file']}: {first['message']}" if first["file"] else first["message"]
    return EngineError(400, "bad_request", message, details)


def validate_files(files: Any) -> dict[str, Any]:
    """The validate answer for six texts, or a 400 when they are not the six texts or one is over 256 kB."""
    try:
        loaded = load_pack_texts(files)
    except PackTextsRefused as exc:
        raise refused(exc.details) from None
    errors = _problems(loaded.errors)
    pack = loaded.pack
    evidence, worst = _evidence(pack)
    studies = ({sid: ready.as_dict() for sid, ready in registry.readiness(pack).items()} if pack is not None
               else registry.not_loaded())
    return {"ok": not errors, "errors": errors, "warnings": _problems(loaded.warnings), "evidence": evidence,
            "worst_label": worst, "studies": studies}


def modes_of(files: Any) -> int | None:
    """The modes a pack's `design` text names, or None (the loader names what is wrong with it)."""
    try:
        modes = yaml.safe_load((files or {}).get("design", "")).get("modes")
    except (yaml.YAMLError, AttributeError, TypeError):
        return None
    return modes if isinstance(modes, int) and not isinstance(modes, bool) else None


def over_ceiling(answer: dict[str, Any], modes: int | None, max_modes: int) -> dict[str, Any] | None:
    """BUG-B12: a copy of the answer for a design of more modes than this engine runs (`QTWIN_MAX_MODES`): not
    valid on this engine (`ok` false, one more error, every study not ready); None for a design within it."""
    if modes is None or modes <= max_modes:
        return None
    error = {"file": "design.yaml", "path": "modes",
             "message": f"this engine runs designs of up to {max_modes} modes; this design has {modes}"}
    return {**answer, "ok": False, "errors": [*answer.get("errors", []), error],
            "studies": {sid: {**entry, "ready": False} for sid, entry in answer.get("studies", {}).items()}}


def with_estimates(answer: dict[str, Any], files: Any, settings: Any) -> dict[str, Any]:
    """A copy of a validate answer as this engine serves it: a design over the modes ceiling in force is not valid
    here (`over_ceiling`, with no estimate); else each study gets its estimate for this engine, where the registry
    has one; a pack that does not load gets none. The answer given is not changed (a version stores it as it is),
    so a ceiling or a constant changed since the save applies at once."""
    modes = modes_of(files)
    capped = over_ceiling(answer, modes, settings.max_modes)
    if capped is not None:
        return capped
    if not answer.get("ok"):
        modes = None
    studies = {}
    for sid, entry in answer.get("studies", {}).items():
        found = registry.estimate(sid, modes, cores=settings.worker_cores, host_factor=settings.host_factor)
        studies[sid] = {**entry, "estimate": found} if found is not None else dict(entry)
    return {**answer, "studies": studies}


@router.post("/packs/validate")
def validate(body: Texts, request: Request) -> dict:
    return with_estimates(validate_files(body.files), body.files, request.app.state.settings)
