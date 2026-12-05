"""Pure date arithmetic used by schedules and day counts.

All functions are total over valid ``datetime.date`` inputs and side-effect free.
"""

from __future__ import annotations

import calendar as _cal
from datetime import date


def is_leap(year: int) -> bool:
    return _cal.isleap(year)


def days_in_month(year: int, month: int) -> int:
    return _cal.monthrange(year, month)[1]


def is_end_of_month(d: date) -> bool:
    return d.day == days_in_month(d.year, d.month)


def end_of_month(d: date) -> date:
    return date(d.year, d.month, days_in_month(d.year, d.month))


def add_months(d: date, months: int, end_of_month_rule: bool = False) -> date:
    """Shift ``d`` by ``months`` calendar months.

    The day is clamped to the target month's length (31 Jan + 1M = 28/29 Feb).
    With ``end_of_month_rule`` an end-of-month input stays end-of-month
    (28 Feb + 1M = 31 Mar), which is the ISDA/ICMA schedule-roll convention.
    """
    total = d.year * 12 + (d.month - 1) + months
    year, month = divmod(total, 12)
    month += 1
    dim = days_in_month(year, month)
    if end_of_month_rule and is_end_of_month(d):
        return date(year, month, dim)
    return date(year, month, min(d.day, dim))


def add_years(d: date, years: int) -> date:
    return add_months(d, 12 * years)
