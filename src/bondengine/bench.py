"""Benchmarks: latency percentiles and throughput for each engine and stage.

Measured stages
---------------
1. compile      term sheet -> schedule -> cash-flow book (exact, parallel)
2. price        vectorised dirty/clean price for a whole book (hot path)
3. yield        vectorised safeguarded-Newton yield solve for a whole book
4. risk         price + duration + convexity + DV01 for a whole book
5. exact        single-bond reference engine (50-digit Decimal) latency
The kernel is also run on the compiled book tiled up to ``scale`` x, because
its cost depends only on the number of cash flows, not on which bonds they are.
"""

from __future__ import annotations

import json
import os
import platform
import random
import time
from datetime import date
from pathlib import Path

import numpy as np

from . import fast, pricing
from .bond import Bond
from .synthetic import random_book


def _pct(samples: list[float]) -> dict[str, float]:
    a = np.asarray(samples) * 1e6
    return {
        "p50_us": float(np.percentile(a, 50)),
        "p99_us": float(np.percentile(a, 99)),
        "max_us": float(a.max()),
    }


def _timeit(fn, repeat: int) -> list[float]:
    out = []
    for _ in range(repeat):
        t = time.perf_counter()
        fn()
        out.append(time.perf_counter() - t)
    return out


def run_bench(n: int = 20000, scale: int = 50, seed: int = 42, workers: int | None = None) -> dict:
    settlement = date(2026, 12, 7)
    sheets = [ts for ts in random_book(int(n * 1.8), seed=seed) if ts.issue_date <= settlement < ts.maturity_date][:n]
    n = len(sheets)

    t = time.perf_counter()
    book = fast.compile_book_parallel(sheets, settlement, workers=workers)
    compile_s = time.perf_counter() - t

    rng = np.random.default_rng(seed)
    y = rng.uniform(-0.005, 0.15, n)
    clean = fast.clean_prices(book, y)

    res: dict = {
        "environment": {
            "python": platform.python_version(),
            "numpy": np.__version__,
            "machine": platform.machine(),
            "system": platform.system(),
            "cpu_count": os.cpu_count(),
            "workers": workers or os.cpu_count(),
        },
        "dataset": {"bonds": n, "cash_flows": int(len(book.amounts)), "avg_flows_per_bond": len(book.amounts) / n},
        "compile": {"seconds": compile_s, "bonds_per_sec": n / compile_s},
    }

    big = fast.tile(book, scale)
    big_y = np.tile(y, scale)
    big_clean = np.tile(clean, scale)
    for label, bk, yy, cc in (("book", book, y, clean), (f"book_x{scale}", big, big_y, big_clean)):
        reps = 20 if bk is book else 5
        pt = _timeit(lambda bk=bk, yy=yy: fast.clean_prices(bk, yy), reps)
        yt = _timeit(lambda bk=bk, cc=cc: fast.solve_yields(bk, cc), max(3, reps // 4))
        rt = _timeit(lambda bk=bk, yy=yy: fast.risk(bk, yy), max(3, reps // 4))
        ys, ok = fast.solve_yields(bk, cc)
        res[label] = {
            "bonds": bk.size,
            "price": {"median_s": float(np.median(pt)), "bonds_per_sec": bk.size / float(np.median(pt))},
            "yield": {
                "median_s": float(np.median(yt)),
                "bonds_per_sec": bk.size / float(np.median(yt)),
                "converged_fraction": float(ok.mean()),
                "max_abs_yield_error": float(np.nanmax(np.abs(ys - yy))),
            },
            "risk": {"median_s": float(np.median(rt)), "bonds_per_sec": bk.size / float(np.median(rt))},
        }

    # Single-bond latency: vectorised engine on a 1-bond book vs exact engine.
    prng = random.Random(seed)
    picks = [prng.randrange(n) for _ in range(200)]
    bonds = {i: Bond(sheets[i]) for i in set(picks)}
    exact_price, exact_yield, fast_single = [], [], []
    singles = {i: fast.compile_book([bonds[i]], settlement) for i in set(picks)}
    for i in picks:
        yi = repr(float(y[i]))
        t = time.perf_counter()
        cp = pricing.clean_price(bonds[i], settlement, yi)
        exact_price.append(time.perf_counter() - t)
        t = time.perf_counter()
        pricing.yield_from_clean(bonds[i], settlement, cp)
        exact_yield.append(time.perf_counter() - t)
        t = time.perf_counter()
        fast.solve_yields(singles[i], np.array([float(cp)]))
        fast_single.append(time.perf_counter() - t)
    res["single_bond_latency"] = {
        "exact_price": _pct(exact_price),
        "exact_yield": _pct(exact_yield),
        "fast_yield_1_bond_book": _pct(fast_single),
    }
    per_bond_fast = res["book"]["yield"]["median_s"] / n
    res["speedup_vectorised_vs_exact_yield"] = float(np.median(exact_yield)) / per_bond_fast
    return res


def write(res: dict, out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    p = out_dir / "bench.json"
    p.write_text(json.dumps(res, indent=2))
    return p


def summarize(res: dict) -> str:
    big = next(k for k in res if k.startswith("book_x"))
    s = res["single_bond_latency"]
    lines = [
        f"Benchmark ({res['environment']['machine']}, {res['environment']['cpu_count']} CPUs, "
        f"Python {res['environment']['python']}, NumPy {res['environment']['numpy']})",
        f"  book: {res['dataset']['bonds']:,} bonds, {res['dataset']['cash_flows']:,} cash flows "
        f"(avg {res['dataset']['avg_flows_per_bond']:.1f}/bond)",
        f"  compile (exact schedules, parallel): {res['compile']['bonds_per_sec']:,.0f} bonds/s",
    ]
    for k in ("book", big):
        r = res[k]
        lines.append(
            f"  [{r['bonds']:,} bonds] price {r['price']['bonds_per_sec']:,.0f}/s | "
            f"yield {r['yield']['bonds_per_sec']:,.0f}/s (converged {r['yield']['converged_fraction']:.4%}, "
            f"max |err| {r['yield']['max_abs_yield_error']:.1e}) | risk {r['risk']['bonds_per_sec']:,.0f}/s"
        )
    lines.append(
        f"  single bond, exact 50-digit engine: price p50 {s['exact_price']['p50_us']:.0f}us "
        f"p99 {s['exact_price']['p99_us']:.0f}us | yield p50 {s['exact_yield']['p50_us']:.0f}us "
        f"p99 {s['exact_yield']['p99_us']:.0f}us"
    )
    lines.append(
        f"  single bond, vectorised engine: yield p50 {s['fast_yield_1_bond_book']['p50_us']:.0f}us "
        f"p99 {s['fast_yield_1_bond_book']['p99_us']:.0f}us"
    )
    lines.append(
        f"  amortised speed-up, vectorised vs exact yield solve: {res['speedup_vectorised_vs_exact_yield']:,.0f}x"
    )
    return "\n".join(lines)
