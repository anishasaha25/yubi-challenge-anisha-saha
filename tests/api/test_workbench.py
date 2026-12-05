"""Browser workbench and the endpoints behind it."""

from decimal import Decimal

from fastapi.testclient import TestClient

from bondengine.api import app

client = TestClient(app)
TS = {
    "id": "W-1",
    "coupon_rate": "0.0718",
    "frequency": 2,
    "issue_date": "2023-08-14",
    "maturity_date": "2033-08-14",
    "day_count": "30/360",
    "calendar": "IN",
}
CURVE = {"tenors": [1, 2, 5, 10], "par_yields": [0.066, 0.067, 0.068, 0.07], "frequency": 2}


def test_workbench_page_is_served():
    r = client.get("/")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    assert "bondengine workbench" in r.text and "/v1/selfcheck" in r.text


def test_sample_book_endpoint():
    d = client.get("/v1/sample").json()
    assert len(d["termsheets"]) == 13 and len(d["quotes"]) == 13
    assert set(d["curves"]) == {"INR", "USD", "EUR"}


def test_cash_flow_present_values_sum_to_dirty_price():
    body = {"termsheet": TS, "settlement": "2026-12-07", "clean_price": "101.25", "include_flows": True, "curve": CURVE}
    r = client.post("/v1/analytics", json=body).json()
    pv = sum(Decimal(c["present_value"]) for c in r["cash_flows"])
    assert abs(pv - Decimal(r["dirty_price"])) < Decimal("1e-9")
    assert "z_spread_bp" in r


def test_bad_curve_is_422():
    bad = {**CURVE, "tenors": [2, 1, 5, 10]}
    r = client.post("/v1/analytics", json={"termsheet": TS, "settlement": "2026-12-07", "yield": "0.07", "curve": bad})
    assert r.status_code == 422


def test_price_yield_curve_is_decreasing_and_matches_exact():
    ys = [0.05 + i * 0.001 for i in range(41)]
    r = client.post("/v1/price-yield-curve", json={"termsheet": TS, "settlement": "2026-12-07", "yields": ys}).json()
    p = r["clean_price"]
    assert all(a > b for a, b in zip(p, p[1:], strict=False))
    exact = client.post(
        "/v1/analytics", json={"termsheet": TS, "settlement": "2026-12-07", "yield": str(ys[20])}
    ).json()
    assert abs(p[20] - float(exact["clean_price"])) < 1e-9


def test_selfcheck_endpoint_reproducible_by_seed():
    a = client.get("/v1/selfcheck?n=30&seed=123").json()
    b = client.get("/v1/selfcheck?n=30&seed=123").json()
    assert a["bonds_checked"] > 20
    assert a["max_fast_vs_exact_price_diff"] < 1e-9
    assert a["max_exact_round_trip_yield_error"] < 1e-20
    assert a["fast_yields_converged"] == a["bonds_checked"]
    assert {k: v for k, v in a.items() if k != "elapsed_ms"} == {k: v for k, v in b.items() if k != "elapsed_ms"}


def test_selfcheck_and_bench_limits():
    assert client.get("/v1/selfcheck?n=100000").status_code == 422
    assert client.get("/v1/bench?n=10").status_code == 422
    r = client.get("/v1/bench?n=150&scale=2").json()
    assert r["book"]["yield"]["converged_fraction"] == 1.0


def test_explain_endpoint_is_consistent():
    r = client.post("/v1/explain", json={"termsheet": TS, "settlement": "2026-12-07", "clean_price": "101.25"}).json()
    assert r["period"]["accrued_fraction"] == "113/360" and r["period"]["time_to_next"] == "67/360"
    assert abs(sum(float(f["pv"]) for f in r["flows"]) - float(r["dirty"])) < 1e-6
    errs = [abs(float(n["price_error"])) for n in r["newton"]]
    assert errs[-1] < 1e-25 and len(errs) <= 8  # quadratic convergence


def test_real_data_endpoints():
    s = client.get("/v1/real/summary").json()
    assert s["treasury"]["exact_to_published_digit"] >= s["treasury"]["auctions"] - 2
    assert s["rbi"]["price_within_published_precision"] == s["rbi"]["observations"]
    b = client.get("/v1/real/book").json()
    assert any(i["termsheet"]["currency"] == "INR" for i in b["items"]) and "USD" in b["curves"]
