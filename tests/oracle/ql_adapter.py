"""Map a bondengine TermSheet onto an equivalent QuantLib FixedRateBond.

QuantLib is used only as an independent test oracle, never at runtime. The
schedule dates are handed to QuantLib explicitly (with regularity flags and the
tenor) so the oracle checks day counts, accruals, reference periods and the
yield/price algebra independently; schedule generation is checked separately
against ql.Schedule's own rule-based generator.
"""

from datetime import date

import QuantLib as ql

from bondengine.schedule import generate_dates
from bondengine.termsheet import TermSheet

DC = {
    "30/360": ql.Thirty360(ql.Thirty360.BondBasis),
    "30E/360": ql.Thirty360(ql.Thirty360.European),
    "30/360 US": ql.Thirty360(ql.Thirty360.USA),
    "ACT/360": ql.Actual360(),
    "ACT/365F": ql.Actual365Fixed(),
    "ACT/ACT ISDA": ql.ActualActual(ql.ActualActual.ISDA),
    "ACT/ACT ICMA": ql.ActualActual(ql.ActualActual.ISMA),
}
FREQ = {1: ql.Annual, 2: ql.Semiannual, 4: ql.Quarterly, 12: ql.Monthly}


def qd(d: date) -> ql.Date:
    return ql.Date(d.day, d.month, d.year)


def ql_bond(ts: TermSheet) -> tuple[ql.FixedRateBond, ql.DayCounter]:
    """Unadjusted/NullCalendar bond: the oracle runs on unadjusted dates."""
    dates, regular = generate_dates(ts)
    sched = ql.Schedule(
        [qd(d) for d in dates],
        ql.NullCalendar(),
        ql.Unadjusted,
        ql.Unadjusted,
        ql.Period(12 // ts.frequency, ql.Months),
        ql.DateGeneration.Backward,
        ts.end_of_month,
        regular,
    )
    dc = DC[ts.day_count.value]
    ex = ql.Period(ts.ex_coupon_days, ql.Days) if ts.ex_coupon_days else ql.Period()
    bond = ql.FixedRateBond(
        0,
        100.0,
        sched,
        [float(ts.coupon_rate)],
        dc,
        ql.Unadjusted,
        float(ts.redemption),
        qd(ts.issue_date),
        ql.NullCalendar(),
        ex,
        ql.NullCalendar(),
        ql.Unadjusted,
        False,
    )
    return bond, dc


def ql_rate(ts: TermSheet, y: float, dc: ql.DayCounter) -> ql.InterestRate:
    if ts.yield_compounding.value == "CONTINUOUS":
        return ql.InterestRate(y, dc, ql.Continuous, ql.Annual)
    return ql.InterestRate(y, dc, ql.Compounded, FREQ[ts.compounding_frequency])
