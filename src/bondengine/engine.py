"""Service layer: the use-case API shared by the CLI and the REST service.

Keeps I/O (argparse, HTTP) out of the numerical core and returns plain,
JSON-serialisable dicts whose numbers are strings, so 50-digit results
are not cut down to binary floats on the way out.
"""

from __future__ import annotations

import json
import os
import random
import time
from collections import Counter
from datetime import date
from decimal import Decimal
from pathlib import Path

import numpy as np

from . import fast, pricing
from .bond import Bond
from .curve import ZeroCurve, z_spread
from .synthetic import random_book, settlement_inside
from .termsheet import TermSheet


def schedule_table(ts: TermSheet) -> list[dict[str, str | bool | None]]:
    bond = Bond(ts)
    return [
        {
            "accrual_start": p.accrual_start.isoformat(),
            "accrual_end": p.accrual_end.isoformat(),
            "payment_date": p.payment_date.isoformat(),
            "ex_date": p.ex_date.isoformat() if p.ex_date else None,
            "notional": str(pricing.to_decimal(p.notional)),
            "rate": str(pricing.to_decimal(p.rate)),
            "accrual_fraction": str(pricing.to_decimal(p.accrual_fraction)),
            "coupon": str(pricing.to_decimal(p.coupon)),
            "principal": str(pricing.to_decimal(p.principal)),
            "regular": p.regular,
        }
        for p in bond.periods
    ]


def analyze(
    ts: TermSheet,
    settlement: date,
    *,
    clean_price: Decimal | str | None = None,
    yield_: Decimal | str | None = None,
    curve: ZeroCurve | None = None,
    digits: int | None = 12,
    include_flows: bool = False,
) -> dict:
    """Full analytics for one bond from exactly one of a clean price or a yield."""
    if (clean_price is None) == (yield_ is None):
        raise ValueError("provide exactly one of clean_price or yield")
    bond = Bond(ts)
    y = pricing.yield_from_clean(bond, settlement, clean_price) if clean_price is not None else Decimal(str(yield_))
    a = pricing.analytics(bond, settlement, y)
    out: dict = {"id": ts.id, **a.as_dict()}
    if ts.call_schedule:
        w = pricing.yield_to_worst(bond, settlement, a.clean)
        out["yield_to_worst"] = str(w.yield_)
        out["workout_date"] = w.workout_date.isoformat()
    if curve is not None:
        out["z_spread_bp"] = str(round(z_spread(bond, settlement, curve, float(a.clean)) * 1e4, 4))
    if digits is not None:
        out = {k: (str(round(Decimal(v), digits)) if k in _NUMERIC else v) for k, v in out.items()}
    if include_flows:
        nd = 12 if digits is None else digits
        out["cash_flows"] = [
            {
                "payment_date": cf.payment_date.isoformat(),
                "amount": str(round(cf.amount, nd)),
                "time": str(round(cf.time, nd)),
                "discount_factor": str(round(cf.discount_factor, nd)),
                "present_value": str(round(cf.present_value, nd)),
            }
            for cf in pricing.cash_flows(bond, settlement, y)
        ]
    return out


def price_yield_curve(ts: TermSheet, settlement: date, yields: list[float]) -> list[float]:
    """Clean price at each yield, computed in one vectorised call (one bond, tiled)."""
    book = fast.compile_book([Bond(ts)], settlement)
    return fast.clean_prices(fast.tile(book, len(yields)), np.asarray(yields, dtype=np.float64)).tolist()


def self_check(n: int = 100, seed: int | None = None) -> dict:
    """Live out-of-sample check on ``n`` random bonds across every convention.

    For each bond: exact price at a random yield, exact yield back from that
    price (round trip), and the vectorised engine on the same inputs.
    """
    seed = random.SystemRandom().randrange(1, 10**9) if seed is None else seed
    rng = random.Random(seed)
    t0 = time.perf_counter()
    rows = []
    for ts in random_book(n, seed=seed):
        bond = Bond(ts)
        s = settlement_inside(ts, rng)
        if not any(t > 0 for t in bond.flows(s).times):
            continue  # yield undefined (all flows at T=0); covered by unit tests
        y = Decimal(f"{rng.uniform(-0.01, 0.2):.6f}")
        clean = pricing.clean_price(bond, s, y)
        y_back = pricing.yield_from_clean(bond, s, clean)
        rows.append((ts, bond, s, y, clean, abs(y_back - y)))
    flowsets = [b.flows(s) for _, b, s, _, _, _ in rows]
    book = fast.compile_flowsets([ts.id for ts, *_ in rows], flowsets)
    ys = np.array([float(r[3]) for r in rows])
    exact_clean = np.array([float(r[4]) for r in rows])
    fast_clean = fast.clean_prices(book, ys)
    fast_y, ok = fast.solve_yields(book, exact_clean)
    diffs = np.abs(fast_clean - exact_clean)
    worst = int(np.argmax(diffs))
    w_ts = rows[worst][0]
    return {
        "seed": seed,
        "bonds_checked": len(rows),
        "max_exact_round_trip_yield_error": float(max(r[5] for r in rows)),
        "max_fast_vs_exact_price_diff": float(diffs.max()),
        "max_fast_yield_error": float(np.nanmax(np.abs(fast_y - ys))),
        "fast_yields_converged": int(ok.sum()),
        "worst_case": {
            "day_count": w_ts.day_count.value,
            "frequency": w_ts.frequency,
            "stub": w_ts.stub.value,
            "settlement": rows[worst][2].isoformat(),
            "maturity": w_ts.maturity_date.isoformat(),
        },
        "coverage": {
            "day_counts": dict(Counter(r[0].day_count.value for r in rows)),
            "frequencies": dict(Counter(str(r[0].frequency) for r in rows)),
            "stubs": dict(Counter(r[0].stub.value for r in rows)),
            "ex_coupon_now": sum(fs.ex_coupon for fs in flowsets),
            "negative_yields": int(np.sum(ys < 0)),
        },
        "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
    }


def sample_dir() -> Path:
    """Sample data: $BONDENGINE_DATA, else ./data/sample, else the repo copy."""
    env = os.environ.get("BONDENGINE_DATA")
    candidates = [Path(env)] if env else []
    candidates += [Path.cwd() / "data" / "sample", Path(__file__).resolve().parents[2] / "data" / "sample"]
    for c in candidates:
        if (c / "termsheets.json").exists():
            return c
    raise FileNotFoundError("sample data not found; set BONDENGINE_DATA")


def load_sample() -> dict:
    d = sample_dir()
    quotes = json.loads((d / "quotes.json").read_text())
    curves = {k: v for k, v in json.loads((d / "curves.json").read_text()).items() if isinstance(v, dict)}
    return {
        "settlement": quotes["settlement"],
        "termsheets": json.loads((d / "termsheets.json").read_text()),
        "quotes": quotes["quotes"],
        "curves": curves,
    }


_NUMERIC = frozenset(
    {
        "yield",
        "clean_price",
        "dirty_price",
        "accrued_interest",
        "macaulay_duration",
        "modified_duration",
        "convexity",
        "dv01",
        "price_yield_elasticity",
        "yield_to_worst",
    }
)


def _fr(x) -> str:
    """A Fraction as 'a/b' (or 'a' when whole)."""
    return str(x.numerator) if x.denominator == 1 else f"{x.numerator}/{x.denominator}"


def _s(x, nd: int = 10) -> str:
    return str(round(Decimal(x), nd))


def explain(
    ts: TermSheet,
    settlement: date,
    *,
    clean_price: Decimal | str | None = None,
    yield_: Decimal | str | None = None,
    curve: ZeroCurve | None = None,
) -> dict:
    """Every intermediate number behind one price, for the Mathematics view."""
    from fractions import Fraction

    from .conventions.daycount import day_count, year_fraction
    from .demand import fit_constant_elasticity, simulate_rfqs, yield_elasticity_of_demand
    from .termsheet import YieldMethod

    if (clean_price is None) == (yield_ is None):
        raise ValueError("provide exactly one of clean_price or yield")
    bond = Bond(ts)
    fs = bond.flows(settlement)
    cur = next(p for p in bond.periods if p.accrual_start <= settlement < p.accrual_end)
    dc = ts.day_count
    acc_frac = year_fraction(dc, cur.accrual_start, settlement, cur.ref_start, cur.ref_end)
    k = pricing._Kernel.of(fs)
    trace: list = []
    if clean_price is not None:
        target = pricing.CTX.add(pricing.to_decimal(str(clean_price)), k.accrued)
        guess = pricing.to_decimal(ts.coupon_rate) if ts.coupon_rate > 0 else Decimal("0.05")
        y = k.solve(target, guess, trace)
    else:
        y = pricing.to_decimal(str(yield_))
    a = pricing.analytics(bond, settlement, y)
    flows = pricing.cash_flows(bond, settlement, y)
    dy = Decimal("0.01")
    actual = pricing.dirty_price(bond, settlement, y + dy) / a.dirty - 1
    first = -a.modified_duration * dy
    second = first + a.convexity * dy * dy / 2

    prices, fairs, qty = simulate_rfqs(400, elasticity=60.0, fair_value=float(a.clean), seed=11)
    dm = fit_constant_elasticity(prices, fairs, qty)

    out = {
        "id": ts.id,
        "settlement": settlement.isoformat(),
        "day_count": dc.value,
        "frequency": ts.frequency,
        "m": fs.frequency,
        "yield_method": ts.yield_method.value,
        "compounding": ts.yield_compounding.value,
        "coupon_rate": str(ts.coupon_rate),
        "period": {
            "start": cur.accrual_start.isoformat(),
            "end": cur.accrual_end.isoformat(),
            "ref_start": cur.ref_start.isoformat(),
            "ref_end": cur.ref_end.isoformat(),
            "regular": cur.regular,
            "rate": _fr(cur.rate),
            "notional": _fr(cur.notional),
            "days_accrued": day_count(dc, cur.accrual_start, settlement),
            "days_in_period": day_count(dc, cur.accrual_start, cur.accrual_end),
            "ref_days_actual": (cur.ref_end - cur.ref_start).days,
            "accrued_fraction": _fr(acc_frac),
            "period_fraction": _fr(cur.accrual_fraction),
            "time_to_next": _fr(cur.accrual_fraction - acc_frac) if not fs.ex_coupon else _fr(fs.times[0]),
        },
        "ex_coupon": fs.ex_coupon,
        "accrued": _s(a.accrued),
        "tau": _s(k.tau) if ts.yield_method is YieldMethod.TREASURY else None,
        "flows": [
            {
                "date": f.payment_date.isoformat(),
                "amount": _s(f.amount, 6),
                "t": _s(f.time, 8),
                "df": _s(f.discount_factor, 10),
                "pv": _s(f.present_value, 8),
            }
            for f in flows
        ],
        "yield": _s(y, 12),
        "dirty": _s(a.dirty),
        "clean": _s(a.clean),
        "newton": [
            {"n": i, "y": _s(t["y"], 16), "price_error": f"{float(t['price_error']):.3e}", "step": t["step"]}
            for i, t in enumerate(trace)
        ],
        "risk": {
            "macaulay": _s(a.macaulay_duration, 8),
            "modified": _s(a.modified_duration, 8),
            "convexity": _s(a.convexity, 6),
            "dv01": _s(a.dv01, 8),
            "taylor_dy": "0.01",
            "taylor_actual": _s(actual * 100, 6),
            "taylor_first_order": _s(first * 100, 6),
            "taylor_second_order": _s(second * 100, 6),
        },
        "demand": {
            "simulated": True,
            "elasticity": round(dm.elasticity, 3),
            "ci95": [round(dm.ci95[0], 3), round(dm.ci95[1], 3)],
            "optimal_markup": round(dm.optimal_markup(), 6),
            "optimal_price": round(float(a.clean) * dm.optimal_markup(), 4),
            "yield_elasticity": round(
                yield_elasticity_of_demand(dm.elasticity, float(a.modified_duration), float(y)), 3
            ),
        },
    }
    if curve is not None:
        out["z_spread_bp"] = round(z_spread(bond, settlement, curve, float(a.clean)) * 1e4, 4)
    del Fraction
    return out
