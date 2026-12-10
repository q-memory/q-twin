"""Adapter `generic_specs`: pack values only, the built-in adapter at launch.

Every physics number comes from the pack's ``profile.yaml``, so ``element``,
``heater`` and ``netlist`` return ``None``. Geometry and netlists are not built yet.
"""

from __future__ import annotations

from typing import Any

NAME = "generic_specs"


class GenericSpecs:
    name = NAME
    version = "pack values only"
    capabilities: frozenset[str] = frozenset()

    def element(self, kind: str, **geom: Any) -> None:
        return None

    def heater(self, kind: str) -> None:
        return None

    def netlist(self, design: Any) -> None:
        return None
