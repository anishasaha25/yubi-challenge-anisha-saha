"""End-to-end run on the sample evaluation data (what ``make run`` executes).

Pipeline: validate term sheets -> price every quote on the exact engine ->
reprice the whole book on the vectorised engine and check parity ->
bootstrap curves and compute Z-spreads -> fit demand elasticity on RFQ data ->
write ``report.json``.
"""

from __future__ import annotations

import json
import time
from datetime import date
from decimal import Decimal
from pathlib import Path

import numpy as np

from . import demand, fast, pricing
from .bond import Bond
from .curve import ZeroCurve
from .engine import analyze
from .termsheet import load_termsheets


def load_curves(path: Path) -> dict[str, ZeroCurve]:
    raw = json.loads(path.read_text())
    return {
        ccy: ZeroCurve.bootstrap_par(c["tenors"], c["par_yields"], c["frequency"])
        for ccy, c in raw.items()
        if isinstance(c, dict)
    }


def run_demo(data_dir: Path, out_dir: Path, verbose: bool = True) -> dict:
    t0 = time.perf_counter()
    termsheets = {ts.id: ts for ts in load_termsheets(data_dir / "termsheets.json")}
    quotes = json.loads((data_dir / "quotes.json").read_text(), parse_float=Decimal)
    settlement = date.fromisoformat(quotes["settlement"])
    curves = load_curves(data_dir / "curves.json")

    results = []
    for q in quotes["quotes"]:
        ts = termsheets[q["id"]]
        results.append(
            analyze(
                ts,
                settlement,
                clean_price=q.get("clean_price"),
                yield_=q.get("yield"),
                curve=curves.get(ts.currency),
                digits=None,  # keep full 50-digit precision in the report
            )
        )

    # Vectorised engine on the same book: must agree with the exact engine.
    bonds = [Bond(termsheets[q["id"]]) for q in quotes["quotes"]]
    book = fast.compile_book(bonds, settlement)
    y = np.array([float(r["yield"]) for r in results])
    fast_risk = fast.risk(book, y)
    fast_clean = fast_risk["clean"]
    exact_clean = np.array([float(r["clean_price"]) for r in results])
    y_back, ok = fast.solve_yields(book, exact_clean)
    parity = {
        "max_abs_clean_price_diff": float(np.max(np.abs(fast_clean - exact_clean))),
        "max_abs_yield_diff": float(np.max(np.abs(y_back - y))),
        "max_abs_mod_duration_diff": float(
            np.max(np.abs(fast_risk["modified_duration"] - np.array([float(r["modified_duration"]) for r in results])))
        ),
        "all_yields_converged": bool(ok.all()),
    }

    # Demand elasticity on seeded synthetic RFQ fills for the 10y G-Sec.
    gsec = next(r for r in results if r["id"] == "IN-GSEC-7.18-2033")
    fair = float(gsec["clean_price"])
    prices, fairs, qty = demand.simulate_rfqs(400, elasticity=60.0, fair_value=fair, seed=11)
    model = demand.fit_constant_elasticity(prices, fairs, qty)
    mod_d = float(gsec["modified_duration"])
    ytm = float(gsec["yield"])
    demand_out = {
        "bond": gsec["id"],
        "true_elasticity_used_to_simulate": 60.0,
        "fit": model.as_dict(),
        "clearing_price_for_100cr": fair * model.clearing_rel_price(100.0),
        "revenue_optimal_price": fair * model.optimal_markup(),
        "yield_elasticity_of_demand": demand.yield_elasticity_of_demand(model.elasticity, mod_d, ytm),
    }

    curve_out = {
        ccy: {
            "nodes": len(c.times),
            "zero_rate_5y": float(c.zero_rate(5.0)),
            "zero_rate_10y": float(c.zero_rate(10.0)),
            "min_forward": float(np.min(c.forwards())),
        }
        for ccy, c in curves.items()
    }

    real_out = real_data_summary()

    report = {
        "settlement": settlement.isoformat(),
        "engine": {"decimal_precision_digits": pricing.PRECISION},
        "bonds": results,
        "fast_engine_parity": parity,
        "curves": curve_out,
        "demand_elasticity": demand_out,
        "real_data_validation": real_out,
        "elapsed_seconds": round(time.perf_counter() - t0, 3),
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "report.json").write_text(json.dumps(report, indent=2))
    if verbose:
        _print(report)
    return report


def real_data_summary() -> dict | None:
    """Validation against official US Treasury and RBI auction data (data/real/)."""
    from . import realdata

    try:
        t = realdata.validate_treasury()
        r = realdata.validate_rbi()
    except FileNotFoundError:
        return None
    return {
        "us_treasury": {k: v for k, v in t.items() if k != "rows"},
        "rbi_gsec": {k: v for k, v in r.items() if k != "rows"},
    }


def _print(report: dict) -> None:
    hdr = (
        f"{'bond':<26}{'clean':>11}{'accrued':>10}{'yield %':>9}{'YTW %':>8}"
        f"{'ModDur':>8}{'Convex':>9}{'DV01':>8}{'Z bp':>8}"
    )
    print(f"\nSettlement {report['settlement']}  (all prices per 100 outstanding)\n")
    print(hdr)
    print("-" * len(hdr))
    for r in report["bonds"]:
        ytw = f"{float(r['yield_to_worst']) * 100:8.3f}" if "yield_to_worst" in r else f"{'':>8}"
        z = f"{float(r['z_spread_bp']):8.1f}" if "z_spread_bp" in r else f"{'':>8}"
        ex = "*" if r["ex_coupon"] else " "
        print(
            f"{r['id']:<26}{float(r['clean_price']):11.4f}{float(r['accrued_interest']):9.4f}{ex}"
            f"{float(r['yield']) * 100:9.4f}{ytw}{float(r['modified_duration']):8.3f}"
            f"{float(r['convexity']):9.2f}{float(r['dv01']):8.4f}{z}"
        )
    print("  * trading ex-coupon (negative accrued)\n")
    p = report["fast_engine_parity"]
    print(
        "Vectorised vs exact engine: max |clean diff| = "
        f"{p['max_abs_clean_price_diff']:.2e}, max |yield diff| = {p['max_abs_yield_diff']:.2e}, "
        f"converged = {p['all_yields_converged']}"
    )
    d = report["demand_elasticity"]
    lo, hi = d["fit"]["ci95"]
    print(
        f"Demand elasticity ({d['bond']}): eps = {d['fit']['elasticity']:.1f} "
        f"[95% CI {lo:.1f}, {hi:.1f}] (true {d['true_elasticity_used_to_simulate']}); "
        f"revenue-optimal price {d['revenue_optimal_price']:.4f}; "
        f"yield-elasticity {d['yield_elasticity_of_demand']:.1f}"
    )
    rd = report.get("real_data_validation")
    if rd:
        t, r = rd["us_treasury"], rd["rbi_gsec"]
        print(
            f"Real data: US Treasury auctions {t['first_auction']}..{t['last_auction']}: "
            f"{t['exact_to_published_digit']}/{t['auctions']} official prices reproduced to the 6th decimal "
            f"(max diff {t['max_abs_difference']}); RBI G-Sec auctions: {r['price_within_published_precision']}/"
            f"{r['observations']} within published precision, {r['yield_matches_4dp']} yields exact to 4 decimals"
        )
    print(f"Report written to out/report.json in {report['elapsed_seconds']}s\n")
