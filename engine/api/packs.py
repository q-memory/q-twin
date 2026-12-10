"""POST /v1/packs/validate: the builder's live check of six texts (K-04, BACKEND.md §3.3). It saves nothing.

    {ok, errors: [{file, path, message}], warnings: [...], evidence: {measured, target, calculated, literature,
     inference}, worst_label, studies: {"S-1": {ready, missing}, ...}}

The texts go through the pack loader (`load_pack_texts`), the one code path a folder also takes. A pack with errors
is a valid request: 200 with `ok: false`. A wrong file set, a text that is not text, or a text over 256 kB is a 400
whose `details` name the file. The answer is what a saved version stores as its `validate` (K-07), so `studies` is
read again before a job is queued (J-02).

It names no tenant and reads no database.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from typing import Any

from fastapi import APIRouter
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


@router.post("/packs/validate")
def validate(body: Texts) -> dict:
    return validate_files(body.files)
