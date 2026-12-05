"""Day-count conventions, evaluated in exact rational arithmetic.

Every year fraction is returned as a :class:`fractions.Fraction`. Day-count
fractions are ratios of integers by definition, so keeping them rational
removes one whole class of floating-point drift from the reference engine:
the only inexact step left in pricing is the discounting power itself.

References: ISDA 2006 Definitions s4.16; ICMA Rule 251; SIA Standard
Securities Calculation Methods (30/360 US end-of-February rules).
"""

from __future__ import annotations

from datetime import date
from enum import Enum
from fractions import Fraction

from .dates import add_months, is_leap


class DayCount(str, Enum):
    THIRTY_360 = "30/360"  # ISDA 30/360 "Bond Basis" (used for Indian G-Secs)
    THIRTY_E_360 = "30E/360"  # Eurobond basis
    THIRTY_360_US = "30/360 US"  # SIA, with end-of-February adjustments
    ACT_360 = "ACT/360"
    ACT_365F = "ACT/365F"
    ACT_ACT_ISDA = "ACT/ACT ISDA"
    ACT_ACT_ICMA = "ACT/ACT ICMA"  # US Treasuries, most sovereigns


def _is_last_of_feb(d: date) -> bool:
    return d.month == 2 and d.day == (29 if is_leap(d.year) else 28)


def _thirty_360_days(d1: date, d2: date, dc: DayCount) -> int:
    dd1, dd2 = d1.day, d2.day
    if dc is DayCount.THIRTY_360:
        if dd1 == 31:
            dd1 = 30
        if dd2 == 31 and dd1 == 30:
            dd2 = 30
    elif dc is DayCount.THIRTY_E_360:
        dd1 = min(dd1, 30)
        dd2 = min(dd2, 30)
    else:  # SIA order of rules matters; this is the published order.
        if _is_last_of_feb(d1) and _is_last_of_feb(d2):
            dd2 = 30
        if _is_last_of_feb(d1):
            dd1 = 30
        if dd2 == 31 and dd1 >= 30:
            dd2 = 30
        if dd1 == 31:
            dd1 = 30
    return 360 * (d2.year - d1.year) + 30 * (d2.month - d1.month) + (dd2 - dd1)


def day_count(dc: DayCount, d1: date, d2: date) -> int:
    """Number of days between ``d1`` and ``d2`` under the convention's day rule."""
    dc = DayCount(dc)
    if dc in (DayCount.THIRTY_360, DayCount.THIRTY_E_360, DayCount.THIRTY_360_US):
        return _thirty_360_days(d1, d2, dc)
    return (d2 - d1).days


def _act_act_isda(d1: date, d2: date) -> Fraction:
    y1, y2 = d1.year, d2.year
    b1 = 366 if is_leap(y1) else 365
    b2 = 366 if is_leap(y2) else 365
    return (
        Fraction(y2 - y1 - 1)
        + Fraction((date(y1 + 1, 1, 1) - d1).days, b1)
        + Fraction((d2 - date(y2, 1, 1)).days, b2)
    )


def _act_act_icma(d1: date, d2: date, ref_start: date | None, ref_end: date | None) -> Fraction:
    """ICMA Actual/Actual: days / (frequency * days in the reference period).

    Irregular (long) periods are split into notional regular reference periods,
    which is the ICMA Rule 251 treatment of long first and long last coupons.
    """
    if d1 == d2:
        return Fraction(0)
    if d1 > d2:
        return -_act_act_icma(d2, d1, ref_start, ref_end)
    if ref_start is None or ref_end is None:
        ref_start, ref_end = d1, d2
    if ref_end <= ref_start:
        raise ValueError("ICMA reference period must have positive length")

    months = int(0.5 + 12 * (ref_end - ref_start).days / 365)
    if months == 0:  # sub-half-month reference period: treat as one year
        ref_start, ref_end, months = d1, add_months(d1, 12), 12
    period = Fraction(months, 12)
    ref_days = (ref_end - ref_start).days

    if d2 <= ref_end:
        if d1 >= ref_start:
            return period * Fraction((d2 - d1).days, ref_days)
        # Long first period: the part before ref_start uses the previous notional period.
        prev_ref = add_months(ref_start, -months)
        if d2 > ref_start:
            return _act_act_icma(d1, ref_start, prev_ref, ref_start) + _act_act_icma(
                ref_start, d2, ref_start, ref_end
            )
        return _act_act_icma(d1, d2, prev_ref, ref_start)

    # Long last period: roll forward whole notional periods past ref_end.
    if ref_start > d1:
        raise ValueError("ICMA: d1 precedes the reference period of a long final period")
    total = _act_act_icma(d1, ref_end, ref_start, ref_end)
    i = 0
    while True:
        new_start = add_months(ref_end, months * i)
        new_end = add_months(ref_end, months * (i + 1))
        if d2 < new_end:
            break
        total += period
        i += 1
    return total + _act_act_icma(new_start, d2, new_start, new_end)


def year_fraction(
    dc: DayCount,
    d1: date,
    d2: date,
    ref_start: date | None = None,
    ref_end: date | None = None,
) -> Fraction:
    """Exact year fraction between ``d1`` and ``d2``.

    ``ref_start``/``ref_end`` give the coupon reference period and matter only
    for ACT/ACT ICMA. The fraction is antisymmetric: yf(d2, d1) == -yf(d1, d2).
    """
    dc = DayCount(dc)
    if d1 == d2:
        return Fraction(0)
    if dc in (DayCount.THIRTY_360, DayCount.THIRTY_E_360, DayCount.THIRTY_360_US):
        if d1 > d2:
            return -year_fraction(dc, d2, d1, ref_start, ref_end)
        return Fraction(_thirty_360_days(d1, d2, dc), 360)
    if dc is DayCount.ACT_360:
        return Fraction((d2 - d1).days, 360)
    if dc is DayCount.ACT_365F:
        return Fraction((d2 - d1).days, 365)
    if dc is DayCount.ACT_ACT_ISDA:
        if d1 > d2:
            return -_act_act_isda(d2, d1)
        return _act_act_isda(d1, d2)
    return _act_act_icma(d1, d2, ref_start, ref_end)
