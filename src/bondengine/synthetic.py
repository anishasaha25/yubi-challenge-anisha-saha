"""Seeded generator of random-but-valid term sheets for stress tests and benchmarks.

The generator deliberately covers the whole convention space (all day counts,
frequencies, stub types, EOM, ex-coupon, amortisation, step-ups) instead of
only well-behaved bullets, so benchmarks measure the realistic case.
"""

from __future__ import annotations

import random
from datetime import date, timedelta
from decimal import Decimal

from .conventions.calendar import BusinessDayConvention
from .conventions.daycount import DayCount
from .termsheet import Stub, TermSheet

_DAY_COUNTS = list(DayCount)
_STUBS = list(Stub)


def random_termsheet(rng: random.Random, idx: int, rich: bool = True) -> TermSheet:
    issue = date(2000, 1, 1) + timedelta(days=rng.randint(0, 9500))
    freq = rng.choice([0, 1, 2, 2, 2, 4, 12]) if rich else 2
    tenor_days = rng.randint(30, 365 * 40) if freq else rng.randint(30, 365 * 10)
    mat = issue + timedelta(days=tenor_days)
    coupon = Decimal(rng.randint(0, 1500)) / Decimal(10000) if freq else Decimal(0)
    kw: dict = {}
    if rich and freq and rng.random() < 0.15 and tenor_days > 365 * 3:
        step_date = issue + timedelta(days=tenor_days // 2)
        kw["coupon_steps"] = [{"start_date": step_date, "rate": coupon + Decimal("0.01")}]
    return TermSheet(
        id=f"SYN{idx:07d}",
        coupon_rate=coupon,
        frequency=freq,
        issue_date=issue,
        maturity_date=mat,
        day_count=rng.choice(_DAY_COUNTS) if rich else DayCount.THIRTY_360,
        business_day_convention=rng.choice(list(BusinessDayConvention)),
        calendar=rng.choice(["WEEKENDS", "IN", "NULL"]),
        end_of_month=rich and rng.random() < 0.2,
        stub=rng.choice(_STUBS) if rich else Stub.SHORT_FIRST,
        ex_coupon_days=rng.choice([0, 0, 0, 7, 15]) if (rich and freq) else 0,
        **kw,
    )


def random_book(n: int, seed: int = 42, rich: bool = True) -> list[TermSheet]:
    rng = random.Random(seed)
    return [random_termsheet(rng, i, rich) for i in range(n)]


def settlement_inside(ts: TermSheet, rng: random.Random) -> date:
    span = (ts.maturity_date - ts.issue_date).days
    return ts.issue_date + timedelta(days=rng.randint(0, span - 1))
