"""End-to-end: CLI commands and the sample evaluation book, with independent
closed-form checks on bonds whose prices can be written down by hand."""

import json
from datetime import date
from decimal import Decimal

from bondengine import pricing
from bondengine.bond import Bond
from bondengine.cli import main
from bondengine.termsheet import load_termsheets


def test_demo_end_to_end(tmp_path, sample_dir, capsys):
    assert main(["demo", "--data", str(sample_dir), "--out", str(tmp_path)]) == 0
    report = json.loads((tmp_path / "report.json").read_text())
    assert len(report["bonds"]) == 13
    p = report["fast_engine_parity"]
    assert p["all_yields_converged"]
    assert p["max_abs_clean_price_diff"] < 1e-9 and p["max_abs_yield_diff"] < 1e-11
    lo, hi = report["demand_elasticity"]["fit"]["ci95"]
    assert lo < 60.0 < hi
    assert "IN-GSEC-7.18-2033" in capsys.readouterr().out


def test_tbill_matches_closed_form(sample_dir):
    ts = next(t for t in load_termsheets(sample_dir / "termsheets.json") if t.id == "IN-TBILL-364D")
    s = date(2026, 12, 7)
    T = Decimal((ts.maturity_date - s).days) / 365
    expected = 100 / (Decimal("1.0655") ** T)
    assert abs(pricing.clean_price(Bond(ts), s, "0.0655") - expected) < Decimal("1e-25")


def test_ex_coupon_ncd_in_sample(sample_dir):
    ts = next(t for t in load_termsheets(sample_dir / "termsheets.json") if t.id == "IN-NCD-9.25-2029")
    fs = Bond(ts).flows(date(2026, 12, 7))
    # 20 Dec 2026 is a Sunday -> paid Mon 21 Dec; ex-date 6 Dec; 13 days of negative accrual
    assert fs.ex_coupon
    assert pricing.to_decimal(fs.accrued) == pricing.to_decimal(-Decimal("9.25") * 13 / 365)


def test_callable_ytw_in_sample(sample_dir):
    ts = next(t for t in load_termsheets(sample_dir / "termsheets.json") if t.id == "IN-NCD-CALL-9.00-2032")
    w = pricing.yield_to_worst(Bond(ts), date(2026, 12, 7), "102.40")
    assert w.workout_date == date(2027, 11, 30) and w.yield_ < w.yield_to_maturity


def test_price_yield_schedule_commands(tmp_path, capsys):
    f = tmp_path / "b.json"
    f.write_text(
        json.dumps(
            {
                "id": "C",
                "coupon_rate": 0.07,
                "frequency": 2,
                "issue_date": "2024-01-15",
                "maturity_date": "2029-01-15",
                "day_count": "30/360",
            }
        )
    )
    assert main(["price", "--termsheet", str(f), "--settlement", "2026-01-15", "--yield", "0.07"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["clean_price"] == "100.000000000000"
    assert main(["yield", "--termsheet", str(f), "--settlement", "2026-01-15", "--clean-price", "100"]) == 0
    assert json.loads(capsys.readouterr().out)["yield"] == "0.070000000000"
    assert main(["schedule", "--termsheet", str(f)]) == 0
    assert len(json.loads(capsys.readouterr().out)) == 10


def test_cli_reports_errors_with_exit_code_2(tmp_path, capsys):
    f = tmp_path / "b.json"
    f.write_text(
        json.dumps(
            {
                "id": "C",
                "coupon_rate": 0.07,
                "frequency": 2,
                "issue_date": "2024-01-15",
                "maturity_date": "2029-01-15",
                "day_count": "30/360",
            }
        )
    )
    assert main(["price", "--termsheet", str(f), "--settlement", "2030-01-01", "--yield", "0.07"]) == 2
    assert "matured" in capsys.readouterr().err
