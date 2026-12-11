"""POST /v1/packs/validate (K-04, BACKEND.md §3.3): six texts in, the builder's live check out; saves nothing.

It takes no tenant and reads no database, so it runs on the database stand-in. A pack with errors is a valid
request (200, `ok: false`); a wrong file set or a text over 256 kB is a 400 whose `details` name the file.
"""
import re
from collections import Counter
from pathlib import Path

import contract_tools
import pytest
from conftest import TOKEN

from qmemory_sim import labels
from qmemory_sim.packs import EMPTY_FILE, TEXT_FILES, load_pack_texts
from studies import registry

PACKS = Path(__file__).resolve().parent / "packs"
CALL = "/v1/packs/validate"
STATUSES = ("measured", "target", "calculated", "literature", "inference")


def texts(name: str = "demo-mesh-6") -> dict[str, str]:
    return {key: (PACKS / name / file).read_text(encoding="utf-8") for key, file in TEXT_FILES.items()}


def good() -> dict[str, str]:
    """The 6-mode example asking for ideal calibration, which is installed: no warning."""
    files = texts()
    files["design"] = re.sub(r"(?m)^calibration:.*$", "calibration: {method: ideal}", files["design"])
    return files


def with_adapter(files: dict[str, str], adapter: str) -> dict[str, str]:
    text, n = re.subn(r"(?m)^adapter:.*$", f"adapter: {adapter}", files["pdk"])
    assert n == 1
    return {**files, "pdk": text}


@pytest.fixture
def auth_client(client):
    client.headers["Authorization"] = f"Bearer {TOKEN}"
    return client


def validate(client, files) -> dict:
    answer = client.post(CALL, json={"files": files})
    contract_tools.check("POST", CALL, answer)
    assert answer.status_code == 200, answer.text
    return answer.json()


def refused(client, body) -> dict:
    answer = client.post(CALL, json=body)
    contract_tools.check("POST", CALL, answer)
    assert answer.status_code == 400, answer.text
    return answer.json()["error"]


# A pack that loads.

def test_a_good_pack_is_ok_with_its_evidence_and_studies(auth_client):
    answer = validate(auth_client, good())
    assert set(answer) == {"ok", "errors", "warnings", "evidence", "worst_label", "studies"}
    assert answer["ok"] is True and answer["errors"] == [] and answer["warnings"] == []
    pack = load_pack_texts(good()).pack
    # each entry is the readiness, with the study's time estimate beside it where the registry has one (BUG-B01)
    without = {sid: {k: v for k, v in entry.items() if k != "estimate"} for sid, entry in answer["studies"].items()}
    assert without == {sid: r.as_dict() for sid, r in registry.readiness(pack).items()}
    assert answer["studies"]["S-1"] == {"ready": True, "missing": [], "estimate": registry.estimate("S-1", 4)}
    assert answer["studies"]["S-6"]["ready"] is False                     # not available yet (D-B-4)


def test_the_evidence_counts_the_leaves_statuses(auth_client):
    answer = validate(auth_client, good())
    leaves = load_pack_texts(good()).pack
    leaves = leaves.profile + leaves.bench
    counted = Counter(leaf.status for leaf in leaves)
    assert answer["evidence"] == {"measured": counted["measured"], "target": counted["target"],
                                  "calculated": counted["calculated"], "literature": counted["literature"],
                                  "inference": sum(leaf.inference for leaf in leaves)}
    assert sum(answer["evidence"][s] for s in STATUSES[:4]) == len(leaves)


def test_the_worst_label_is_the_labels_rule(auth_client):
    answer = validate(auth_client, good())
    pack = load_pack_texts(good()).pack
    expected = labels.worst_label(labels.EvidenceLabel(leaf.status, leaf.inference) for leaf in pack.profile + pack.bench)
    assert answer["worst_label"] == str(expected)


def test_a_pack_with_warnings_is_ok_and_lists_them(auth_client):
    answer = validate(auth_client, texts())                               # asks for `miller`, not installed here
    assert answer["ok"] is True and answer["errors"] == []
    assert len(answer["warnings"]) == 1
    warning = answer["warnings"][0]
    assert (warning["file"], warning["path"]) == ("design.yaml", "calibration.method")
    assert "miller" in warning["message"] and "ideal" in warning["message"]


def test_a_study_that_is_not_ready_names_what_is_missing(auth_client):
    answer = validate(auth_client, texts("tiny-mesh-4"))
    assert answer["ok"] is True
    s1 = answer["studies"]["S-1"]
    assert s1["ready"] is False and any("propagation_db_per_cm" in key for key in s1["missing"])
    assert answer["studies"]["S-8"]["ready"] is True


# A pack that does not load: 200, ok false.

def test_a_pack_with_errors_is_200_not_ok(auth_client):
    answer = validate(auth_client, texts("broken-7-no-threshold"))
    assert answer["ok"] is False
    assert [e["file"] for e in answer["errors"]] == ["gates.yaml"]
    assert all(set(e) == {"file", "path", "message"} for e in answer["errors"])
    assert answer["studies"] == registry.not_loaded()
    assert answer["evidence"] == dict.fromkeys(STATUSES, 0) and answer["worst_label"] == "none"


def test_a_load_error_maps_to_file_path_message(auth_client):
    files = good()
    files["design"] = re.sub(r"(?m)^modes:.*$", "modes: seven", files["design"])
    answer = validate(auth_client, files)
    loaded = load_pack_texts(files)
    assert answer["errors"] == [{"file": e.file, "path": e.key, "message": e.message} for e in loaded.errors]
    assert any(e["path"] == "modes" and e["file"] == "design.yaml" for e in answer["errors"])


def test_a_blank_pack_lists_its_load_errors(auth_client):
    answer = validate(auth_client, dict.fromkeys(TEXT_FILES, ""))
    assert answer["ok"] is False
    where = {(e["file"], e["path"]) for e in answer["errors"]}
    assert {("README.md", "version"), ("README.md", "date")} <= where
    for file in ("design.yaml", "pdk.yaml", "profile.yaml", "bench.yaml", "gates.yaml"):
        assert (file, "") in where, file
    assert answer["studies"] == registry.not_loaded()


@pytest.mark.parametrize("text", ["# only a comment\n\n   \n", "---\n", "null\n", "~\n"],
                         ids=["comment", "marker", "null", "tilde"])
@pytest.mark.parametrize("key", ["design", "pdk", "profile", "bench", "gates"])
def test_one_empty_file_is_an_error_on_that_file(auth_client, key, text):
    files = {**good(), key: text}
    answer = validate(auth_client, files)
    assert answer["ok"] is False
    assert answer["errors"] == [{"file": TEXT_FILES[key], "path": "", "message": EMPTY_FILE}]
    assert answer["studies"] == registry.not_loaded()


@pytest.mark.parametrize("adapter", ["foundry_pdk", "demo-open-pdk", "nothing"])
def test_an_adapter_the_registry_does_not_list_is_an_error_on_pdk_yaml(auth_client, adapter):
    answer = validate(auth_client, with_adapter(good(), adapter))
    assert answer["ok"] is False
    assert [(e["file"], e["path"]) for e in answer["errors"]] == [("pdk.yaml", "adapter")]
    assert "generic_specs" in answer["errors"][0]["message"]


# Refused before any text is read: 400 naming the file.

def test_a_missing_file_is_400_naming_it(auth_client):
    files = good()
    del files["gates"]
    error = refused(auth_client, {"files": files})
    assert error["code"] == "bad_request"
    assert [d["file"] for d in error["details"]] == ["gates.yaml"]


def test_an_extra_file_is_400_naming_it(auth_client):
    error = refused(auth_client, {"files": {**good(), "extra": "x"}})
    assert [d["file"] for d in error["details"]] == ["extra"]


def test_a_text_over_256_kb_is_400_naming_its_file(auth_client):
    error = refused(auth_client, {"files": {**good(), "design": "x" * (256 * 1024 + 1)}})
    assert [d["file"] for d in error["details"]] == ["design.yaml"]
    assert "256 kB" in error["message"]


def test_a_text_of_exactly_256_kb_is_read(auth_client):
    files = good()
    files["readme"] = files["readme"] + " " * (256 * 1024 - len(files["readme"].encode()))
    assert validate(auth_client, files)["ok"] is True


@pytest.mark.parametrize("body", [{}, {"files": None}, {"files": "six texts"}, {"files": {**good(), "pdk": 5}}])
def test_files_that_are_not_six_texts_are_400(auth_client, body):
    error = refused(auth_client, body)
    assert error["code"] == "bad_request" and error["details"]


def test_validate_needs_the_token(client):
    answer = client.post(CALL, json={"files": good()})
    contract_tools.check("POST", CALL, answer)
    assert answer.status_code == 401


def test_validate_takes_no_tenant_and_answers_with_the_database_down(auth):
    from conftest import dev_settings
    from fastapi.testclient import TestClient

    from engine.app import create_app
    down = TestClient(create_app(dev_settings()), headers=auth)       # nothing listens at its database address
    assert validate(down, good())["ok"] is True
