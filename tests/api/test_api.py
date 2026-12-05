from fastapi.testclient import TestClient

from bondengine.api import app

client = TestClient(app)
TS = {
    "id": "API-1",
    "coupon_rate": "0.0718",
    "frequency": 2,
    "issue_date": "2023-08-14",
    "maturity_date": "2033-08-14",
    "day_count": "30/360",
    "calendar": "IN",
}


def test_healthz():
    assert client.get("/healthz").json()["status"] == "ok"


def test_analytics_from_yield_and_round_trip_from_price():
    r = client.post("/v1/analytics", json={"termsheet": TS, "settlement": "2026-12-07", "yield": "0.07"})
    assert r.status_code == 200
    body = r.json()
    r2 = client.post(
        "/v1/analytics", json={"termsheet": TS, "settlement": "2026-12-07", "clean_price": body["clean_price"]}
    )
    assert abs(float(r2.json()["yield"]) - 0.07) < 1e-11


def test_exactly_one_quote_required():
    for extra in ({}, {"yield": "0.07", "clean_price": "100"}):
        r = client.post("/v1/analytics", json={"termsheet": TS, "settlement": "2026-12-07", **extra})
        assert r.status_code == 422


def test_invalid_termsheet_and_matured_bond_are_422():
    bad = {**TS, "frequency": 3}
    assert (
        client.post("/v1/analytics", json={"termsheet": bad, "settlement": "2026-12-07", "yield": 0.07}).status_code
        == 422
    )
    r = client.post("/v1/analytics", json={"termsheet": TS, "settlement": "2040-01-01", "yield": 0.07})
    assert r.status_code == 422 and "matured" in r.json()["detail"]


def test_schedule_and_batch():
    sched = client.post("/v1/schedule", json=TS).json()
    assert len(sched) == 20 and sched[0]["coupon"] == "3.59"
    r = client.post(
        "/v1/batch/price",
        json={"settlement": "2026-12-07", "termsheets": [TS, {**TS, "id": "API-2"}], "yields": [0.07, 0.08]},
    )
    body = r.json()
    assert body["ids"] == ["API-1", "API-2"]
    assert body["clean_price"][0] > body["clean_price"][1]


def test_batch_length_mismatch():
    r = client.post("/v1/batch/price", json={"settlement": "2026-12-07", "termsheets": [TS], "yields": [0.07, 0.08]})
    assert r.status_code == 422
