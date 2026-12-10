"""Adapter interface: what every PDK adapter offers, built in or a plug-in."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable


class AdapterUnavailable(RuntimeError):
    """The adapter cannot run here: its plug-in is not installed, or it failed to load."""


@dataclass(frozen=True)
class PdkValue:
    """One number from a PDK. Status is always ``literature``; a pack value with the same key wins."""

    value: float
    unit: str
    source: str
    note: str = ""
    status: str = "literature"


@runtime_checkable
class PdkAdapter(Protocol):
    """S-matrices, heater models and netlists for one PDK.

    Values returned carry status ``literature`` and source "PDK <package> <version>";
    a profile value with the same key overrides them, and the report prints both.

    An adapter may also declare ``capabilities``, a set of the element kinds it gives values for
    (for example ``{"mmi2x2", "grating_coupler"}``). A study asks :func:`supplies` before it asks
    for a kind it cannot count on, and never tests an adapter's name. ``capabilities`` is not part
    of the protocol, so an adapter without it still conforms; it then supplies nothing a study must
    ask about first.
    """

    name: str
    version: str

    def element(self, kind: str, **geom: Any) -> Any:
        """S-matrix + loss + status + source for one cell."""

    def heater(self, kind: str) -> Any | None:
        """Pπ, R, τ and safe limit, or ``None`` if the PDK does not say."""

    def netlist(self, design: Any) -> Any | None:
        """gdsfactory netlist when a layout exists."""


def supplies(adapter: Any, kind: str) -> bool:
    """Whether ``adapter`` declares a value for element ``kind`` in its ``capabilities``."""
    return kind in frozenset(getattr(adapter, "capabilities", ()) or ())
