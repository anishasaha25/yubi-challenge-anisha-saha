"""REST API and browser workbench (FastAPI). Run with ``bondengine serve``.

Endpoints
---------
GET  /                       browser workbench (single static page, no build step)
POST /v1/analytics           term sheet + settlement + (clean_price | yield) [+ curve] -> analytics
POST /v1/schedule            term sheet -> cash-flow schedule
POST /v1/price-yield-curve   term sheet + settlement + yields -> clean prices (vectorised engine)
POST /v1/batch/price         many term sheets + yields -> prices and risk (vectorised engine)
GET  /v1/sample              the sample book: term sheets, quotes, par curves
GET  /v1/selfcheck?n=&seed=  live exact-vs-vectorised check on n random bonds
GET  /v1/bench?n=&scale=     live benchmark (small sizes)
POST /v1/explain             every intermediate number behind one price (Mathematics view)
GET  /v1/real/summary        validation against official US Treasury and RBI auction data
GET  /v1/real/book           real bonds with their official quotes, ready to price
GET  /healthz                liveness; OpenAPI docs at /docs

Numbers are accepted as JSON numbers or strings and returned as strings, so
no precision is lost to binary floating point at the boundary.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from functools import lru_cache
from importlib.resources import files
from typing import Literal

import numpy as np
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import __version__, fast
from .bond import Bond, BondError
from .curve import ZeroCurve
from .engine import analyze, explain, load_sample, price_yield_curve, schedule_table, self_check
from .termsheet import TermSheet

app = FastAPI(title="bondengine", version=__version__, description="Deterministic bond pricing engine")


class CurveSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tenors: list[float] = Field(min_length=1, max_length=200)
    par_yields: list[float] = Field(min_length=1, max_length=200)
    frequency: Literal[1, 2, 4, 12] = 2


class AnalyticsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    termsheet: TermSheet
    settlement: date
    clean_price: Decimal | None = Field(default=None, gt=0)
    yield_: Decimal | None = Field(default=None, alias="yield")
    curve: CurveSpec | None = None
    include_flows: bool = False

    @model_validator(mode="after")
    def _one_quote(self) -> AnalyticsRequest:
        if (self.clean_price is None) == (self.yield_ is None):
            raise ValueError("provide exactly one of clean_price or yield")
        return self


class BatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    settlement: date
    termsheets: list[TermSheet] = Field(min_length=1, max_length=100_000)
    yields: list[float]

    @model_validator(mode="after")
    def _same_len(self) -> BatchRequest:
        if len(self.yields) != len(self.termsheets):
            raise ValueError("yields and termsheets must have the same length")
        return self


class CurveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    termsheet: TermSheet
    settlement: date
    yields: list[float] = Field(min_length=1, max_length=2000)


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
def workbench() -> str:
    return files("bondengine").joinpath("static/index.html").read_text(encoding="utf-8")


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok", "version": __version__}


@app.post("/v1/analytics")
def post_analytics(req: AnalyticsRequest) -> dict:
    try:
        curve = (
            ZeroCurve.bootstrap_par(req.curve.tenors, req.curve.par_yields, req.curve.frequency)
            if req.curve is not None
            else None
        )
        return analyze(
            req.termsheet,
            req.settlement,
            clean_price=req.clean_price,
            yield_=req.yield_,
            curve=curve,
            include_flows=req.include_flows,
        )
    except (BondError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/v1/explain")
def post_explain(req: AnalyticsRequest) -> dict:
    try:
        curve = (
            ZeroCurve.bootstrap_par(req.curve.tenors, req.curve.par_yields, req.curve.frequency)
            if req.curve is not None
            else None
        )
        return explain(req.termsheet, req.settlement, clean_price=req.clean_price, yield_=req.yield_, curve=curve)
    except (BondError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@lru_cache(maxsize=1)
def _real_summary() -> dict:
    from . import realdata

    t = realdata.validate_treasury()
    r = realdata.validate_rbi()
    c = realdata.us_par_curve()
    misses = [row for row in t["rows"] if not row["exact"]]
    return {
        "treasury": {
            **{k: v for k, v in t.items() if k != "rows"},
            "latest": t["rows"][-40:][::-1],
            "not_exact": misses,
        },
        "rbi": r,
        "us_curve": {k: v for k, v in c.items() if k != "curve"},
    }


@app.get("/v1/real/summary")
def get_real_summary() -> dict:
    try:
        return _real_summary()
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/v1/real/book")
def get_real_book() -> dict:
    from . import realdata

    try:
        book = realdata.real_book()
        curve = realdata.us_par_curve()
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    usd = {"tenors": curve["tenors"], "par_yields": curve["par_yields"], "frequency": 2, "date": curve["date"]}
    return {**book, "curves": {"USD": usd}}


@app.post("/v1/price-yield-curve")
def post_price_yield_curve(req: CurveRequest) -> dict:
    try:
        return {"yields": req.yields, "clean_price": price_yield_curve(req.termsheet, req.settlement, req.yields)}
    except (BondError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/v1/sample")
def get_sample() -> dict:
    try:
        return load_sample()
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/v1/selfcheck")
def get_selfcheck(n: int = Query(100, ge=5, le=400), seed: int | None = Query(None, ge=0)) -> dict:
    return self_check(n, seed)


@app.get("/v1/bench")
def get_bench(n: int = Query(5000, ge=100, le=20000), scale: int = Query(20, ge=1, le=50)) -> dict:
    import os

    from .bench import run_bench

    # Process-pool start-up costs ~1s; only fan out when each worker gets >= 2k bonds.
    workers = max(1, min(os.cpu_count() or 1, n // 2000))
    return run_bench(n=n, scale=scale, workers=workers)


@app.post("/v1/schedule")
def post_schedule(ts: TermSheet) -> list[dict]:
    try:
        return schedule_table(ts)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/v1/batch/price")
def post_batch(req: BatchRequest) -> dict:
    try:
        book = fast.compile_book([Bond(t) for t in req.termsheets], req.settlement)
        y = np.asarray(req.yields, dtype=np.float64)
        r = fast.risk(book, y)
    except (BondError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {
        "ids": list(book.ids),
        "clean_price": r["clean"].tolist(),
        "dirty_price": r["dirty"].tolist(),
        "modified_duration": r["modified_duration"].tolist(),
        "dv01": r["dv01"].tolist(),
    }
