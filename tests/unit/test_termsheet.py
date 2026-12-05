import json
from datetime import date
from decimal import Decimal

import pytest
from pydantic import ValidationError

from bondengine.termsheet import TermSheet, load_termsheets

BASE = {
    "id": "X",
    "coupon_rate": "0.05",
    "frequency": 2,
    "issue_date": "2025-01-15",
    "maturity_date": "2030-01-15",
    "day_count": "30/360",
}


def make(**kw):
    return TermSheet.model_validate({**BASE, **kw})


def test_valid_minimal():
    ts = make()
    assert ts.coupon_rate == Decimal("0.05")
    assert ts.compounding_frequency == 2


@pytest.mark.parametrize(
    "bad",
    [
        {"maturity_date": "2025-01-15"},  # maturity == issue
        {"maturity_date": "2024-01-15"},  # maturity < issue
        {"frequency": 3},  # unsupported frequency
        {"coupon_rate": "-0.01"},  # negative coupon
        {"coupon_rate": "1.5"},  # coupon above 100%
        {"frequency": 0},  # zero-coupon with a coupon
        {"day_count": "ACT/999"},  # unknown convention
        {"unexpected_field": 1},  # extra keys rejected
        {"first_coupon_date": "2031-01-01"},  # after maturity
        {"amortization": [{"date": "2027-01-15", "amount": 60}, {"date": "2028-01-15", "amount": 40}]},
        {"amortization": [{"date": "2028-01-15", "amount": 10}, {"date": "2027-01-15", "amount": 10}]},
        {"call_schedule": [{"date": "2030-01-15", "price": 100}]},  # call at maturity
        {"coupon_steps": [{"start_date": "2024-01-01", "rate": "0.06"}]},  # before issue
        {"ex_coupon_days": -1},
        {"maturity_date": "2130-01-15"},  # > 100y
        {"id": ""},
    ],
)
def test_invalid_termsheets_are_rejected(bad):
    with pytest.raises(ValidationError):
        make(**bad)


def test_json_loader_keeps_decimals_exact(tmp_path):
    p = tmp_path / "ts.json"
    p.write_text(json.dumps({**BASE, "coupon_rate": 0.0718}).replace('"0.0718"', "0.0718"))
    (ts,) = load_termsheets(p)
    assert ts.coupon_rate == Decimal("0.0718")  # not 0.07180000000000000215...


def test_loader_accepts_list_and_directory(tmp_path):
    (tmp_path / "a.json").write_text(json.dumps(BASE))
    (tmp_path / "b.json").write_text(json.dumps({**BASE, "id": "Y"}))
    assert [t.id for t in load_termsheets(tmp_path)] == ["X", "Y"]
    lst = tmp_path / "list.json"
    lst.write_text(json.dumps([BASE, {**BASE, "id": "Z"}]))
    assert len(load_termsheets(lst)) == 2


def test_frozen():
    ts = make()
    with pytest.raises(ValidationError):
        ts.coupon_rate = Decimal("0.1")
    assert ts.issue_date == date(2025, 1, 15)
