from datetime import date
from fractions import Fraction as F

import pytest

from bondengine.bond import Bond
from bondengine.schedule import generate_dates
from bondengine.termsheet import TermSheet


def ts(**kw):
    base = dict(
        id="S",
        coupon_rate="0.06",
        frequency=2,
        issue_date=date(2025, 2, 3),
        maturity_date=date(2030, 1, 31),
        day_count="ACT/ACT ICMA",
        calendar="NULL",
    )
    base.update(kw)
    return TermSheet.model_validate(base)


def test_backward_generation_short_first_with_eom():
    b = Bond(ts(end_of_month=True))
    first = b.periods[0]
    assert (first.accrual_start, first.accrual_end) == (date(2025, 2, 3), date(2025, 7, 31))
    assert not first.regular
    assert (first.ref_start, first.ref_end) == (date(2025, 1, 31), date(2025, 7, 31))
    # EOM roll keeps every coupon on the last day of the month
    assert all(p.accrual_end.day in (28, 29, 30, 31) for p in b.periods)
    assert b.periods[1].accrual_end == date(2026, 1, 31)
    # short stub: ICMA fraction strictly below a full period
    assert first.accrual_fraction < F(1, 2)
    assert all(p.accrual_fraction == F(1, 2) for p in b.periods[1:])


def test_anchor_based_dates_do_not_decay():
    # Monthly from the 31st without EOM: clamp in short months, but return to the 31st.
    dates, _ = generate_dates(ts(frequency=12, issue_date=date(2025, 1, 31), maturity_date=date(2025, 6, 30)))
    assert date(2025, 2, 28) in dates or date(2025, 1, 30) in dates
    dates, _ = generate_dates(
        ts(frequency=12, issue_date=date(2025, 1, 31), maturity_date=date(2025, 7, 31), stub="SHORT_LAST")
    )
    assert dates == [
        date(2025, 1, 31),
        date(2025, 2, 28),
        date(2025, 3, 31),
        date(2025, 4, 30),
        date(2025, 5, 31),
        date(2025, 6, 30),
        date(2025, 7, 31),
    ]


def test_long_first_merges_stub():
    short = Bond(ts())
    long_ = Bond(ts(stub="LONG_FIRST"))
    assert len(long_.periods) == len(short.periods) - 1
    assert long_.periods[0].accrual_end == short.periods[1].accrual_end
    assert F(1, 2) < long_.periods[0].accrual_fraction < F(1)


def test_forward_generation_short_and_long_last():
    s = Bond(ts(stub="SHORT_LAST", issue_date=date(2025, 1, 15), maturity_date=date(2027, 3, 1)))
    assert s.periods[-1].accrual_start == date(2027, 1, 15) and not s.periods[-1].regular
    assert (s.periods[-1].ref_start, s.periods[-1].ref_end) == (date(2027, 1, 15), date(2027, 7, 15))
    lg = Bond(ts(stub="LONG_LAST", issue_date=date(2025, 1, 15), maturity_date=date(2027, 3, 1)))
    assert lg.periods[-1].accrual_start == date(2026, 7, 15)
    assert len(lg.periods) == len(s.periods) - 1


def test_explicit_first_coupon_date():
    b = Bond(ts(issue_date=date(2025, 1, 10), maturity_date=date(2028, 6, 30), first_coupon_date=date(2025, 6, 30)))
    assert b.periods[0].accrual_end == date(2025, 6, 30)
    assert b.periods[1].accrual_end == date(2025, 12, 30)


def test_payment_dates_adjusted_accrual_unadjusted():
    b = Bond(ts(calendar="WEEKENDS", issue_date=date(2025, 5, 31), maturity_date=date(2027, 5, 31), day_count="30/360"))
    p = b.periods[0]  # 30 Nov 2025 is a Sunday
    assert p.accrual_end == date(2025, 11, 30)
    assert p.payment_date == date(2025, 12, 1)
    assert p.accrual_fraction == F(1, 2)


def test_zero_coupon_single_period():
    b = Bond(ts(frequency=0, coupon_rate="0", day_count="ACT/365F"))
    assert len(b.periods) == 1
    assert b.periods[0].coupon == 0 and b.periods[0].principal == 100


def test_amortisation_and_conservation_of_principal():
    b = Bond(
        ts(
            issue_date=date(2025, 1, 15),
            maturity_date=date(2029, 1, 15),
            amortization=[{"date": "2027-01-15", "amount": 30}, {"date": "2028-01-15", "amount": 30}],
            redemption=100,
        )
    )
    assert sum(p.principal for p in b.periods) == 100  # invariant: all principal repaid exactly once
    notionals = [p.notional for p in b.periods]
    assert notionals == sorted(notionals, reverse=True)
    assert b.periods[-1].notional == 40
    after = next(p for p in b.periods if p.accrual_start == date(2027, 1, 15))
    assert after.coupon == 70 * F(6, 100) * after.accrual_fraction


def test_coupon_step_up():
    b = Bond(
        ts(
            issue_date=date(2025, 1, 15),
            maturity_date=date(2028, 1, 15),
            coupon_steps=[{"start_date": "2026-07-15", "rate": "0.08"}],
        )
    )
    rates = {p.accrual_start: p.rate for p in b.periods}
    assert rates[date(2026, 1, 15)] == F(6, 100)
    assert rates[date(2026, 7, 15)] == F(8, 100)


@pytest.mark.parametrize(
    "kw",
    [
        {"amortization": [{"date": "2027-03-01", "amount": 10}]},  # not a coupon date
        {"call_schedule": [{"date": "2027-03-01", "price": 101}]},
    ],
)
def test_off_schedule_dates_rejected(kw):
    with pytest.raises(ValueError, match="not .*coupon date"):
        Bond(ts(issue_date=date(2025, 1, 15), maturity_date=date(2029, 1, 15), **kw))


def test_ex_dates():
    b = Bond(ts(ex_coupon_days=15, calendar="WEEKENDS"))
    for p in b.periods:
        assert (p.payment_date - p.ex_date).days == 15
