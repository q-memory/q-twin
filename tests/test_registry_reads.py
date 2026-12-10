"""The registry against the studies themselves (K-02), so its tables cannot drift from the code.

Each built study runs from its command line on made-up packs, one seed and a few targets each. Every key a
study looks up and finds through `Inputs` is recorded. Then:

- every key a study read is listed in the registry as read by that study;
- every key the registry lists as read by a study was read by it on one of the packs;
- the registry's `ready` matches what the study did: ready ⇔ exit 0, not ready ⇔ exit 5 (a needed value
  missing; a study that crashes instead also counts as not ready).

The packs: the 6-mode example (MMI splitters, undercut heaters, a loss budget), a variant of it with every
optional key (directional couplers, standard heaters, the per-element loss path, a driver), and variants of
those with one key taken away or one design value changed. A study runs on a variant only when the change
touches a key it reads or the design, so the test stays small; a study whose keys the change does not touch
behaves as on the pack it came from, which the first two checks hold the registry to.
"""
from __future__ import annotations

import importlib
import io
import shutil
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import dataclass
from pathlib import Path

import pytest
import yaml

from qmemory_sim.packs import load_pack
from studies import _run, registry
from studies.registry import KEYS, STUDIES, readiness

REPO = Path(__file__).resolve().parent.parent
PACKS = REPO / "tests" / "packs"
PACK_STUDIES = [s.id for s in STUDIES if s.available and s.id != "S-8"]
EXTRA = {"S-2": ["--targets", "2", "--perms", "0"], "S-5": ["--targets", "2"], "S-7": ["--targets", "2"]}
DESIGN = "design"


def leaf(value, unit=None, **more):
    return {"value": value, **({"unit": unit} if unit else {}), "status": "target", "source": "made-up test", **more}


def _full() -> dict:
    """The 6-mode example with every optional key: directional couplers, standard heaters, the per-element loss
    path and no loss budget, a driver with its overdrive limits, a heater limit, a path rule."""
    def design(d):
        d["cell"] = {"splitter": "dc", "theta": {"kind": "thermal", "variant": "standard"},
                     "phi": {"kind": "thermal", "variant": "standard"}}

    def profile(d):
        d.pop("loss_budget")
        d["chip"]["path_rule_um"] = leaf(20, "µm")
        d["optics"] = {
            "edge_coupler_db": leaf(1.0, "dB", corners={"best": 0.7, "weak": 1.8}),
            "propagation_db_per_cm": leaf(0.5, "dB/cm"), "path_length_cm": leaf(1.2, "cm"),
            "mmi_excess_loss_db": leaf(0.1, "dB"), "pigtails_db": leaf(0.3, "dB"),
            "coupler_split_pct": leaf(50, "%"), "coupler_spread_pct": leaf([1, 2], "± %"),
        }
        d["heaters"] = {
            "p_pi_mW": leaf([20, 30], "mW", spread_pct=5), "safe_power_standard_mW": leaf(120, "mW"),
            "crosstalk_neighbour_pct": leaf(3, "% of self"), "response_standard_us": leaf([300, 600], "µs"),
            "drift_mrad_per_min": leaf(5, "mrad/min"),
        }

    def bench(d):
        d["driver"] = {"i_max_mA": leaf(25, "mA"), "v_max_V": leaf(12, "V"), "dac_bits": leaf(16),
                       "overdrive_v_max_pct": leaf(130, "%"), "overdrive_width_max_standard_us": leaf(200, "µs")}

    return {"design.yaml": design, "profile.yaml": profile, "bench.yaml": bench}


def _drop(file: str, path: str):
    section, key = path.split(".", 1)
    return {file: lambda d: d[section].pop(key)}


def _rename(path: str, new: str):
    section, key = path.split(".", 1)
    return {"profile.yaml": lambda d: d[section].update({new: d[section].pop(key)})}


def _no_budget_rows(d):
    d["loss_budget"] = {"total": d["loss_budget"]["total"]}


def _design(**cell):
    return {"design.yaml": lambda d: d["cell"].update(cell)}


@dataclass(frozen=True)
class Case:
    name: str
    base: str                       # "demo" (the example) or "full" (the example with every optional key)
    edits: tuple = ()               # each {file: edit(data)}
    touches: tuple[str, ...] = ()   # key ids changed, or DESIGN

    def studies(self) -> list[str]:
        """The studies to run on this pack: all of them on a base pack, else those that read a touched key."""
        if not self.touches or DESIGN in self.touches:
            return PACK_STUDIES
        read = {s for k in self.touches for s in _read_by(k)}
        return [s for s in PACK_STUDIES if s in read]


def _read_by(key_id: str) -> tuple[str, ...]:
    for k in KEYS:
        stem = k.file.removesuffix(".yaml")
        for variant in ("standard", "undercut"):
            if f"{stem}.{k.path}".replace("<variant>", variant) == key_id:
                return k.read_by
    raise AssertionError(f"{key_id} is not a listed key")


CASES = [
    Case("demo", "demo"),
    Case("full", "full"),
    # the heater response, each of the four ways it may be given
    Case("resp-us", "full", (_rename("heaters.response_standard_us", "response_us"),),
         ("profile.heaters.response_standard_us", "profile.heaters.response_us")),
    Case("resp-ms", "full", (_rename("heaters.response_standard_us", "response_ms"),),
         ("profile.heaters.response_standard_us", "profile.heaters.response_ms")),
    Case("no-resp", "full", (_drop("profile.yaml", "heaters.response_standard_us"),), ("profile.heaters.response_standard_us",)),
    # needed keys, one at a time
    Case("no-ppi", "full", (_drop("profile.yaml", "heaters.p_pi_mW"),), ("profile.heaters.p_pi_mW",)),
    Case("no-xt", "full", (_drop("profile.yaml", "heaters.crosstalk_neighbour_pct"),), ("profile.heaters.crosstalk_neighbour_pct",)),
    Case("no-drift", "full", (_drop("profile.yaml", "heaters.drift_mrad_per_min"),), ("profile.heaters.drift_mrad_per_min",)),
    Case("no-split", "full", (_drop("profile.yaml", "optics.coupler_split_pct"),), ("profile.optics.coupler_split_pct",)),
    Case("no-spread", "demo", (_drop("profile.yaml", "optics.mmi_split_spread_pct"),), ("profile.optics.mmi_split_spread_pct",)),
    Case("no-prop", "full", (_drop("profile.yaml", "optics.propagation_db_per_cm"),), ("profile.optics.propagation_db_per_cm",)),
    Case("no-total", "demo", (_drop("profile.yaml", "loss_budget.total"),), ("profile.loss_budget.total",)),
    Case("no-rows", "demo", ({"profile.yaml": _no_budget_rows},), ("profile.loss_budget.*",)),
    Case("no-pair-rate", "full", (_drop("bench.yaml", "source.pair_rate_hz"),), ("bench.source.pair_rate_hz",)),
    Case("no-coherence", "full", (_drop("bench.yaml", "source.coherence_length_mm"),), ("bench.source.coherence_length_mm",)),
    Case("no-dark", "full", (_drop("bench.yaml", "detectors.snspd_dark_hz"),), ("bench.detectors.snspd_dark_hz",)),
    Case("no-v-max", "full", (_drop("bench.yaml", "driver.v_max_V"),), ("bench.driver.v_max_V",)),
    Case("no-driver", "full", ({"bench.yaml": lambda d: d.pop("driver")},), ("bench.driver.i_max_mA",)),
    # design changes
    Case("dual-arm", "demo", (_design(layout="dual_arm"),), (DESIGN,)),
]


def _make(root: Path, case: Case) -> Path:
    folder = root / case.name
    shutil.copytree(PACKS / "demo-mesh-6", folder)
    readme = folder / "README.md"
    readme.write_text(readme.read_text().replace("name: demo-mesh-6", f"name: {case.name}"))
    edits = ([_full()] if case.base == "full" else []) + list(case.edits)
    for edit in edits:
        for file, fn in edit.items():
            path = folder / file
            data = yaml.safe_load(path.read_text())
            fn(data)
            path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False))
    return folder


def _module(study_id: str):
    [path] = (REPO / "studies").glob(f"s{study_id[2:]}_*.py")
    return importlib.import_module(f"studies.{path.stem}")


@dataclass
class Outcome:
    case: str
    study: str
    code: object                    # the exit code, or the exception's class name
    reads: set[tuple[str, str, str]]  # (file stem, section, key)
    variant: str
    ready: bool                     # what the registry said before the run


@pytest.fixture(scope="module")
def outcomes(tmp_path_factory):
    root = tmp_path_factory.mktemp("packs")
    out = tmp_path_factory.mktemp("runs")
    found: list[Outcome] = []
    reads: set[tuple[str, str, str]] = set()
    original = _run.Inputs.find

    def recording_find(self, section, key, which="profile"):
        leaf_found = original(self, section, key, which)
        if leaf_found is not None:
            reads.add((which, section, key))
        return leaf_found

    _run.Inputs.find = recording_find
    try:
        for case in CASES:
            folder = _make(root, case)
            pack = load_pack(root, case.name)
            variant = registry.Design.of(pack.design).variant
            ready = readiness(pack)
            for study in case.studies():
                reads.clear()
                argv = ["--pack-dir", str(folder), "--results-root", str(out / case.name), "--seeds", "1000:1",
                        "--workers", "1", *EXTRA.get(study, [])]
                try:
                    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                        code = _module(study).main(argv)
                except Exception as exc:  # noqa: BLE001 - a study that crashes is not ready either
                    code = type(exc).__name__
                found.append(Outcome(case.name, study, code, set(reads), variant, ready[study].ready))
    finally:
        _run.Inputs.find = original
    return found


def _key_of(read: tuple[str, str, str], variant: str, study: str) -> registry.Key | None:
    """The registry key a concrete read is, for a pack of this heater variant: an exact one, else a `*` row."""
    which, section, key = read
    exact = registry.key_for(f"{which}.{section}.{key}", variant)
    if exact is not None and study in exact.read_by:
        return exact
    return registry.key_for(f"{which}.{section}.*", variant)


def test_every_key_a_study_read_is_listed_as_read_by_it(outcomes):
    unlisted = set()
    for o in outcomes:
        for read in o.reads:
            key = _key_of(read, o.variant, o.study)
            if key is None or o.study not in key.read_by:
                unlisted.add((o.study, ".".join(read)))
    assert not unlisted, f"read but not listed: {sorted(unlisted)}"


def test_every_listed_key_was_read_by_each_study_that_lists_it(outcomes):
    seen = {(o.study, _key_of(read, o.variant, o.study)) for o in outcomes for read in o.reads}
    never = [(s, k.file, k.path) for k in KEYS for s in k.read_by if (s, k) not in seen]
    assert not never, f"listed but never read: {never}"


def test_ready_matches_what_each_study_did(outcomes):
    wrong = [(o.case, o.study, o.code) for o in outcomes if o.ready != (o.code == 0)]
    assert not wrong, f"ready does not match the run (case, study, exit): {wrong}"


def test_a_study_that_is_not_ready_ends_as_a_missing_input(outcomes):
    """Not a crash: exit 5, the reason on standard error."""
    assert [(o.case, o.study, o.code) for o in outcomes if not o.ready and o.code != _run.EXIT_INPUT] == []


def test_the_cases_reach_both_answers_for_every_study(outcomes):
    for s in PACK_STUDIES:
        answers = {o.code == 0 for o in outcomes if o.study == s}
        assert answers == {True, False}, s
