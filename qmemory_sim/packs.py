"""Design-pack loader: the pack format and its load rules.

A pack is a directory ``<root>/<name>/`` with six files::

    design.yaml   topology, cell types, io facet ports, encoder, calibration method
    pdk.yaml      adapter name, version pin, cell -> element map
    profile.yaml  numbers; every leaf is {value, status, source}
    bench.yaml    source, detectors, driver, TEC; leaves as in profile.yaml
    gates.yaml    the design's acceptance gates
    README.md     front matter with version and date

What this module does: read the six files with the safe YAML loader only, enforce the
load rules below, resolve variants, and return plain data for the service and the
studies. It does not apply corner overrides to draws, seed virtual chips or merge
adapter values; the studies do that. A pack sent as six texts (:func:`load_pack_texts`) is
written to a folder and loaded the same way. Hostile input gives load errors, never another
exception.

Load rules. Every :class:`LoadError` and :class:`LoadWarning` carries one of these numbers:

0. Every file is present, is UTF-8 text and is YAML the safe loader can build; the pack
   directory exists. A YAML file is not empty: blank, only comments or ``---``, or a document
   that is only ``null`` or ``~`` is one error on that file, with key ``""``. An alias may not refer to a node that contains it, and a file may not
   stand for more than :data:`MAX_NODES` values, or more than :data:`MAX_EXPANDED_CHARS` characters of key paths
   and values, with each alias counted where it is used.
1. Every profile and bench leaf has ``value``, ``status`` and ``source``; the status is
   one of the evidence statuses (optionally ``+ inference``); ``spread_pct`` and
   ``spread`` are numbers ≥ 0; ``corners`` is a mapping; a ``bench.yaml`` ``inherit`` block
   names, by its folder name, another pack beside this one that loads, and a list of section
   names.
2. A ``measured`` leaf has ``measured_on`` and ``measurement``.
3. ``README.md`` front matter is a YAML mapping with ``version`` and ``date``.
4. ``design.yaml`` is a mapping: ``modes`` is an integer ≥ 2 and ``mesh`` a mapping whose
   ``family`` is a known family.
5. ``pdk.yaml``: ``adapter`` is one the adapter registry lists
   (:func:`qmemory_sim.pdk.adapter_names`); ``run_pdk``, if set, is ``pack`` or one of them.
6. ``design.yaml``: ``io`` and ``calibration`` are mappings; every facet port has a known role;
   an encoder needs a ``laser`` port and a ``feeds_ports`` range that does not overlap the
   photon ports; the calibration method is one :func:`qmemory_sim.calibration.choose` accepts.
   A known method that cannot run here is a **warning**, not an error: the pack keeps the
   requested name and a run uses ideal calibration.
7. ``gates`` is a list, and every gate has ``id`` and ``threshold``.
8. A variant names its ``base``.

Variants live in ``<root>/variants/<name>/variant.yaml``::

    base: demo-mesh-6
    change: "mesh.family reck"
    design: {mesh: {family: reck}}          # deep-merged over the base design.yaml
    profile: {optics: {loss_per_mzi_db: {value: 0.3, status: literature, source: "..."}}}
                                            # each leaf replaces the base leaf whole
"""

from __future__ import annotations

import copy
import re
import tempfile
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .calibration import UnknownMethod, choose, method_names
from .labels import INFERENCE, Status
from .pdk import PACK, adapter_names

PACK_FILES: tuple[str, ...] = (
    "design.yaml",
    "pdk.yaml",
    "profile.yaml",
    "bench.yaml",
    "gates.yaml",
    "README.md",
)
#: Facet-port roles. Mesh inputs fed on chip by the encoder are not facet ports.
PORT_ROLES: tuple[str, ...] = ("photon", "laser", "reference", "loopback", "monitor")
MESH_FAMILIES: tuple[str, ...] = ("clements", "reck", "multiport", "custom")
STATUSES: tuple[str, ...] = tuple(s.value for s in Status)
LEAF_KEYS = {"value", "status", "source"}
_LEAF_FIELDS = {"value", "status", "source", "unit", "label", "distribution", "measured_on", "measurement", "corners", "inference", "spread_pct", "spread"}


# --------------------------------------------------------------------------- errors


@dataclass(frozen=True)
class _Finding:
    """Where a load rule applies: ``file``, 1-based ``line`` where known, dotted ``key``, ``rule`` number."""

    file: str
    line: int | None
    key: str
    rule: str
    message: str

    def where(self) -> str:
        return f"{self.file}:{self.line}" if self.line else self.file

    def __str__(self) -> str:
        return f"{self.where()} {self.key}: {self.message} ({type(self).__name__}, rule {self.rule})"


@dataclass(frozen=True)
class LoadError(_Finding):
    """One violated load rule (see the module docstring for the numbers). The pack does not load."""


@dataclass(frozen=True)
class LoadWarning(_Finding):
    """A load rule met with a caveat. The pack loads; a run's report repeats the warning."""


class PackLoadError(Exception):
    """Raised by :func:`load_pack` with every error found, not only the first, and the warnings so far."""

    def __init__(self, pack: str, errors: list[LoadError], warnings: list[LoadWarning] | None = None):
        self.pack = pack
        self.errors = errors
        self.warnings = list(warnings or [])
        super().__init__("; ".join(str(e) for e in errors))


# --------------------------------------------------------------------------- data


@dataclass
class Leaf:
    """One profile or bench value with its evidence."""

    section: str
    key: str
    value: Any
    status: str
    inference: bool
    source: str
    unit: str | None = None
    label: str | None = None
    distribution: str | None = None
    measured_on: str | None = None
    corners: dict[str, Any] = field(default_factory=dict)
    extra: dict[str, Any] = field(default_factory=dict)
    #: Within-die variation: ± % of the value, or an absolute ±.
    spread_pct: float | None = None
    spread: float | None = None

    @property
    def is_range(self) -> bool:
        """A ``[lo, hi]`` value: a design range resolved by corner, never drawn per element."""
        v = self.value
        return isinstance(v, list) and len(v) == 2 and all(isinstance(x, (int, float)) for x in v)

    def at_corner(self, corner: str) -> Any:
        """The value at ``corner``: an explicit ``corners`` entry, else a range → best lo, nominal middle, weak hi."""
        if corner in self.corners:
            return self.corners[corner]
        if self.is_range:
            lo, hi = self.value
            return {"best": lo, "weak": hi}.get(corner, (lo + hi) / 2)
        return self.value

    @property
    def tags(self) -> list[str]:
        return [self.status] + ([INFERENCE] if self.inference else [])

    @property
    def title(self) -> str:
        return self.label or self.key.replace("_", " ")


@dataclass
class Gate:
    id: str
    threshold: str
    name: str = ""
    question: str = ""
    metric: str = ""
    measurement: str = ""
    study: str = ""
    status: str = "target"
    source: str = ""


@dataclass
class Pack:
    name: str
    path: Path
    meta: dict[str, Any]
    design: dict[str, Any]
    pdk: dict[str, Any]
    profile: list[Leaf]
    bench: list[Leaf]
    gates: list[Gate]
    variant_of: str | None = None
    variant_change: str | None = None
    warnings: list[LoadWarning] = field(default_factory=list)

    @property
    def version(self) -> str:
        return str(self.meta.get("version", ""))

    @property
    def date(self) -> str:
        return str(self.meta.get("date", ""))

    @property
    def adapter(self) -> str:
        return str(self.pdk.get("adapter", ""))

    @property
    def pdk_pin(self) -> str:
        return str(self.pdk.get("pin") or "—")

    @property
    def calibration_method(self) -> str:
        return str((self.design.get("calibration") or {}).get("method", ""))

    def ports(self, side: str) -> list[dict[str, Any]]:
        """``side`` is ``ports_in`` or ``ports_out``; entries are ``{role, n, ...}``."""
        return list((self.design.get("io") or {}).get(side) or [])

    @property
    def encoder(self) -> dict[str, Any] | None:
        return self.design.get("encoder") or None

    def sections(self, which: str = "profile") -> dict[str, list[Leaf]]:
        out: dict[str, list[Leaf]] = {}
        for leaf in getattr(self, which):
            out.setdefault(leaf.section, []).append(leaf)
        return out


# --------------------------------------------------------------------------- yaml helpers

#: A text that stands for more values than this once its aliases are expanded is refused (rule 0):
#: a few hundred bytes of nested aliases can otherwise stand for millions of values.
MAX_NODES = 100_000
#: A text whose key paths and values come to more characters than this, each counted every time it is reached (an
#: alias where it is used, a key once for every value below it), is refused too (rule 0): a long key above many
#: values, or a long value behind many aliases, otherwise makes the line index and the error list grow to gigabytes
#: from a text under 256 kB (W-06). The made-up packs come to a few thousand.
MAX_EXPANDED_CHARS = 4 * 1024 * 1024
#: A folder name: what ``inherit.pack`` and :func:`load_pack_texts`'s ``name`` may be.
_SAFE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")


class _Unreadable(Exception):
    """A text the YAML library cannot build into data; ``line`` is 1-based where known."""

    def __init__(self, message: str, line: int | None = None):
        super().__init__(message)
        self.message = message
        self.line = line


def _mark_line(exc: Exception) -> int | None:
    mark = getattr(exc, "problem_mark", None) or getattr(exc, "context_mark", None)
    return mark.line + 1 if mark else None


def _index_nodes(root: yaml.Node | None) -> dict[str, int]:
    """Dotted key path -> 1-based line number, from the YAML node tree.

    Raises :class:`_Unreadable` for an alias that refers to a node containing it (the data would
    be a cycle), and for a tree of more than :data:`MAX_NODES` values or :data:`MAX_EXPANDED_CHARS`
    characters of key paths and values once aliases are expanded.
    """
    index: dict[str, int] = {}
    seen = 0
    chars = 0
    on_path: set[int] = set()

    def walk(node: yaml.Node, prefix: str) -> None:
        nonlocal seen, chars
        seen += 1
        if seen > MAX_NODES:
            raise _Unreadable(f"YAML error: more than {MAX_NODES} values, an alias counted each time it is used")
        chars += len(prefix) + (len(node.value) if isinstance(node, yaml.ScalarNode) else 0)
        if chars > MAX_EXPANDED_CHARS:
            raise _Unreadable(f"YAML error: more than {MAX_EXPANDED_CHARS} characters of keys and values, "
                              "a key counted for each value below it and an alias each time it is used")
        if id(node) in on_path:
            raise _Unreadable("YAML error: an alias refers to a node that contains it", node.start_mark.line + 1)
        if not isinstance(node, (yaml.MappingNode, yaml.SequenceNode)):
            return
        on_path.add(id(node))
        if isinstance(node, yaml.MappingNode):
            for k, v in node.value:
                key = k.value if isinstance(k, yaml.ScalarNode) else "?"
                path = f"{prefix}.{key}" if prefix else str(key)
                index[path] = k.start_mark.line + 1
                walk(v, path)
        else:
            for i, v in enumerate(node.value):
                path = f"{prefix}[{i}]"
                index[path] = v.start_mark.line + 1
                walk(v, path)
        on_path.discard(id(node))

    if root is not None:
        walk(root, "")
    return index


def _parse(text: str) -> tuple[Any, dict[str, int]]:
    """``yaml.safe_load`` and the line index in one pass. Raises :class:`_Unreadable`.

    Whatever the library raises on a user's text is a load error, not a crash: besides its own
    errors it lets Python's through (a date that does not exist, ``!!int abc``, nesting too deep).
    """
    try:
        loader = yaml.SafeLoader(text)
    except yaml.YAMLError as exc:
        raise _Unreadable(f"YAML error: {exc}", _mark_line(exc)) from None
    try:
        root = loader.get_single_node()
        index = _index_nodes(root)
        return (None if root is None else loader.construct_document(root)), index
    except _Unreadable:
        raise
    except yaml.YAMLError as exc:
        raise _Unreadable(f"YAML error: {exc}", _mark_line(exc)) from None
    except RecursionError:
        raise _Unreadable("YAML error: nested too deeply") from None
    except (ValueError, TypeError, AttributeError, KeyError, IndexError, OverflowError) as exc:
        # The library builds values with Python's own types, which raise their own errors.
        raise _Unreadable(f"YAML error: a value cannot be read ({type(exc).__name__}: {exc})") from None
    finally:
        loader.dispose()


def _read_text(path: Path, file: str, errors: list[LoadError]) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        errors.append(LoadError(file, None, file, "0", "file is missing from the pack"))
    except UnicodeDecodeError as exc:
        errors.append(LoadError(file, None, file, "0", f"is not UTF-8 text (byte {exc.start})"))
    except OSError:
        errors.append(LoadError(file, None, file, "0", "file cannot be read"))
    return None


def _read_yaml(path: Path, errors: list[LoadError]) -> tuple[Any, dict[str, int]]:
    text = _read_text(path, path.name, errors)
    if text is None:
        return None, {}
    try:
        return _parse(text)
    except _Unreadable as exc:
        errors.append(LoadError(path.name, exc.line, path.name, "0", exc.message))
        return None, {}


#: The rule 0 message for a pack YAML file that holds nothing.
EMPTY_FILE = "the file is empty: the pack does not load"


def _read_pack_yaml(path: Path, errors: list[LoadError]) -> tuple[Any, dict[str, int]]:
    """:func:`_read_yaml` for one of the pack's five YAML files, which may not be empty (rule 0).

    The safe loader reads a file with nothing in it as ``None``, and the later rules skip ``None``,
    so without this a pack with no modes or no adapter would load.
    """
    before = len(errors)
    data, lines = _read_yaml(path, errors)
    if data is None and len(errors) == before:
        errors.append(LoadError(path.name, None, "", "0", EMPTY_FILE))
    return data, lines


_FRONT_MATTER = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.DOTALL)


def _read_front_matter(path: Path, errors: list[LoadError]) -> dict[str, Any]:
    f = "README.md"
    text = _read_text(path, f, errors)
    if text is None:
        return {}
    m = _FRONT_MATTER.match(text)
    meta: Any = None
    if m:
        try:
            meta, _ = _parse(m.group(1))
        except _Unreadable as exc:
            # The front matter starts on line 2, after the opening ``---``.
            errors.append(LoadError(f, exc.line + 1 if exc.line else 1, f, "3", f"front matter: {exc.message}"))
            return {}
        if meta is not None and not isinstance(meta, dict):
            errors.append(LoadError(f, 2, f, "3", "front matter must be a mapping with `version` and `date`"))
            return {}
    meta = meta or {}
    for key in ("version", "date"):
        if not meta.get(key):
            errors.append(LoadError(f, 1, key, "3", f"front matter has no `{key}`"))
    return meta


def _deep_merge(base: dict[str, Any], over: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


# --------------------------------------------------------------------------- leaves


def _iter_leaves(tree: Any, prefix: str = "") -> Iterator[tuple[str, Any]]:
    """Yield (dotted path, node) for every leaf. A leaf is any dict holding ``value``,
    or any non-dict node (which is then a bare value and an error)."""
    if isinstance(tree, dict):
        if "value" in tree or (LEAF_KEYS & set(tree) and not any(isinstance(v, dict) for v in tree.values())):
            yield prefix, tree
            return
        for k, v in tree.items():
            yield from _iter_leaves(v, f"{prefix}.{k}" if prefix else str(k))
    else:
        yield prefix, tree


def _parse_leaves(tree: Any, fname: str, lines: dict[str, int], errors: list[LoadError]) -> list[Leaf]:
    leaves: list[Leaf] = []
    if tree is None:
        return leaves
    if not isinstance(tree, dict):
        errors.append(LoadError(fname, 1, fname, "1", "top level must be a mapping of sections"))
        return leaves
    for path, node in _iter_leaves(tree):
        line = lines.get(path)
        section, _, key = path.partition(".")
        key = key or section
        if not isinstance(node, dict):
            errors.append(LoadError(fname, line, path, "1", "is a bare value; every leaf needs value, status and source"))
            continue
        missing = [k for k in ("value", "status", "source") if k not in node or node[k] in (None, "")]
        if missing:
            has = "has a value but no" if "value" not in missing else "has no"
            errors.append(LoadError(fname, line, path, "1", f"{has} {', '.join('`' + m + '`' for m in missing)}"))
            continue
        words = str(node["status"]).replace("+", " ").split()
        inference = INFERENCE in words
        status = [w for w in words if w != INFERENCE]
        if len(status) != 1 or status[0] not in STATUSES:
            errors.append(LoadError(fname, line, path, "1", f"status `{node['status']}` is not one of {', '.join(STATUSES)}"))
            continue
        if status[0] == Status.MEASURED.value and not (node.get("measured_on") and node.get("measurement")):
            errors.append(LoadError(fname, line, path, "2", "is `measured` but has no `measured_on` and `measurement`"))
            continue
        bad = [k for k in ("spread_pct", "spread") if k in node and not (isinstance(node[k], (int, float)) and node[k] >= 0)]
        if bad:
            errors.append(LoadError(fname, line, path, "1", f"`{bad[0]}` must be a number ≥ 0"))
            continue
        if node.get("corners") is not None and not isinstance(node["corners"], dict):
            errors.append(LoadError(fname, line, path, "1", "`corners` must map a corner name to a value"))
            continue
        leaves.append(
            Leaf(
                section=section,
                key=key,
                value=node["value"],
                status=status[0],
                inference=inference or bool(node.get("inference")),
                source=str(node["source"]),
                unit=node.get("unit"),
                label=node.get("label"),
                distribution=node.get("distribution"),
                measured_on=node.get("measured_on"),
                corners=dict(node.get("corners") or {}),
                extra={k: v for k, v in node.items() if k not in _LEAF_FIELDS},
                spread_pct=node.get("spread_pct"),
                spread=node.get("spread"),
            )
        )
    return leaves


# --------------------------------------------------------------------------- design and pdk rules


def _check_design(design: Any, lines: dict[str, int], errors: list[LoadError], warnings: list[LoadWarning]) -> None:
    f = "design.yaml"
    if not isinstance(design, dict):
        errors.append(LoadError(f, 1, f, "4", "top level must be a mapping"))
        return
    if not isinstance(design.get("modes"), int) or design["modes"] < 2:
        errors.append(LoadError(f, lines.get("modes"), "modes", "4", "must be an integer ≥ 2"))
    mesh = design.get("mesh")
    if mesh is not None and not isinstance(mesh, dict):
        errors.append(LoadError(f, lines.get("mesh"), "mesh", "4", "must be a mapping with `family`"))
    elif (mesh or {}).get("family") not in MESH_FAMILIES:
        errors.append(LoadError(f, lines.get("mesh.family") or lines.get("mesh"), "mesh.family", "4", f"must be one of {', '.join(MESH_FAMILIES)}"))

    io = design.get("io")
    io_is_mapping = io is None or isinstance(io, dict)
    if not io_is_mapping:
        errors.append(LoadError(f, lines.get("io"), "io", "6", "must be a mapping with `ports_in` and `ports_out`"))
    io = io if isinstance(io, dict) else {}
    roles_seen: set[str] = set()
    photon_ranges: list[tuple[int, int]] = []
    for side in ("ports_in", "ports_out") if io_is_mapping else ():
        ports = io.get(side)
        if not isinstance(ports, list) or not ports:
            errors.append(LoadError(f, lines.get(f"io.{side}") or lines.get("io"), f"io.{side}", "6", "must list ports with a role each"))
            continue
        for i, p in enumerate(ports):
            role = (p or {}).get("role") if isinstance(p, dict) else None
            if role not in PORT_ROLES:
                errors.append(LoadError(f, lines.get(f"io.{side}[{i}]"), f"io.{side}[{i}].role", "6", f"role `{role}` is not one of {', '.join(PORT_ROLES)}"))
            else:
                roles_seen.add(role)
                if side == "ports_in" and role == "photon" and _is_range(p.get("mesh_ports")):
                    photon_ranges.append(tuple(p["mesh_ports"]))

    encoder = design.get("encoder")
    if encoder:
        if io_is_mapping and "laser" not in roles_seen:  # a broken `io` is its own error
            errors.append(LoadError(f, lines.get("encoder"), "encoder", "6", "pack has an encoder block but no `laser` facet port feeds it"))
        feeds = encoder.get("feeds_ports") if isinstance(encoder, dict) else None
        if not _is_range(feeds):
            errors.append(LoadError(f, lines.get("encoder.feeds_ports") or lines.get("encoder"), "encoder.feeds_ports", "6", "must be [first, last] mesh ports"))
        else:
            for lo, hi in photon_ranges:
                if feeds[0] <= hi and lo <= feeds[1]:
                    errors.append(LoadError(f, lines.get("encoder.feeds_ports"), "encoder.feeds_ports", "6",
                                            f"mesh ports {feeds[0]}–{feeds[1]} overlap photon port mesh_ports {lo}–{hi}"))

    cal = design.get("calibration")
    if cal is not None and not isinstance(cal, dict):
        errors.append(LoadError(f, lines.get("calibration"), "calibration", "6", "must be a mapping with `method`"))
        return
    method = (cal or {}).get("method")
    mline = lines.get("calibration.method") or lines.get("calibration")
    if not isinstance(method, str) or not method:
        errors.append(LoadError(f, mline, "calibration.method", "6", f"is required and must be one of {', '.join(method_names())}"))
        return
    try:
        choice = choose(method)
    except UnknownMethod as exc:
        errors.append(LoadError(f, mline, "calibration.method", "6", str(exc)))
        return
    if choice.warning:
        # The pack keeps the name it asked for; the run records the method it used.
        warnings.append(LoadWarning(f, mline, "calibration.method", "6", choice.warning))


def _is_range(r: Any) -> bool:
    return isinstance(r, (list, tuple)) and len(r) == 2 and all(isinstance(x, int) for x in r) and r[0] <= r[1]


def _check_pdk(pdk: Any, lines: dict[str, int], errors: list[LoadError]) -> None:
    names = adapter_names()  # the registry: built-ins and installed plug-ins
    if not isinstance(pdk, dict) or pdk.get("adapter") not in names:
        adapter = pdk.get("adapter") if isinstance(pdk, dict) else None
        errors.append(LoadError("pdk.yaml", lines.get("adapter"), "adapter", "5", f"adapter `{adapter}` is not one of {', '.join(names)}"))
    run_pdk = pdk.get("run_pdk") if isinstance(pdk, dict) else None
    if run_pdk is not None and run_pdk not in (*names, PACK):
        errors.append(LoadError("pdk.yaml", lines.get("run_pdk"), "run_pdk", "5", f"run_pdk `{run_pdk}` is not `{PACK}` or one of {', '.join(names)}"))


def _parse_gates(raw: Any, lines: dict[str, int], errors: list[LoadError]) -> list[Gate]:
    gates: list[Gate] = []
    items = raw.get("gates") if isinstance(raw, dict) else raw
    if items is None:
        return gates
    if not isinstance(items, list):
        errors.append(LoadError("gates.yaml", lines.get("gates") or 1, "gates", "7",
                                "must be a list of gates, each with `id` and `threshold`"))
        return gates
    for i, g in enumerate(items):
        if not isinstance(g, dict) or not g.get("id") or not g.get("threshold"):
            errors.append(LoadError("gates.yaml", lines.get(f"gates[{i}]") or lines.get(f"[{i}]"), f"gates[{i}]", "7", "a gate needs `id` and `threshold`"))
            continue
        gates.append(Gate(**{k: str(v) for k, v in g.items() if k in Gate.__dataclass_fields__}))
    return gates


# --------------------------------------------------------------------------- public API


def pack_names(root: Path) -> list[str]:
    """Committed packs, sorted; excludes ``variants/`` and ``private/``."""
    root = Path(root)
    if not root.is_dir():
        return []
    return sorted(
        p.name
        for p in root.iterdir()
        if p.is_dir() and p.name not in ("variants", "private") and not p.name.startswith(".")
    )


def variant_names(root: Path) -> list[str]:
    vdir = Path(root) / "variants"
    return sorted(p.name for p in vdir.iterdir() if (p / "variant.yaml").is_file()) if vdir.is_dir() else []


def load_pack(root: Path, name: str) -> Pack:
    """Load and validate one pack or variant. Raises :class:`PackLoadError` with every error."""
    root = Path(root)
    vfile = root / "variants" / name / "variant.yaml"
    if vfile.is_file():
        return _load_variant(root, name, vfile)

    path = root / name
    errors: list[LoadError] = []
    warnings: list[LoadWarning] = []
    if not path.is_dir():
        raise PackLoadError(name, [LoadError(name, None, name, "0", "no such pack directory")])

    design, dl = _read_pack_yaml(path / "design.yaml", errors)
    pdk, pl = _read_pack_yaml(path / "pdk.yaml", errors)
    profile, fl = _read_pack_yaml(path / "profile.yaml", errors)
    bench, bl = _read_pack_yaml(path / "bench.yaml", errors)
    gates_raw, gl = _read_pack_yaml(path / "gates.yaml", errors)
    meta = _read_front_matter(path / "README.md", errors)

    if design is not None:
        _check_design(design, dl, errors, warnings)
    if pdk is not None:
        _check_pdk(pdk, pl, errors)
    profile_leaves = _parse_leaves(profile, "profile.yaml", fl, errors)
    inherit = bench.pop("inherit", None) if isinstance(bench, dict) else None
    bench_leaves = _parse_leaves(bench, "bench.yaml", bl, errors)
    if inherit:
        bench_leaves = _inherit_bench(root, name, inherit, bench_leaves, bl, errors)
    gates = _parse_gates(gates_raw, gl, errors)

    if errors:
        raise PackLoadError(name, errors, warnings)
    return Pack(name, path, meta, design or {}, pdk or {}, profile_leaves, bench_leaves, gates, warnings=warnings)


def _inherit_bench(root: Path, name: str, inherit: Any, local: list[Leaf], lines: dict[str, int],
                   errors: list[LoadError]) -> list[Leaf]:
    """``inherit: {pack: <name>, sections: [...]}`` in bench.yaml: take those sections of another
    pack's bench and let local leaves with the same key win (a bench.yaml may
    reference a shared bench file). The inherited leaves keep their own status and source."""
    line = lines.get("inherit")
    sections = inherit.get("sections") if isinstance(inherit, dict) else None
    if (not isinstance(inherit, dict) or not inherit.get("pack") or not isinstance(sections, list)
            or not all(isinstance(s, str) for s in sections)):
        errors.append(LoadError("bench.yaml", line, "inherit", "1", "needs `pack` and a list of `sections`"))
        return local
    other = inherit["pack"]
    if not isinstance(other, str) or not _SAFE_NAME.fullmatch(other):
        errors.append(LoadError("bench.yaml", line, "inherit.pack", "1",
                                "must be the folder name of a pack beside this one"))
        return local
    if other == name:
        errors.append(LoadError("bench.yaml", line, "inherit.pack", "1", "a pack cannot inherit from itself"))
        return local
    oerr: list[LoadError] = []
    obench, ol = _read_yaml(Path(root) / other / "bench.yaml", oerr)
    if isinstance(obench, dict):
        obench.pop("inherit", None)       # one level only
    oleaves = _parse_leaves(obench, f"{other}/bench.yaml", ol, oerr)
    if oerr:
        errors.append(LoadError("bench.yaml", line, "inherit.pack", "1", f"`{other}` bench does not load: {oerr[0].message}"))
        return local
    have = {(l.section, l.key) for l in local}
    wanted = set(sections)
    added = [l for l in oleaves if l.section in wanted and (l.section, l.key) not in have]
    for l in added:
        l.extra = {**l.extra, "inherited_from": other}
    return local + added


def _load_variant(root: Path, name: str, vfile: Path) -> Pack:
    errors: list[LoadError] = []
    spec, vlines = _read_yaml(vfile, errors)
    if errors or not isinstance(spec, dict) or not spec.get("base"):
        errors.append(LoadError("variant.yaml", 1, "base", "8", "a variant needs `base`"))
        raise PackLoadError(name, errors)
    base = load_pack(root, str(spec["base"]))
    design = _deep_merge(base.design, spec.get("design") or {})
    lines: dict[str, int] = {}
    dwarn: list[LoadWarning] = []
    _check_design(design, lines, errors, dwarn)
    # The merged design is checked again, so its findings replace the base's design.yaml ones.
    warnings = [w for w in base.warnings if w.file != "design.yaml"]
    warnings += [LoadWarning("variant.yaml", w.line, w.key, w.rule, w.message) for w in dwarn]
    if errors:
        raise PackLoadError(name, [LoadError("variant.yaml", e.line, e.key, e.rule, e.message) for e in errors], warnings)
    profile = base.profile
    if spec.get("profile"):
        over = _parse_leaves(spec["profile"], "variant.yaml",
                             {k[len("profile."):]: v for k, v in vlines.items() if k.startswith("profile.")}, errors)
        if errors:
            raise PackLoadError(name, errors, warnings)
        # A variant leaf replaces the base leaf whole, so a base source never sits under a variant value.
        mine = {(l.section, l.key): l for l in over}
        profile = [mine.pop((l.section, l.key), l) for l in base.profile] + list(mine.values())
    meta = dict(base.meta)
    meta.update({k: v for k, v in spec.items() if k in ("version", "date", "owner")})
    return Pack(
        name=name,
        path=vfile.parent,
        meta=meta,
        design=design,
        pdk=_deep_merge(base.pdk, spec.get("pdk") or {}),
        profile=profile,
        bench=base.bench,
        gates=base.gates,
        variant_of=base.name,
        variant_change=spec.get("change"),
        warnings=warnings,
    )


def try_load(root: Path, name: str) -> tuple[Pack | None, list[LoadError]]:
    """Load without raising: the errors come back as data. Warnings are on the pack, or on the exception."""
    try:
        return load_pack(root, name), []
    except PackLoadError as exc:
        return None, exc.errors


# --------------------------------------------------------------------------- a pack from six texts

#: The six texts of :func:`load_pack_texts`, by key, and the file each one becomes.
TEXT_FILES: dict[str, str] = {
    "readme": "README.md",
    "design": "design.yaml",
    "pdk": "pdk.yaml",
    "profile": "profile.yaml",
    "bench": "bench.yaml",
    "gates": "gates.yaml",
}
#: The largest text :func:`load_pack_texts` takes, in UTF-8 bytes.
MAX_TEXT_BYTES = 256 * 1024


class PackTextsRefused(ValueError):
    """The texts were refused before any was parsed: not the six names, not text, or too large.

    ``details`` is a list of ``{file, path, message}``, one per problem; ``file`` names the file
    a text would become, or the key as given when it is not one of the six.
    """

    def __init__(self, details: list[dict[str, str]]):
        self.details = details
        super().__init__("; ".join(f"{d['file']}: {d['message']}" if d["file"] else d["message"] for d in details))


@dataclass
class TextsLoad:
    """What :func:`load_pack_texts` found: the pack when it loads, else its errors; warnings either way."""

    pack: Pack | None
    errors: list[LoadError]
    warnings: list[LoadWarning]

    @property
    def ok(self) -> bool:
        return not self.errors


def _refusals(files: Any) -> list[dict[str, str]]:
    if not isinstance(files, Mapping):
        return [{"file": "", "path": "", "message": f"must be a mapping of the six texts {', '.join(TEXT_FILES)}"}]
    out: list[dict[str, str]] = []
    for key, file in TEXT_FILES.items():
        if key not in files:
            out.append({"file": file, "path": "", "message": f"`{key}` is missing; a pack has six texts"})
        elif not isinstance(files[key], str):
            out.append({"file": file, "path": "", "message": f"`{key}` must be text"})
        elif len(files[key].encode("utf-8", "surrogatepass")) > MAX_TEXT_BYTES:
            out.append({"file": file, "path": "", "message": f"is over {MAX_TEXT_BYTES // 1024} kB"})
    out += [{"file": str(key), "path": "", "message": f"`{key}` is not one of {', '.join(TEXT_FILES)}"}
            for key in files if key not in TEXT_FILES]
    return out


def load_pack_texts(files: Mapping[str, str], name: str = "pack") -> TextsLoad:
    """Load a pack from its six texts, ``{readme, design, pdk, profile, bench, gates}``.

    The texts are checked before any is parsed: exactly the six keys, each a string of at most
    :data:`MAX_TEXT_BYTES` in UTF-8, else :class:`PackTextsRefused` with every problem. They are
    then written to ``<temporary folder>/<name>/`` and loaded by :func:`load_pack`, so a pack gives
    the same errors and warnings from texts as from a folder. A text that is not valid UTF-8 (a lone
    surrogate) becomes an unreadable file: a rule 0 error. Nothing beside the pack is in the
    temporary folder, so ``bench.yaml`` cannot inherit from another pack. The folder is removed
    before this returns; ``pack.path`` names where it was.
    """
    if not isinstance(name, str) or not _SAFE_NAME.fullmatch(name):
        raise ValueError(f"name {name!r} is not a folder name")
    refused = _refusals(files)
    if refused:
        raise PackTextsRefused(refused)
    with tempfile.TemporaryDirectory(prefix="qtwin-pack-") as tmp:
        folder = Path(tmp) / name
        folder.mkdir()
        for key, file in TEXT_FILES.items():
            (folder / file).write_bytes(files[key].encode("utf-8", "surrogatepass"))
        try:
            pack = load_pack(Path(tmp), name)
        except PackLoadError as exc:
            return TextsLoad(None, exc.errors, exc.warnings)
    return TextsLoad(pack, [], pack.warnings)
