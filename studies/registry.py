"""The key registry: the pack keys each study reads and needs, and which studies a pack is ready for (K-02).

One table in code, served whole by ``GET /v1/registry`` (K-03) and used by the pack check (K-04):

- :data:`KEYS`: each ``profile.yaml`` and ``bench.yaml`` key a study reads, ``{file, path, unit, read_by}``.
- :data:`STUDIES`: each study, ``{id, name, corners, needs}``, with whether it is built (S-6 is not, D-B-4 (a)).
- :func:`readiness`: for a loaded pack, each study's ``{ready, missing}``.

A path may hold two placeholders. ``<variant>`` is the θ heater variant the design names
(``design.yaml`` ``cell.theta.variant``, ``standard`` when it names none), as in ``heaters.p_pi_<variant>_mW``.
``*`` is any row of the section, as in ``loss_budget.*``: S-1 sums every row of a loss budget but its total.
The answer spells ``<variant>`` out for each of :data:`HEATER_VARIANTS` and keeps ``*``.

A study's needs depend on the design (which splitter, which heater variant), and some come in alternatives
(one Pπ for every variant, or one per variant; the loss along the path element by element, or a loss budget).
So each study gives its needs as a function of the design (:class:`Design`): a list of :data:`Need`, each a
tuple of alternatives, each alternative a tuple of :class:`Want` that must all be met. The first alternative
is the one :func:`readiness` names as missing, and the one ``needs`` lists for the default design.

The registry mirrors the studies' code; ``tests/test_registry_reads.py`` runs every study on made-up packs and
holds the two to each other: every key a study reads through ``_run.Inputs`` is listed as read by it, every
listed key is read, and ``ready`` is what the study then does.

Gates (``gates.yaml``) are not keys here: a study matches a gate to what it computes by the gate's ``name`` and
``metric`` (``_run.GATE_WORDS``, decision D-B-12 (1)). Were gates to carry an explicit ``quantity:``, it would be
one more file in :data:`KEYS` (``gates.yaml``, path ``gates[].quantity``) and a list of quantities per study.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from qmemory_sim import calibration, mesh, pdk
from qmemory_sim.packs import Pack

from ._run import CORNERS

SCHEMA_VERSION = "2.0"

VARIANT = "<variant>"
ROW = "*"
#: The heater variants the answer spells a ``<variant>`` key out for. A design may name another; its keys are
#: then read and checked all the same, and only the builder's list of keys lacks them.
HEATER_VARIANTS = ("standard", "undercut")
DEFAULT_VARIANT = "standard"
DEFAULT_SPLITTER = "dc"
#: The calibration methods that program with the analytic decomposition (``studies._chip``; a test holds them equal).
DECOMPOSITION_METHODS = ("ideal", "local_variance")
#: The post-selected CZ of S-4 needs this many modes.
CZ_MODES = 6

FILES = {"profile": "profile.yaml", "bench": "bench.yaml", "design": "design.yaml", "pdk": "pdk.yaml"}


# --------------------------------------------------------------------------- the keys


@dataclass(frozen=True)
class Key:
    """One pack key a study reads. ``path`` is ``section.key``, maybe with ``<variant>`` or ``*``."""

    file: str
    path: str
    unit: str | None
    read_by: tuple[str, ...]

    @property
    def name(self) -> str:
        """``profile.heaters.p_pi_<variant>_mW``: the file without ``.yaml``, then the path."""
        return f"{self.file.removesuffix('.yaml')}.{self.path}"

    def spelled(self) -> list[dict[str, Any]]:
        """The key as the answer lists it: once per heater variant for a ``<variant>`` path."""
        paths = [self.path.replace(VARIANT, v) for v in HEATER_VARIANTS] if VARIANT in self.path else [self.path]
        return [{"file": self.file, "path": p, "unit": self.unit, "read_by": list(self.read_by)} for p in paths]


_LOSS = ("S-1", "S-3", "S-4", "S-7")           # the loss along the longest path, element by element
_CHIP = ("S-2", "S-3", "S-4", "S-5", "S-7")    # the studies that calibrate a virtual chip
_PHOTONS = ("S-3", "S-4")


def _k(file: str, path: str, unit: str | None, *read_by: str) -> Key:
    return Key(FILES[file], path, unit, tuple(sorted(read_by)))


KEYS: tuple[Key, ...] = (
    # profile.yaml, optics: the loss along the longest path (S-1 sums it; S-3, S-4 use it; S-7 varies it)
    _k("profile", "optics.edge_coupler_db", "dB", *_LOSS),
    _k("profile", "optics.propagation_db_per_cm", "dB/cm", *_LOSS),
    _k("profile", "optics.path_length_cm", "cm", *_LOSS),
    _k("profile", "optics.mmi_excess_loss_db", "dB", *_LOSS),
    _k("profile", "optics.pigtails_db", "dB", *_LOSS),
    # profile.yaml, loss_budget: a pack's own budget, in place of the per-element path
    _k("profile", "loss_budget.*", "dB", "S-1"),
    _k("profile", "loss_budget.total", "dB", *_PHOTONS),
    # profile.yaml, optics: the splitters (directional coupler, else MMI)
    _k("profile", "optics.coupler_split_pct", "%", *_CHIP),
    _k("profile", "optics.coupler_spread_pct", "± %", *_CHIP),
    _k("profile", "optics.mmi_split_pct", "%", *_CHIP),
    _k("profile", "optics.mmi_split_spread_pct", "± %", *_CHIP),
    # profile.yaml, heaters
    _k("profile", "heaters.p_pi_mW", "mW", "S-1", *_CHIP),
    _k("profile", f"heaters.p_pi_{VARIANT}_mW", "mW", "S-1", *_CHIP),
    _k("profile", f"heaters.safe_power_{VARIANT}_mW", "mW", "S-1", "S-5"),
    _k("profile", "heaters.crosstalk_neighbour_pct", "% of self", *_CHIP),
    _k("profile", f"heaters.response_{VARIANT}_ms", "ms", "S-5", "S-7"),
    _k("profile", f"heaters.response_{VARIANT}_us", "µs", "S-5", "S-7"),
    _k("profile", "heaters.response_us", "µs", "S-5", "S-7"),
    _k("profile", "heaters.response_ms", "ms", "S-5", "S-7"),
    _k("profile", "heaters.drift_mrad_per_min", "mrad/min", "S-5", "S-7"),
    # profile.yaml, chip
    _k("profile", "chip.path_rule_um", "µm", "S-3"),
    # bench.yaml, driver
    _k("bench", "driver.i_max_mA", "mA", "S-1", "S-5"),
    _k("bench", "driver.v_max_V", "V", "S-1", "S-5"),
    _k("bench", "driver.dac_bits", "bits", "S-1"),
    _k("bench", "driver.overdrive_v_max_pct", "%", "S-5"),
    _k("bench", f"driver.overdrive_width_max_{VARIANT}_us", "µs", "S-5"),
    # bench.yaml, source and detectors
    _k("bench", "source.pair_rate_hz", "pairs/s", *_PHOTONS),
    _k("bench", "source.indist_zero_delay", None, *_PHOTONS),
    _k("bench", "source.coherence_length_mm", "mm", "S-3"),
    *(_k("bench", f"detectors.{d}_{q}", unit, *_PHOTONS)
      for d in ("apd", "snspd") for q, unit in (("efficiency_pct", "%"), ("dark_hz", "Hz"), ("window_ns", "ns"))),
)


def key_for(name: str, variant: str = DEFAULT_VARIANT) -> Key | None:
    """The listed key a concrete name is, for a design of this heater variant: ``profile.heaters.p_pi_undercut_mW``
    is ``heaters.p_pi_<variant>_mW`` when the variant is ``undercut``. A ``*`` key matches only its own name."""
    for k in KEYS:
        if k.name.replace(VARIANT, variant) == name:
            return k
    return None


def keys_list() -> list[dict[str, Any]]:
    """The keys as ``GET /v1/registry`` lists them."""
    return [entry for k in KEYS for entry in k.spelled()]


# --------------------------------------------------------------------------- what a study needs


@dataclass(frozen=True)
class Design:
    """What of ``design.yaml`` decides a study's needs, read as the studies read it."""

    variant: str = DEFAULT_VARIANT
    splitter: str = DEFAULT_SPLITTER

    @classmethod
    def of(cls, design: Mapping[str, Any]) -> Design:
        cell = design.get("cell") or {}
        return cls((cell.get("theta") or {}).get("variant", DEFAULT_VARIANT), cell.get("splitter", DEFAULT_SPLITTER))


@dataclass(frozen=True)
class Want:
    """One condition on a key. ``pdk`` names the adapter element that may give the value in the pack's place;
    ``absent`` is met when the pack does not have the key (a study takes another path without it)."""

    key: str
    pdk: str | None = None
    absent: bool = False


#: Alternatives; each alternative is met when each of its wants is.
Need = tuple[tuple[Want, ...], ...]


def _optional(need: Need) -> bool:
    """A need one of whose alternatives is only the absence of keys: a pack without those keys meets it."""
    return any(all(w.absent for w in alternative) for alternative in need)


def _one(*keys: str | Want) -> Need:
    return (tuple(k if isinstance(k, Want) else Want(k) for k in keys),)


def _either(*alternatives: tuple[str | Want, ...]) -> Need:
    return tuple(_one(*alt)[0] for alt in alternatives)


_LOSS_PATH = ("optics.edge_coupler_db", "optics.propagation_db_per_cm", "optics.path_length_cm",
              "optics.mmi_excess_loss_db", "optics.pigtails_db")


def _p(path: str) -> str:
    return f"profile.{path}"


def _b(path: str) -> str:
    return f"bench.{path}"


def _ppi(d: Design) -> Need:
    # one Pπ for every variant wins; without it the variant's own (named when both are missing)
    return _either((_p(f"heaters.p_pi_{d.variant}_mW"),), (_p("heaters.p_pi_mW"),))


def _chip(d: Design) -> list[Need]:
    """``_chip.chip_params``: the splitters, Pπ and the heater crosstalk."""
    if d.splitter == "dc":
        split = [_one(_p("optics.coupler_split_pct")), _one(_p("optics.coupler_spread_pct"))]
    else:
        split = [_one(Want(_p("optics.mmi_split_pct"), pdk="mmi2x2_split")), _one(_p("optics.mmi_split_spread_pct"))]
    return [*split, _ppi(d), _one(_p("heaters.crosstalk_neighbour_pct"))]


def _transmission() -> Need:
    """``_chip.chip_transmission_db``: the five loss keys of the pack, else its budget's total."""
    return _either(tuple(_p(k) for k in _LOSS_PATH), (_p("loss_budget.total"),))


def _detectors() -> list[Need]:
    return [_one(*(_b(f"detectors.{d}_{q}") for d in ("apd", "snspd") for q in ("efficiency_pct", "dark_hz", "window_ns")))]


def _response(d: Design) -> Need:
    """``_chip.response_tau_ms``: the first of four keys found."""
    return _either(*((_p(f"heaters.{k}"),) for k in (f"response_{d.variant}_ms", f"response_{d.variant}_us",
                                                      "response_us", "response_ms")))


def _s1(d: Design) -> list[Need]:
    # A budget is summed when the pack has rows and lacks the edge coupler or the path length; else the path,
    # where the adapter may give the edge coupler, propagation and MMI losses.
    path = (Want(_p("optics.edge_coupler_db"), pdk="edge_coupler"),
            Want(_p("optics.propagation_db_per_cm"), pdk="straight"), Want(_p("optics.path_length_cm")),
            Want(_p("optics.mmi_excess_loss_db"), pdk="mmi2x2"), Want(_p("optics.pigtails_db")))
    rows = Want(_p("loss_budget.*"))
    loss = _either(path, (rows, Want(_p("optics.edge_coupler_db"), absent=True)),
                   (rows, Want(_p("optics.path_length_cm"), absent=True)))
    # a driver channel, when the bench gives one, needs its voltage and DAC
    i_max = _b("driver.i_max_mA")
    driver = _either((i_max, _b("driver.v_max_V"), _b("driver.dac_bits")), (Want(i_max, absent=True),))
    return [loss, _ppi(d), driver]


def _s2(d: Design) -> list[Need]:
    return _chip(d)


def _s3(d: Design) -> list[Need]:
    source = _one(*(_b(f"source.{k}") for k in ("pair_rate_hz", "indist_zero_delay", "coherence_length_mm")))
    return [*_chip(d), source, _transmission(), *_detectors()]


def _s4(d: Design) -> list[Need]:
    source = _one(_b("source.pair_rate_hz"), _b("source.indist_zero_delay"))
    return [*_chip(d), source, _transmission(), *_detectors()]


def _s5(d: Design) -> list[Need]:
    return [*_chip(d), _response(d), _one(_p("heaters.drift_mrad_per_min"))]


def _s7(d: Design) -> list[Need]:
    return [*_chip(d), _one(_p("heaters.drift_mrad_per_min")), _response(d)]


def _nothing(d: Design) -> list[Need]:
    return []


# --------------------------------------------------------------------------- what a study asks of the design


@dataclass(frozen=True)
class Problem:
    """Why a study is not ready, where the pack would change: as an error's ``details`` item."""

    file: str
    path: str
    message: str

    def as_dict(self) -> dict[str, str]:
        return {"file": self.file, "path": self.path, "message": self.message}


def _mesh(pack: Pack, study: Study) -> Problem | None:
    try:
        mesh.columns_for(pack.design)
    except NotImplementedError as exc:
        return Problem(FILES["design"], "mesh.family", f"{study.id} cannot run on this design: {exc}")
    return None


def _decomposition(pack: Pack, study: Study) -> Problem | None:
    """``_chip.chip_params``: ideal and local-variance calibration program only the θ/φ cell in Clements order."""
    try:
        method = calibration.choose(pack.calibration_method).name
        cols = mesh.columns_for(pack.design)
        clements = mesh.mzi_pairs(cols) == mesh.mzi_pairs(mesh.clements_columns(int(pack.design["modes"])))
        theta_phi = mesh.cell_layout(pack.design) == "theta_phi"
    except (calibration.UnknownMethod, NotImplementedError, ValueError, KeyError, TypeError):
        return None   # another check, or the pack loader, names it
    if method in DECOMPOSITION_METHODS and not (clements and theta_phi):
        return Problem(FILES["design"], "calibration.method",
                       f"{study.id}: calibration method {method} programs with the analytic decomposition, which needs "
                       "the θ/φ cell in the Clements order; this design has another mesh or cell")
    return None


def _six_modes(pack: Pack, study: Study) -> Problem | None:
    modes = pack.design.get("modes")
    if isinstance(modes, int) and modes < CZ_MODES:
        return Problem(FILES["design"], "modes", f"{study.id} needs {CZ_MODES} modes or more; this design has {modes}")
    return None


Check = Callable[[Pack, "Study"], "Problem | None"]


# --------------------------------------------------------------------------- the studies


@dataclass(frozen=True)
class Study:
    """One study: its id and name (the module's ``STUDY_ID`` and ``TITLE``), its corners, its needs."""

    id: str
    name: str
    needs: Callable[[Design], list[Need]] = _nothing
    checks: tuple[Check, ...] = ()
    available: bool = True
    reads_pack: bool = True        # S-8 reads other studies' runs, not a pack's values
    corners: tuple[str, ...] = CORNERS

    def needs_list(self, design: Design | None = None) -> list[str]:
        """The keys the study needs on a design (default: directional couplers, standard heaters), each need's
        first alternative. A need met by a key's absence (a driver channel's other values) is optional, so left out."""
        return list(dict.fromkeys(w.key for need in self.needs(design or Design()) if not _optional(need)
                                  for w in need[0] if not w.absent))

    def as_dict(self) -> dict[str, Any]:
        return {"id": self.id, "name": self.name, "corners": list(self.corners), "needs": self.needs_list(),
                "available": self.available}


_CHIP_CHECKS: tuple[Check, ...] = (_mesh, _decomposition)

STUDIES: tuple[Study, ...] = (
    Study("S-1", "Drive envelope and loss", _s1, (_mesh,)),
    Study("S-2", "Calibration yield", _s2, _CHIP_CHECKS),
    Study("S-3", "HOM and timing", _s3, _CHIP_CHECKS),
    Study("S-4", "Two-photon gate", _s4, (_six_modes, *_CHIP_CHECKS)),
    Study("S-5", "Drift and recalibration", _s5, _CHIP_CHECKS),
    Study("S-6", "AI effective bits", available=False),
    Study("S-7", "Sensitivity", _s7, _CHIP_CHECKS),
    Study("S-8", "Cross-design comparison", reads_pack=False),
)


def study(study_id: str) -> Study:
    """The study of this id; ``KeyError`` for an id the registry does not list."""
    for s in STUDIES:
        if s.id == study_id:
            return s
    raise KeyError(study_id)


# --------------------------------------------------------------------------- readiness


@dataclass(frozen=True)
class Readiness:
    """Whether a study can run on a pack. ``missing`` names the keys to add (``profile.heaters.p_pi_mW``);
    ``problems`` has one item per missing key and per design value the study cannot run on."""

    ready: bool
    missing: tuple[str, ...] = ()
    problems: tuple[Problem, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        """The ``studies`` entry of ``POST /v1/packs/validate``."""
        return {"ready": self.ready, "missing": list(self.missing)}


@dataclass
class _Have:
    """What a pack gives: its leaves, and the adapter's elements where a key may come from it."""

    pack: Pack
    leaves: set[tuple[str, str, str]] = field(default_factory=set)
    rows: set[tuple[str, str]] = field(default_factory=set)
    _adapter: Any = None
    _opened: bool = False

    def __post_init__(self) -> None:
        for which in ("profile", "bench"):
            for leaf in getattr(self.pack, which):
                self.leaves.add((which, leaf.section, leaf.key))
                if not (leaf.extra.get("total") or leaf.extra.get("after_total")):
                    self.rows.add((which, leaf.section))

    def adapter(self) -> Any:
        if not self._opened:
            self._opened = True
            try:
                name = pdk.resolve(None, self.pack.adapter, self.pack.pdk.get("run_pdk"), environ={})
                self._adapter = pdk.get_adapter(name)
            except (pdk.AdapterNotChosen, pdk.AdapterUnavailable):
                self._adapter = None
        return self._adapter

    def has(self, key: str) -> bool:
        which, section, rest = key.split(".", 2)
        if rest == ROW:
            return (which, section) in self.rows
        return (which, section, rest) in self.leaves

    def met(self, want: Want) -> bool:
        if want.absent:
            return not self.has(want.key)
        if self.has(want.key):
            return True
        adapter = self.adapter() if want.pdk else None
        return adapter is not None and adapter.element(want.pdk) is not None


def _where(key: str) -> tuple[str, str]:
    which, path = key.split(".", 1)
    return FILES[which], path


def _check(s: Study, pack: Pack, have: _Have, design: Design) -> Readiness:
    if not s.available:
        return Readiness(False)
    problems = [p for p in (check(pack, s) for check in s.checks) if p is not None]
    if s.reads_pack and have.adapter() is None:
        problems.append(Problem(FILES["pdk"], "adapter", f"{s.id}: the pack's adapter {pack.adapter} cannot run here"))
    if any(p.path == "mesh.family" for p in problems):
        return Readiness(False, (), tuple(problems))
    missing: list[str] = []
    for need in s.needs(design):
        if not any(all(have.met(w) for w in alternative) for alternative in need):
            missing += [w.key for w in need[0] if not w.absent and not have.met(w) and w.key not in missing]
    for key in missing:
        file, path = _where(key)
        problems.append(Problem(file, path, f"{s.id} needs {path} in {file}"))
    return Readiness(not problems, tuple(missing), tuple(problems))


def readiness(pack: Pack) -> dict[str, Readiness]:
    """For a pack that loads, each study's readiness, in the registry's order."""
    have, design = _Have(pack), Design.of(pack.design)
    return {s.id: _check(s, pack, have, design) for s in STUDIES}


def not_loaded() -> dict[str, dict[str, Any]]:
    """The ``studies`` entry of ``POST /v1/packs/validate`` for a pack that does not load: ready for nothing."""
    return {s.id: {"ready": False, "missing": []} for s in STUDIES}


# --------------------------------------------------------------------------- estimates (BUG-B01)

#: Seconds of one corner of a study, on the reference machine (a laptop) with one core per run, as the worker starts
#: it: ``{modes: (fixed_s, per_seed_s, how)}``, ``how`` "measured" or "extrapolated". Measured 2026-12-11, nominal
#: corner, on demo-mesh-6, demo-mesh-16 and a scratch copy of demo-mesh-16 set to 32 modes. S-2, S-5 and S-7 again
#: after BUG-B05 (the mesh walked a column at a time, each target decomposed once per run): 2 and 4 seeds at 6 and
#: 16 modes and S-2 at 32; S-5 and S-7 at 32 with 2 seeds. S-1, S-3 and S-4 are BUG-B01's (after the crosstalk fix):
#: 2 and 4 seeds at 6 and 16 modes, 2 seeds at 32. per_seed_s is the difference over 2 seeds and fixed_s what is left
#: of the 2-seed run, at least 1 s; with a 2-seed run only, fixed_s is the 16-mode one and per_seed_s the rest. Where
#: 2 and 4 seeds took the same time to 0.1 s, per_seed_s is that resolution's bound, 0.05 s. Since BUG-B05 a target's
#: decomposition is done for the first seed only, so it sits in fixed_s where both runs were made (S-2 at 32 modes:
#: 5.7 s). Rough on purpose: the answer it serves is "well under the limit", "near it" or "over it"; every number is
#: rounded up, because an estimate too low hides the warning. S-1 ignores its seeds; S-8 reads finished runs, and
#: its time follows the number of packs it compares, not a size, so it has none.
ESTIMATES: dict[str, dict[int, tuple[float, float, str]]] = {
    "S-1": {6: (1.8, 0.0, "measured"), 16: (1.8, 0.0, "measured"), 32: (1.8, 0.0, "measured")},
    "S-2": {6: (1.8, 0.2, "measured"), 16: (2.3, 0.4, "measured"), 32: (5.7, 1.05, "measured")},
    "S-3": {6: (1.1, 0.05, "measured"), 16: (1.1, 0.05, "measured"), 32: (1.1, 0.2, "measured")},
    "S-4": {6: (1.1, 0.05, "measured"), 16: (1.1, 0.05, "measured"), 32: (1.1, 0.15, "measured")},
    "S-5": {6: (2.2, 2.05, "measured"), 16: (2.4, 8.45, "measured"), 32: (2.4, 37.45, "measured")},
    "S-7": {6: (1.5, 1.35, "measured"), 16: (1.6, 4.2, "measured"), 32: (1.6, 19.7, "measured")},
}
#: The studies whose seeds a process pool spreads over a run's cores (``studies._chip.run_chips``).
POOLED = ("S-2", "S-3", "S-4", "S-5", "S-7")


def _cells(modes: int) -> int:
    return modes * (modes - 1) // 2


def _power_law(m: int, lo: tuple[int, float], hi: tuple[int, float]) -> float:
    """per_seed_s at ``m`` modes on the power law in cells through ``lo`` and ``hi`` (modes, per_seed_s); linear
    where one of them is 0."""
    (m_lo, p_lo), (m_hi, p_hi) = lo, hi
    t = (math.log(_cells(m)) - math.log(_cells(m_lo))) / (math.log(_cells(m_hi)) - math.log(_cells(m_lo)))
    if p_lo > 0 and p_hi > 0:
        return math.exp(math.log(p_lo) + t * (math.log(p_hi) - math.log(p_lo)))
    return max(0.0, p_lo + t * (p_hi - p_lo))


def _constants(study_id: str, modes: Any) -> tuple[float, float] | None:
    """(fixed_s, per_seed_s) of one corner at ``modes`` on the reference machine, not rounded; None without."""
    table = ESTIMATES.get(study_id)
    if not table or not isinstance(modes, int) or isinstance(modes, bool) or modes < 2:
        return None
    sizes = sorted(table)
    if modes <= sizes[0]:
        return table[sizes[0]][:2]
    if modes in table:
        return table[modes][:2]
    if modes < sizes[-1]:
        lo = max(size for size in sizes if size < modes)
        hi = min(size for size in sizes if size > modes)
        t = (math.log(_cells(modes)) - math.log(_cells(lo))) / (math.log(_cells(hi)) - math.log(_cells(lo)))
        fixed_s = table[lo][0] + t * (table[hi][0] - table[lo][0])
        return fixed_s, _power_law(modes, (lo, table[lo][1]), (hi, table[hi][1]))
    # above the table: the power law of the two largest measured sizes, up to twice the largest measured
    measured = sorted(size for size, row in table.items() if row[2] == "measured")
    if modes > sizes[-1] and len(measured) >= 2 and measured[-1] == sizes[-1] and modes <= 2 * measured[-1]:
        lo, hi = measured[-2], measured[-1]
        return table[hi][0], _power_law(modes, (lo, table[lo][1]), (hi, table[hi][1]))
    return None


def _up(value: float, places: int) -> float:
    """Rounded up to ``places`` decimals (a float's last-bit noise is not rounded up)."""
    scale = 10 ** places
    return math.ceil(round(value * scale, 6)) / scale


def estimate(study_id: str, modes: Any, *, cores: int = 1, host_factor: float = 1.0) -> dict[str, float] | None:
    """``{fixed_s, per_seed_s}`` of one corner of ``study_id`` on a design of ``modes`` modes, on this engine: the
    table's constants (:data:`ESTIMATES`) times ``host_factor``, the per-seed part shared by ``cores`` for a pooled
    study, rounded up. Between two sizes of the table: fixed_s linear and per_seed_s a power law in the number of
    cells; below the smallest, the smallest's (a smaller mesh takes less); above the table, the power law of the two
    largest measured sizes up to twice the largest measured; beyond that, or with no constants, None."""
    found = _constants(study_id, modes)
    if found is None:
        return None
    fixed_s, per_seed_s = found
    if study_id in POOLED and cores > 1:
        per_seed_s /= cores
    return {"fixed_s": _up(fixed_s * host_factor, 1), "per_seed_s": _up(per_seed_s * host_factor, 2)}


def job_seconds(study_id: str, modes: Any, seeds: int, corner: str, *, cores: int = 1,
                host_factor: float = 1.0) -> float | None:
    """The estimate of one job: fixed_s + per_seed_s × seeds, three times for the corner `all`; None without one."""
    found = estimate(study_id, modes, cores=cores, host_factor=host_factor)
    if found is None:
        return None
    one = found["fixed_s"] + found["per_seed_s"] * seeds
    return _up(3 * one if corner == "all" else one, 1)


# --------------------------------------------------------------------------- the answer


def answer() -> dict[str, Any]:
    """``GET /v1/registry``: the studies, the adapters and calibration methods installed here, the keys."""
    return {
        "schema_version": SCHEMA_VERSION,
        "studies": [s.as_dict() for s in STUDIES],
        "adapters": [a.as_dict() for a in pdk.adapters()],
        "keys": keys_list(),
        "calibration_methods": [m.as_dict() for m in calibration.methods()],
    }
