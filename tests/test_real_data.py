"""Validation against official market data (data/real/, no network needed).

US Treasury: every fixed-rate Note/Bond auction since 2004-09-29 priced at its
official high yield must reproduce the officially published price.
RBI: every G-Sec auction price/yield pair must be reproduced within the
precision RBI publishes (price to 2 decimals, yield to 4).
"""

from datetime import date
from decimal import Decimal

import numpy as np
import pytest

from bondengine import fast, pricing, realdata
from bondengine.bond import Bond


@pytest.fixture(scope="module")
def treasury():
    return realdata.validate_treasury()


def test_treasury_auctions_reproduced_to_the_published_digit(treasury):
    assert treasury["auctions"] >= 1500
    # Exact to 6 decimals except exact half-unit ties in the accrued interest,
    # which the Treasury's own arithmetic rounds either way.
    assert treasury["exact_to_published_digit"] >= treasury["auctions"] - 2
    assert Decimal(treasury["max_abs_difference"]) <= Decimal("0.000001")


def test_treasury_reopenings_need_the_treasury_method():
    """With the street (compound) convention, mid-period reopenings miss; the
    Treasury method (simple interest to the next coupon) is what matches."""
    rec = next(r for r in realdata.load_treasury()["records"] if r["cusip"] == "912810UX4")
    ts = realdata.treasury_termsheet(rec)
    settle, y = date.fromisoformat(rec["issue_date"]), Decimal(rec["high_yield_pct"]) / 100
    street = Bond(ts.model_copy(update={"yield_method": "STREET"}))
    treasury = Bond(ts)
    official = Decimal(rec["high_price"])
    assert abs(pricing.clean_price(street, settle, y) - official) > Decimal("0.0001")  # 100x the published precision
    assert abs(realdata.treasury_published_price(treasury, settle, y) - official) <= Decimal("0.000001")


def test_treasury_method_vectorised_parity():
    recs = realdata.load_treasury()["records"][-300:]
    bonds = [Bond(realdata.treasury_termsheet(r)) for r in recs]
    flowsets = [b.flows(date.fromisoformat(r["issue_date"])) for b, r in zip(bonds, recs, strict=True)]
    book = fast.compile_flowsets([r["cusip"] for r in recs], flowsets)
    y = np.array([float(r["high_yield_pct"]) / 100 for r in recs])
    exact = np.array(
        [
            float(pricing.clean_price(b, date.fromisoformat(r["issue_date"]), Decimal(r["high_yield_pct"]) / 100))
            for b, r in zip(bonds, recs, strict=True)
        ]
    )
    np.testing.assert_allclose(fast.clean_prices(book, y), exact, atol=1e-9)
    y_back, ok = fast.solve_yields(book, exact)
    assert ok.all() and np.max(np.abs(y_back - y)) < 1e-11


def test_rbi_gsec_auctions_reproduced():
    r = realdata.validate_rbi()
    assert r["observations"] >= 18
    assert r["price_within_published_precision"] == r["observations"]
    assert r["yield_matches_4dp"] >= r["observations"] - 1
    for row in r["rows"]:
        assert row["result_url"].startswith("https://www.rbi.org.in/")


def test_us_par_curve_bootstraps_and_reprices_par():
    c = realdata.us_par_curve()
    curve = c["curve"]
    for t, par in zip(c["tenors"], c["par_yields"], strict=True):
        if t < 0.5:
            continue
        grid = np.arange(1, int(round(t * 2)) + 1) / 2
        assert abs(par / 2 * curve.df(grid).sum() + curve.df(t) - 1) < 1e-12


def test_real_book_items_price_at_their_official_quote():
    for it in realdata.real_book()["items"]:
        from bondengine.termsheet import TermSheet

        ts = TermSheet.model_validate(it["termsheet"])
        y = pricing.yield_from_clean(Bond(ts), date.fromisoformat(it["settlement"]), it["clean_price"]) * 100
        assert abs(y - Decimal(it["official_yield_pct"])) < Decimal("0.0006")
