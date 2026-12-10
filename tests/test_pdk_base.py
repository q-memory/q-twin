"""The adapter interface: a value from a kit, and the protocol an adapter meets."""

from __future__ import annotations

from qmemory_sim.pdk.base import AdapterUnavailable, PdkAdapter, PdkValue


def test_a_kit_value_is_literature_by_default():
    v = PdkValue(1.5, "dB/cm", "kit example 1.0")
    assert v.status == "literature" and v.note == ""


def test_an_object_with_the_three_calls_is_an_adapter():
    class Made:
        name = "made_up"
        version = "0"

        def element(self, kind, **geom):
            return None

        def heater(self, kind):
            return None

        def netlist(self, design):
            return None

    assert isinstance(Made(), PdkAdapter)
    assert not isinstance(object(), PdkAdapter)


def test_unavailable_is_a_runtime_error():
    assert issubclass(AdapterUnavailable, RuntimeError)
