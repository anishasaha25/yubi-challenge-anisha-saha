"""Service layer: the use-case API shared by the CLI and the REST service.

Keeps I/O (argparse, HTTP) out of the numerical core and returns plain,
JSON-serialisable dicts whose numbers are strings, so 50-digit results
are not cut down to binary floats on the way out.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from . import pricing
from .bond import Bond
from .curve import ZeroCurve, z_spread
from .termsheet import TermSheet


def schedule_table(ts: TermSheet) -> list[dict[str, str | bool | None]]:
    bond = Bond(ts)
    return [
        {
            "accrual_start": p.accrual_start.isoformat(),
            "accrual_end": p.accrual_end.isoformat(),
            "payment_date": p.payment_date.isoformat(),
            "ex_date": p.ex_date.isoformat() if p.ex_date else None,
            "notional": str(pricing.to_decimal(p.notional)),
            "rate": str(pricing.to_decimal(p.rate)),
            "accrual_fraction": str(pricing.to_decimal(p.accrual_fraction)),
            "coupon": str(pricing.to_decimal(p.coupon)),
            "principal": str(pricing.to_decimal(p.principal)),
            "regular": p.regular,
        }
        for p in bond.periods
    ]


def analyze(
    ts: TermSheet,
    settlement: date,
    *,
    clean_price: Decimal | str | None = None,
    yield_: Decimal | str | None = None,
    curve: ZeroCurve | None = None,
    digits: int | None = 12,
) -> dict:
    """Full analytics for one bond from exactly one of a clean price or a yield."""
    if (clean_price is None) == (yield_ is None):
        raise ValueError("provide exactly one of clean_price or yield")
    bond = Bond(ts)
    y = pricing.yield_from_clean(bond, settlement, clean_price) if clean_price is not None else Decimal(str(yield_))
    a = pricing.analytics(bond, settlement, y)
    out: dict = {"id": ts.id, **a.as_dict()}
    if ts.call_schedule:
        w = pricing.yield_to_worst(bond, settlement, a.clean)
        out["yield_to_worst"] = str(w.yield_)
        out["workout_date"] = w.workout_date.isoformat()
    if curve is not None:
        out["z_spread_bp"] = str(round(z_spread(bond, settlement, curve, float(a.clean)) * 1e4, 4))
    if digits is not None:
        out = {k: (str(round(Decimal(v), digits)) if k in _NUMERIC else v) for k, v in out.items()}
    return out


_NUMERIC = frozenset(
    {
        "yield",
        "clean_price",
        "dirty_price",
        "accrued_interest",
        "macaulay_duration",
        "modified_duration",
        "convexity",
        "dv01",
        "price_yield_elasticity",
        "yield_to_worst",
    }
)
