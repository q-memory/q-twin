"""The pack loader and its load rules, on made-up packs (tests/packs/).

``tests/packs/`` holds the made-up packs: ``tiny-mesh-4``, the smallest pack the tests need; copies
of the two example packs of ``fixtures/engine/examples/``; the variant ``tiny-mesh-4-reck``; and one
broken pack per load rule, ``broken-<rule>-<what>``, each ``tiny-mesh-4`` with one thing changed.
Most other cases copy ``tests/packs`` to a temporary folder and change one thing there.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from qmemory_sim import calibration, pdk
from qmemory_sim.packs import (
    LoadError,
    LoadWarning,
    PackLoadError,
    PackTextsRefused,
    load_pack,
    load_pack_texts,
    pack_names,
    try_load,
    variant_names,
)

REPO = Path(__file__).resolve().parent.parent
PACKS = REPO / "tests" / "packs"
EXAMPLES = REPO / "fixtures" / "engine" / "examples"
NAME = "tiny-mesh-4"


@pytest.fixture
def root(tmp_path):
    """A copy of tests/packs to break one file at a time."""
    dest = tmp_path / "packs"
    shutil.copytree(PACKS, dest)
    return dest


def edit(root: Path, file: str, old: str, new: str, name: str = NAME) -> None:
    path = root / name / file
    text = path.read_text(encoding="utf-8")
    assert old in text, f"{old!r} not in {file}"
    path.write_text(text.replace(old, new), encoding="utf-8")


def errors_of(root: Path, name: str = NAME) -> list[LoadError]:
    with pytest.raises(PackLoadError) as exc:
        load_pack(root, name)
    return exc.value.errors


def has(errors, rule: str, file: str | None = None, key: str | None = None) -> bool:
    return any(
        e.rule == rule and (file is None or e.file == file) and (key is None or e.key == key) for e in errors
    )


# --------------------------------------------------------------------------- a good pack


def test_the_made_up_pack_loads():
    p = load_pack(PACKS, NAME)
    assert (p.name, p.version, str(p.date)) == (NAME, "0.1", "2026-12-10")
    assert (p.adapter, p.pdk_pin, p.calibration_method) == ("generic_specs", "—", "ideal")
    assert p.warnings == []
    assert all(leaf.status and leaf.source for leaf in p.profile + p.bench)
    assert [g.id for g in p.gates] == ["G1"]
    assert p.encoder == {"feeds_ports": [2, 3]}
    assert [port["role"] for port in p.ports("ports_in")] == ["photon", "laser"]


def test_leaves_keep_status_inference_range_and_corners():
    p = load_pack(PACKS, NAME)
    edge = next(leaf for leaf in p.profile if leaf.key == "edge_coupler_db")
    assert (edge.section, edge.status, edge.inference, edge.tags) == ("optics", "target", True, ["target", "inference"])
    assert edge.is_range
    assert (edge.at_corner("best"), edge.at_corner("nominal"), edge.at_corner("weak")) == (0.8, 1.5, 2.0)
    heater = next(leaf for leaf in p.profile if leaf.key == "p_pi_mW")
    assert (heater.status, heater.spread_pct) == ("measured", 5)
    assert set(p.sections()) == {"optics", "heaters"}


GOOD = ["demo-mesh-16", "demo-mesh-6", NAME]


def test_pack_and_variant_names():
    assert [n for n in pack_names(PACKS) if not n.startswith("broken-")] == GOOD
    assert variant_names(PACKS) == ["broken-8-no-base", "tiny-mesh-4-reck"]
    assert pack_names(PACKS / "nowhere") == []


def test_pack_names_skip_variants_private_and_hidden_folders(root):
    (root / "private" / "secret-pack").mkdir(parents=True)
    (root / ".hidden").mkdir()
    assert "variants" not in pack_names(root)
    assert pack_names(root) == pack_names(PACKS)


@pytest.mark.parametrize("name", GOOD)
def test_the_good_packs_load(name):
    p = load_pack(PACKS, name)
    assert p.version and p.date and p.calibration_method and p.gates
    assert all(leaf.status and leaf.source for leaf in p.profile + p.bench)


def test_the_6_mode_example_has_facet_ports_only():
    # The encoder's mesh inputs are not facet ports; this example has no encoder at all.
    p = load_pack(PACKS, "demo-mesh-6")
    assert [port["role"] for port in p.ports("ports_in")] == ["photon", "reference", "loopback"]
    assert p.encoder is None and p.design["modes"] == 6


def test_try_load_returns_errors_as_data(root):
    assert try_load(PACKS, NAME)[1] == []
    edit(root, "pdk.yaml", "adapter: generic_specs", "adapter: no_such_kit")
    pack, errors = try_load(root, NAME)
    assert pack is None and has(errors, "5", "pdk.yaml", "adapter")


# --------------------------------------------------------------------------- rule 0: files


def test_rule_0_no_such_pack(root):
    assert has(errors_of(root, "no-such-pack"), "0")


def test_rule_0_missing_file(root):
    (root / NAME / "gates.yaml").unlink()
    (root / NAME / "README.md").unlink()
    errors = errors_of(root)
    assert has(errors, "0", "gates.yaml") and has(errors, "0", "README.md")


def test_rule_0_yaml_error_has_a_line(root):
    edit(root, "bench.yaml", "detectors:", "detectors: [unclosed")
    errors = errors_of(root)
    assert has(errors, "0", "bench.yaml") and next(e for e in errors if e.file == "bench.yaml").line


def test_rule_0_only_safe_yaml(root):
    # A Python tag would run code under yaml.load; safe_load refuses it.
    edit(root, "pdk.yaml", "pin: null", "pin: !!python/object/apply:os.getcwd []")
    assert has(errors_of(root), "0", "pdk.yaml")


# --------------------------------------------------------------------------- rules 1 and 2: leaves


def test_rule_1_missing_source_names_key_and_line(root):
    edit(root, "profile.yaml", 'unit: dB, status: literature, source: "made-up test"}', "unit: dB, status: literature}")
    errors = errors_of(root)
    e = next(e for e in errors if e.rule == "1")
    assert (e.file, e.key, e.line) == ("profile.yaml", "optics.loss_per_mzi_db", 3)
    assert "source" in e.message and str(e).startswith("profile.yaml:3 optics.loss_per_mzi_db:")


def test_rule_1_bare_value(root):
    edit(root, "bench.yaml", "efficiency_pct: {", "bare: 3\n  efficiency_pct: {")
    assert has(errors_of(root), "1", "bench.yaml", "detectors.bare")


def test_rule_1_unknown_status(root):
    edit(root, "bench.yaml", "status: target", "status: guess")
    assert has(errors_of(root), "1", "bench.yaml")


def test_rule_1_negative_spread(root):
    edit(root, "profile.yaml", "spread_pct: 5", "spread_pct: -1")
    assert has(errors_of(root), "1", "profile.yaml", "heaters.p_pi_mW")


def test_rule_1_top_level_not_a_mapping(root):
    (root / NAME / "profile.yaml").write_text("- 1\n- 2\n", encoding="utf-8")
    assert has(errors_of(root), "1", "profile.yaml")


def test_rule_1_bench_inherit(root):
    other = root / "tiny-bench"
    other.mkdir()
    (other / "bench.yaml").write_text(
        "source:\n  rate_mhz: {value: 80, status: target, source: \"made-up test\"}\n"
        "detectors:\n  efficiency_pct: {value: 50, status: target, source: \"made-up other\"}\n",
        encoding="utf-8",
    )
    bench = root / NAME / "bench.yaml"
    text = bench.read_text(encoding="utf-8")
    bench.write_text(text + "inherit: {pack: tiny-bench, sections: [source, detectors]}\n", encoding="utf-8")
    p = load_pack(root, NAME)
    rate = next(leaf for leaf in p.bench if leaf.key == "rate_mhz")
    assert rate.extra["inherited_from"] == "tiny-bench"
    assert next(leaf for leaf in p.bench if leaf.key == "efficiency_pct").value == 80  # the local leaf wins

    bench.write_text(text + "inherit: {pack: tiny-mesh-4, sections: [source]}\n", encoding="utf-8")
    assert has(errors_of(root), "1", "bench.yaml", "inherit.pack")
    bench.write_text(text + "inherit: {pack: tiny-bench}\n", encoding="utf-8")
    assert has(errors_of(root), "1", "bench.yaml", "inherit")


def test_rule_2_measured_needs_date_and_measurement(root):
    edit(root, "profile.yaml", ', measurement: "made-up bench run"', "")
    assert has(errors_of(root), "2", "profile.yaml", "heaters.p_pi_mW")


# --------------------------------------------------------------------------- rule 3: README front matter


def test_rule_3_front_matter_needs_version_and_date(root):
    edit(root, "README.md", 'version: "0.1"\ndate: 2026-12-10\n', "")
    errors = errors_of(root)
    assert has(errors, "3", "README.md", "version") and has(errors, "3", "README.md", "date")


# --------------------------------------------------------------------------- rule 4: design


def test_rule_4_modes(root):
    edit(root, "design.yaml", "modes: 4", "modes: 1")
    assert has(errors_of(root), "4", "design.yaml", "modes")


def test_rule_4_mesh_family(root):
    edit(root, "design.yaml", "family: clements", "family: spiral")
    e = next(e for e in errors_of(root) if e.rule == "4")
    assert (e.key, e.line) == ("mesh.family", 4)


def test_rule_4_design_not_a_mapping(root):
    (root / NAME / "design.yaml").write_text("- 4\n", encoding="utf-8")
    assert has(errors_of(root), "4", "design.yaml")


# --------------------------------------------------------------------------- rule 5: adapter


def test_rule_5_adapter_not_in_the_registry(root):
    edit(root, "pdk.yaml", "adapter: generic_specs", "adapter: foundry_pdk")
    e = next(e for e in errors_of(root) if e.rule == "5")
    assert (e.file, e.key, e.line) == ("pdk.yaml", "adapter", 1)
    assert "generic_specs" in e.message


def test_rule_5_no_adapter(root):
    edit(root, "pdk.yaml", "adapter: generic_specs\n", "")
    assert has(errors_of(root), "5", "pdk.yaml", "adapter")


def test_rule_5_run_pdk(root):
    edit(root, "pdk.yaml", "run_pdk: pack", "run_pdk: no_such_kit")
    assert has(errors_of(root), "5", "pdk.yaml", "run_pdk")


def test_rule_5_reads_the_adapter_registry(root, monkeypatch):
    # An installed plug-in is listed by pdk.adapter_names(), so a pack may name it.
    monkeypatch.setattr(pdk, "_plugins", lambda: {"made_up_kit": object()})
    edit(root, "pdk.yaml", "adapter: generic_specs", "adapter: made_up_kit")
    edit(root, "pdk.yaml", "run_pdk: pack", "run_pdk: made_up_kit")
    assert load_pack(root, NAME).adapter == "made_up_kit"


# --------------------------------------------------------------------------- rule 6: ports, encoder, calibration


def test_rule_6_ports_need_roles(root):
    edit(root, "design.yaml", "- {role: photon, n: 4}", "- {role: encoder, n: 4}")
    assert has(errors_of(root), "6", "design.yaml", "io.ports_out[0].role")


def test_rule_6_encoder_is_not_a_port_role(root):
    edit(root, "design.yaml", "- {role: laser, n: 1}", "- {role: encoder, n: 1}")
    errors = errors_of(root)
    assert has(errors, "6", "design.yaml", "io.ports_in[1].role") and has(errors, "6", "design.yaml", "encoder")


def test_rule_6_ports_must_be_listed(root):
    edit(root, "design.yaml", "  ports_out:\n    - {role: photon, n: 4}\n", "")
    assert has(errors_of(root), "6", "design.yaml", "io.ports_out")


def test_rule_6_encoder_needs_a_laser_port(root):
    edit(root, "design.yaml", "    - {role: laser, n: 1}\n", "")
    assert has(errors_of(root), "6", "design.yaml", "encoder")


def test_rule_6_encoder_feeds_ports_is_a_range(root):
    edit(root, "design.yaml", "feeds_ports: [2, 3]", "feeds_ports: 2")
    assert has(errors_of(root), "6", "design.yaml", "encoder.feeds_ports")


def test_rule_6_encoder_overlaps_photon_ports(root):
    edit(root, "design.yaml", "mesh_ports: [0, 1]", "mesh_ports: [0, 2]")
    e = next(e for e in errors_of(root) if e.key == "encoder.feeds_ports")
    assert e.rule == "6" and "overlap" in e.message


def test_rule_6_unknown_calibration_method_is_an_error(root):
    edit(root, "design.yaml", "method: ideal", "method: no-such-method")
    e = next(e for e in errors_of(root) if e.key == "calibration.method")
    assert (e.file, e.rule, e.line) == ("design.yaml", "6", 17)
    with pytest.raises(calibration.UnknownMethod) as exc:
        calibration.choose("no-such-method")
    assert e.message == str(exc.value)


def test_rule_6_missing_calibration_method_is_an_error(root):
    edit(root, "design.yaml", "calibration: {method: ideal}\n", "")
    e = next(e for e in errors_of(root) if e.key == "calibration.method")
    assert e.rule == "6" and "ideal" in e.message


def test_rule_6_known_method_without_plug_in_is_a_warning(root):
    edit(root, "design.yaml", "method: ideal", "method: miller")
    p = load_pack(root, NAME)
    assert p.calibration_method == "miller"  # the requested name is kept
    [w] = p.warnings
    assert isinstance(w, LoadWarning) and not isinstance(w, LoadError)
    assert (w.file, w.line, w.key, w.rule) == ("design.yaml", 17, "calibration.method", "6")
    assert w.message == calibration.choose("miller").warning
    assert "(LoadWarning, rule 6)" in str(w)


def test_warnings_travel_with_errors(root):
    edit(root, "design.yaml", "method: ideal", "method: miller")
    edit(root, "pdk.yaml", "adapter: generic_specs", "adapter: no_such_kit")
    with pytest.raises(PackLoadError) as exc:
        load_pack(root, NAME)
    assert [w.rule for w in exc.value.warnings] == ["6"]
    assert has(exc.value.errors, "5")


# --------------------------------------------------------------------------- rule 7: gates


def test_rule_7_gate_needs_id_and_threshold(root):
    edit(root, "gates.yaml", 'threshold: "≤ 5 dB", ', "")
    assert has(errors_of(root), "7", "gates.yaml", "gates[0]")


# --------------------------------------------------------------------------- rule 8: variants


def test_variant_changes_one_thing_and_replaces_leaves_whole():
    v = load_pack(PACKS, "tiny-mesh-4-reck")
    base = load_pack(PACKS, NAME)
    assert (v.variant_of, v.variant_change, v.version) == (NAME, "mesh.family reck", "0.1-reck")
    assert v.design["mesh"]["family"] == "reck" and v.design["modes"] == base.design["modes"]
    leaf = next(leaf for leaf in v.profile if leaf.key == "loss_per_mzi_db")
    assert (leaf.value, leaf.status, leaf.source, leaf.unit, leaf.label, leaf.corners) == (
        0.4, "target", "made-up variant", None, None, {})
    assert len(v.profile) == len(base.profile) + 1


def test_variant_leaf_without_source_fails(root):
    vfile = root / "variants" / "tiny-mesh-4-reck" / "variant.yaml"
    vfile.write_text(vfile.read_text(encoding="utf-8").replace(', source: "made-up variant"}', "}"), encoding="utf-8")
    errors = errors_of(root, "tiny-mesh-4-reck")
    assert any(e.file == "variant.yaml" and e.rule == "1" and "source" in e.message for e in errors)


def test_variant_design_is_checked(root):
    vfile = root / "variants" / "tiny-mesh-4-reck" / "variant.yaml"
    vfile.write_text(vfile.read_text(encoding="utf-8").replace("family: reck", "family: spiral"), encoding="utf-8")
    assert has(errors_of(root, "tiny-mesh-4-reck"), "4", "variant.yaml", "mesh.family")


def test_variant_keeps_the_calibration_warning(root):
    edit(root, "design.yaml", "method: ideal", "method: miller")
    v = load_pack(root, "tiny-mesh-4-reck")
    assert [(w.file, w.rule) for w in v.warnings] == [("variant.yaml", "6")]


def test_rule_8_variant_needs_a_base(root):
    vfile = root / "variants" / "tiny-mesh-4-reck" / "variant.yaml"
    vfile.write_text(vfile.read_text(encoding="utf-8").replace("base: tiny-mesh-4\n", ""), encoding="utf-8")
    assert has(errors_of(root, "tiny-mesh-4-reck"), "8", "variant.yaml", "base")


# --------------------------------------------------------------------------- one broken pack per rule, as files

#: pack -> the one error it gives: (rule, file, key, line).
BROKEN_PACKS = {
    "broken-0-yaml": ("0", "bench.yaml", "bench.yaml", 4),
    "broken-1-no-source": ("1", "profile.yaml", "optics.loss_per_mzi_db", 4),
    "broken-2-measured": ("2", "profile.yaml", "heaters.p_pi_mW", 7),
    "broken-3-no-version": ("3", "README.md", "version", 1),
    "broken-4-modes": ("4", "design.yaml", "modes", 3),
    "broken-5-adapter": ("5", "pdk.yaml", "adapter", 2),
    "broken-6-no-laser": ("6", "design.yaml", "encoder", 15),
    "broken-7-no-threshold": ("7", "gates.yaml", "gates[0]", 4),
    "broken-8-no-base": ("8", "variant.yaml", "base", 1),
}
YAML_FILES = ("design.yaml", "pdk.yaml", "profile.yaml", "bench.yaml", "gates.yaml")


def test_there_is_one_broken_pack_for_every_rule():
    assert sorted(rule for rule, *_ in BROKEN_PACKS.values()) == [str(n) for n in range(9)]
    on_disk = [n for n in pack_names(PACKS) + variant_names(PACKS) if n.startswith("broken-")]
    assert sorted(on_disk) == sorted(BROKEN_PACKS)


@pytest.mark.parametrize("name", sorted(BROKEN_PACKS))
def test_each_broken_pack_gives_its_one_error(name):
    [e] = errors_of(PACKS, name)
    assert (e.rule, e.file, e.key, e.line) == BROKEN_PACKS[name]


@pytest.mark.parametrize("name", sorted(n for n in BROKEN_PACKS if n != "broken-8-no-base"))
def test_a_broken_pack_is_the_tiny_pack_with_one_file_changed(name):
    file = BROKEN_PACKS[name][1]
    differ = [f for f in YAML_FILES
              if (PACKS / name / f).read_bytes() != (PACKS / NAME / f).read_bytes()]
    assert differ == ([] if file == "README.md" else [file])


@pytest.mark.parametrize("name", sorted(n for n in BROKEN_PACKS if n != "broken-8-no-base"))
def test_a_broken_pack_gives_the_same_error_from_texts(name):
    result = load_pack_texts(texts_of(PACKS / name), name=name)
    assert (result.errors, result.warnings) == folder_findings(PACKS, name)


# --------------------------------------------------------------------------- the example packs


@pytest.mark.parametrize("name", ["demo-mesh-6", "demo-mesh-16"])
def test_example_packs_load_with_the_calibration_warning(name):
    p = load_pack(EXAMPLES, name)
    assert (p.adapter, p.calibration_method) == ("generic_specs", "miller")
    assert [(w.file, w.key, w.rule) for w in p.warnings] == [("design.yaml", "calibration.method", "6")]


# --------------------------------------------------------------------------- hostile input never crashes (K-01)


def test_rule_4_mesh_not_a_mapping(root):
    edit(root, "design.yaml", "mesh:\n  family: clements", "mesh: [clements]")
    assert has(errors_of(root), "4", "design.yaml", "mesh")


def test_rule_6_io_not_a_mapping(root):
    text = (root / NAME / "design.yaml").read_text(encoding="utf-8")
    start, end = text.index("io:\n"), text.index("encoder:")
    (root / NAME / "design.yaml").write_text(text[:start] + "io: photon\n" + text[end:], encoding="utf-8")
    errors = errors_of(root)
    assert has(errors, "6", "design.yaml", "io")
    assert not has(errors, "6", "design.yaml", "encoder")  # one cause, one error


def test_rule_6_calibration_not_a_mapping(root):
    edit(root, "design.yaml", "calibration: {method: ideal}", "calibration: ideal")
    assert has(errors_of(root), "6", "design.yaml", "calibration")


def test_rule_1_corners_as_a_list(root):
    edit(root, "profile.yaml", "corners: {best: 0.8}", "corners: [0.8, 1.2]")
    assert has(errors_of(root), "1", "profile.yaml", "optics.edge_coupler_db")


def test_rule_7_gates_not_a_list(root):
    (root / NAME / "gates.yaml").write_text("gates: 3\n", encoding="utf-8")
    assert has(errors_of(root), "7", "gates.yaml", "gates")
    (root / NAME / "gates.yaml").write_text("just words\n", encoding="utf-8")
    assert has(errors_of(root), "7", "gates.yaml", "gates")


def test_rule_3_front_matter_bad_yaml(root):
    edit(root, "README.md", 'version: "0.1"', "version: [0.1")
    e = next(e for e in errors_of(root) if e.file == "README.md")
    assert (e.rule, e.key) == ("3", "README.md") and e.line


def test_rule_3_front_matter_a_list(root):
    edit(root, "README.md", 'name: tiny-mesh-4\nversion: "0.1"\ndate: 2026-12-10\n', "- 0.1\n- 2026-12-10\n")
    assert has(errors_of(root), "3", "README.md", "README.md")


@pytest.mark.parametrize("file", ["design.yaml", "gates.yaml", "README.md"])
def test_rule_0_file_not_utf8(root, file):
    path = root / NAME / file
    path.write_bytes(path.read_bytes() + b"\n# \xff\xfe\n")
    assert has(errors_of(root), "0", file, file)


@pytest.mark.parametrize(
    "text",
    [
        "date: 2026-13-45\n",              # a date that does not exist: ValueError in the YAML library
        "n: !!int abc\n",                  # a bad tagged scalar: ValueError
        "t: !!timestamp abc\n",            # AttributeError in the YAML library
        "[" * 5000,                        # nested too deep: RecursionError
        "a: &a [*a]\n",                    # an alias cycle
        "a: &a {b: *a}\n",
    ],
    ids=["bad-date", "bad-int-tag", "bad-timestamp-tag", "deep", "list-cycle", "map-cycle"],
)
def test_rule_0_yaml_the_library_cannot_build(root, text):
    (root / NAME / "profile.yaml").write_text(text, encoding="utf-8")
    assert has(errors_of(root), "0", "profile.yaml", "profile.yaml")


def test_rule_0_alias_bomb_is_refused_quickly(root):
    lines = ['l0: &l0 {value: 1, status: target, source: "x"}']
    lines += [f"l{i}: &l{i} [{', '.join([f'*l{i - 1}'] * 9)}]" for i in range(1, 10)]
    (root / NAME / "profile.yaml").write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert has(errors_of(root), "0", "profile.yaml", "profile.yaml")


def test_rule_1_inherit_sections_must_be_names(root):
    bench = root / NAME / "bench.yaml"
    bench.write_text(bench.read_text(encoding="utf-8") + "inherit: {pack: other, sections: [{a: 1}]}\n",
                     encoding="utf-8")
    assert has(errors_of(root), "1", "bench.yaml", "inherit")


@pytest.mark.parametrize("target", ["../outside", "ABSOLUTE"])
def test_rule_1_inherit_reads_only_a_pack_beside_it(root, tmp_path, target):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "bench.yaml").write_text(
        'source:\n  rate_mhz: {value: 80, status: target, source: "made-up outside"}\n', encoding="utf-8")
    pack = str(outside) if target == "ABSOLUTE" else target
    bench = root / NAME / "bench.yaml"
    bench.write_text(bench.read_text(encoding="utf-8") + f"inherit: {{pack: '{pack}', sections: [source]}}\n",
                     encoding="utf-8")
    assert has(errors_of(root), "1", "bench.yaml", "inherit.pack")


# --------------------------------------------------------------------------- K-01: a pack from six texts

TEXT_FILES = {"readme": "README.md", "design": "design.yaml", "pdk": "pdk.yaml",
              "profile": "profile.yaml", "bench": "bench.yaml", "gates": "gates.yaml"}


def texts_of(folder: Path) -> dict[str, str]:
    return {key: (folder / file).read_text(encoding="utf-8") for key, file in TEXT_FILES.items()}


def folder_findings(root: Path, name: str = NAME):
    try:
        return [], load_pack(root, name).warnings
    except PackLoadError as exc:
        return exc.errors, exc.warnings


def test_texts_load_the_made_up_pack():
    from qmemory_sim.packs import TEXT_FILES as names
    assert names == TEXT_FILES
    result = load_pack_texts(texts_of(PACKS / NAME), name=NAME)
    assert result.ok and result.errors == [] and result.warnings == []
    folder = load_pack(PACKS, NAME)
    p = result.pack
    assert (p.name, p.version, p.adapter, p.calibration_method) == (NAME, "0.1", "generic_specs", "ideal")
    assert (p.design, p.pdk, p.profile, p.bench, p.gates, p.meta) == (
        folder.design, folder.pdk, folder.profile, folder.bench, folder.gates, folder.meta)


def test_texts_default_name():
    assert load_pack_texts(texts_of(PACKS / NAME)).pack.name == "pack"


BROKEN = {
    "good": [],
    "warning-miller": [("design.yaml", "method: ideal", "method: miller")],
    "rule-0-yaml": [("bench.yaml", "detectors:", "detectors: [unclosed")],
    "rule-0-python-tag": [("pdk.yaml", "pin: null", "pin: !!python/object/apply:os.getcwd []")],
    "rule-1-no-source": [("profile.yaml", 'unit: dB, status: literature, source: "made-up test"}',
                          "unit: dB, status: literature}")],
    "rule-1-corners-list": [("profile.yaml", "corners: {best: 0.8}", "corners: [0.8]")],
    "rule-1-inherit": [("bench.yaml", "detectors:", "inherit: {pack: tiny-bench, sections: [source]}\ndetectors:")],
    "rule-2": [("profile.yaml", ', measurement: "made-up bench run"', "")],
    "rule-3": [("README.md", 'version: "0.1"\ndate: 2026-12-10\n', "")],
    "rule-3-bad-yaml": [("README.md", 'version: "0.1"', "version: [0.1")],
    "rule-4-and-5": [("design.yaml", "modes: 4", "modes: 1"), ("pdk.yaml", "adapter: generic_specs", "adapter: x")],
    "rule-4-mesh-list": [("design.yaml", "mesh:\n  family: clements", "mesh: [clements]")],
    "rule-6-and-warning": [("design.yaml", "method: ideal", "method: miller"),
                           ("design.yaml", "mesh_ports: [0, 1]", "mesh_ports: [0, 2]")],
    "rule-6-calibration-scalar": [("design.yaml", "calibration: {method: ideal}", "calibration: ideal")],
    "rule-7": [("gates.yaml", 'threshold: "≤ 5 dB", ', "")],
    "rule-7-scalar": [("gates.yaml", "gates:\n  - {", "gates: 3\nx:\n  - {")],
}


@pytest.mark.parametrize("case", list(BROKEN))
def test_texts_and_folder_give_the_same_findings(root, case):
    for file, old, new in BROKEN[case]:
        edit(root, file, old, new)
    errors, warnings = folder_findings(root)
    result = load_pack_texts(texts_of(root / NAME), name=NAME)
    assert (result.errors, result.warnings) == (errors, warnings)
    assert result.ok == (not errors) == (result.pack is not None)
    if case != "good":
        assert errors or warnings


def test_texts_over_256_kB_are_refused_naming_the_file():
    texts = texts_of(PACKS / NAME)
    limit = 256 * 1024
    texts["profile"] += "#" * (limit - len(texts["profile"].encode("utf-8")))
    assert load_pack_texts(texts).ok  # exactly at the limit
    texts["profile"] += "#"
    texts["bench"] += "#" * limit
    with pytest.raises(PackTextsRefused) as exc:
        load_pack_texts(texts)
    assert [d["file"] for d in exc.value.details] == ["profile.yaml", "bench.yaml"]
    assert all(set(d) == {"file", "path", "message"} and "256 kB" in d["message"] for d in exc.value.details)
    assert isinstance(exc.value, ValueError) and "profile.yaml" in str(exc.value)


def test_texts_size_counts_utf8_bytes():
    texts = texts_of(PACKS / NAME)
    texts["gates"] += "#" + "é" * (128 * 1024)  # 256 kB + 1 byte in UTF-8, half that in characters
    with pytest.raises(PackTextsRefused) as exc:
        load_pack_texts(texts)
    assert [d["file"] for d in exc.value.details] == ["gates.yaml"]


@pytest.mark.parametrize(
    ("change", "files"),
    [
        (lambda t: t.pop("gates"), ["gates.yaml"]),
        (lambda t: t.update(variant="base: x"), ["variant"]),
        (lambda t: (t.pop("readme"), t.update({"README.md": "---\n---\n"})), ["README.md", "README.md"]),
        (lambda t: t.update(design=None, pdk=b"adapter: generic_specs"), ["design.yaml", "pdk.yaml"]),
    ],
    ids=["missing", "extra", "file-name-as-key", "not-text"],
)
def test_texts_must_be_exactly_the_six_names(change, files):
    texts = texts_of(PACKS / NAME)
    change(texts)
    with pytest.raises(PackTextsRefused) as exc:
        load_pack_texts(texts)
    assert sorted(d["file"] for d in exc.value.details) == sorted(files)
    assert all(d["path"] == "" and d["message"] for d in exc.value.details)


@pytest.mark.parametrize("name", ["", "..", "a/b", "/abs", ".hidden", "x" * 129, None])
def test_texts_name_must_be_a_folder_name(name):
    with pytest.raises(ValueError, match="folder name") as exc:
        load_pack_texts(texts_of(PACKS / NAME), name=name)
    assert not isinstance(exc.value, PackTextsRefused)  # the caller's mistake, not the user's texts


def test_texts_not_a_mapping_is_refused():
    with pytest.raises(PackTextsRefused):
        load_pack_texts(["readme"])


def test_texts_lone_surrogate_is_a_rule_0_error():
    # JSON may carry "\ud800"; it is not UTF-8, so the file it becomes is unreadable (rule 0).
    texts = texts_of(PACKS / NAME)
    texts["design"] += "# \ud800\n"
    result = load_pack_texts(texts)
    assert not result.ok and has(result.errors, "0", "design.yaml", "design.yaml")


def test_texts_cannot_inherit_from_outside(tmp_path):
    (tmp_path / "bench.yaml").write_text(
        'source:\n  rate_mhz: {value: 80, status: target, source: "made-up outside"}\n', encoding="utf-8")
    texts = texts_of(PACKS / NAME)
    texts["bench"] += f"inherit: {{pack: '{tmp_path}', sections: [source]}}\n"
    result = load_pack_texts(texts)
    assert not result.ok and has(result.errors, "1", "bench.yaml", "inherit.pack")


# --------------------------------------------------------------------------- property: nothing but the refusal escapes

_GOOD = texts_of(PACKS / NAME)
_SOUP = st.lists(
    st.sampled_from([
        "[", "]", "{", "}", ": ", "- ", ", ", "&a ", "*a ", "&b ", "*b ", "!!int ", "!!float ", "!!timestamp ",
        "!!set ", "!!binary ", "!!python/name:os.system ", "? ", "'", '"', "|\n", ">\n", "# ", "\n", "  ", "---\n",
        "value", "status", "source", "target", "measured", "gates", "mesh", "io", "calibration", "corners",
        "inherit", "pack", "sections", "modes", "1", "-1", "2026-13-45", "null", "~", "\t", "\x00", "\ud800",
    ]),
    max_size=60,
).map("".join)


@settings(max_examples=150, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    key=st.sampled_from(sorted(TEXT_FILES)),
    text=st.one_of(
        st.text(max_size=300),
        _SOUP,
        st.sampled_from(sorted(TEXT_FILES)).flatmap(
            lambda k: st.integers(0, len(_GOOD[k])).map(lambda n, k=k: _GOOD[k][:n])),
    ),
)
def test_texts_never_raise_on_hostile_input(key, text):
    texts = dict(_GOOD)
    texts[key] = text
    result = load_pack_texts(texts)
    assert result.ok == (result.pack is not None) == (not result.errors)
    assert all(isinstance(e, LoadError) for e in result.errors)


# --------------------------------------------------------------------------- rule 0: an empty pack file (D-B-21 (1))

#: Every form of a YAML file that holds nothing: the safe loader reads each as no mapping (None).
EMPTY_TEXTS = {
    "blank": "",
    "blank-lines": "\n   \n\n",
    "comments": "# only a comment\n\n   # and another\n",
    "document-marker": "---\n",
    "markers-and-comment": "# a comment\n---\n...\n",
    "null": "null\n",
    "tilde": "~\n",
    "marker-and-null": "--- ~\n",
}


@pytest.mark.parametrize("text", list(EMPTY_TEXTS.values()), ids=list(EMPTY_TEXTS))
@pytest.mark.parametrize("file", YAML_FILES)
def test_rule_0_an_empty_file_is_one_error_on_that_file(root, file, text):
    (root / NAME / file).write_text(text, encoding="utf-8")
    errors = errors_of(root)
    assert [(e.file, e.key, e.rule) for e in errors] == [(file, "", "0")], errors
    assert errors[0].message == "the file is empty: the pack does not load"


@pytest.mark.parametrize("file", YAML_FILES)
def test_rule_0_an_empty_file_gives_the_same_error_from_texts(file):
    files = {key: (PACKS / NAME / f).read_text(encoding="utf-8") for key, f in TEXT_FILES.items()}
    files[next(k for k, f in TEXT_FILES.items() if f == file)] = "# nothing here\n---\n"
    loaded = load_pack_texts(files, NAME)
    assert loaded.pack is None and [(e.file, e.key, e.rule) for e in loaded.errors] == [(file, "", "0")]


def test_rule_0_every_empty_file_is_named_once(root):
    for file in YAML_FILES:
        (root / NAME / file).write_text("~\n", encoding="utf-8")
    empty = [e.file for e in errors_of(root) if e.rule == "0" and e.key == ""]
    assert sorted(empty) == sorted(YAML_FILES)


@pytest.mark.parametrize("file", YAML_FILES)
def test_rule_0_a_file_that_is_not_empty_is_not_called_empty(root, file):
    (root / NAME / file).write_text("0\n", encoding="utf-8")     # a document, though a wrong one
    assert not any(e.key == "" for e in errors_of(root))
