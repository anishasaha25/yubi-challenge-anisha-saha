"""Market-data layer: par-curve bootstrapping, curve pricing and Z-spread.

The curve is bootstrapped from par yields of a benchmark (e.g. the G-Sec par
curve) on a regular coupon grid, solving each discount factor in closed form:

    1 = (c_n/f) * sum_{i<n} DF_i + (1 + c_n/f) * DF_n
 => DF_n = (1 - (c_n/f) * sum_{i<n} DF_i) / (1 + c_n/f)

so there is no iterative root-finding and the round-trip invariant (every input
par instrument reprices to exactly par) holds to machine precision.

Interpolation is linear in log discount factor (piecewise-flat forwards):
local, so moving one quote does not ripple across the curve, and DF(t) > 0
always holds. Beyond the last node the last forward is extended flat.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

import numpy as np

from .bond import Bond, FlowSet
from .conventions.daycount import DayCount, year_fraction


@dataclass(frozen=True)
class ZeroCurve:
    times: np.ndarray  # strictly increasing, > 0, years (ACT/365F)
    log_dfs: np.ndarray

    def __post_init__(self) -> None:
        if len(self.times) == 0 or np.any(np.diff(self.times) <= 0) or self.times[0] <= 0:
            raise ValueError("curve times must be positive and strictly increasing")
        if not np.all(np.isfinite(self.log_dfs)):
            raise ValueError("curve discount factors must be finite and positive")

    def log_df(self, t: np.ndarray | float) -> np.ndarray:
        t = np.asarray(t, dtype=np.float64)
        if np.any(t < 0):
            raise ValueError("curve time must be non-negative")
        x = np.concatenate(([0.0], self.times))
        y = np.concatenate(([0.0], self.log_dfs))
        inside = np.interp(t, x, y)
        last_fwd = (y[-1] - y[-2]) / (x[-1] - x[-2])
        return np.where(t > x[-1], y[-1] + last_fwd * (t - x[-1]), inside)

    def df(self, t: np.ndarray | float) -> np.ndarray:
        return np.exp(self.log_df(t))

    def zero_rate(self, t: np.ndarray | float) -> np.ndarray:
        """Continuously compounded zero rate."""
        t = np.asarray(t, dtype=np.float64)
        return -self.log_df(t) / t

    def forwards(self) -> np.ndarray:
        """Instantaneous forward on each node interval (piecewise constant)."""
        x = np.concatenate(([0.0], self.times))
        y = np.concatenate(([0.0], self.log_dfs))
        return -np.diff(y) / np.diff(x)

    @classmethod
    def bootstrap_par(
        cls, tenors: Sequence[float], par_yields: Sequence[float], frequency: int = 2
    ) -> ZeroCurve:
        """Bootstrap from par yields at ``tenors`` (years).

        Tenors shorter than one coupon period are treated as money-market
        (simple-interest) instruments. Longer tenors must lie on the coupon
        grid (multiples of 1/frequency); par yields are linearly interpolated
        onto the grid points in between.
        """
        tenors_a = np.asarray(tenors, dtype=np.float64)
        pars = np.asarray(par_yields, dtype=np.float64)
        if tenors_a.shape != pars.shape or len(tenors_a) == 0:
            raise ValueError("tenors and par_yields must be non-empty and the same length")
        if np.any(np.diff(tenors_a) <= 0) or tenors_a[0] <= 0:
            raise ValueError("tenors must be positive and strictly increasing")
        if frequency not in (1, 2, 4, 12):
            raise ValueError("frequency must be 1, 2, 4 or 12")
        dt = 1.0 / frequency
        short = tenors_a < dt - 1e-12
        times: list[float] = []
        log_dfs: list[float] = []
        for t, r in zip(tenors_a[short], pars[short], strict=True):
            times.append(float(t))
            log_dfs.append(-float(np.log1p(r * t)))

        long_t, long_r = tenors_a[~short], pars[~short]
        if len(long_t):
            steps = long_t * frequency
            if np.any(np.abs(steps - np.round(steps)) > 1e-9):
                raise ValueError("tenors of one period or more must lie on the coupon grid")
            n_max = int(round(steps[-1]))
            grid = np.arange(1, n_max + 1) * dt
            # flat extrapolation of the par curve below the first long tenor
            par_grid = np.interp(grid, long_t, long_r)
            annuity = 0.0
            for t, c in zip(grid, par_grid, strict=True):
                cpn = c / frequency
                dfn = (1.0 - cpn * annuity) / (1.0 + cpn)
                if dfn <= 0:
                    raise ValueError(f"bootstrapped discount factor at t={t} is not positive")
                annuity += dfn
                times.append(float(t))
                log_dfs.append(float(np.log(dfn)))
        order = np.argsort(times)
        return cls(np.asarray(times)[order], np.asarray(log_dfs)[order])


def curve_times(fs: FlowSet) -> np.ndarray:
    """Curve time of each cash flow: ACT/365F from settlement to *payment* date."""
    return np.array(
        [float(year_fraction(DayCount.ACT_365F, fs.settlement, d)) for d in fs.payment_dates],
        dtype=np.float64,
    )


@dataclass(frozen=True)
class CurvePrice:
    dirty: float
    clean: float
    z_spread: float


def price_on_curve(bond: Bond, settlement: date, curve: ZeroCurve, z_spread: float = 0.0) -> CurvePrice:
    fs = bond.flows(settlement)
    t = curve_times(fs)
    cf = np.array([float(a) for a in fs.amounts])
    dirty = float(np.sum(cf * curve.df(t) * np.exp(-z_spread * t)))
    return CurvePrice(dirty, dirty - float(fs.accrued), z_spread)


def z_spread(bond: Bond, settlement: date, curve: ZeroCurve, clean: float, tol: float = 1e-12) -> float:
    """Constant continuously-compounded spread over the zero curve matching ``clean``.

    PV(z) is strictly decreasing and convex, so Newton from z=0 inside a
    bisection bracket converges monotonically.
    """
    fs = bond.flows(settlement)
    t = curve_times(fs)
    cf = np.array([float(a) for a in fs.amounts])
    base = cf * curve.df(t)
    target = clean + float(fs.accrued)
    if target <= 0:
        raise ValueError("dirty price must be positive")
    if np.all(t == 0):
        raise ValueError("no cash flow after settlement has positive curve time")
    lo, hi, z = -1.0, 5.0, 0.0
    for _ in range(200):
        e = np.exp(-z * t)
        f = float(np.sum(base * e)) - target
        d = -float(np.sum(base * t * e))
        if f > 0:
            lo = z
        else:
            hi = z
        step = f / d if d != 0 else np.inf
        if abs(f) <= tol * target or abs(step) <= tol:
            return z
        nz = z - step
        z = nz if lo < nz < hi else 0.5 * (lo + hi)
    raise ValueError("z-spread solver did not converge")
