"""Real market data: loaders, term-sheet builders and validation against official figures.

Data lives in data/real/ (rebuilt by scripts/fetch_real_data.py; provenance and
hashes are stored beside it). Nothing here touches the network.

Validations
-----------
US Treasury auctions (TreasuryDirect): price every fixed-rate Note and Bond at
its official high yield with the Treasury's own formula (31 CFR 356 App. B:
simple interest to the next coupon, ACT/ACT, semi-annual) and compare with the
officially published price. Treasury rounds the dirty price and the accrued
interest separately to 6 decimals; we apply the same rounding.

RBI G-Sec auctions: for each official cut-off / weighted-average price, solve
the yield (Indian convention: 30/360, semi-annual, street method) and compare
with the officially published yield (4 decimals), and price at the official
yield and compare with the published price (2 decimals).
"""

from __future__ import annotations

import csv
import json
import os
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from functools import lru_cache
from pathlib import Path

from . import pricing
from .bond import Bond
from .conventions.dates import add_months, is_end_of_month
from .curve import ZeroCurve
from .termsheet import Stub, TermSheet, YieldMethod

SIX = Decimal("0.000001")


def real_dir() -> Path:
    env = os.environ.get("BONDENGINE_REAL_DATA")
    candidates = [Path(env)] if env else []
    candidates += [Path.cwd() / "data" / "real", Path(__file__).resolve().parents[2] / "data" / "real"]
    for c in candidates:
        if (c / "us_treasury_auctions.json").exists():
            return c
    raise FileNotFoundError("real data not found; run scripts/fetch_real_data.py or set BONDENGINE_REAL_DATA")


@lru_cache(maxsize=1)
def load_treasury() -> dict:
    return json.loads((real_dir() / "us_treasury_auctions.json").read_text())


@lru_cache(maxsize=1)
def load_rbi() -> dict:
    return json.loads((real_dir() / "rbi_gsec_auctions.json").read_text())


# ----------------------------------------------------------------------------- US Treasury


def treasury_termsheet(rec: dict) -> TermSheet:
    mat = date.fromisoformat(rec["maturity_date"])
    stub = Stub.LONG_FIRST if rec["first_interest_payment"] == "Long" else Stub.SHORT_FIRST
    return TermSheet(
        id=rec["cusip"],
        description=(
            f"US Treasury {rec['security_term']} {rec['security_type'].lower()}, auctioned {rec['auction_date']}"
        ),
        currency="USD",
        coupon_rate=Decimal(rec["interest_rate_pct"]) / 100,
        frequency=2,
        issue_date=date.fromisoformat(rec["dated_date"]),
        maturity_date=mat,
        day_count="ACT/ACT ICMA",
        calendar="WEEKENDS",
        end_of_month=is_end_of_month(mat),
        stub=stub,
        settlement_days=1,
        yield_method=YieldMethod.TREASURY,
    )


def treasury_published_price(bond: Bond, settlement: date, y: Decimal) -> Decimal:
    """Price as the Treasury publishes it: round(dirty, 6) - round(accrued, 6)."""
    a = pricing.analytics(bond, settlement, y)
    return a.dirty.quantize(SIX, ROUND_HALF_UP) - a.accrued.quantize(SIX, ROUND_HALF_UP)


def validate_treasury(limit: int | None = None) -> dict:
    recs = load_treasury()["records"]
    rows = []
    for rec in recs[-limit:] if limit else recs:
        bond = Bond(treasury_termsheet(rec))
        settle = date.fromisoformat(rec["issue_date"])
        y = Decimal(rec["high_yield_pct"]) / 100
        ours = treasury_published_price(bond, settle, y)
        official = Decimal(rec["high_price"])
        raw_clean = pricing.clean_price(bond, settle, y)
        rows.append(
            {
                "cusip": rec["cusip"],
                "security": f"{rec['interest_rate_pct']}% {rec['security_term']} {rec['security_type']}",
                "auction_date": rec["auction_date"],
                "settlement": rec["issue_date"],
                "maturity": rec["maturity_date"],
                "reopening": rec["reopening"],
                "official_yield_pct": rec["high_yield_pct"],
                "official_price": str(official),
                "engine_price": str(ours),
                "engine_price_unrounded": str(round(raw_clean, 9)),
                "difference": str(ours - official),
                "exact": ours == official,
            }
        )
    exact = sum(r["exact"] for r in rows)
    worst = max(abs(Decimal(r["difference"])) for r in rows)
    return {
        "source": load_treasury()["source"],
        "retrieved_utc": load_treasury()["retrieved_utc"],
        "auctions": len(rows),
        "exact_to_published_digit": exact,
        "max_abs_difference": str(worst),
        "first_auction": rows[0]["auction_date"],
        "last_auction": rows[-1]["auction_date"],
        "rows": rows,
    }


# ----------------------------------------------------------------------------- RBI G-Secs


def _issue_date_for(sec: dict, settlement: date) -> date:
    """The official issue date when published; otherwise the last coupon date on or
    before settlement. Price depends only on the current and later periods, so for a
    settlement after the first coupon this gives the identical price."""
    if sec.get("issue_date") and date.fromisoformat(sec["issue_date"]) <= settlement:
        return date.fromisoformat(sec["issue_date"])
    mat = date.fromisoformat(sec["maturity_date"])
    k = 1
    while (d := add_months(mat, -6 * k)) > settlement:
        k += 1
    return d


def rbi_termsheet(sec: dict, settlement: date) -> TermSheet:
    green = "SGrB" in sec["name"]
    return TermSheet(
        id=sec["name"],
        description=(
            f"Government of India {'sovereign green bond' if green else 'dated security'} (real, RBI auction data)"
        ),
        currency="INR",
        coupon_rate=Decimal(sec["coupon_pct"]) / 100,
        frequency=2,
        issue_date=_issue_date_for(sec, settlement),
        maturity_date=date.fromisoformat(sec["maturity_date"]),
        day_count="30/360",
        calendar="IN",
        settlement_days=1,
    )


def validate_rbi() -> dict:
    data = load_rbi()
    secs = {s["maturity_date"]: s for s in data["securities"]}
    rows = []
    for o in data["observations"]:
        if o["price"] is None:
            continue
        settle = date.fromisoformat(o["settlement_date"])
        bond = Bond(rbi_termsheet(secs[o["maturity_date"]], settle))
        y_off = Decimal(o["yield_pct"]) / 100
        p_off = Decimal(o["price"])
        y_ours = pricing.yield_from_clean(bond, settle, p_off) * 100
        p_ours = pricing.clean_price(bond, settle, y_off)
        rows.append(
            {
                "security": o["security"],
                "kind": o["kind"],
                "auction_date": o["auction_date"],
                "settlement": o["settlement_date"],
                "maturity": o["maturity_date"],
                "official_price": o["price"],
                "official_yield_pct": o["yield_pct"],
                "engine_yield_pct": str(round(y_ours, 6)),
                "engine_price_at_official_yield": str(round(p_ours, 4)),
                "yield_difference_pct": str(round(y_ours - Decimal(o["yield_pct"]), 6)),
                "yield_matches_4dp": abs(y_ours - Decimal(o["yield_pct"])) <= Decimal("0.00005"),
                "price_within_published_precision": abs(p_ours - p_off) <= Decimal("0.005") + Decimal("1e-9"),
                "result_url": o["result_url"],
                "announcement_url": o["announcement_url"],
            }
        )
    return {
        "source": data["source"],
        "retrieved_utc": data["retrieved_utc"],
        "observations": len(rows),
        "yield_matches_4dp": sum(r["yield_matches_4dp"] for r in rows),
        "price_within_published_precision": sum(r["price_within_published_precision"] for r in rows),
        "rows": rows,
    }


# ----------------------------------------------------------------------------- real books and curves


def real_book() -> dict:
    """Real bonds with their official quotes, ready for the pricer: the RBI G-Secs at
    their most recent auction and the latest US Treasury auctions."""
    data = load_rbi()
    secs = {s["maturity_date"]: s for s in data["securities"]}
    latest: dict[str, dict] = {}
    for o in data["observations"]:
        if o["price"] is not None and o["kind"] == "cut-off":
            if o["maturity_date"] not in latest or o["auction_date"] > latest[o["maturity_date"]]["auction_date"]:
                latest[o["maturity_date"]] = o
    items = []
    for mat, o in sorted(latest.items()):
        settle = date.fromisoformat(o["settlement_date"])
        ts = rbi_termsheet(secs[mat], settle)
        items.append(
            {
                "termsheet": json.loads(ts.model_dump_json()),
                "settlement": o["settlement_date"],
                "clean_price": o["price"],
                "official_yield_pct": o["yield_pct"],
                "source": o["result_url"],
                "label": f"{o['security']} · RBI cut-off {o['auction_date']}",
            }
        )
    for rec in load_treasury()["records"][-8:]:
        ts = treasury_termsheet(rec)
        items.append(
            {
                "termsheet": json.loads(ts.model_dump_json()),
                "settlement": rec["issue_date"],
                "clean_price": rec["high_price"],
                "official_yield_pct": rec["high_yield_pct"],
                "source": "https://www.treasurydirect.gov/TA_WS/securities/search?format=json&cusip=" + rec["cusip"],
                "label": (
                    f"UST {rec['interest_rate_pct']}% {rec['maturity_date'][:4]} ({rec['cusip']})"
                    f" · auction {rec['auction_date']}"
                ),
            }
        )
    return {"items": items}


TENOR_YEARS = {
    "1 Mo": 1 / 12, "1.5 Month": 1.5 / 12, "2 Mo": 2 / 12, "3 Mo": 0.25, "4 Mo": 4 / 12, "6 Mo": 0.5,
    "1 Yr": 1, "2 Yr": 2, "3 Yr": 3, "5 Yr": 5, "7 Yr": 7, "10 Yr": 10, "20 Yr": 20, "30 Yr": 30,
}  # fmt: skip


def us_par_curve(on: str | None = None) -> dict:
    """Official US Treasury par yield curve for a date (latest by default), bootstrapped."""
    with open(real_dir() / "us_treasury_par_yield_curve.csv", newline="") as fh:
        rows = list(csv.DictReader(fh))
    row = (
        rows[0]
        if on is None
        else next(r for r in rows if datetime.strptime(r["Date"], "%m/%d/%Y").date().isoformat() == on)
    )
    pts = sorted((TENOR_YEARS[k], float(v) / 100) for k, v in row.items() if k in TENOR_YEARS and v)
    tenors = [t for t, _ in pts]
    pars = [p for _, p in pts]
    # Bill-tenor points below six months are money-market; keep the coupon-grid ones on the grid.
    curve = ZeroCurve.bootstrap_par(tenors, pars, frequency=2)
    return {
        "date": datetime.strptime(row["Date"], "%m/%d/%Y").date().isoformat(),
        "tenors": tenors,
        "par_yields": pars,
        "zero_rates": [float(curve.zero_rate(t)) for t in tenors],
        "curve": curve,
    }
