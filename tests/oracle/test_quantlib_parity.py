"""Independent-oracle parity: bondengine vs QuantLib 1.44 on random bonds.

QuantLib is a test-only dependency. Tolerances are float64-level (1e-9 on a
price of ~100), i.e. any disagreement in conventions, which shows up at 1e-4
or more, would fail loudly.
"""

from datetime import date, timedelta

import pytest
import QuantLib as ql
from hypothesis import assume, given
from hypothesis import strategies as st

from bondengine import pricing
from bondengine.bond import Bond
from bondengine.conventions.daycount import DayCount, year_fraction
from bondengine.schedule import generate_dates
from bondengine.termsheet import Stub, TermSheet
from tests.oracle.ql_adapter import DC, FREQ, qd, ql_bond, ql_rate
from tests.strategies import bond_settlement

pytestmark = pytest.mark.quantlib

coupon_bonds = bond_settlement(frequencies=(1, 2, 4, 12), calendars=("NULL",), yield_methods=("STREET",))
ql_yields = st.floats(-0.01, 0.25, allow_nan=False)


def _ex_before_accrual_start(b: Bond, s: date) -> bool:
    """Documented divergence: a stub shorter than the ex-coupon period, settled on
    its accrual start. QuantLib reports accrued 0 (FixedRateCoupon::accruedAmount
    returns 0 for d <= accrualStart) while dropping the coupon; we apply the
    ex-dividend rule consistently (accrued = -stub coupon). Pinned in
    tests/unit/test_bond_flows.py::test_ex_date_before_accrual_start."""
    cur = next(p for p in b.periods if p.accrual_start <= s < p.accrual_end)
    return cur.ex_date is not None and cur.ex_date <= s == cur.accrual_start


@given(coupon_bonds, ql_yields)
def test_clean_price_and_accrued(bs, y):
    ts, s = bs
    b = Bond(ts)
    assume(not _ex_before_accrual_start(b, s))
    qb, dc = ql_bond(ts)
    ql.Settings.instance().evaluationDate = qd(s)
    rate = ql_rate(ts, y, dc)
    q_clean = ql.BondFunctions.cleanPrice(qb, rate, qd(s))
    q_acc = ql.BondFunctions.accruedAmount(qb, qd(s))
    ours = pricing.analytics(b, s, repr(y))
    assert float(ours.accrued) == pytest.approx(q_acc, abs=1e-9)
    assert float(ours.clean) == pytest.approx(q_clean, abs=1e-9 * max(1.0, q_clean))


@given(coupon_bonds, ql_yields)
def test_duration_and_convexity(bs, y):
    ts, s = bs
    b = Bond(ts)
    qb, dc = ql_bond(ts)
    ql.Settings.instance().evaluationDate = qd(s)
    rate = ql_rate(ts, y, dc)
    a = pricing.analytics(b, s, repr(y))
    q_mod = ql.BondFunctions.duration(qb, rate, ql.Duration.Modified, qd(s))
    q_mac = (
        ql.BondFunctions.duration(qb, rate, ql.Duration.Macaulay, qd(s))
        if ts.yield_compounding.value == "PERIODIC"
        else None
    )
    q_conv = ql.BondFunctions.convexity(qb, rate, qd(s))
    assert float(a.modified_duration) == pytest.approx(q_mod, rel=1e-9, abs=1e-9)
    if q_mac is not None:
        assert float(a.macaulay_duration) == pytest.approx(q_mac, rel=1e-9, abs=1e-9)
    assert float(a.convexity) == pytest.approx(q_conv, rel=1e-8, abs=1e-8)


@given(coupon_bonds, st.floats(60.0, 160.0))
def test_yield_from_price(bs, clean):
    ts, s = bs
    b = Bond(ts)
    fs = b.flows(s)
    assume(not _ex_before_accrual_start(b, s))
    # >= 3 months to maturity: below that, a 60-160 price implies yields of
    # 1e3..1e80 %, where both solvers legitimately stop (ours raises YieldError).
    assume(all(t > 0 for t in fs.times) and max(fs.times) >= 0.25 and clean + float(fs.accrued) > 1)
    qb, dc = ql_bond(ts)
    ql.Settings.instance().evaluationDate = qd(s)
    comp = ql.Continuous if ts.yield_compounding.value == "CONTINUOUS" else ql.Compounded
    freq = ql.Annual if comp == ql.Continuous else FREQ[ts.compounding_frequency]
    try:
        q_y = ql.BondFunctions.bondYield(
            qb, ql.BondPrice(clean, ql.BondPrice.Clean), dc, comp, freq, qd(s), 1e-14, 500, 0.05
        )
    except RuntimeError:
        assume(False)  # QuantLib's solver failed to bracket; ours is checked elsewhere
    ours = float(pricing.yield_from_clean(b, s, repr(clean)))
    assert ours == pytest.approx(q_y, rel=1e-9, abs=1e-9)


@given(
    st.dates(date(1995, 1, 1), date(2035, 12, 31)),
    st.integers(40, 365 * 30),
    st.sampled_from([1, 2, 4, 12]),
    st.sampled_from([Stub.SHORT_FIRST, Stub.SHORT_LAST]),
    st.booleans(),
)
def test_schedule_generation_matches_quantlib_rules(issue, tenor, freq, stub, eom):
    mat = issue + timedelta(days=tenor)
    ts = TermSheet(
        id="Q",
        coupon_rate="0.05",
        frequency=freq,
        issue_date=issue,
        maturity_date=mat,
        day_count="ACT/ACT ICMA",
        calendar="NULL",
        stub=stub,
        end_of_month=eom,
    )
    rule = ql.DateGeneration.Backward if stub is Stub.SHORT_FIRST else ql.DateGeneration.Forward
    # QuantLib only honours EOM when the anchor date is month-end, as we do.
    sched = ql.Schedule(
        qd(issue), qd(mat), ql.Period(12 // freq, ql.Months), ql.NullCalendar(), ql.Unadjusted, ql.Unadjusted, rule, eom
    )
    ql_dates = [date(d.year(), d.month(), d.dayOfMonth()) for d in sched]
    ours, regular = generate_dates(ts)
    assert ours == ql_dates
    ql_regular = [sched.isRegular(i) for i in range(1, len(ql_dates))]
    assert regular == ql_regular


@given(
    st.sampled_from(list(DayCount)),
    st.dates(date(1990, 1, 1), date(2060, 1, 1)),
    st.integers(0, 15000),
)
def test_day_count_fractions(dc, d1, n):
    d2 = d1 + timedelta(days=n)
    ref = (d1, d2) if n > 0 else (None, None)
    q = DC[dc.value].yearFraction(qd(d1), qd(d2), *(qd(r) for r in ref)) if n > 0 else 0.0
    assert float(year_fraction(dc, d1, d2, *ref)) == pytest.approx(q, abs=1e-14)


@pytest.mark.parametrize(
    ("d1", "d2"),
    [
        (date(2023, 2, 28), date(2023, 3, 31)),  # last-of-Feb start, 31st end (rule-order edge)
        (date(2024, 2, 29), date(2025, 2, 28)),  # both last-of-Feb
        (date(2024, 2, 29), date(2024, 3, 31)),
        (date(2023, 1, 31), date(2023, 2, 28)),
    ],
)
def test_thirty_360_us_february_edges(d1, d2):
    """The SIA end-of-February rules agree with QuantLib on every edge case."""
    assert year_fraction(DayCount.THIRTY_360_US, d1, d2) * 360 == DC["30/360 US"].dayCount(qd(d1), qd(d2))
