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
    return Book(tuple(ids), amounts, times, owner, offsets, accrued, m)


def compile_book(bonds: Sequence[Bond], settlement: date) -> Book:
    return compile_flowsets([b.id for b in bonds], [b.flows(settlement) for b in bonds])


def _per_flow(book: Book, y: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Discount factors and the per-flow first/second derivative multipliers."""
    m_b = book.m
    cont_b = m_b == 0.0
    m_safe = np.where(cont_b, 1.0, m_b)
    base = 1.0 + y / m_safe
    if np.any((base <= 0.0) & ~cont_b):
        raise ValueError("yield at or below -m for a periodically compounded bond")
    # log-rate per bond: periodic -> m*log1p(y/m), continuous -> y
    k_b = np.where(cont_b, y, m_safe * np.log1p(np.where(cont_b, 0.0, y / m_safe)))
    inv_b = np.where(cont_b, 1.0, 1.0 / np.where(cont_b, 1.0, base))
    o = book.owner
    t = book.times
    df = np.exp(-k_b[o] * t)
    # d/dy df = -T * df * inv ; d2/dy2 df = T (T + 1/m) df inv^2 (periodic), T^2 df (continuous)
    inv = inv_b[o]
    d1 = -t * df * inv
    extra = np.where(cont_b, 0.0, 1.0 / m_safe)[o]
    d2 = t * (t + extra) * df * inv * inv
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
    lo = np.where(cont, -0.99, -book.m * (1.0 - 1e-9))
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
