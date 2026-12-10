"""The adapter registry: built-ins plus the plug-ins of entry-point group ``qtwin.pdk``.

The plug-ins here are made up. Each is a module put into ``sys.modules`` at run time and
announced through a patched ``importlib.metadata.entry_points``, so nothing is installed.
"""

from __future__ import annotations

import importlib.metadata
import sys
import types

import pytest

from qmemory_sim import pdk
from qmemory_sim.pdk import (
    ENTRY_POINT_GROUP,
    PACK,
    AdapterInfo,
    AdapterNotChosen,
    AdapterUnavailable,
    PdkAdapter,
    adapter_names,
    adapters,
    get_adapter,
    resolve,
)


class DummyKit:
    name = "dummy_kit"
    version = "0.1.0"

    def element(self, kind, **geom):
        return {"kind": kind}

    def heater(self, kind):
        return None

    def netlist(self, design):
        return None


class NotAnAdapter:
    name = "half_kit"


def _install(monkeypatch, entries: dict[str, str], members: dict[str, object] | None = None) -> None:
    """Announce ``entries`` (name -> "module:attr") under the adapter group."""
    module = types.ModuleType("qtwin_dummy_plugin")
    for attr, obj in (members or {"DummyKit": DummyKit, "NotAnAdapter": NotAnAdapter}).items():
        setattr(module, attr, obj)
    monkeypatch.setitem(sys.modules, "qtwin_dummy_plugin", module)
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
def dummy_plugin(monkeypatch):
    _install(monkeypatch, {"dummy_kit": "qtwin_dummy_plugin:DummyKit"})


# ---- the registry -------------------------------------------------------------


def test_the_group_name():
    assert ENTRY_POINT_GROUP == "qtwin.pdk"


def test_only_generic_specs_is_built_in(no_plugins):
    assert adapter_names() == ("generic_specs",)
    assert adapters() == [AdapterInfo("generic_specs", "builtin", True)]


def test_registry_lists_the_builtin_and_an_installed_plugin(dummy_plugin):
    assert adapter_names() == ("generic_specs", "dummy_kit")
    assert adapters() == [
        AdapterInfo("generic_specs", "builtin", True),
        AdapterInfo("dummy_kit", "plugin", True),
    ]


def test_registry_entry_has_the_contract_shape(dummy_plugin):
    assert [a.as_dict() for a in adapters()][1] == {"name": "dummy_kit", "kind": "plugin", "available": True}


def test_get_adapter_builds_the_builtin(no_plugins):
    a = get_adapter("generic_specs")
    assert isinstance(a, PdkAdapter)
    assert a.name == "generic_specs"
    assert a.element("mmi") is None and a.heater("ps") is None and a.netlist(object()) is None
    assert a.version == "pack values only"   # written into every result; names no library that is not a dependency


def test_get_adapter_loads_a_plugin(dummy_plugin):
    a = get_adapter("dummy_kit")
    assert isinstance(a, DummyKit)
    assert a.element("mmi") == {"kind": "mmi"}


def test_a_missing_plugin_raises_adapter_unavailable(no_plugins):
    with pytest.raises(AdapterUnavailable, match="not_installed_kit"):
        get_adapter("not_installed_kit")


def test_a_plugin_that_fails_to_import_raises_adapter_unavailable(monkeypatch):
    _install(monkeypatch, {"broken_kit": "qtwin_no_such_module_anywhere:Kit"})
    assert "broken_kit" in adapter_names()
    with pytest.raises(AdapterUnavailable, match="broken_kit"):
        get_adapter("broken_kit")


def test_a_plugin_that_is_not_an_adapter_raises_adapter_unavailable(monkeypatch):
    _install(monkeypatch, {"half_kit": "qtwin_dummy_plugin:NotAnAdapter"})
    with pytest.raises(AdapterUnavailable, match="half_kit"):
        get_adapter("half_kit")


def test_a_plugin_cannot_replace_a_builtin(monkeypatch):
    _install(monkeypatch, {"generic_specs": "qtwin_dummy_plugin:DummyKit"})
    assert adapter_names() == ("generic_specs",)
    assert adapters() == [AdapterInfo("generic_specs", "builtin", True)]
    assert not isinstance(get_adapter("generic_specs"), DummyKit)


# ---- no built-in default, and the order -----------------------------------------


def test_there_is_no_built_in_default():
    assert not hasattr(pdk, "DEFAULT_ADAPTER")
    assert not hasattr(pdk, "ADAPTERS")
    with pytest.raises(AdapterNotChosen):
        resolve(None, None, None, environ={})


def test_adapter_not_chosen_is_a_value_error():
    # The pack loader turns a ValueError into a load error.
    assert issubclass(AdapterNotChosen, ValueError)


def test_pack_keyword_with_a_pack_that_names_no_adapter_is_not_chosen():
    with pytest.raises(AdapterNotChosen):
        resolve(PACK, None, environ={})
    with pytest.raises(AdapterNotChosen):
        resolve(None, "", PACK, environ={})


def test_order_pdk_argument_then_env_then_run_pdk_then_pack_adapter():
    env = {"QTWIN_PDK": "from_env"}
    assert resolve("from_arg", "from_pack", "from_run_pdk", environ=env) == "from_arg"
    assert resolve(None, "from_pack", "from_run_pdk", environ=env) == "from_env"
    assert resolve(None, "from_pack", "from_run_pdk", environ={}) == "from_run_pdk"
    assert resolve(None, "from_pack", None, environ={}) == "from_pack"


def test_an_empty_value_counts_as_not_set():
    assert resolve("", "from_pack", "", environ={"QTWIN_PDK": ""}) == "from_pack"


def test_pack_at_any_level_means_the_packs_own_adapter():
    assert resolve(PACK, "from_pack", "from_run_pdk", environ={"QTWIN_PDK": "from_env"}) == "from_pack"
    assert resolve(None, "from_pack", "from_run_pdk", environ={"QTWIN_PDK": PACK}) == "from_pack"
    assert resolve(None, "from_pack", PACK, environ={}) == "from_pack"


def test_resolve_reads_qtwin_pdk_from_the_process_environment(monkeypatch):
    monkeypatch.setenv("QTWIN_PDK", "from_env")
    assert resolve(None, "from_pack") == "from_env"
    monkeypatch.delenv("QTWIN_PDK")
    assert resolve(None, "from_pack") == "from_pack"


def test_resolve_names_the_adapter_and_get_adapter_checks_it(no_plugins):
    # Choosing a name never imports a plug-in; opening it does.
    name = resolve("not_installed_kit", "generic_specs", environ={})
    assert name == "not_installed_kit"
    with pytest.raises(AdapterUnavailable):
        get_adapter(name)
