"""Core financial invariants of the exact engine, checked on random bonds
covering every day count, frequency, stub, EOM, ex-coupon and compounding mode."""

from datetime import date
from decimal import Decimal
from fractions import Fraction

from hypothesis import assume, given
from hypothesis import strategies as st

from bondengine import pricing
from bondengine.bond import Bond
from bondengine.conventions.daycount import DayCount
from bondengine.termsheet import Compounding
from tests.strategies import bond_settlement, yields

D = Decimal


@given(bond_settlement(), yields)
def test_price_yield_round_trip(bs, y):
    """yield(price(y)) == y to ~1e-25: the solver inverts the pricer exactly."""
    ts, s = bs
    b = Bond(ts)
    assume(any(t > 0 for t in b.flows(s).times))
    clean = pricing.clean_price(b, s, y)
    y_back = pricing.yield_from_clean(b, s, clean)
    assert abs(y_back - y) < D("1e-25")


@given(bond_settlement(), yields)
def test_dirty_equals_clean_plus_accrued(bs, y):
    ts, s = bs
    b = Bond(ts)
    a = pricing.analytics(b, s, y)
    # identity up to one rounding in the 50th significant digit
    assert abs(a.dirty - (a.clean + a.accrued)) <= D("1e-45") * max(D(1), abs(a.dirty))


@given(bond_settlement(), yields, st.decimals(D("0.0001"), D("0.05"), places=4))
def test_price_strictly_decreasing_and_convex_in_yield(bs, y, h):
    ts, s = bs
    b = Bond(ts)
    assume(any(t > 0 for t in b.flows(s).times))
    lo, mid, hi = (pricing.dirty_price(b, s, y - h), pricing.dirty_price(b, s, y), pricing.dirty_price(b, s, y + h))
    assert lo > mid > hi
    assert lo + hi - 2 * mid > 0  # strict convexity


@given(bond_settlement(), yields)
def test_duration_and_convexity_match_finite_differences(bs, y):
    ts, s = bs
    b = Bond(ts)
    assume(any(t > 0 for t in b.flows(s).times))
    a = pricing.analytics(b, s, y)
    h = D("1e-12")
    up, dn = pricing.dirty_price(b, s, y + h), pricing.dirty_price(b, s, y - h)
    fd_mod = -(up - dn) / (2 * h) / a.dirty
    assert abs(fd_mod - a.modified_duration) <= D("1e-15") * max(D(1), a.modified_duration)
    h2 = D("1e-8")
    up2, dn2 = pricing.dirty_price(b, s, y + h2), pricing.dirty_price(b, s, y - h2)
    fd_conv = (up2 + dn2 - 2 * a.dirty) / (h2 * h2) / a.dirty
    assert abs(fd_conv - a.convexity) <= D("1e-6") * max(D(1), a.convexity)


@given(bond_settlement(compounding=False, yield_methods=("STREET",)), yields)
def test_macaulay_modified_relation(bs, y):
    ts, s = bs
    b = Bond(ts)
    a = pricing.analytics(b, s, y)
    m = D(ts.compounding_frequency)
    assert abs(a.macaulay_duration - a.modified_duration * (1 + y / m)) < D("1e-40")


@given(bond_settlement(), yields, st.decimals(D("-0.01"), D("0.01"), places=5))
def test_second_order_taylor_error_is_third_order(bs, y, dy):
    ts, s = bs
    b = Bond(ts)
    a = pricing.analytics(b, s, y)
    actual = pricing.dirty_price(b, s, y + dy) / a.dirty - 1
    approx = -a.modified_duration * dy + a.convexity * dy * dy / 2
    T = max(b.flows(s).times)
    bound = D(float(T) ** 3 + 1) * abs(dy) ** 3 * 3
    assert abs(actual - approx) <= bound + D("1e-30")


@given(
    st.dates(date(1995, 1, 1), date(2035, 12, 31)),
    st.sampled_from([1, 2, 4, 12]),
    st.integers(1, 60),
    st.integers(0, 2000),
    st.booleans(),
)
def test_par_bond_prices_at_par_on_coupon_dates(start, freq, n_periods, cpn_bp, eom):
    """At a coupon date with y == coupon (same compounding), price == 100 exactly
    for every regular ICMA period - the defining property of the yield."""
    from bondengine.conventions.dates import add_months
    from bondengine.termsheet import TermSheet

    months = 12 // freq
    mat = add_months(start, months * n_periods, eom)
    ts = TermSheet(
        id="P",
        coupon_rate=D(cpn_bp) / 10000,
        frequency=freq,
        issue_date=start,
        maturity_date=mat,
        day_count=DayCount.ACT_ACT_ICMA,
        calendar="NULL",
        end_of_month=eom,
    )
    b = Bond(ts)
    assume(all(p.regular for p in b.periods))
    for p in b.periods[:: max(1, len(b.periods) // 4)]:
        clean = pricing.clean_price(b, p.accrual_start, ts.coupon_rate)
        assert abs(clean - 100) < D("1e-40")


@given(bond_settlement(ex_coupon=False), yields)
def test_accrued_bounded_by_current_coupon(bs, y):
    ts, s = bs
    b = Bond(ts)
    fs = b.flows(s)
    cur = next(p for p in b.periods if p.accrual_start <= s < p.accrual_end)
    assert 0 <= fs.accrued * fs.outstanding / 100 <= cur.coupon


@given(bond_settlement())
def test_cash_flow_principal_is_conserved(bs):
    ts, _ = bs
    b = Bond(ts)
    assert sum(p.principal for p in b.periods) == Fraction(ts.redemption)
    assert all(p.coupon >= 0 for p in b.periods)


@given(bond_settlement(), yields)
def test_bounds_on_price(bs, y):
    """0 < dirty, and for non-negative periodic yields dirty <= sum of cash flows."""
    ts, s = bs
    b = Bond(ts)
    dirty = pricing.dirty_price(b, s, y)
    assert dirty > 0
    if y >= 0:
        assert dirty <= pricing.to_decimal(sum(b.flows(s).amounts)) + D("1e-40")


@given(bond_settlement(), st.decimals(D("5"), D("400"), places=3))
def test_any_positive_price_has_a_unique_yield(bs, clean):
    """Existence and uniqueness: every positive dirty price maps to one yield."""
    ts, s = bs
    b = Bond(ts)
    fs = b.flows(s)
    assume(any(t > 0 for t in fs.times))
    target = clean + pricing.to_decimal(fs.accrued)
    assume(target > 0)
    try:
        y = pricing.yield_from_clean(b, s, clean)
    except pricing.YieldError as exc:  # price above the y -> -m limit for periodic yields
        assert "too high" in str(exc) or "too low" in str(exc)
        return
    assert abs(pricing.clean_price(b, s, y) - clean) < D("1e-25") * max(D(1), clean)


@given(bond_settlement(), yields)
def test_continuous_and_periodic_agree_at_equivalent_rates(bs, y):
    """(1 + y/m)^m = e^r  =>  identical prices: compounding is applied consistently."""
    ts, s = bs
    assume(ts.yield_compounding is Compounding.PERIODIC and ts.yield_method.value == "STREET")
    m = D(ts.compounding_frequency)
    r = m * pricing.CTX.ln(1 + y / m)
    cont = Bond(ts.model_copy(update={"yield_compounding": Compounding.CONTINUOUS}))
    assert abs(pricing.dirty_price(Bond(ts), s, y) - pricing.dirty_price(cont, s, r)) < D("1e-38")


@given(bond_settlement(), yields)
def test_exact_engine_is_deterministic(bs, y):
    ts, s = bs
    assert pricing.analytics(Bond(ts), s, y) == pricing.analytics(Bond(ts), s, y)
