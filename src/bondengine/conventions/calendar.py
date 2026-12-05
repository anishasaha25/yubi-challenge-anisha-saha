"""Business-day calendars and business-day adjustment conventions.

Calendars are rule-based (weekends + fixed-date holidays) and can be extended
with explicit holiday lists supplied in the term sheet or a holiday file, so no
year-specific table is hard-coded into the engine.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, timedelta
from enum import Enum


class BusinessDayConvention(str, Enum):
    UNADJUSTED = "UNADJUSTED"
    FOLLOWING = "FOLLOWING"
    MODIFIED_FOLLOWING = "MODIFIED_FOLLOWING"
    PRECEDING = "PRECEDING"
    MODIFIED_PRECEDING = "MODIFIED_PRECEDING"


# Fixed-date national/settlement holidays observed every year by Indian money
# markets (RBI / FIMMDA, Mumbai). Lunar holidays (Diwali, Holi, Eid, ...) move
# every year and must be supplied as explicit dates.
_IN_FIXED: frozenset[tuple[int, int]] = frozenset(
    {
        (1, 26),  # Republic Day
        (5, 1),  # Maharashtra Day (Mumbai settlement holiday)
        (8, 15),  # Independence Day
        (10, 2),  # Gandhi Jayanti
        (12, 25),  # Christmas
    }
)


@dataclass(frozen=True)
class Calendar:
    """A business-day calendar.

    ``weekend`` holds ISO weekday numbers (Mon=1 .. Sun=7).
    ``fixed_holidays`` holds (month, day) pairs that recur every year.
    ``holidays`` holds explicit one-off dates.
    """

    name: str
    weekend: frozenset[int] = frozenset({6, 7})
    fixed_holidays: frozenset[tuple[int, int]] = frozenset()
    holidays: frozenset[date] = field(default_factory=frozenset)

    def is_business_day(self, d: date) -> bool:
        if d.isoweekday() in self.weekend:
            return False
        if (d.month, d.day) in self.fixed_holidays:
            return False
        return d not in self.holidays

    def with_holidays(self, extra: Iterable[date]) -> Calendar:
        extra = frozenset(extra)
        if not extra:
            return self
        return Calendar(self.name, self.weekend, self.fixed_holidays, self.holidays | extra)

    def adjust(self, d: date, convention: BusinessDayConvention) -> date:
        c = BusinessDayConvention(convention)
        if c is BusinessDayConvention.UNADJUSTED or self.is_business_day(d):
            return d
        if c in (BusinessDayConvention.FOLLOWING, BusinessDayConvention.MODIFIED_FOLLOWING):
            adj = self._roll(d, +1)
            if c is BusinessDayConvention.MODIFIED_FOLLOWING and adj.month != d.month:
                adj = self._roll(d, -1)
            return adj
        adj = self._roll(d, -1)
        if c is BusinessDayConvention.MODIFIED_PRECEDING and adj.month != d.month:
            adj = self._roll(d, +1)
        return adj

    def advance(self, d: date, business_days: int) -> date:
        """Move ``business_days`` good business days forward (or back if negative)."""
        step = 1 if business_days >= 0 else -1
        remaining = abs(business_days)
        cur = d
        while remaining > 0:
            cur += timedelta(days=step)
            if self.is_business_day(cur):
                remaining -= 1
        return cur

    def _roll(self, d: date, step: int) -> date:
        cur = d
        # A calendar with every weekday closed would loop forever; 31 bounds it.
        for _ in range(31):
            cur += timedelta(days=step)
            if self.is_business_day(cur):
                return cur
        raise ValueError(f"calendar {self.name!r} has no business day within 31 days of {d}")


NULL_CALENDAR = Calendar("NULL", weekend=frozenset())
WEEKENDS_ONLY = Calendar("WEEKENDS")
INDIA = Calendar("IN", fixed_holidays=_IN_FIXED)

_REGISTRY = {c.name: c for c in (NULL_CALENDAR, WEEKENDS_ONLY, INDIA)}


def get_calendar(name: str, extra_holidays: Iterable[date] = ()) -> Calendar:
    try:
        base = _REGISTRY[name.upper()]
    except KeyError:
        raise ValueError(f"unknown calendar {name!r}; known: {sorted(_REGISTRY)}") from None
    return base.with_holidays(extra_holidays)
