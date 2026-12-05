from datetime import date

import numpy as np
import pytest
from hypothesis import given
from hypothesis import strategies as st

from bondengine.bond import Bond
from bondengine.curve import ZeroCurve, price_on_curve, z_spread
from bondengine.termsheet import TermSheet

TENORS = [0.25, 0.5, 1, 2, 3, 5, 7, 10, 15, 20, 30]
PARS = [0.065, 0.0655, 0.066, 0.0668, 0.0674, 0.0682, 0.069, 0.0698, 0.0708, 0.0712, 0.0718]


@pytest.fixture(scope="module")
def curve():
    return ZeroCurve.bootstrap_par(TENORS, PARS, 2)


def test_bootstrap_reprices_every_par_instrument_to_par(curve):
    for t, c in zip(TENORS, PARS, strict=True):
        if t < 0.5:
            assert abs(curve.df(t) * (1 + c * t) - 1) < 1e-15
            continue
        n = int(round(t * 2))
        grid = np.arange(1, n + 1) / 2
        pv = c / 2 * curve.df(grid).sum() + curve.df(t)
        assert abs(pv - 1.0) < 1e-14, t


@given(st.floats(0.0, 0.12), st.lists(st.floats(-0.01, 0.01), min_size=2, max_size=12))
def test_bootstrap_random_smooth_par_curves(start, steps):
    """Realistic curves (<=100bp change per tenor) always bootstrap and round-trip."""
    pars = list(np.clip(start + np.cumsum([0.0, *steps]), -0.01, 0.15))
    tenors = list(range(1, len(pars) + 1))
    c = ZeroCurve.bootstrap_par(tenors, pars, 2)
    for t, r in zip(tenors, pars, strict=True):
        grid = np.arange(1, 2 * t + 1) / 2
        assert abs(r / 2 * c.df(grid).sum() + c.df(t) - 1.0) < 1e-12
    assert np.all(c.df(np.linspace(0, 40, 200)) > 0)


@given(st.lists(st.floats(-0.01, 0.15), min_size=3, max_size=10))
def test_bootstrap_never_returns_an_arbitrage_curve(pars):
    """Any par curve either bootstraps to strictly positive DFs or is rejected
    explicitly; it never yields NaN or negative discount factors."""
    tenors = list(range(1, len(pars) + 1))
    try:
        c = ZeroCurve.bootstrap_par(tenors, pars, 2)
    except ValueError as exc:
        assert "not positive" in str(exc)
        return
    assert np.all(np.isfinite(c.log_dfs))
    assert np.all(c.df(np.linspace(0, 40, 200)) > 0)


def test_extreme_par_jump_is_rejected():
    with pytest.raises(ValueError, match="not positive"):
        ZeroCurve.bootstrap_par(range(1, 9), [0.0] * 7 + [0.140625], 2)


def test_curve_shape_properties(curve):
    assert curve.df(0.0) == pytest.approx(1.0, abs=0)
    ts = np.linspace(0.01, 50, 500)
    assert np.all(np.diff(curve.df(ts)) < 0)  # positive forwards on this curve
    assert np.all(curve.forwards() > 0)
    # flat-forward extrapolation beyond the last node
    f_last = curve.forwards()[-1]
    assert -np.log(curve.df(45) / curve.df(40)) / 5 == pytest.approx(f_last, rel=1e-12)


def test_zspread_round_trip(curve):
    ts = TermSheet(
        id="Z",
        coupon_rate="0.0725",
        frequency=2,
        issue_date=date(2024, 3, 1),
        maturity_date=date(2034, 3, 1),
        day_count="30/360",
        calendar="IN",
    )
    b = Bond(ts)
    s = date(2026, 12, 7)
    for z in (-0.005, 0.0, 0.0125, 0.05):
        cp = price_on_curve(b, s, curve, z)
        assert z_spread(b, s, curve, cp.clean) == pytest.approx(z, abs=1e-11)
    assert price_on_curve(b, s, curve, 0.01).dirty < price_on_curve(b, s, curve, 0.0).dirty


@pytest.mark.parametrize(
    ("tenors", "pars"),
    [([1, 2.3], [0.05, 0.05]), ([2, 1], [0.05, 0.05]), ([], []), ([1, 2], [0.05])],
)
def test_invalid_curve_inputs(tenors, pars):
    with pytest.raises(ValueError):
        ZeroCurve.bootstrap_par(tenors, pars, 2)


def test_negative_time_rejected(curve):
    with pytest.raises(ValueError):
        curve.df(-1.0)
