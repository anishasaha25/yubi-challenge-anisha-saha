"""Vectorised float64 engine for high-throughput repricing.

Architecture: *compile once, reprice many.* Term sheets change rarely, market
quotes change constantly. ``compile_book`` turns N bonds into a flat
CSR-style layout (one contiguous array of cash flows, one of times, plus
segment offsets). Every market tick then costs a few fused NumPy passes over
``nnz`` elements with no Python-level loop over bonds:

    df_i   = exp(-m_b * T_i * log1p(y_b / m_b))      (or exp(-y_b T_i))
    P_b    = sum over i in segment b of CF_i * df_i   (np.add.reduceat)

A flat layout beats a padded (N x max_periods) matrix: a book that mixes
3-month bills and 40-year bonds would otherwise waste most of its memory on
padding.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

import numpy as np

from .bond import Bond, FlowSet
from .termsheet import Compounding


@dataclass(frozen=True)
class Book:
    ids: tuple[str, ...]
    amounts: np.ndarray  # float64[nnz], per 100 outstanding
    times: np.ndarray  # float64[nnz], years from settlement
    owner: np.ndarray  # int64[nnz], bond index of each flow
    offsets: np.ndarray  # int64[n], start of each bond's segment
    accrued: np.ndarray  # float64[n]
    m: np.ndarray  # float64[n], compounding frequency; 0 means continuous
    tau: np.ndarray | None = None  # float64[n], simple-interest period fraction (TREASURY method), else 0

    @property
    def size(self) -> int:
        return len(self.ids)


def compile_flowsets(ids: Sequence[str], flowsets: Sequence[FlowSet]) -> Book:
    counts = np.fromiter((len(f.amounts) for f in flowsets), dtype=np.int64, count=len(flowsets))
    if np.any(counts == 0):
        raise ValueError("every bond in a book needs at least one future cash flow")
    offsets = np.zeros(len(flowsets), dtype=np.int64)
    np.cumsum(counts[:-1], out=offsets[1:])
    amounts = np.fromiter((float(a) for f in flowsets for a in f.amounts), dtype=np.float64)
    times = np.fromiter((float(t) for f in flowsets for t in f.times), dtype=np.float64)
    owner = np.repeat(np.arange(len(flowsets), dtype=np.int64), counts)
    accrued = np.fromiter((float(f.accrued) for f in flowsets), dtype=np.float64)
    m = np.fromiter(
        (0.0 if f.compounding is Compounding.CONTINUOUS else float(f.frequency) for f in flowsets),
        dtype=np.float64,
    )
    tau = np.fromiter(
        (
            float(f.frequency * f.times[0]) if (f.simple_first and f.compounding is not Compounding.CONTINUOUS) else 0.0
            for f in flowsets
        ),
        dtype=np.float64,
    )
    return Book(tuple(ids), amounts, times, owner, offsets, accrued, m, tau)


def compile_book(bonds: Sequence[Bond], settlement: date) -> Book:
    return compile_flowsets([b.id for b in bonds], [b.flows(settlement) for b in bonds])


def _per_flow(book: Book, y: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Discount factors and the per-flow first/second derivative multipliers."""
    m_b = book.m
    cont_b = m_b == 0.0
    m_safe = np.where(cont_b, 1.0, m_b)
    tau_b = np.zeros_like(m_b) if book.tau is None else book.tau
    base = 1.0 + y / m_safe
    if np.any((base <= 0.0) & ~cont_b):
        raise ValueError("yield at or below -m for a periodically compounded bond")
    simple = 1.0 + tau_b * y / m_safe
    if np.any(simple <= 0.0):
        raise ValueError("yield makes the simple-interest factor non-positive")
    # log-rate per bond: periodic -> m*log1p(y/m), continuous -> y
    k_b = np.where(cont_b, y, m_safe * np.log1p(np.where(cont_b, 0.0, y / m_safe)))
    inv_b = np.where(cont_b, 1.0, 1.0 / np.where(cont_b, 1.0, base))
    a_b = tau_b / m_safe  # 0 except for TREASURY-method bonds
    g_b = 1.0 / simple
    ag_b = a_b * g_b
    o = book.owner
    e = book.times - a_b[o]  # t - tau/m
    df = g_b[o] * np.exp(-k_b[o] * e)
    # product rule on g(y) * (1+y/m)^-(m t - tau):
    #   d1 = df (-e inv - a g),  d2 = df (2 a^2 g^2 + 2 a g e inv + e (e + 1/m) inv^2)
    # (continuous: inv = 1, 1/m term = 0, a = 0  ->  d1 = -t df, d2 = t^2 df)
    inv = inv_b[o]
    ag = ag_b[o]
    d1 = -df * (e * inv + ag)
    extra = np.where(cont_b, 0.0, 1.0 / m_safe)[o]
    d2 = df * (2.0 * ag * ag + 2.0 * ag * e * inv + e * (e + extra) * inv * inv)
    return df, d1, d2


def dirty_prices(book: Book, y: np.ndarray) -> np.ndarray:
    y = np.asarray(y, dtype=np.float64)
    df, _, _ = _per_flow(book, y)
    return np.add.reduceat(book.amounts * df, book.offsets)


def clean_prices(book: Book, y: np.ndarray) -> np.ndarray:
    return dirty_prices(book, y) - book.accrued


def risk(book: Book, y: np.ndarray) -> dict[str, np.ndarray]:
    y = np.asarray(y, dtype=np.float64)
    df, d1, d2 = _per_flow(book, y)
    cf = book.amounts
    pv = np.add.reduceat(cf * df, book.offsets)
    dp = np.add.reduceat(cf * d1, book.offsets)
    d2p = np.add.reduceat(cf * d2, book.offsets)
    tw = np.add.reduceat(cf * df * book.times, book.offsets)
    mod = -dp / pv
    return {
        "dirty": pv,
        "clean": pv - book.accrued,
        "macaulay_duration": tw / pv,
        "modified_duration": mod,
        "convexity": d2p / pv,
        "dv01": -dp * 1e-4,
        "price_yield_elasticity": -mod * y,
    }


def solve_yields(
    book: Book,
    clean: np.ndarray,
    guess: np.ndarray | None = None,
    tol: float = 1e-14,
    max_iter: int = 100,
) -> tuple[np.ndarray, np.ndarray]:
    """Vectorised safeguarded Newton. Returns (yields, converged_mask).

    Every bond keeps its own bisection bracket [lo, hi]; a Newton step that
    would leave the bracket (or is not finite) is replaced by bisection, so
    convergence is guaranteed for any positive price, while the typical bond
    converges quadratically in 4-6 iterations. Converged bonds are frozen.
    """
    clean = np.asarray(clean, dtype=np.float64)
    target = clean + book.accrued
    n = book.size
    cont = book.m == 0.0
    tau = np.zeros(n) if book.tau is None else book.tau
    lo = np.where(cont, -0.99, -book.m * (1.0 - 1e-9) / np.maximum(1.0, tau))
    hi = np.full(n, 5.0)
    y = np.full(n, 0.05) if guess is None else np.clip(np.asarray(guess, dtype=np.float64), lo, hi)
    done = ~(target > 0.0)  # non-positive / NaN prices are reported as not converged
    ok = np.zeros(n, dtype=bool)
    y = np.where(done, np.nan, y)
    for _ in range(max_iter):
        active = ~done
        if not active.any():
            break
        df, d1, _ = _per_flow(book, np.where(active, y, 0.0))
        pv = np.add.reduceat(book.amounts * df, book.offsets)
        dp = np.add.reduceat(book.amounts * d1, book.offsets)
        f = pv - target
        lo = np.where(active & (f > 0), y, lo)
        hi = np.where(active & (f <= 0), y, hi)
        with np.errstate(divide="ignore", invalid="ignore"):
            step = f / dp
            newton = y - step
        # Converged when the price residual, the Newton step or the bracket is
        # at float64 resolution; asking for more would chase rounding noise.
        conv = active & ((np.abs(f) <= tol * target) | (np.abs(step) <= tol) | (hi - lo <= tol))
        ok |= conv
        done |= conv
        bad = ~np.isfinite(newton) | (newton <= lo) | (newton >= hi)
        y = np.where(done, y, np.where(bad, 0.5 * (lo + hi), newton))
    return np.where(ok, y, np.nan), ok


# ---------------------------------------------------------------------------
# Parallel compilation. Building schedules is exact-rational and CPU bound
# (~10 us per coupon period), so it is spread over processes. Workers return
# plain arrays: cheap to pickle, no Fraction objects cross the process boundary.
# ---------------------------------------------------------------------------


def _compile_chunk(
    args: tuple[list[dict], date],
) -> tuple:
    from .termsheet import TermSheet

    raw, settlement = args
    bonds = [Bond(TermSheet.model_validate(r)) for r in raw]
    book = compile_book(bonds, settlement)
    counts = np.diff(np.append(book.offsets, len(book.amounts)))
    return list(book.ids), book.amounts, book.times, counts, book.accrued, book.m, book.tau


def compile_book_parallel(
    termsheets: Sequence, settlement: date, workers: int | None = None, chunk: int = 2000
) -> Book:
    """Compile term sheets into a Book using a process pool (order preserved)."""
    import os
    from concurrent.futures import ProcessPoolExecutor

    workers = workers or max(1, (os.cpu_count() or 1))
    raw = [ts.model_dump(mode="json") for ts in termsheets]
    jobs = [(raw[i : i + chunk], settlement) for i in range(0, len(raw), chunk)]
    if workers == 1 or len(jobs) == 1:
        parts = [_compile_chunk(j) for j in jobs]
    else:
        with ProcessPoolExecutor(max_workers=workers) as ex:
            parts = list(ex.map(_compile_chunk, jobs))
    ids = tuple(i for p in parts for i in p[0])
    amounts = np.concatenate([p[1] for p in parts])
    times = np.concatenate([p[2] for p in parts])
    counts = np.concatenate([p[3] for p in parts])
    offsets = np.zeros(len(counts), dtype=np.int64)
    np.cumsum(counts[:-1], out=offsets[1:])
    owner = np.repeat(np.arange(len(counts), dtype=np.int64), counts)
    accrued = np.concatenate([p[4] for p in parts])
    m = np.concatenate([p[5] for p in parts])
    tau = np.concatenate([p[6] for p in parts])
    return Book(ids, amounts, times, owner, offsets, accrued, m, tau)


def tile(book: Book, k: int) -> Book:
    """Replicate a book k times (kernel-throughput benchmarking at scale)."""
    counts = np.diff(np.append(book.offsets, len(book.amounts)))
    counts_k = np.tile(counts, k)
    offsets = np.zeros(len(counts_k), dtype=np.int64)
    np.cumsum(counts_k[:-1], out=offsets[1:])
    return Book(
        ids=tuple(f"{i}#{r}" for r in range(k) for i in book.ids),
        amounts=np.tile(book.amounts, k),
        times=np.tile(book.times, k),
        owner=np.repeat(np.arange(len(counts_k), dtype=np.int64), counts_k),
        offsets=offsets,
        accrued=np.tile(book.accrued, k),
        m=np.tile(book.m, k),
        tau=None if book.tau is None else np.tile(book.tau, k),
    )
