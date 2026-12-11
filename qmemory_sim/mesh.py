"""Transfer matrix from the pack's column list; Clements / Reck / multiport generators; analytic decomposition.

Built so far: the column list (from ``design.yaml`` or the Clements generator), path
counting for S-1, the transfer matrix of a mesh of imperfect MZIs for S-2, and the
Clements decomposition with its compiler. The Reck and multiport generators are not built yet.

MZI convention ("imperfect MZI"): two couplers with cross-power fraction
κ₁, κ₂, an internal phase θ on the upper arm and an external phase φ on the upper
input. ``T = C(κ₂) · diag(−e^{iθ}, 1) · C(κ₁) · diag(e^{iφ}, 1)`` with
``C(κ) = [[√(1−κ), i√κ], [i√κ, √(1−κ)]]``. With ideal couplers θ = 0 is the bar
state (identity up to phase) and θ = π the cross state.
Heaters are numbered per MZI in column order: θ of MZI m is heater 2m, φ is 2m + 1.

Dual-arm cell (``cell="dual_arm"``): one heater on each arm and
none on the input, ``T = C(κ₂) · diag(e^{iθ₁}, e^{iθ₂}) · C(κ₁)``; θ₁ (upper arm) is heater 2m,
θ₂ (lower arm) is 2m + 1. With ideal couplers κ is set by θ₁ − θ₂ and (θ₁ + θ₂)/2 is a
common phase on both outputs.
Universality: a Clements mesh of dual-arm cells alone is N/2 − 1 parameters short
of universality (modulo input and output phases); one phase shifter on the unpaired top
waveguide after each even column that precedes an odd column closes the gap
(``dual_arm_edges``; 7 extra heaters for N = 16). Edge heaters follow the 2·n_mzi cell heaters.
Holds no chip numbers; every value comes from a design pack.
"""

from __future__ import annotations

from typing import Any

import numpy as np

Pair = tuple[int, int]
Column = list[Pair]

__all__ = ["clements_columns", "columns_for", "mzi_count", "longest_path_mzis", "mzi_pairs", "coupler", "column_steps", "transfer", "extinction_db",  # noqa: RUF022
           "CELLS", "cell_layout", "dual_arm_edges", "phase_rank",
           "decompose_theta_phi", "decompose_dual_arm", "compile_mesh"]

CELLS = ("theta_phi", "dual_arm")


def clements_columns(n: int) -> list[Column]:
    """Rectangular Clements order for ``n`` modes: ``n`` columns, alternating even and odd pairs."""
    if n < 2:
        raise ValueError("a mesh needs at least 2 modes")
    return [[(a, a + 1) for a in range(col % 2, n - 1, 2)] for col in range(n)]


def columns_for(design: dict[str, Any]) -> list[Column]:
    """The pack's column list; generated for ``clements`` when the pack gives none."""
    mesh = design.get("mesh") or {}
    cols = mesh.get("columns")
    if cols:
        return [[(int(a), int(b)) for a, b in col] for col in cols]
    family = mesh.get("family")
    if family == "clements":
        return clements_columns(int(design["modes"]))
    raise NotImplementedError(f"mesh family `{family}` without explicit columns is not built yet")


def mzi_count(columns: list[Column]) -> int:
    return sum(len(col) for col in columns)


def longest_path_mzis(modes: int, columns: list[Column]) -> int:
    """Most MZIs any input-to-output route passes through.

    Light can leave an MZI on either of its two modes, so the count at a pair is one
    more than the larger count arriving on either mode.
    """
    count = [0] * modes
    for col in columns:
        nxt = list(count)
        for a, b in col:
            nxt[a] = nxt[b] = max(count[a], count[b]) + 1
        count = nxt
    return max(count)


def mzi_pairs(columns: list[Column]) -> list[Pair]:
    """MZIs in heater order: column by column, top to bottom as the pack lists them."""
    return [pair for col in columns for pair in col]


def coupler(kappa: np.ndarray) -> np.ndarray:
    """2 × 2 coupler matrices for cross-power fractions ``kappa`` (any shape) → shape (..., 2, 2)."""
    k = np.asarray(kappa, dtype=float)
    t, x = np.sqrt(1 - k), 1j * np.sqrt(k)
    return np.stack([np.stack([t, x], -1), np.stack([x, t], -1)], -2)


def cell_layout(design: dict[str, Any]) -> str:
    """The pack's MZI cell: ``design.cell.layout``, default ``theta_phi`` (θ on the upper arm, φ on the upper input)."""
    layout = (design.get("cell") or {}).get("layout", "theta_phi")
    if layout not in CELLS:
        raise ValueError(f"unknown cell layout `{layout}`; expected one of {CELLS}")
    return layout


def dual_arm_edges(columns: list[Column]) -> list[tuple[int, int]]:
    """Edge phase shifters a dual-arm Clements mesh needs: (index of the last MZI of the column, mode 0).

    One after every column whose top waveguide is unpaired and which is followed by another
    column (0-based columns 1, 3, …, n − 3 for the Clements order): N/2 − 1 for even N.
    """
    edges, m = [], -1
    for c, col in enumerate(columns):
        m += len(col)
        if c < len(columns) - 1 and col and min(a for a, _ in col) > 0:
            edges.append((m, 0))
    return edges


def column_steps(pairs: tuple[Pair, ...], edges: tuple[tuple[int, int], ...]
                 ) -> list[tuple[range, np.ndarray, tuple[tuple[int, int], ...]]]:
    """The walk of :func:`transfer`: runs of consecutive MZIs that touch different waveguides (a Clements column).

    Each step is ``(cells, rows, after)``: the MZI indices, the waveguides they touch as ``[a₀, b₀, a₁, b₁, …]``,
    and the edge phase shifters ``(index, mode)`` applied after the step's last MZI. A step ends at every MZI an edge
    follows, so edges come exactly where the cell-by-cell order puts them.
    """
    key = (tuple((int(a), int(b)) for a, b in pairs), tuple((int(m), int(k)) for m, k in edges))
    steps = _STEPS.get(key)
    if steps is None:
        if len(_STEPS) >= 64:
            _STEPS.clear()
        steps = _STEPS[key] = _column_steps(*key)
    return steps


#: The steps of the meshes walked in this process, by (pairs, edges).
_STEPS: dict[tuple, list[tuple[range, np.ndarray, tuple[tuple[int, int], ...]]]] = {}


def _column_steps(pairs: tuple[Pair, ...], edges: tuple[tuple[int, int], ...]
                  ) -> list[tuple[range, np.ndarray, tuple[tuple[int, int], ...]]]:
    after = {m for m, _ in edges}
    steps, start, used = [], 0, set()

    def close(stop: int) -> None:
        rows = np.array([w for a, b in pairs[start:stop] for w in (a, b)], dtype=np.intp)
        rows.setflags(write=False)
        steps.append((range(start, stop), rows, tuple((e, k) for e, (m, k) in enumerate(edges) if m == stop - 1)))

    for m, (a, b) in enumerate(pairs):
        if a in used or b in used:
            close(m)
            start, used = m, set()
        used.update((a, b))
        if m in after:
            close(m + 1)
            start, used = m + 1, set()
    if start < len(pairs):
        close(len(pairs))
    return steps


def transfer(modes: int, pairs: list[Pair], kappa: np.ndarray, phases: np.ndarray, cell: str = "theta_phi",
             edges: list[tuple[int, int]] | None = None) -> np.ndarray:
    """Field transfer matrices for a batch of heater settings.

    ``kappa``: (n_mzi, 2) coupler cross fractions. ``phases``: (S, 2·n_mzi) heater phases
    in radians. Returns (S, modes, modes) complex; column j is the output for input j.
    Lossless: loss per element is applied by the caller where a study needs it.
    ``cell``: ``theta_phi`` (default) or ``dual_arm`` (module docstring). ``edges``: extra
    single-waveguide phase shifters as (after MZI index, mode); their phases follow the
    2·n_mzi cell phases in ``phases``.

    Every cell's 2 × 2 matrix is built in one set of array steps, and the cells are applied a column at a time
    (:func:`column_steps`): cells of one column touch different waveguides, so applying them together is applying
    them one after the other. The products are the ones a cell-by-cell walk takes, so the result is the same to the
    last bit (BUG-B05).
    """
    if cell not in CELLS:
        raise ValueError(f"unknown cell `{cell}`")
    phases = np.atleast_2d(phases)
    s, nm = phases.shape[0], len(pairs)
    u = np.broadcast_to(np.eye(modes, dtype=complex), (s, modes, modes)).copy()
    if nm == 0:
        return u
    c1, c2 = coupler(kappa[:nm, 0]), coupler(kappa[:nm, 1])
    p0, p1 = phases[:, 0:2 * nm:2], phases[:, 1:2 * nm:2]
    if cell == "dual_arm":
        # T = C2 · diag(e^{iθ₁}, e^{iθ₂}) · C1
        d_mid = np.stack([np.exp(1j * p0), np.exp(1j * p1)], -1)
        t = c2 @ (d_mid[..., :, None] * c1)
    else:
        # T = C2 · diag(−e^{iθ}, 1) · C1 · diag(e^{iφ}, 1), built per setting
        d_in = np.ones((s, nm, 2), complex)
        d_in[..., 0] = np.exp(1j * p1)
        d_mid = np.ones((s, nm, 2), complex)
        d_mid[..., 0] = -np.exp(1j * p0)
        t = c2 @ (d_mid[..., :, None] * (c1 * d_in[..., None, :]))
    for cells, rows, after in column_steps(pairs, tuple(edges or ())):
        k = len(cells)
        u[:, rows, :] = (t[:, cells.start:cells.stop] @ u[:, rows, :].reshape(s, k, 2, modes)).reshape(s, 2 * k, modes)
        for e, mode in after:
            u[:, mode, :] *= np.exp(1j * phases[:, 2 * nm + e])[:, None]
    return u


def extinction_db(kappa: np.ndarray) -> np.ndarray:
    """Worst-port extinction of each MZI from its two couplers' cross fractions.

    Bar port: min (√((1−κ₁)(1−κ₂)) − √(κ₁κ₂))², max (… + …)². Cross port: min
    (√(κ₁(1−κ₂)) − √(κ₂(1−κ₁)))². ±2 % about 50 % gives 28 dB, ±5 % gives 20 dB.
    """
    k1, k2 = kappa[..., 0], kappa[..., 1]
    a, b = np.sqrt((1 - k1) * (1 - k2)), np.sqrt(k1 * k2)
    c, d = np.sqrt(k1 * (1 - k2)), np.sqrt(k2 * (1 - k1))
    floor = 1e-15
    bar = (a + b) ** 2 / np.maximum((a - b) ** 2, floor)
    cross = (c + d) ** 2 / np.maximum((c - d) ** 2, floor)
    return 10 * np.log10(np.minimum(bar, cross))


def phase_rank(modes: int, pairs: list[Pair], cell: str, phases: np.ndarray, kappa: np.ndarray | None = None,
               eps: float = 1e-6, edges: list[tuple[int, int]] | None = None, tol: float = 1e-7) -> int:
    """Rank of the mesh's phase map at ``phases`` (one setting), counted modulo free input and output phases.

    Input and output phases change no detected quantity, so the mesh must
    reach U(N) up to D_out · U · D_in, a space of dimension (N − 1)². The tangent directions
    are A_i = U† ∂U/∂p_i (central differences, step ``eps``); the free directions are
    i·diag(e_k) on the input side and U† i·diag(e_k) U on the output side. The function
    returns rank[A, free] − rank[free], which equals (N − 1)² when the map is locally onto
    the quotient. A full rank at random settings is a necessary condition for universality,
    not a proof; a fit to random targets is the stronger test. The
    Jacobian of a 16-mode Clements mesh at uniform random phases is badly conditioned
    (singular values fall smoothly to 1e-6), so the count is reliable to N ≈ 8; use the
    fit test above that.
    """
    n_p = 2 * len(pairs) + len(edges or ())
    if kappa is None:
        kappa = np.full((len(pairs), 2), 0.5)
    p = np.asarray(phases, float).reshape(n_p)
    steps = np.eye(n_p) * eps
    batch = np.concatenate([p + steps, p - steps, p[None]])
    us = transfer(modes, pairs, kappa, batch, cell, edges)
    u = us[-1]
    du = (us[:n_p] - us[n_p:2 * n_p]) / (2 * eps)
    a = u.conj().T[None] @ du
    free = []
    for k in range(modes):
        d = np.zeros((modes, modes), complex)
        d[k, k] = 1j
        free.append(d)
        free.append(u.conj().T @ d @ u)
    free = np.array(free)

    def realify(x: np.ndarray) -> np.ndarray:
        x = x.reshape(len(x), -1)
        return np.concatenate([x.real, x.imag], 1)

    r_free = np.linalg.matrix_rank(realify(free), tol)
    r_all = np.linalg.matrix_rank(np.concatenate([realify(a), realify(free)]), tol)
    return int(r_all - r_free)


# --- Deterministic compiler (Clements decomposition, θ/φ and dual-arm cells) -----------------------
#
# Ideal 50:50 couplers. M(θ) = C·diag(−e^{iθ}, 1)·C = e^{iθ/2}·[[−cos θ/2, sin θ/2], [sin θ/2, cos θ/2]],
# so the θ/φ cell is T(θ, φ) = M(θ)·diag(e^{iφ}, 1) and the dual-arm cell is
# C·diag(e^{iθ₁}, e^{iθ₂})·C = e^{iθ₂}·M(θ₁ − θ₂ − π). Identity used for the dual-arm branch:
# M(2π − θ) = e^{−iθ}·Z·M(θ)·Z with Z = diag(1, −1).

TWO_PI = 2 * np.pi


def _t2(theta: float, phi: float) -> np.ndarray:
    c, s, g = np.cos(theta / 2), np.sin(theta / 2), np.exp(1j * theta / 2)
    return g * np.array([[-c * np.exp(1j * phi), s], [s * np.exp(1j * phi), c]])


def _split_dt(v: np.ndarray) -> tuple[float, float, complex, complex]:
    """Factor a 2 × 2 unitary as V = diag(e1, e2)·T(θ, φ) with θ ∈ [0, π]."""
    theta = 2 * np.arctan2(abs(v[0, 1]), abs(v[0, 0]))
    c, s, g = np.cos(theta / 2), np.sin(theta / 2), np.exp(1j * theta / 2)
    e1 = np.exp(1j * np.angle(v[0, 1] * np.conj(g)))
    e2 = np.exp(1j * np.angle(v[1, 1] * np.conj(g)))
    if abs(v[0, 1]) == 0:  # bar: e1 only fixed together with φ; take e1 from V00 with φ = 0
        e1 = np.exp(1j * np.angle(-v[0, 0] * np.conj(g)))
    phi = np.angle(-v[0, 0] * np.conj(e1 * g)) if c >= s else np.angle(v[1, 0] * np.conj(e2 * g))
    return float(theta), float(phi), e1, e2


def _place(n: int, ops: list[tuple[int, float, float]]) -> np.ndarray:
    """Put a time-ordered list of (upper mode, θ, φ) into the Clements slots; return phases[2·n_mzi]."""
    cols = clements_columns(n)
    slot = {(c, a): i for i, (c, a) in enumerate((c, a) for c, col in enumerate(cols) for a, _ in col)}
    last = [-1] * n
    phases = np.full(2 * len(slot), np.nan)
    for a, th, ph in ops:
        c = max(last[a], last[a + 1]) + 1
        if c % 2 != a % 2:
            c += 1
        m = slot.get((c, a))
        if m is None or not np.isnan(phases[2 * m]):
            raise RuntimeError("Clements placement failed")
        phases[2 * m], phases[2 * m + 1] = th, ph
        last[a] = last[a + 1] = c
    if np.isnan(phases).any():
        raise RuntimeError("Clements placement left empty slots")
    return phases


def decompose_theta_phi(u: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Clements et al., Optica 3, 1460 (2016), for this module's θ/φ cell and ideal couplers.

    Returns ``(phases[2·n_mzi], d_out[N])`` with ``diag(d_out) · transfer(N, pairs, ½, phases) = u``
    for the Clements order (``clements_columns``); θ ∈ [0, π], φ ∈ [0, 2π). Nulls the anti-diagonals
    alternately from the right (T⁻¹ on columns) and the left (T on rows), then moves the diagonal
    through the left-hand cells to the output side.
    """
    u = np.array(u, dtype=complex)
    n = u.shape[0]
    right, left = [], []
    for i in range(n - 1):
        if i % 2 == 0:
            for j in range(i + 1):
                r, m = n - 1 - j, i - j
                x, y = u[r, m], u[r, m + 1]
                th, ph = 2 * np.arctan2(abs(x), abs(y)), np.angle(x) - np.angle(y)
                u[:, [m, m + 1]] = u[:, [m, m + 1]] @ _t2(th, ph).conj().T
                right.append((m, th, ph))
        else:
            for j in range(i + 1):
                m, col = n - 2 - i + j, j
                x, y = u[m, col], u[m + 1, col]
                th, ph = 2 * np.arctan2(abs(y), abs(x)), np.angle(y) - np.angle(x) + np.pi
                u[[m, m + 1], :] = _t2(th, ph) @ u[[m, m + 1], :]
                left.append((m, th, ph))
    d = np.diag(u).copy()
    pushed = []
    for m, th, ph in reversed(left):  # L_k^† · D = D' · T'
        th2, ph2, e1, e2 = _split_dt(_t2(th, ph).conj().T @ np.diag(d[[m, m + 1]]))
        d[m], d[m + 1] = e1, e2
        pushed.append((m, th2, ph2))
    phases = _place(n, right + pushed)
    phases[1::2] = np.mod(phases[1::2], TWO_PI)
    return phases, d


def _min_total_phase(p0: np.ndarray, b: np.ndarray, dirs: np.ndarray, sweeps: int = 30) -> np.ndarray:
    """Coordinate descent on Σ mod(p0 + b·x, 2π) along ``dirs`` (rows); returns x.

    Along one direction the sum is piecewise linear, so its minimum on a window sits at a wrap
    point of one term; every wrap point in |t| ≤ 2π is tried. Deterministic.
    """
    x = np.zeros(b.shape[1])

    def total(p):
        return np.mod(p, TWO_PI).sum(-1)

    best = total(p0)
    for _ in range(sweeps):
        improved = False
        for v in dirs:
            p, w = p0 + b @ x, b @ v
            nz = np.abs(w) > 1e-12
            pk, wk = p[nz], w[nz]
            span = TWO_PI * np.abs(wk)
            ks = [np.arange(np.ceil((pk[i] - span[i]) / TWO_PI), np.floor((pk[i] + span[i]) / TWO_PI) + 1)
                  for i in range(len(pk))]
            # land 1e-10 rad past each wrap so that term reads ≈ 0, not ≈ 2π
            t = np.concatenate([(TWO_PI * k + 1e-10 - pk[i]) / wk[i] for i, k in enumerate(ks)] + [np.zeros(1)])
            t = t[np.abs(t) <= TWO_PI + 1e-9]
            vals = total(p[None] + t[:, None] * w[None])
            k = int(np.argmin(vals))
            if vals[k] < best - 1e-9:
                best, x, improved = vals[k], x + t[k] * v, True
        if not improved:
            break
    return x


def _wrap(p: np.ndarray) -> np.ndarray:
    p = np.mod(p, TWO_PI)
    p[p > TWO_PI - 1e-13] = 0.0  # a phase of 2π − ε is the same heater state as 0
    return p


def compile_mesh(u: np.ndarray, cell: str = "dual_arm", min_phase: bool = True
                 ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Target ``u`` → ``(phases, d_in, d_out)`` with ``diag(d_out) · transfer(...) · diag(d_in) = u``.

    Clements order, ideal couplers; for ``dual_arm`` the edges are ``dual_arm_edges`` and their
    phases follow the cell phases. Every heater phase is in [0, 2π). Method: the θ/φ decomposition
    is re-gauged mode by mode. A per-mode phase q (affine in unknowns: input phases, one common
    phase σ per dual-arm cell, edge phases) is carried from column to column; a cell on (a, b)
    needs q_a − q_b equal to its input phase φ. For ``theta_phi`` the cell's φ absorbs q_a − q_b
    instead (unknowns: input phases only). For ``dual_arm`` the cell uses the branch
    θ₁ − θ₂ = π − θ (split heat π − θ ≤ π, from M(2π − θ) = e^{−iθ} Z M(θ) Z) and the constraints
    q_a − q_b = φ + π form one linear system, solved by least squares (exact: universality note at the top). With
    ``min_phase`` the free directions (null space) are searched for the least total phase.
    """
    u = np.asarray(u, dtype=complex)
    n = u.shape[0]
    cols = clements_columns(n)
    pairs = mzi_pairs(cols)
    nm = len(pairs)
    tp, d_out = decompose_theta_phi(u)
    theta, phi = tp[0::2], tp[1::2]
    edges = dual_arm_edges(cols) if cell == "dual_arm" else []
    ne = len(edges)
    nx = n + (nm if cell == "dual_arm" else 0) + ne
    q = [(np.eye(nx)[k], 0.0) for k in range(n)]          # q_k = coef·x + const
    rows, rhs = [], []
    p_coef, p_const = np.zeros((2 * nm + ne, nx)), np.zeros(2 * nm + ne)
    edge_at = {after: e for e, (after, _) in enumerate(edges)}
    for m, (a, b) in enumerate(pairs):
        (ca, ka), (cb, kb) = q[a], q[b]
        if cell == "theta_phi":
            # φ' = φ − (q_a − q_b); outputs carry q_b on both modes
            p_const[2 * m], p_const[2 * m + 1] = theta[m], phi[m] - (ka - kb)
            p_coef[2 * m + 1] = -(ca - cb)
            q[a] = q[b] = (cb, kb)
        else:
            sig = np.eye(nx)[n + m]
            rows.append(ca - cb)
            rhs.append(phi[m] + np.pi - (ka - kb))
            p_coef[2 * m], p_const[2 * m] = sig, np.pi - theta[m]     # θ₁ = σ + π − θ
            p_coef[2 * m + 1] = sig                                    # θ₂ = σ
            q[a] = (sig + cb, kb - theta[m] + np.pi)
            q[b] = (sig + cb, kb - theta[m])
        if m in edge_at:
            e = edge_at[m]
            col = np.eye(nx)[n + nm + e]
            p_coef[2 * nm + e] = col
            q[0] = (q[0][0] + col, q[0][1])
    if cell == "theta_phi":
        x0, dirs = np.zeros(nx), np.eye(nx)
    else:
        a_mat, r = np.array(rows), np.array(rhs)
        x0 = np.linalg.lstsq(a_mat, r, rcond=None)[0]
        if np.abs(np.mod(a_mat @ x0 - r + np.pi, TWO_PI) - np.pi).max() > 1e-9:
            raise RuntimeError("dual-arm phase system not solvable")
        _, sv, vt = np.linalg.svd(a_mat)
        dirs = vt[int((sv > 1e-9).sum()):]
    p0 = p_const + p_coef @ x0
    x = x0 + (_min_total_phase(p0, p_coef, dirs) if min_phase else 0)
    phases = _wrap(p_const + p_coef @ x)
    q_in = x[:n]
    q_f = np.array([c @ x + k for c, k in q])
    return phases, np.exp(1j * q_in), d_out * np.exp(-1j * q_f)


def decompose_dual_arm(u: np.ndarray, min_phase: bool = True) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """``(phases[2·n_mzi + n_edges], d_in, d_out)`` with
    ``diag(d_out) · transfer(N, pairs, ½, phases, "dual_arm", dual_arm_edges(cols)) · diag(d_in) = u``."""
    return compile_mesh(u, "dual_arm", min_phase)
