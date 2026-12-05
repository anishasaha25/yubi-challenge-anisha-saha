"""Term-sheet schema: the single validated input contract for every bond.

Validation is strict (unknown keys rejected, cross-field rules enforced) so a
malformed term sheet fails loudly at the boundary instead of producing a
plausible-looking wrong price deep inside the engine.
"""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from enum import Enum
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .conventions.calendar import BusinessDayConvention
from .conventions.daycount import DayCount


class Stub(str, Enum):
    SHORT_FIRST = "SHORT_FIRST"  # backward generation from maturity (market default)
    LONG_FIRST = "LONG_FIRST"
    SHORT_LAST = "SHORT_LAST"  # forward generation from issue
    LONG_LAST = "LONG_LAST"


class Compounding(str, Enum):
    PERIODIC = "PERIODIC"
    CONTINUOUS = "CONTINUOUS"


class YieldMethod(str, Enum):
    """How the fractional period up to the next coupon is discounted.

    STREET   (1 + y/m) ** (r/s)       compound; ICMA / SIFMA street convention, Indian G-Secs
    TREASURY 1 + (r/s) * y/m          simple interest; US Treasury auction formula,
                                      31 CFR Part 356 Appendix B
    The two agree when settlement falls on a coupon date (r/s = 1).
    """

    STREET = "STREET"
    TREASURY = "TREASURY"


Pct = Annotated[Decimal, Field(gt=0, le=1000)]


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class AmortizationStep(_Frozen):
    date: date
    amount: Pct  # principal repaid, % of original face


class CouponStep(_Frozen):
    start_date: date  # rate applies to periods whose accrual starts on/after this date
    rate: Annotated[Decimal, Field(ge=0, le=1)]


class CallStep(_Frozen):
    date: date
    price: Pct  # call price, % of outstanding notional


class TermSheet(_Frozen):
    id: Annotated[str, Field(min_length=1, max_length=64)]
    description: str = ""
    currency: Annotated[str, Field(min_length=3, max_length=3)] = "INR"
    coupon_rate: Annotated[Decimal, Field(ge=0, le=1)]  # annual, as a fraction (0.0718)
    frequency: Literal[0, 1, 2, 4, 12]  # 0 = zero-coupon
    issue_date: date
    maturity_date: date
    first_coupon_date: date | None = None
    day_count: DayCount
    business_day_convention: BusinessDayConvention = BusinessDayConvention.FOLLOWING
    calendar: str = "WEEKENDS"
    holidays: tuple[date, ...] = ()
    end_of_month: bool = False
    stub: Stub = Stub.SHORT_FIRST
    ex_coupon_days: Annotated[int, Field(ge=0, le=60)] = 0
    redemption: Pct = Decimal(100)  # % of outstanding repaid at maturity
    amortization: tuple[AmortizationStep, ...] = ()
    coupon_steps: tuple[CouponStep, ...] = ()
    call_schedule: tuple[CallStep, ...] = ()
    settlement_days: Annotated[int, Field(ge=0, le=10)] = 1
    yield_compounding: Compounding = Compounding.PERIODIC
    yield_frequency: Literal[1, 2, 4, 12] | None = None
    yield_method: YieldMethod = YieldMethod.STREET

    @model_validator(mode="after")
    def _check(self) -> TermSheet:
        if self.yield_method is YieldMethod.TREASURY and self.yield_compounding is not Compounding.PERIODIC:
            raise ValueError("the TREASURY yield method requires PERIODIC compounding")
        if self.maturity_date <= self.issue_date:
            raise ValueError("maturity_date must be after issue_date")
        if (self.maturity_date - self.issue_date).days > 365 * 101:
            raise ValueError("tenor above 100 years is not supported")
        if self.frequency == 0:
            if self.coupon_rate != 0 or self.coupon_steps:
                raise ValueError("a zero-coupon bond (frequency 0) must have coupon_rate 0")
            if self.amortization:
                raise ValueError("a zero-coupon bond cannot amortize")
            if self.first_coupon_date is not None:
                raise ValueError("a zero-coupon bond has no first_coupon_date")
        if self.first_coupon_date is not None and not (self.issue_date < self.first_coupon_date <= self.maturity_date):
            raise ValueError("first_coupon_date must lie in (issue_date, maturity_date]")

        _strictly_increasing([a.date for a in self.amortization], "amortization dates")
        for a in self.amortization:
            if not (self.issue_date < a.date < self.maturity_date):
                raise ValueError("amortization dates must lie strictly inside (issue, maturity)")
        if sum((a.amount for a in self.amortization), Decimal(0)) >= 100:
            raise ValueError("amortization must leave a positive notional to redeem at maturity")

        _strictly_increasing([s.start_date for s in self.coupon_steps], "coupon step dates")
        for s in self.coupon_steps:
            if not (self.issue_date <= s.start_date < self.maturity_date):
                raise ValueError("coupon step dates must lie in [issue, maturity)")

        _strictly_increasing([c.date for c in self.call_schedule], "call dates")
        for c in self.call_schedule:
            if not (self.issue_date < c.date < self.maturity_date):
                raise ValueError("call dates must lie strictly inside (issue, maturity)")
        return self

    @property
    def compounding_frequency(self) -> int:
        """Compounding frequency of the quoted yield (bond frequency by default)."""
        if self.yield_frequency is not None:
            return self.yield_frequency
        return self.frequency if self.frequency > 0 else 1

    @classmethod
    def from_json_file(cls, path: str | Path) -> TermSheet:
        with open(path, encoding="utf-8") as fh:
            # parse_float=Decimal keeps "0.0718" exact instead of a binary float.
            return cls.model_validate(json.load(fh, parse_float=Decimal))


def _strictly_increasing(values: list[date], what: str) -> None:
    for a, b in zip(values, values[1:], strict=False):
        if b <= a:
            raise ValueError(f"{what} must be strictly increasing")


def load_termsheets(path: str | Path) -> list[TermSheet]:
    """Load one term sheet, a JSON list of them, or every ``*.json`` in a directory."""
    p = Path(path)
    if p.is_dir():
        return [TermSheet.from_json_file(f) for f in sorted(p.glob("*.json"))]
    with open(p, encoding="utf-8") as fh:
        raw = json.load(fh, parse_float=Decimal)
    if isinstance(raw, list):
        return [TermSheet.model_validate(r) for r in raw]
    return [TermSheet.model_validate(raw)]
