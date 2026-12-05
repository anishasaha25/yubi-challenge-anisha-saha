"""Reference (exact) pricing engine.

Cash flows and times are exact rationals (see ``Bond.flows``). Discounting is
done in 50-significant-digit ``Decimal`` arithmetic under a private context,
so results are bit-for-bit reproducible across machines and threads. This
engine is the numerical ground truth that the vectorised float64 engine is
tested against.

Yield convention (ICMA / street, as in QuantLib ``CashFlows::npv``):
    dirty = sum_k CF_k * (1 + y/m) ** (-m * T_k)     (periodic, m per year)
    dirty = sum_k CF_k * exp(-y * T_k)               (continuous)
where ``T_k`` is the bond-day-count year fraction from settlement to the k-th
cash flow, accumulated period by period with each coupon's reference period.

US Treasury method (31 CFR 356 App. B): the fraction tau = m*T_1 of the current
period is discounted with simple interest instead:
    dirty = sum_k CF_k * (1 + y/m) ** (-(m*T_k - tau)) / (1 + tau * y/m)
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_EVEN, Context, Decimal
from fractions import Fraction

from .bond import Bond, BondError, FlowSet
from .termsheet import Compounding

PRECISION = 50
CTX = Context(prec=PRECISION, rounding=ROUND_HALF_EVEN, Emax=999999, Emin=-999999)
ONE_BP = Decimal("0.0001")
_TOL = Decimal("1e-30")


class YieldError(BondError):
    """Raised when no unique yield exists for the inputs."""


def to_decimal(x: Fraction | int | Decimal | str) -> Decimal:
    if isinstance(x, Fraction):
        return CTX.divide(Decimal(x.numerator), Decimal(x.denominator))
    return CTX.create_decimal(x)


@dataclass(frozen=True)
class _Kernel:
    """Decimal view of a FlowSet, prepared once per (bond, settlement)."""

    amounts: tuple[Decimal, ...]
    times: tuple[Decimal, ...]
    accrued: Decimal
    continuous: bool
    m: Decimal
    tau: Decimal = Decimal(0)  # simple-interest fraction of the current period (TREASURY method)

    @classmethod
    def of(cls, fs: FlowSet) -> _Kernel:
        continuous = fs.compounding is Compounding.CONTINUOUS
        times = tuple(to_decimal(t) for t in fs.times)
        m = Decimal(fs.frequency)
        tau = CTX.multiply(m, times[0]) if (fs.simple_first and not continuous) else Decimal(0)
        return cls(
            amounts=tuple(to_decimal(a) for a in fs.amounts),
            times=times,
            accrued=to_decimal(fs.accrued),
            continuous=continuous,
            m=m,
            tau=tau,
        )

    def _base(self, y: Decimal) -> Decimal:
        base = CTX.add(1, CTX.divide(y, self.m))
        if base <= 0:
            raise YieldError(f"yield {y} is at or below -{self.m} (1 + y/m <= 0)")
        return base

    def _simple(self, y: Decimal) -> Decimal:
        """1 / (1 + tau*y/m): the simple-interest factor (1 when tau = 0)."""
        f = CTX.add(1, CTX.multiply(self.tau, CTX.divide(y, self.m)))
        if f <= 0:
            raise YieldError(f"yield {y} makes the simple-interest factor non-positive")
        return CTX.divide(1, f)

    def df(self, y: Decimal, t: Decimal) -> Decimal:
        if self.continuous:
            return CTX.exp(CTX.minus(CTX.multiply(y, t)))
        expo = CTX.subtract(CTX.multiply(self.m, t), self.tau)
        h = CTX.power(self._base(y), CTX.minus(expo))
        return h if self.tau == 0 else CTX.multiply(self._simple(y), h)

    def value(self, y: Decimal) -> tuple[Decimal, Decimal, Decimal, Decimal]:
        """Return (PV, dPV/dy, d2PV/dy2, sum T*CF*df) at yield ``y``."""
        pv = d1 = d2 = tw = Decimal(0)
        if self.continuous:
            for a, t in zip(self.amounts, self.times, strict=True):
                v = CTX.multiply(a, self.df(y, t))
                pv = CTX.add(pv, v)
                tv = CTX.multiply(t, v)
                tw = CTX.add(tw, tv)
                d1 = CTX.subtract(d1, tv)
                d2 = CTX.add(d2, CTX.multiply(t, tv))
            return pv, d1, d2, tw
        # u_k = g(y) h_k(y), g = 1/(1+tau y/m), h_k = (1+y/m)^-(m t_k - tau); product rule:
        # u' = u (-e inv - a g),  u'' = u (2 a^2 g^2 + 2 a g e inv + e (e + 1/m) inv^2),
        # with e = t_k - tau/m, a = tau/m, inv = 1/(1+y/m). tau = 0 gives the street formulas.
        base = self._base(y)
        inv = CTX.divide(1, base)
        inv_m = CTX.divide(1, self.m)
        a_ = CTX.divide(self.tau, self.m)
        g = self._simple(y)
        ag = CTX.multiply(a_, g)
        for a, t in zip(self.amounts, self.times, strict=True):
            v = CTX.multiply(a, self.df(y, t))
            pv = CTX.add(pv, v)
            tw = CTX.add(tw, CTX.multiply(t, v))
            e = CTX.subtract(t, a_)
            ei = CTX.multiply(e, inv)
            d1 = CTX.subtract(d1, CTX.multiply(v, CTX.add(ei, ag)))
            k2 = CTX.add(
                CTX.add(CTX.multiply(2, CTX.multiply(ag, ag)), CTX.multiply(2, CTX.multiply(ag, ei))),
                CTX.multiply(CTX.multiply(e, CTX.add(e, inv_m)), CTX.multiply(inv, inv)),
            )
            d2 = CTX.add(d2, CTX.multiply(v, k2))
        return pv, d1, d2, tw

    def solve(self, target_dirty: Decimal, guess: Decimal, trace: list | None = None) -> Decimal:
        """Safeguarded Newton: Newton steps inside a shrinking bisection bracket.

        PV(y) is strictly decreasing and convex in y for positive cash flows
        with at least one T > 0, so the root is unique and the bracket always
        contains it; Newton gives quadratic convergence, bisection gives the
        guarantee.
        """
        if target_dirty <= 0:
            raise YieldError("dirty price must be positive")
        if all(t == 0 for t in self.times):
            raise YieldError("all cash flows are at zero year fraction; yield is undefined")
        if any(a < 0 for a in self.amounts):
            raise YieldError("negative cash flows: yield may not be unique")

        if self.continuous:
            lo = Decimal(-1)
            while self.value(lo)[0] <= target_dirty:
                lo *= 2
                if lo < -1000:
                    raise YieldError("price is too high to be matched by any yield")
        else:
            lo = CTX.divide(CTX.multiply(-self.m, Decimal(1) - Decimal("1e-12")), max(Decimal(1), self.tau))
            if self.value(lo)[0] <= target_dirty:
                raise YieldError("price is too high to be matched by any yield above -m")
        hi = Decimal(1)
        while self.value(hi)[0] >= target_dirty:
            hi *= 2
            if hi > 10**6:
                raise YieldError("price is too low to be matched by any finite yield")

        y = min(max(guess, lo), hi)
        method = "start"
        for _ in range(200):
            pv, d1, _, _ = self.value(y)
            f = CTX.subtract(pv, target_dirty)
            if trace is not None:
                trace.append({"y": y, "price_error": f, "slope": d1, "step": method})
            if f > 0:
                lo = y
            else:
                hi = y
            if abs(f) <= _TOL * target_dirty or CTX.subtract(hi, lo) <= _TOL:
                return y
            step_ok = d1 != 0
            y_new = CTX.subtract(y, CTX.divide(f, d1)) if step_ok else y
            method = "newton"
            if not step_ok or not (lo < y_new < hi):
                y_new = CTX.divide(CTX.add(lo, hi), 2)
                method = "bisection"
            y = y_new
        raise YieldError("yield solver did not converge in 200 iterations")


@dataclass(frozen=True)
class Analytics:
    settlement: date
    yield_: Decimal
    clean: Decimal
    dirty: Decimal
    accrued: Decimal
    macaulay_duration: Decimal
    modified_duration: Decimal
    convexity: Decimal
    dv01: Decimal  # price change per 100 outstanding for a 1bp fall in yield
    price_yield_elasticity: Decimal  # (dP/P)/(dy/y) = -D_mod * y
    ex_coupon: bool

    def as_dict(self) -> dict[str, str | bool]:
        return {
            "settlement": self.settlement.isoformat(),
            "yield": str(self.yield_),
            "clean_price": str(self.clean),
            "dirty_price": str(self.dirty),
            "accrued_interest": str(self.accrued),
            "macaulay_duration": str(self.macaulay_duration),
            "modified_duration": str(self.modified_duration),
            "convexity": str(self.convexity),
            "dv01": str(self.dv01),
            "price_yield_elasticity": str(self.price_yield_elasticity),
            "ex_coupon": self.ex_coupon,
        }


def _kernel(bond: Bond, settlement: date) -> _Kernel:
    return _Kernel.of(bond.flows(settlement))


def accrued_interest(bond: Bond, settlement: date) -> Decimal:
    return to_decimal(bond.flows(settlement).accrued)


def dirty_price(bond: Bond, settlement: date, y: Decimal | str | float) -> Decimal:
    return _kernel(bond, settlement).value(to_decimal(str(y)))[0]


def clean_price(bond: Bond, settlement: date, y: Decimal | str | float) -> Decimal:
    k = _kernel(bond, settlement)
    return CTX.subtract(k.value(to_decimal(str(y)))[0], k.accrued)


def yield_from_clean(bond: Bond, settlement: date, clean: Decimal | str | float) -> Decimal:
    k = _kernel(bond, settlement)
    target = CTX.add(to_decimal(str(clean)), k.accrued)
    guess = to_decimal(bond.ts.coupon_rate) if bond.ts.coupon_rate > 0 else Decimal("0.05")
    return k.solve(target, guess)


def analytics(bond: Bond, settlement: date, y: Decimal | str | float) -> Analytics:
    k = _kernel(bond, settlement)
    yd = to_decimal(str(y))
    pv, d1, d2, tw = k.value(yd)
    mod = CTX.divide(CTX.minus(d1), pv)
    return Analytics(
        settlement=settlement,
        yield_=yd,
        clean=CTX.subtract(pv, k.accrued),
        dirty=pv,
        accrued=k.accrued,
        macaulay_duration=CTX.divide(tw, pv),
        modified_duration=mod,
        convexity=CTX.divide(d2, pv),
        dv01=CTX.multiply(CTX.minus(d1), ONE_BP),
        price_yield_elasticity=CTX.minus(CTX.multiply(mod, yd)),
        ex_coupon=bond.flows(settlement).ex_coupon,
    )


@dataclass(frozen=True)
class WorstYield:
    yield_: Decimal
    workout_date: date
    workout_price: Decimal  # % of outstanding repaid at the workout date
    yield_to_maturity: Decimal


def yield_to_worst(bond: Bond, settlement: date, clean: Decimal | str | float) -> WorstYield:
    """Minimum of yield-to-maturity and yield-to-call over all future call dates."""
    clean_d = to_decimal(str(clean))
    ytm = yield_from_clean(bond, settlement, clean_d)
    best = WorstYield(ytm, bond.periods[-1].accrual_end, to_decimal(bond.ts.redemption), ytm)
    for call_date, call_price in bond.call_dates_after(settlement):
        k = _Kernel.of(bond.flows(settlement, redeem_at=call_date, redeem_price=call_price))
        ytc = k.solve(CTX.add(clean_d, k.accrued), ytm)
        if ytc < best.yield_:
            best = WorstYield(ytc, call_date, to_decimal(call_price), ytm)
    return best


@dataclass(frozen=True)
class CashFlow:
    payment_date: date
    amount: Decimal  # per 100 outstanding
    time: Decimal  # years from settlement (bond day count)
    discount_factor: Decimal
    present_value: Decimal


def cash_flows(bond: Bond, settlement: date, y: Decimal | str | float) -> list[CashFlow]:
    """Each future cash flow with its discount factor and present value at ``y``.

    The present values sum to the dirty price (tested), which makes the
    pricing formula visible flow by flow.
    """
    fs = bond.flows(settlement)
    k = _Kernel.of(fs)
    yd = to_decimal(str(y))
    out = []
    for d, a, t in zip(fs.payment_dates, k.amounts, k.times, strict=True):
        df = k.df(yd, t)
        out.append(CashFlow(d, a, t, df, CTX.multiply(a, df)))
    return out
