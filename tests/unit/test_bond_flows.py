from datetime import date
from decimal import Decimal
from fractions import Fraction as F

import pytest

from bondengine import pricing
from bondengine.bond import Bond, BondError
from bondengine.conventions.daycount import year_fraction
from bondengine.termsheet import TermSheet


def bond(**kw):
    base = dict(
        id="B",
        coupon_rate="0.05",
        frequency=4,
        issue_date=date(2015, 1, 31),
        maturity_date=date(2022, 12, 13),
        day_count="30/360",
        calendar="NULL",
    )
    base.update(kw)
    return Bond(TermSheet.model_validate(base))


def test_first_period_time_is_period_minus_accrued():
    """Regression for the AI-audit bug: 30/360 is not additive, so the time to
    the next coupon must be E - A, not yf(settlement, next_coupon)."""
    b = bond()
    s = date(2020, 5, 31)
    fs = b.flows(s)
    cur = next(p for p in b.periods if p.accrual_start <= s < p.accrual_end)
    accrued_fraction = year_fraction(b.ts.day_count, cur.accrual_start, s)
    assert accrued_fraction == F(78, 360)
    assert fs.times[0] == F(12, 360)  # 90 - 78, not 13 days
    assert fs.times[0] + accrued_fraction == cur.accrual_fraction


def test_settlement_bounds():
    b = bond()
    with pytest.raises(BondError, match="precedes issue"):
        b.flows(date(2015, 1, 30))
    with pytest.raises(BondError, match="matured"):
        b.flows(date(2022, 12, 13))
    fs = b.flows(date(2022, 12, 12))  # one day before maturity is still priceable
    assert len(fs.amounts) == 1


def test_settlement_on_coupon_date_excludes_that_coupon():
    b = bond()
    s = date(2020, 6, 13)
    fs = b.flows(s)
    assert fs.accrued == 0
    assert fs.accrual_end_dates[0] == date(2020, 9, 13)


def test_ex_coupon_window():
    b = bond(ex_coupon_days=7)
    # Coupon on 13 Jun 2020 -> ex-date 6 Jun.
    before = b.flows(date(2020, 6, 5))
    on = b.flows(date(2020, 6, 6))
    assert not before.ex_coupon and before.accrued > 0
    assert on.ex_coupon and on.accrued < 0
    assert on.accrued == -100 * F(5, 100) * F(7, 360)
    # The ex coupon is not paid to the buyer: the first flow drops by the coupon.
    assert before.amounts[0] - on.amounts[0] == F(125, 100)


def test_amortising_bond_prices_per_100_outstanding():
    b = Bond(
        TermSheet.model_validate(
            dict(
                id="A",
                coupon_rate="0.08",
                frequency=2,
                issue_date=date(2025, 1, 15),
                maturity_date=date(2029, 1, 15),
                day_count="ACT/ACT ICMA",
                calendar="NULL",
                amortization=[{"date": "2027-01-15", "amount": 25}],
            )
        )
    )
    s = date(2027, 1, 15)
    fs = b.flows(s)
    assert fs.outstanding == 75
    # at a coupon date, yield == coupon => price is par per 100 outstanding
    assert abs(pricing.clean_price(b, s, Decimal("0.08")) - 100) < Decimal("1e-40")


def test_yield_to_worst_picks_call():
    b = Bond(
        TermSheet.model_validate(
            dict(
                id="C",
                coupon_rate="0.09",
                frequency=1,
                issue_date=date(2022, 11, 30),
                maturity_date=date(2032, 11, 30),
                day_count="ACT/365F",
                calendar="NULL",
                call_schedule=[{"date": "2027-11-30", "price": 101}, {"date": "2030-11-30", "price": 100}],
            )
        )
    )
    s = date(2026, 12, 7)
    w = pricing.yield_to_worst(b, s, "105")  # premium bond: worst is an early call
    assert w.workout_date == date(2027, 11, 30)
    assert w.yield_ < w.yield_to_maturity
    w2 = pricing.yield_to_worst(b, s, "90")  # discount bond: worst is maturity
    assert w2.workout_date == date(2032, 11, 30)
    assert w2.yield_ == w2.yield_to_maturity


def test_yield_undefined_cases():
    b = bond()
    with pytest.raises(pricing.YieldError):
        pricing.yield_from_clean(b, date(2020, 5, 31), "-200")  # non-positive dirty price
    # 30/360 counts 30 Mar -> 31 Mar as zero days: the only flow is at T = 0,
    # so the price does not depend on the yield and no yield can be implied.
    z = bond(issue_date=date(2020, 3, 30), maturity_date=date(2020, 3, 31), frequency=0, coupon_rate="0")
    assert z.flows(date(2020, 3, 30)).times == (0,)
    with pytest.raises(pricing.YieldError, match="undefined"):
        pricing.yield_from_clean(z, date(2020, 3, 30), "100")


def test_yield_below_minus_m_rejected():
    with pytest.raises(pricing.YieldError):
        pricing.clean_price(bond(), date(2020, 5, 31), "-4.5")  # 1 + y/4 < 0


def test_ex_date_before_accrual_start():
    """A 1-day first stub with a 7-day ex period: the record date passes before
    accrual even starts. Buyer does not get the stub coupon and owes it back via
    negative accrued, so clean = dirty - accrued stays continuous."""
    b = bond(issue_date=date(2000, 1, 1), maturity_date=date(2004, 1, 2), frequency=1, ex_coupon_days=7)
    s = date(2000, 1, 1)
    fs = b.flows(s)
    stub = b.periods[0]
    assert stub.accrual_end == date(2000, 1, 2)
    assert fs.ex_coupon
    assert fs.accrued == -stub.coupon
    assert fs.amounts[0] == 0  # stub coupon goes to the seller
