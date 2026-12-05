"""Coupon schedule generation and cash-flow construction.

A term sheet is compiled once into an immutable list of :class:`Period` objects
holding exact (rational) amounts. Pricing never re-derives the schedule, so the
hot path only touches pre-computed numbers.

Conventions
-----------
* Accrual uses *unadjusted* dates; payments use dates adjusted by the
  business-day convention (standard for bullet bonds).
* Dates are generated from an anchor (``anchor +/- k * tenor``) rather than by
  repeated stepping, so a 31st never decays to the 28th after February.
* Irregular first/last periods carry a notional regular reference period, which
  ACT/ACT ICMA needs to price stubs.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from fractions import Fraction

from .conventions.calendar import Calendar
from .conventions.dates import add_months
from .conventions.daycount import year_fraction
from .termsheet import Stub, TermSheet


@dataclass(frozen=True, slots=True)
class Period:
    accrual_start: date
    accrual_end: date
    payment_date: date
    ref_start: date
    ref_end: date
    notional: Fraction  # outstanding during the period, per 100 of original face
    rate: Fraction
    accrual_fraction: Fraction
    coupon: Fraction  # notional * rate * accrual_fraction
    principal: Fraction  # principal paid at period end
    ex_date: date | None
    regular: bool


def generate_dates(ts: TermSheet) -> tuple[list[date], list[bool]]:
    """Unadjusted schedule dates and per-period regularity flags."""
    issue, mat, eom = ts.issue_date, ts.maturity_date, ts.end_of_month
    if ts.frequency == 0:
        return [issue, mat], [True]
    months = 12 // ts.frequency

    if ts.first_coupon_date is not None:
        first = ts.first_coupon_date
        back = [mat]
        k = 1
        while (d := add_months(mat, -months * k, eom)) > first:
            back.append(d)
            k += 1
        hit = d == first
        dates = [issue, first, *reversed(back)] if first != mat else [issue, mat]
        regular = [add_months(first, -months, eom) == issue]
        if first != mat:
            regular.append(hit)
            regular.extend([True] * (len(dates) - 3))
        return dates, regular

    if ts.stub in (Stub.SHORT_FIRST, Stub.LONG_FIRST):
        back = [mat]
        k = 1
        while (d := add_months(mat, -months * k, eom)) > issue:
            back.append(d)
            k += 1
        first_regular = d == issue
        dates = [issue, *reversed(back)]
        regular = [first_regular] + [True] * (len(dates) - 2)
        if ts.stub is Stub.LONG_FIRST and not first_regular and len(dates) > 2:
            del dates[1]
            del regular[1]
            regular[0] = False
        return dates, regular

    fwd = [issue]
    k = 1
    while (d := add_months(issue, months * k, eom)) < mat:
        fwd.append(d)
        k += 1
    last_regular = d == mat
    dates = [*fwd, mat]
    regular = [True] * (len(dates) - 2) + [last_regular]
    if ts.stub is Stub.LONG_LAST and not last_regular and len(dates) > 2:
        del dates[-2]
        del regular[-2]
        regular[-1] = False
    return dates, regular


def _reference_period(
    ts: TermSheet, i: int, n: int, start: date, end: date, regular: bool
) -> tuple[date, date]:
    if ts.frequency == 0 or regular:
        return start, end
    months = 12 // ts.frequency
    if i == 0:
        return add_months(end, -months, ts.end_of_month), end
    if i == n - 1:
        return start, add_months(start, months, ts.end_of_month)
    return start, end


def build_periods(ts: TermSheet, calendar: Calendar) -> tuple[Period, ...]:
    dates, regular = generate_dates(ts)
    n = len(dates) - 1

    amort = {a.date: Fraction(a.amount) for a in ts.amortization}
    ends = set(dates[1:])
    missing = sorted(d for d in amort if d not in ends)
    if missing:
        raise ValueError(f"amortization dates {missing} are not coupon dates of the schedule")
    for c in ts.call_schedule:
        if c.date not in ends:
            raise ValueError(f"call date {c.date} is not a coupon date of the schedule")

    steps = sorted((s.start_date, Fraction(s.rate)) for s in ts.coupon_steps)
    base_rate = Fraction(ts.coupon_rate)
    redemption = Fraction(ts.redemption) / 100

    periods: list[Period] = []
    outstanding = Fraction(100)
    for i in range(n):
        start, end = dates[i], dates[i + 1]
        ref_start, ref_end = _reference_period(ts, i, n, start, end, regular[i])
        rate = base_rate
        for step_date, step_rate in steps:
            if step_date <= start:
                rate = step_rate
        yf = year_fraction(ts.day_count, start, end, ref_start, ref_end)
        coupon = outstanding * rate * yf
        principal = outstanding * redemption if i == n - 1 else amort.get(end, Fraction(0))
        payment = calendar.adjust(end, ts.business_day_convention)
        ex_date = payment - timedelta(days=ts.ex_coupon_days) if ts.ex_coupon_days else None
        periods.append(
            Period(
                accrual_start=start,
                accrual_end=end,
                payment_date=payment,
                ref_start=ref_start,
                ref_end=ref_end,
                notional=outstanding,
                rate=rate,
                accrual_fraction=yf,
                coupon=coupon,
                principal=principal,
                ex_date=ex_date,
                regular=regular[i],
            )
        )
        if i < n - 1:
            outstanding -= amort.get(end, Fraction(0))
    return tuple(periods)
