"""Hypothesis strategies generating valid term sheets across the whole convention space."""

from datetime import date, timedelta
from decimal import Decimal

from hypothesis import strategies as st

from bondengine.conventions.calendar import BusinessDayConvention
from bondengine.conventions.daycount import DayCount
from bondengine.termsheet import Compounding, Stub, TermSheet, YieldMethod

ALL_DC = tuple(DayCount)


@st.composite
def termsheets(
    draw,
    day_counts=ALL_DC,
    frequencies=(0, 1, 2, 4, 12),
    stubs=tuple(Stub),
    max_years=40,
    calendars=("NULL", "WEEKENDS", "IN"),
    ex_coupon=True,
    compounding=True,
    yield_methods=tuple(YieldMethod),
):
    issue = draw(st.dates(date(1995, 1, 1), date(2035, 12, 31)))
    freq = draw(st.sampled_from(frequencies))
    tenor = draw(st.integers(20, 365 * (max_years if freq else min(max_years, 10))))
    coupon = Decimal(draw(st.integers(0, 2000))) / 10000 if freq else Decimal(0)
    comp = draw(st.sampled_from(list(Compounding))) if compounding else Compounding.PERIODIC
    method = draw(st.sampled_from(yield_methods)) if comp is Compounding.PERIODIC else YieldMethod.STREET
    return TermSheet(
        id="H",
        coupon_rate=coupon,
        frequency=freq,
        issue_date=issue,
        maturity_date=issue + timedelta(days=tenor),
        day_count=draw(st.sampled_from(day_counts)),
        business_day_convention=draw(st.sampled_from(list(BusinessDayConvention))),
        calendar=draw(st.sampled_from(calendars)),
        end_of_month=draw(st.booleans()),
        stub=draw(st.sampled_from(stubs)),
        ex_coupon_days=draw(st.sampled_from([0, 0, 7, 15])) if (ex_coupon and freq) else 0,
        yield_compounding=comp,
        yield_frequency=draw(st.sampled_from([None, None, 1, 2, 4, 12])),
        yield_method=method,
    )


@st.composite
def bond_settlement(draw, **kw):
    ts = draw(termsheets(**kw))
    span = (ts.maturity_date - ts.issue_date).days
    settlement = ts.issue_date + timedelta(days=draw(st.integers(0, span - 1)))
    return ts, settlement


yields = st.decimals(min_value=Decimal("-0.02"), max_value=Decimal("0.25"), places=6, allow_nan=False)
