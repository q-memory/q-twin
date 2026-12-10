"""The calibration registry: built-ins plus the plug-ins of entry-point group ``qtwin.calibration``.

The plug-ins here are made up. Each is a module put into ``sys.modules`` at run time and
announced through a patched ``importlib.metadata.entry_points``, so nothing is installed.
"""

from __future__ import annotations

import importlib.metadata
import sys
import types

import pytest

from qmemory_sim import calibration
from qmemory_sim.calibration import (
    COMPANY,
    ENTRY_POINT_GROUP,
    IDEAL,
    CalibrationMethod,
    Choice,
    MethodInfo,
    MethodUnavailable,
    UnknownMethod,
    available_methods,
    choose,
    get,
    is_known,
    method_names,
    methods,
)
from qmemory_sim.calibration.ideal import IdealCalibration


class DummyMethod(IdealCalibration):
    """A plug-in that behaves like ideal calibration under another name."""

    name = "dummy"
    version = "0.1.0"


class HalfMethod:
    name = "half"


class Broken:
    def __init__(self):
        raise RuntimeError("cannot start")


def _install(monkeypatch, entries: dict[str, str]) -> None:
    """Announce ``entries`` (name -> "module:attr") under the calibration group."""
    module = types.ModuleType("qtwin_dummy_calibration")
    for attr, obj in {"DummyMethod": DummyMethod, "HalfMethod": HalfMethod, "Broken": Broken}.items():
        setattr(module, attr, obj)
    monkeypatch.setitem(sys.modules, "qtwin_dummy_calibration", module)
    eps = importlib.metadata.EntryPoints(
        importlib.metadata.EntryPoint(name=n, value=v, group=ENTRY_POINT_GROUP) for n, v in entries.items()
    )
    real = importlib.metadata.entry_points

    def fake(**params):
        if params.get("group") == ENTRY_POINT_GROUP:
            return eps
        return real(**params)

    monkeypatch.setattr(importlib.metadata, "entry_points", fake)


@pytest.fixture
def no_plugins(monkeypatch):
    _install(monkeypatch, {})


@pytest.fixture
def company_plugin(monkeypatch):
    _install(monkeypatch, {COMPANY: "qtwin_dummy_calibration:DummyMethod"})


# ---- names --------------------------------------------------------------------


def test_the_group_and_the_public_names():
    assert ENTRY_POINT_GROUP == "qtwin.calibration"
    assert IDEAL == "ideal"
    assert COMPANY == "company"


def test_with_no_plugin_the_built_ins_are_available_and_the_known_methods_are_not(no_plugins):
    assert methods() == [
        MethodInfo("ideal", True),
        MethodInfo("local_variance", True),
        MethodInfo("company", False),
        MethodInfo("miller", False),
        MethodInfo("miller_taps", False),
    ]
    assert methods()[0].as_dict() == {"name": "ideal", "available": True}


def test_available_methods_is_what_health_reports(no_plugins):
    assert available_methods() == ["ideal", "local_variance"]


def test_every_name_a_pack_may_give(no_plugins):
    assert method_names() == ("ideal", "local_variance", "company", "miller", "miller_taps")
    assert is_known("company") and is_known("miller") and not is_known("no_such_method")


def test_an_installed_plugin_makes_its_known_name_available(company_plugin):
    assert MethodInfo("company", True) in methods()
    assert available_methods() == ["ideal", "local_variance", "company"]
    assert get(COMPANY).name == "dummy"


def test_a_plugin_under_a_new_name_is_listed_after_the_known_ones(monkeypatch):
    _install(monkeypatch, {"zeta": "qtwin_dummy_calibration:DummyMethod"})
    assert method_names()[-1] == "zeta"
    assert methods()[-1] == MethodInfo("zeta", True)


def test_a_plugin_cannot_replace_a_built_in(monkeypatch):
    _install(monkeypatch, {IDEAL: "qtwin_dummy_calibration:DummyMethod"})
    assert isinstance(get(IDEAL), IdealCalibration) and get(IDEAL).name == "ideal"
    assert method_names().count("ideal") == 1


# ---- get ----------------------------------------------------------------------


def test_get_returns_the_built_ins(no_plugins):
    for name in ("ideal", "local_variance"):
        method = get(name)
        assert isinstance(method, CalibrationMethod)
        assert method.name == name and method.version


def test_get_raises_for_a_known_method_that_is_not_installed(no_plugins):
    with pytest.raises(MethodUnavailable, match="'company' is not installed"):
        get(COMPANY)


def test_get_raises_for_an_unknown_name(no_plugins):
    with pytest.raises(MethodUnavailable, match="no_such_method"):
        get("no_such_method")


def test_a_broken_plugin_is_unavailable_but_still_listed(monkeypatch):
    _install(monkeypatch, {COMPANY: "qtwin_dummy_calibration:Broken"})
    with pytest.raises(MethodUnavailable, match="failed to load: cannot start"):
        get(COMPANY)
    assert MethodInfo("company", True) in methods()  # installed; get() says why it cannot run


def test_a_plugin_that_does_not_offer_the_interface_is_unavailable(monkeypatch):
    _install(monkeypatch, {COMPANY: "qtwin_dummy_calibration:HalfMethod"})
    with pytest.raises(MethodUnavailable, match="does not offer"):
        get(COMPANY)


def test_method_unavailable_is_a_lookup_error():
    assert issubclass(MethodUnavailable, LookupError)
    assert issubclass(UnknownMethod, ValueError)


# ---- choose: what the pack loader and the studies call --------------------------


def test_choose_runs_an_available_method_without_a_warning(no_plugins):
    choice = choose("local_variance")
    assert choice == Choice(requested="local_variance", name="local_variance", method=choice.method, warning=None)
    assert not choice.fallback
    assert choice.method.name == "local_variance"


def test_choose_falls_back_to_ideal_for_a_known_method_that_is_not_installed(no_plugins):
    choice = choose(COMPANY)
    assert choice.requested == "company"
    assert choice.name == "ideal"           # the root attribute calibration_method
    assert choice.method.name == "ideal"
    assert choice.fallback
    assert "'company'" in choice.warning and "not installed" in choice.warning
    assert "ideal calibration" in choice.warning


def test_choose_falls_back_for_the_example_packs_method(no_plugins):
    choice = choose("miller")
    assert choice.fallback and choice.name == "ideal"


def test_choose_falls_back_and_says_why_when_a_plugin_fails(monkeypatch):
    _install(monkeypatch, {COMPANY: "qtwin_dummy_calibration:Broken"})
    choice = choose(COMPANY)
    assert choice.fallback and choice.name == "ideal"
    assert "failed to load" in choice.warning


def test_choose_runs_the_plugin_when_it_is_installed(company_plugin):
    choice = choose(COMPANY)
    assert not choice.fallback and choice.warning is None
    assert choice.name == "company" and choice.method.name == "dummy"


def test_choose_refuses_a_name_nobody_knows(no_plugins):
    with pytest.raises(UnknownMethod, match="one of ideal, local_variance, company, miller, miller_taps"):
        choose("no_such_method")


def test_choose_of_ideal_is_never_a_fallback(no_plugins):
    choice = choose(IDEAL)
    assert choice.name == "ideal" and not choice.fallback and choice.warning is None


def test_the_package_lists_its_public_names():
    for name in ("get", "methods", "available_methods", "choose", "ChipModel", "model_powers", "Bench", "FitReport"):
        assert name in calibration.__all__
