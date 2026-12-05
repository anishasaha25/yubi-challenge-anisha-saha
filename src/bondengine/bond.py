"""Compiled bond: term sheet + schedule, and settlement-date cash-flow extraction.

``Bond.flows(settlement)`` is the single source of truth for *what* is paid and
*when*. The exact engine, the vectorised engine and the curve pricer all take
its output, so they cannot disagree about cash flows, only about arithmetic,
and the parity tests check that arithmetic.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from fractions import Fraction

from .conventions.calendar import get_calendar
from .conventions.daycount import year_fraction
from .schedule import Period, build_periods
from .termsheet import Compounding, TermSheet, YieldMethod


class BondError(ValueError):
    """Raised when a request is invalid for the bond (matured, before issue, ...)."""


@dataclass(frozen=True, slots=True)
class FlowSet:
    """Cash flows strictly after settlement, normalised per 100 of outstanding."""

    settlement: date
    amounts: tuple[Fraction, ...]  # per 100 outstanding notional
    times: tuple[Fraction, ...]  # cumulative year fractions (bond day count) from settlement
    accrual_end_dates: tuple[date, ...]
    payment_dates: tuple[date, ...]
    accrued: Fraction  # per 100 outstanding; negative when trading ex-coupon
    outstanding: Fraction  # per 100 original face
    ex_coupon: bool
    compounding: Compounding
    frequency: int  # yield compounding frequency (ignored for continuous)
    simple_first: bool = False  # TREASURY yield method: simple interest to the next coupon


class Bond:
    """An immutable, compiled bond. Construction validates the whole schedule."""

    __slots__ = ("calendar", "periods", "ts")

    def __init__(self, ts: TermSheet):
        self.ts = ts
        self.calendar = get_calendar(ts.calendar, ts.holidays)
        self.periods: tuple[Period, ...] = build_periods(ts, self.calendar)

    @property
    def id(self) -> str:
        return self.ts.id

    def settlement_date(self, trade_date: date) -> date:
        return self.calendar.advance(trade_date, self.ts.settlement_days)

    def _current_index(self, settlement: date) -> int:
        if settlement < self.ts.issue_date:
            raise BondError(f"{self.id}: settlement {settlement} precedes issue {self.ts.issue_date}")
        if settlement >= self.periods[-1].accrual_end:
            raise BondError(f"{self.id}: bond has matured on or before settlement {settlement}")
        for i, p in enumerate(self.periods):
            if p.accrual_start <= settlement < p.accrual_end:
                return i
        raise AssertionError("unreachable: periods tile [issue, maturity)")

    def flows(self, settlement: date, redeem_at: date | None = None, redeem_price: Fraction | None = None) -> FlowSet:
        """Future cash flows seen by a buyer settling on ``settlement``.

        ``redeem_at``/``redeem_price`` truncate the bond at a call date, repaying
        the outstanding notional at ``redeem_price`` % (used for yield-to-call).
        """
        ts = self.ts
        idx = self._current_index(settlement)
        cur = self.periods[idx]
        # Ex-coupon iff the record (ex) date is on/before settlement. This also
        # covers a stub shorter than the ex period, where the ex date precedes
        # the accrual start; the buyer then owes back the whole stub coupon.
        ex = cur.ex_date is not None and cur.ex_date <= settlement

        if ex:
            accrued = (
                -cur.notional
                * cur.rate
                * year_fraction(ts.day_count, settlement, cur.accrual_end, cur.ref_start, cur.ref_end)
            )
        elif settlement == cur.accrual_start:
            accrued = Fraction(0)
        else:
            accrued = (
                cur.notional
                * cur.rate
                * year_fraction(ts.day_count, cur.accrual_start, settlement, cur.ref_start, cur.ref_end)
            )

        amounts: list[Fraction] = []
        times: list[Fraction] = []
        ends: list[date] = []
        pays: list[date] = []
        t = Fraction(0)
        last = settlement
        for j in range(idx, len(self.periods)):
            p = self.periods[j]
            if j == idx:
                # SIA/ICMA "DSC = E - A": time to the next coupon is the period
                # fraction minus the accrued fraction. 30/360 fractions are not
                # additive (13Mar->31May = 78d, 31May->13Jun = 13d, period = 90d),
                # so yf(settlement, next) would be inconsistent with accrued interest.
                t += p.accrual_fraction - year_fraction(
                    ts.day_count, p.accrual_start, settlement, p.ref_start, p.ref_end
                )
            else:
                t += year_fraction(ts.day_count, last, p.accrual_end, p.ref_start, p.ref_end)
            last = p.accrual_end
            coupon = Fraction(0) if (j == idx and ex) else p.coupon
            if redeem_at is not None and p.accrual_end == redeem_at:
                outstanding_after = p.notional - (p.principal if j < len(self.periods) - 1 else 0)
                principal = p.principal + outstanding_after * redeem_price / 100
                amounts.append(coupon + principal)
                times.append(t)
                ends.append(p.accrual_end)
                pays.append(p.payment_date)
                break
            amounts.append(coupon + p.principal)
            times.append(t)
            ends.append(p.accrual_end)
            pays.append(p.payment_date)

        scale = 100 / cur.notional
        return FlowSet(
            settlement=settlement,
            amounts=tuple(a * scale for a in amounts),
            times=tuple(times),
            accrual_end_dates=tuple(ends),
            payment_dates=tuple(pays),
            accrued=accrued * scale,
            outstanding=cur.notional,
            ex_coupon=ex,
            compounding=ts.yield_compounding,
            frequency=ts.compounding_frequency,
            simple_first=ts.yield_method is YieldMethod.TREASURY,
        )

    def call_dates_after(self, settlement: date) -> list[tuple[date, Fraction]]:
        return [(c.date, Fraction(c.price)) for c in self.ts.call_schedule if c.date > settlement]
