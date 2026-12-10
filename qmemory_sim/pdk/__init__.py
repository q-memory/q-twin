"""PDK adapters: the registry and the choice of adapter for a run.

One adapter per PDK, not per chip. The registry holds the built-in adapters of
this package plus every plug-in installed under the entry-point group
``qtwin.pdk``. A plug-in is a Python package that names a class (or a factory
with no arguments) whose instances meet :class:`PdkAdapter`, for example::

    [project.entry-points."qtwin.pdk"]
    my_kit = "my_kit_adapter:MyKit"

Built in: ``generic_specs`` (pack values only). A plug-in never replaces a
built-in of the same name. Opening an adapter that is not built in and not
installed, or a plug-in that fails to load, raises :class:`AdapterUnavailable`.

There is no built-in default adapter. The adapter for a run is the first that is
set of:

1. ``--pdk <adapter>|pack`` on the command line;
2. the ``QTWIN_PDK`` environment variable;
3. the pack's ``run_pdk`` in ``pdk.yaml``;
4. the pack's ``adapter`` in ``pdk.yaml``.

``pack`` at any of the first three steps means the pack's own ``adapter``. When
none is set, :func:`resolve` raises :class:`AdapterNotChosen`, a ``ValueError``
the pack loader reports as a load error.

Pack values still win over PDK values; the report prints both. What a study needs
to know about an adapter is a capability it declares (:func:`supplies`), never its name.
"""

from __future__ import annotations

import importlib.metadata
import os
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass

from .base import AdapterUnavailable, PdkAdapter, PdkValue, supplies
from .generic_specs import GenericSpecs

ENTRY_POINT_GROUP = "qtwin.pdk"
PACK = "pack"
ENV_VAR = "QTWIN_PDK"

BUILTIN = "builtin"
PLUGIN = "plugin"

#: The adapters of this package, by name. A factory with no arguments for each.
BUILTINS: dict[str, Callable[[], PdkAdapter]] = {GenericSpecs.name: GenericSpecs}

__all__ = [
    "BUILTIN",
    "BUILTINS",
    "ENTRY_POINT_GROUP",
    "ENV_VAR",
    "PACK",
    "PLUGIN",
    "AdapterInfo",
    "AdapterNotChosen",
    "AdapterUnavailable",
    "PdkAdapter",
    "PdkValue",
    "adapter_names",
    "adapters",
    "get_adapter",
    "resolve",
    "supplies",
]


class AdapterNotChosen(ValueError):
    """No adapter is named: not by ``--pdk``, ``QTWIN_PDK``, ``run_pdk`` or the pack's ``adapter``."""


@dataclass(frozen=True)
class AdapterInfo:
    """One registry entry: ``kind`` is ``builtin`` or ``plugin``."""

    name: str
    kind: str
    available: bool

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


def _plugins() -> dict[str, importlib.metadata.EntryPoint]:
    """Installed plug-ins by name, built-in names left out. The first of two with one name wins."""
    found: dict[str, importlib.metadata.EntryPoint] = {}
    for ep in importlib.metadata.entry_points(group=ENTRY_POINT_GROUP):
        if ep.name not in BUILTINS and ep.name not in found:
            found[ep.name] = ep
    return found


def adapter_names() -> tuple[str, ...]:
    """Every adapter a pack may name here: the built-ins, then the installed plug-ins by name."""
    return (*BUILTINS, *sorted(_plugins()))


def adapters() -> list[AdapterInfo]:
    """The registry, in the order of :func:`adapter_names`. A listed plug-in is installed, so available."""
    return [AdapterInfo(n, BUILTIN, True) for n in BUILTINS] + [
        AdapterInfo(n, PLUGIN, True) for n in sorted(_plugins())
    ]


def get_adapter(name: str) -> PdkAdapter:
    """Open the adapter ``name``. Raises :class:`AdapterUnavailable` if it cannot run here."""
    if name in BUILTINS:
        return BUILTINS[name]()
    ep = _plugins().get(name)
    if ep is None:
        raise AdapterUnavailable(
            f"PDK adapter {name!r} is not built in and no plug-in of that name is installed "
            f"(entry-point group {ENTRY_POINT_GROUP!r}); installed: {', '.join(adapter_names())}"
        )
    try:
        adapter = ep.load()()
    except Exception as exc:  # a broken plug-in must not stop the engine
        raise AdapterUnavailable(f"PDK adapter plug-in {name!r} failed to load: {exc}") from exc
    if not isinstance(adapter, PdkAdapter):
        raise AdapterUnavailable(
            f"PDK adapter plug-in {name!r} does not offer name, version, element, heater and netlist"
        )
    return adapter


def resolve(
    choice: str | None,
    pack_adapter: str | None,
    run_pdk: str | None = None,
    *,
    environ: Mapping[str, str] | None = None,
) -> str:
    """The adapter name for a run, by the order of the module docstring.

    Only the name is chosen here; :func:`get_adapter` checks that it can run.
    ``environ`` defaults to the process environment.
    """
    env = os.environ if environ is None else environ
    name = choice or env.get(ENV_VAR) or run_pdk or pack_adapter
    if name == PACK:
        name = pack_adapter
    if not name:
        raise AdapterNotChosen(
            f"no PDK adapter: give --pdk, set {ENV_VAR}, or name `run_pdk` or `adapter` in the pack's pdk.yaml"
        )
    return name
