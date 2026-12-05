"""REST API (FastAPI). Run with ``bondengine serve``; OpenAPI docs at /docs.

Endpoints
---------
POST /v1/analytics   term sheet + settlement + (clean_price | yield) -> full analytics
POST /v1/schedule    term sheet -> cash-flow schedule
POST /v1/batch/price many term sheets + yields -> clean prices (vectorised engine)
GET  /healthz

Numbers are accepted as JSON numbers or strings and returned as strings, so
no precision is lost to binary floating point at the boundary.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import numpy as np
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import __version__, fast
from .bond import Bond, BondError
from .engine import analyze, schedule_table
from .termsheet import TermSheet

app = FastAPI(title="bondengine", version=__version__, description="Deterministic bond pricing engine")


class AnalyticsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    termsheet: TermSheet
    settlement: date
    clean_price: Decimal | None = Field(default=None, gt=0)
    yield_: Decimal | None = Field(default=None, alias="yield")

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


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok", "version": __version__}


@app.post("/v1/analytics")
def post_analytics(req: AnalyticsRequest) -> dict:
    try:
        return analyze(req.termsheet, req.settlement, clean_price=req.clean_price, yield_=req.yield_)
    except (BondError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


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
