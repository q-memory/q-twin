"""Calibration methods: the registry, and the choice of method for a run.

A pack names its method in ``design.yaml`` (``calibration.method``). The registry holds the
methods built into this package plus every plug-in installed under the entry-point group
``qtwin.calibration``. A plug-in is a Python package that names a class (or a factory with no
arguments) whose instances meet :class:`CalibrationMethod`, for example::

    [project.entry-points."qtwin.calibration"]
    company = "some_package:Method"

This package never imports a plug-in by name; it finds it only through the entry point.

Built in:

* ``ideal``: the chip as it is, programmed with the analytic decomposition (:mod:`.ideal`).
* ``local_variance``: the published local-variance method, arXiv:2607.14759 (:mod:`.local_variance`).

Known but not built in (:data:`KNOWN`): ``company``, the company's own method, which is a
private plug-in; ``miller`` and ``miller_taps``, Miller self-configuration, not built yet. A
known method that is not installed is listed with ``available: false``. A plug-in never
replaces a built-in of the same name.

**Without a plug-in, everything still runs.** :func:`choose` gives the method for a pack's
name: when a known method is not installed, or its plug-in fails to load, the run uses ideal
calibration and the choice carries a warning, which the pack loader reports, the study's
report repeats and the root attribute ``calibration_method`` (``ideal``) records. A name that
is not known at all is a load error (:class:`UnknownMethod`).

The chip model and the forward model are public and live in :mod:`.model`, which every
method, built in or plug-in, imports.
"""

from __future__ import annotations

import importlib.metadata
from collections.abc import Callable
from dataclasses import asdict, dataclass

from .ideal import IdealCalibration
from .local_variance import LocalVarianceCalibration
from .model import Bench, CalibrationMethod, ChipModel, FitReport, model_powers

ENTRY_POINT_GROUP = "qtwin.calibration"
IDEAL = "ideal"
COMPANY = "company"

#: The methods of this package, by name. A factory with no arguments for each.
BUILTINS: dict[str, Callable[[], CalibrationMethod]] = {
    IdealCalibration.name: IdealCalibration,
    LocalVarianceCalibration.name: LocalVarianceCalibration,
}

#: Methods a pack may name that this package does not hold: available only when a plug-in installs them.
KNOWN: tuple[str, ...] = (COMPANY, "miller", "miller_taps")

__all__ = [
    "BUILTINS",
    "COMPANY",
    "ENTRY_POINT_GROUP",
    "IDEAL",
    "KNOWN",
    "Bench",
    "CalibrationMethod",
    "ChipModel",
    "Choice",
    "FitReport",
    "MethodInfo",
    "MethodUnavailable",
    "UnknownMethod",
    "available_methods",
    "choose",
    "get",
    "is_known",
    "method_names",
    "methods",
    "model_powers",
]


class MethodUnavailable(LookupError):
    """The method cannot run here: not built in, not installed, or its plug-in failed to load."""


class UnknownMethod(ValueError):
    """A pack names a method that is neither built in, known nor installed: a load error."""


@dataclass(frozen=True)
class MethodInfo:
    """One registry entry, as ``GET /v1/registry`` gives it."""

    name: str
    available: bool

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass(frozen=True)
class Choice:
    """The method a run uses for the method its pack names.

    ``name`` is what the run records as ``calibration_method``; ``warning`` is set when the run
    falls back to ideal calibration, and says why.
    """

    requested: str
    name: str
    method: CalibrationMethod
    warning: str | None = None

    @property
    def fallback(self) -> bool:
        return self.warning is not None


def _plugins() -> dict[str, importlib.metadata.EntryPoint]:
    """Installed plug-ins by name, built-in names left out. The first of two with one name wins."""
    found: dict[str, importlib.metadata.EntryPoint] = {}
    for ep in importlib.metadata.entry_points(group=ENTRY_POINT_GROUP):
        if ep.name not in BUILTINS and ep.name not in found:
            found[ep.name] = ep
    return found


def method_names() -> tuple[str, ...]:
    """Every method a pack may name: the built-ins, the known methods, then other installed plug-ins by name."""
    return (*BUILTINS, *KNOWN, *sorted(set(_plugins()) - set(KNOWN)))


def is_known(name: str) -> bool:
    """True if a pack may name ``name`` (whether or not it can run here)."""
    return name in method_names()


def methods() -> list[MethodInfo]:
    """The registry, in the order of :func:`method_names`. A method is available when built in or installed."""
    installed = _plugins()
    return [MethodInfo(n, n in BUILTINS or n in installed) for n in method_names()]


def available_methods() -> list[str]:
    """The names of the methods that are built in or installed, as ``GET /v1/health`` reports them."""
    return [m.name for m in methods() if m.available]


def get(name: str) -> CalibrationMethod:
    """Open the method ``name``. Raises :class:`MethodUnavailable` if it cannot run here."""
    if name in BUILTINS:
        return BUILTINS[name]()
    ep = _plugins().get(name)
    if ep is None:
        what = "is not installed: no plug-in provides it" if name in KNOWN else "is not built in, and no plug-in of that name is installed"
        raise MethodUnavailable(
            f"calibration method {name!r} {what} (entry-point group {ENTRY_POINT_GROUP!r}); "
            f"available here: {', '.join(available_methods())}"
        )
    try:
        method = ep.load()()
    except Exception as exc:  # a broken plug-in must not stop the engine
        raise MethodUnavailable(f"calibration method plug-in {name!r} failed to load: {exc}") from exc
    if not isinstance(method, CalibrationMethod):
        raise MethodUnavailable(
            f"calibration method plug-in {name!r} does not offer name, version, fit, refit, program and match_phases"
        )
    return method


def choose(requested: str) -> Choice:
    """The method a run uses for the method its pack names, falling back to ideal calibration.

    Raises :class:`UnknownMethod` for a name a pack may not give (:func:`method_names`).
    """
    if not is_known(requested):
        raise UnknownMethod(
            f"calibration method {requested!r} is unknown; it must be one of {', '.join(method_names())}"
        )
    try:
        return Choice(requested, requested, get(requested))
    except MethodUnavailable as exc:
        warning = f"{exc}. The run uses ideal calibration in its place, and its report says so."
        return Choice(requested, IDEAL, get(IDEAL), warning)
