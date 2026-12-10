"""The key registry (K-02): its tables, and which studies a pack is ready for.

That the tables match what the studies read is shown by running them, in `test_registry_reads.py`.
"""
from __future__ import annotations

import importlib
import shutil
from pathlib import Path

import pytest
import yaml

from qmemory_sim import calibration
from qmemory_sim.packs import load_pack
from studies import _chip, _run, registry
from studies.registry import KEYS, SCHEMA_VERSION, STUDIES, Design, readiness

REPO = Path(__file__).resolve().parent.parent
PACKS = REPO / "tests" / "packs"
BUILT = [s.id for s in STUDIES if s.available]
PACK_STUDIES = [s for s in BUILT if s != "S-8"]          # the studies that read a pack's values
CHIP_STUDIES = ["S-2", "S-3", "S-4", "S-5", "S-7"]        # the studies that calibrate a virtual chip


def module_of(study_id: str):
    [path] = (REPO / "studies").glob(f"s{study_id[2:]}_*.py")
    return importlib.import_module(f"studies.{path.stem}")


def copy_pack(tmp_path: Path, name: str, new: str) -> Path:
    shutil.copytree(PACKS / name, tmp_path / new)
    readme = tmp_path / new / "README.md"
    readme.write_text(readme.read_text().replace(f"name: {name}", f"name: {new}"))
    return tmp_path / new


def change(folder: Path, file: str, edit) -> None:
    """Load one YAML file of a pack, let `edit` change the data, write it back."""
    path = folder / file
    data = yaml.safe_load(path.read_text())
    edit(data)
    path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False))


# --------------------------------------------------------------------------- the tables


def test_the_schema_version_is_2_0():
    assert SCHEMA_VERSION == "2.0"


def test_every_study_is_listed_once_in_order():
    assert [s.id for s in STUDIES] == [f"S-{n}" for n in range(1, 9)]


@pytest.mark.parametrize("study", STUDIES, ids=lambda s: s.id)
def test_each_study_has_its_modules_id_name_and_availability(study):
    module = module_of(study.id)
    assert (study.id, study.name) == (module.STUDY_ID, module.TITLE)
    assert study.available == getattr(module, "AVAILABLE", True)


def test_s6_is_listed_and_not_available():
    s6 = registry.study("S-6")
    assert s6.available is False and s6.name == "AI effective bits"


def test_every_study_lists_the_three_corners_and_not_all():
    for s in STUDIES:
        assert s.corners == ("nominal", "weak", "best") == _run.CORNERS
        assert _run.ALL not in s.corners


def test_every_key_names_a_profile_or_bench_leaf_and_a_built_study():
    assert len({(k.file, k.path) for k in KEYS}) == len(KEYS)
    for k in KEYS:
        assert k.file in ("profile.yaml", "bench.yaml")
        assert k.path.count(".") >= 1 and not k.path.startswith(".")
        assert k.read_by and set(k.read_by) <= set(PACK_STUDIES), k
        assert list(k.read_by) == sorted(k.read_by), k


def test_the_decomposition_methods_are_the_studies_own():
    assert registry.DECOMPOSITION_METHODS == _chip.DECOMPOSITION_METHODS


@pytest.mark.parametrize("splitter", ["dc", "mmi2x2"])
@pytest.mark.parametrize("variant", ["standard", "undercut", "thin"])
def test_every_needed_key_is_a_listed_key_read_by_that_study(variant, splitter):
    design = Design(variant=variant, splitter=splitter)
    for s in STUDIES:
        for need in s.needs(design):
            for alternative in need:
                for want in alternative:
                    key = registry.key_for(want.key, variant)
                    assert key is not None, f"{s.id} needs {want.key}, which the registry does not list"
                    assert s.id in key.read_by, f"{s.id} needs {want.key}, listed as read by {key.read_by}"


def test_s1_needs_the_per_element_loss_and_one_heater_power():
    assert registry.study("S-1").needs_list() == [
        "profile.optics.edge_coupler_db", "profile.optics.propagation_db_per_cm", "profile.optics.path_length_cm",
        "profile.optics.mmi_excess_loss_db", "profile.optics.pigtails_db", "profile.heaters.p_pi_standard_mW",
    ]


def test_s6_and_s8_need_nothing_from_a_pack():
    assert registry.study("S-6").needs_list() == [] and registry.study("S-8").needs_list() == []


def test_the_answer_spells_out_each_heater_variant():
    paths = {k["path"] for k in registry.keys_list()}
    assert {"heaters.p_pi_mW", "heaters.p_pi_standard_mW", "heaters.p_pi_undercut_mW"} <= paths
    assert not any("<" in p for p in paths)
    assert "loss_budget.*" in paths and "loss_budget.total" in paths


def test_every_listed_need_is_in_the_answers_keys():
    listed = {f"{k['file'].removesuffix('.yaml')}.{k['path']}" for k in registry.keys_list()}
    for s in STUDIES:
        assert set(s.needs_list()) <= listed, s.id


def test_the_answer():
    answer = registry.answer()
    assert set(answer) == {"schema_version", "studies", "adapters", "keys", "calibration_methods"}
    assert answer["schema_version"] == "2.0"
    assert [s["id"] for s in answer["studies"]] == [f"S-{n}" for n in range(1, 9)]
    s1 = answer["studies"][0]
    assert s1 == {"id": "S-1", "name": "Drive envelope and loss", "corners": ["nominal", "weak", "best"],
                  "needs": registry.study("S-1").needs_list(), "available": True}
    assert answer["studies"][5]["available"] is False and answer["studies"][5]["needs"] == []
    assert answer["adapters"] == [{"name": "generic_specs", "kind": "builtin", "available": True}]
    assert answer["calibration_methods"] == [m.as_dict() for m in calibration.methods()]
    p_pi = next(k for k in answer["keys"] if k["path"] == "heaters.p_pi_undercut_mW")
    assert p_pi == {"file": "profile.yaml", "path": "heaters.p_pi_undercut_mW", "unit": "mW",
                    "read_by": ["S-1", "S-2", "S-3", "S-4", "S-5", "S-7"]}


def test_the_answer_lists_an_installed_adapter_plugin(monkeypatch):
    from qmemory_sim import pdk
    from qmemory_sim.pdk import AdapterInfo

    monkeypatch.setattr(pdk, "adapters", lambda: [AdapterInfo("generic_specs", "builtin", True),
                                                  AdapterInfo("made_up_kit", "plugin", True)])
    assert [a["name"] for a in registry.answer()["adapters"]] == ["generic_specs", "made_up_kit"]


# --------------------------------------------------------------------------- readiness


def test_the_6_mode_example_is_ready_for_every_built_study():
    ready = readiness(load_pack(PACKS, "demo-mesh-6"))
    assert list(ready) == [s.id for s in STUDIES]
    assert {s: r.ready for s, r in ready.items()} == {s.id: s.available for s in STUDIES}
    assert all(r.missing == () and r.problems == () for r in ready.values())


def test_s6_is_not_ready_for_any_pack():
    for name in ("demo-mesh-6", "demo-mesh-16", "tiny-mesh-4"):
        r = readiness(load_pack(PACKS, name))["S-6"]
        assert (r.ready, r.missing, r.problems) == (False, (), ())


def test_the_tiny_pack_is_not_ready_for_s1_and_names_the_missing_loss_keys():
    r = readiness(load_pack(PACKS, "tiny-mesh-4"))
    assert r["S-1"].ready is False
    assert r["S-1"].missing == ("profile.optics.propagation_db_per_cm", "profile.optics.path_length_cm",
                                "profile.optics.mmi_excess_loss_db", "profile.optics.pigtails_db")
    assert [(p.file, p.path) for p in r["S-1"].problems] == [
        ("profile.yaml", "optics.propagation_db_per_cm"), ("profile.yaml", "optics.path_length_cm"),
        ("profile.yaml", "optics.mmi_excess_loss_db"), ("profile.yaml", "optics.pigtails_db")]
    assert all(not r[s].ready for s in PACK_STUDIES)
    assert r["S-8"].ready is True


def test_s4_needs_six_modes():
    r = readiness(load_pack(PACKS, "tiny-mesh-4"))["S-4"]
    assert ("design.yaml", "modes") in [(p.file, p.path) for p in r.problems]


def test_a_missing_heater_power_is_named_for_the_packs_variant(tmp_path):
    folder = copy_pack(tmp_path, "demo-mesh-6", "no-ppi")
    change(folder, "profile.yaml", lambda d: d["heaters"].pop("p_pi_undercut_mW"))
    r = readiness(load_pack(tmp_path, "no-ppi"))
    for s in ["S-1", *CHIP_STUDIES]:
        assert r[s].ready is False and r[s].missing == ("profile.heaters.p_pi_undercut_mW",), s
        assert r[s].problems[0].message


def test_one_heater_power_for_every_variant_is_enough(tmp_path):
    folder = copy_pack(tmp_path, "demo-mesh-6", "one-ppi")
    change(folder, "profile.yaml", lambda d: d["heaters"].update(p_pi_mW=d["heaters"].pop("p_pi_undercut_mW")))
    r = readiness(load_pack(tmp_path, "one-ppi"))
    assert all(r[s].ready for s in BUILT)


def test_a_driver_channel_needs_its_voltage_and_dac(tmp_path):
    folder = copy_pack(tmp_path, "demo-mesh-6", "half-driver")
    leaf = {"value": 20, "unit": "mA", "status": "target", "source": "made-up test"}
    change(folder, "bench.yaml", lambda d: d.update(driver={"i_max_mA": leaf}))
    r = readiness(load_pack(tmp_path, "half-driver"))
    assert r["S-1"].missing == ("bench.driver.v_max_V", "bench.driver.dac_bits")
    assert r["S-5"].ready is True


def test_a_layout_that_ideal_calibration_cannot_program_is_not_ready(tmp_path):
    folder = copy_pack(tmp_path, "demo-mesh-6", "dual-arm")
    change(folder, "design.yaml", lambda d: d["cell"].update(layout="dual_arm"))
    r = readiness(load_pack(tmp_path, "dual-arm"))
    assert r["S-1"].ready is True
    for s in CHIP_STUDIES:
        assert r[s].ready is False and r[s].missing == ()
        assert [(p.file, p.path) for p in r[s].problems] == [("design.yaml", "calibration.method")], s


def test_a_mesh_without_columns_is_not_ready(tmp_path):
    folder = copy_pack(tmp_path, "demo-mesh-6", "reck")
    change(folder, "design.yaml", lambda d: d["mesh"].update(family="reck"))
    r = readiness(load_pack(tmp_path, "reck"))
    for s in PACK_STUDIES:
        assert r[s].ready is False and ("design.yaml", "mesh.family") in [(p.file, p.path) for p in r[s].problems], s
    assert r["S-8"].ready is True


def test_the_answer_for_validate_is_ready_and_missing_only():
    r = readiness(load_pack(PACKS, "tiny-mesh-4"))["S-1"]
    assert r.as_dict() == {"ready": False, "missing": list(r.missing)}


def test_a_pack_that_does_not_load_is_ready_for_nothing():
    assert registry.not_loaded() == {s.id: {"ready": False, "missing": []} for s in STUDIES}
