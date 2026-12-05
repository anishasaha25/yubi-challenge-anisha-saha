from datetime import date

import pytest

from bondengine.conventions.calendar import BusinessDayConvention as BDC
from bondengine.conventions.calendar import INDIA, NULL_CALENDAR, WEEKENDS_ONLY, Calendar, get_calendar
from bondengine.conventions.dates import add_months, is_end_of_month


@pytest.mark.parametrize(
    ("d", "n", "eom", "expected"),
    [
        (date(2023, 1, 31), 1, False, date(2023, 2, 28)),  # clamp to short month
        (date(2024, 1, 31), 1, False, date(2024, 2, 29)),  # leap year
        (date(2023, 2, 28), 1, True, date(2023, 3, 31)),  # EOM rule keeps month-end
        (date(2024, 2, 28), 1, True, date(2024, 3, 28)),  # 28 Feb 2024 is not month-end
        (date(2023, 3, 31), -1, False, date(2023, 2, 28)),
        (date(2023, 12, 15), 1, False, date(2024, 1, 15)),  # year roll
        (date(2024, 1, 15), -13, False, date(2022, 12, 15)),
    ],
)
def test_add_months(d, n, eom, expected):
    assert add_months(d, n, eom) == expected


def test_end_of_month_detection():
    assert is_end_of_month(date(2024, 2, 29))
    assert not is_end_of_month(date(2024, 2, 28))


@pytest.mark.parametrize(
    ("d", "conv", "expected"),
    [
        (date(2025, 5, 31), BDC.FOLLOWING, date(2025, 6, 2)),  # Sat -> Mon
        (date(2025, 5, 31), BDC.MODIFIED_FOLLOWING, date(2025, 5, 30)),  # stays in May
        (date(2025, 5, 31), BDC.PRECEDING, date(2025, 5, 30)),
        (date(2025, 6, 1), BDC.MODIFIED_PRECEDING, date(2025, 6, 2)),  # Sun 1 Jun stays in June
        (date(2025, 5, 31), BDC.UNADJUSTED, date(2025, 5, 31)),
        (date(2025, 6, 3), BDC.FOLLOWING, date(2025, 6, 3)),  # business day untouched
    ],
)
def test_business_day_conventions(d, conv, expected):
    assert WEEKENDS_ONLY.adjust(d, conv) == expected


def test_india_fixed_holidays_are_rule_based_across_years():
    for year in (2026, 2031, 2040):
        assert not INDIA.is_business_day(date(year, 8, 15)) or date(year, 8, 15).isoweekday() > 5
        assert not INDIA.is_business_day(date(year, 1, 26))
    assert INDIA.adjust(date(2026, 1, 26), BDC.FOLLOWING) == date(2026, 1, 27)  # Monday holiday


def test_extra_holidays_and_advance():
    cal = get_calendar("WEEKENDS", [date(2026, 12, 8)])
    assert cal.advance(date(2026, 12, 4), 1) == date(2026, 12, 7)  # Fri -> Mon
    assert cal.advance(date(2026, 12, 7), 1) == date(2026, 12, 9)  # skips the extra holiday
    assert cal.advance(date(2026, 12, 9), -2) == date(2026, 12, 4)
    assert NULL_CALENDAR.adjust(date(2025, 5, 31), BDC.FOLLOWING) == date(2025, 5, 31)


def test_unknown_calendar_and_closed_calendar():
    with pytest.raises(ValueError, match="unknown calendar"):
        get_calendar("MARS")
    closed = Calendar("CLOSED", weekend=frozenset(range(1, 8)))
    with pytest.raises(ValueError, match="no business day"):
        closed.adjust(date(2025, 1, 1), BDC.FOLLOWING)
