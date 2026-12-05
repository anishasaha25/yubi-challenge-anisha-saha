"""Day counts against hand-derived exact fractions (ISDA / ICMA worked cases)."""

from datetime import date, timedelta
from fractions import Fraction as F

import pytest
from hypothesis import given
from hypothesis import strategies as st

from bondengine.conventions.dates import add_months
from bondengine.conventions.daycount import DayCount as DC
from bondengine.conventions.daycount import day_count, year_fraction


@pytest.mark.parametrize(
    ("dc", "d1", "d2", "ref", "expected"),
    [
        # ISDA "EMU and market conventions" semi-annual case
        (DC.ACT_ACT_ISDA, date(2003, 11, 1), date(2004, 5, 1), None, F(61, 365) + F(121, 366)),
        (DC.ACT_ACT_ICMA, date(2003, 11, 1), date(2004, 5, 1), (date(2003, 11, 1), date(2004, 5, 1)), F(1, 2)),
        # Short first annual period: 150 actual days in a 365-day reference year
        (DC.ACT_ACT_ICMA, date(1999, 2, 1), date(1999, 7, 1), (date(1998, 7, 1), date(1999, 7, 1)), F(150, 365)),
        # Long first semi-annual period: split over the previous notional period
        (
            DC.ACT_ACT_ICMA,
            date(2002, 8, 15),
            date(2003, 7, 15),
            (date(2003, 1, 15), date(2003, 7, 15)),
            F(1, 2) * F(153, 184) + F(1, 2),
        ),
        (DC.ACT_360, date(2024, 1, 1), date(2024, 12, 31), None, F(365, 360)),
        (DC.ACT_365F, date(2024, 1, 1), date(2025, 1, 1), None, F(366, 365)),
        # 30/360 variants differ exactly on month-end / February edges
        (DC.THIRTY_360, date(2023, 2, 28), date(2023, 3, 31), None, F(33, 360)),
        (DC.THIRTY_E_360, date(2023, 2, 28), date(2023, 3, 31), None, F(32, 360)),
        (DC.THIRTY_360_US, date(2023, 2, 28), date(2023, 3, 31), None, F(30, 360)),
        (DC.THIRTY_360, date(2023, 1, 31), date(2023, 2, 28), None, F(28, 360)),
        (DC.THIRTY_360, date(2023, 3, 30), date(2023, 3, 31), None, F(0)),  # zero-length 30/360 interval
        (DC.THIRTY_360_US, date(2024, 2, 29), date(2025, 2, 28), None, F(360, 360)),  # both last-of-Feb
    ],
)
def test_known_fractions(dc, d1, d2, ref, expected):
    ref = ref or (None, None)
    assert year_fraction(dc, d1, d2, *ref) == expected


def test_day_count_days():
    assert day_count(DC.THIRTY_360, date(2023, 3, 13), date(2023, 5, 31)) == 78
    assert day_count(DC.THIRTY_360, date(2023, 5, 31), date(2023, 6, 13)) == 13
    assert day_count(DC.ACT_365F, date(2023, 5, 31), date(2023, 6, 13)) == 13


dates = st.dates(date(1990, 1, 1), date(2060, 12, 31))


@given(st.sampled_from(list(DC)), dates, dates)
def test_antisymmetry(dc, d1, d2):
    assert year_fraction(dc, d1, d2) == -year_fraction(dc, d2, d1)


@given(dates, st.integers(0, 4000), st.integers(0, 4000))
def test_act_act_isda_is_additive(a, x, y):
    b, c = a + timedelta(days=x), a + timedelta(days=x + y)
    assert year_fraction(DC.ACT_ACT_ISDA, a, b) + year_fraction(DC.ACT_ACT_ISDA, b, c) == year_fraction(
        DC.ACT_ACT_ISDA, a, c
    )


@given(dates, st.sampled_from([1, 2, 4, 12]), st.booleans())
def test_icma_regular_period_is_exactly_one_over_frequency(start, freq, eom):
    end = add_months(start, 12 // freq, eom)
    assert year_fraction(DC.ACT_ACT_ICMA, start, end, start, end) == F(1, freq)


@given(st.sampled_from(list(DC)), dates, st.integers(1, 20000))
def test_positive_interval_has_non_negative_fraction(dc, d1, n):
    assert year_fraction(dc, d1, d1 + timedelta(days=n)) >= 0


def test_icma_rejects_degenerate_reference():
    with pytest.raises(ValueError):
        year_fraction(DC.ACT_ACT_ICMA, date(2020, 1, 1), date(2020, 2, 1), date(2020, 1, 1), date(2020, 1, 1))
