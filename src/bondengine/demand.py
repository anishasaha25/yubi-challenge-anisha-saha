"""Price elasticity of demand for a bond.

Model (constant elasticity, quoted relative to the engine's fair value P*):

    Q(P) = A * (P / P*) ** (-eps)       <=>   ln Q = a - eps * ln(P / P*) + noise

``eps`` is estimated by OLS on observed (price, fair value, quantity) triples,
e.g. RFQ fills or primary-issue bids, with a heteroskedasticity-robust (HC1)
standard error, so the confidence interval stays honest when fill sizes are
noisier at some price levels.

Two quantities that matter to a desk follow from it:

* clearing price for a target size Q:   P = P* * (A / Q) ** (1 / eps)
* revenue-optimal markup over P* for a seller with zero marginal cost on a
  constant-elasticity curve (Lerner rule):  P / P* = eps / (eps - 1), eps > 1.

Linking to the pricing engine: since dlnP/dlny = -D_mod * y, the elasticity of
demand with respect to *yield* is  eps_y = eps * D_mod * y. Long-duration bonds
therefore have demand that is more yield-sensitive for the same price
elasticity.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

Z_95 = 1.959963984540054  # standard normal 97.5% quantile


@dataclass(frozen=True)
class DemandModel:
    log_a: float
    elasticity: float  # eps > 0 means demand falls as price rises
    std_err: float
    ci95: tuple[float, float]
    r_squared: float
    n_obs: int

    def quantity(self, rel_price: np.ndarray | float) -> np.ndarray:
        rel = np.asarray(rel_price, dtype=np.float64)
        if np.any(rel <= 0):
            raise ValueError("relative price must be positive")
        return np.exp(self.log_a - self.elasticity * np.log(rel))

    def clearing_rel_price(self, quantity: float) -> float:
        """Price relative to fair value at which expected demand equals ``quantity``."""
        if quantity <= 0:
            raise ValueError("quantity must be positive")
        if self.elasticity <= 0:
            raise ValueError("clearing price is undefined for non-negative demand slope")
        return float(np.exp((self.log_a - np.log(quantity)) / self.elasticity))

    def optimal_markup(self) -> float:
        """Revenue-optimal price relative to fair value, eps / (eps - 1)."""
        if self.elasticity <= 1:
            raise ValueError("optimal markup is unbounded for inelastic demand (eps <= 1)")
        return self.elasticity / (self.elasticity - 1.0)

    def as_dict(self) -> dict[str, float | int | list[float]]:
        return {
            "elasticity": self.elasticity,
            "std_err": self.std_err,
            "ci95": list(self.ci95),
            "r_squared": self.r_squared,
            "n_obs": self.n_obs,
            "log_a": self.log_a,
        }


def fit_constant_elasticity(
    prices: np.ndarray, fair_values: np.ndarray, quantities: np.ndarray
) -> DemandModel:
    p = np.asarray(prices, dtype=np.float64)
    f = np.asarray(fair_values, dtype=np.float64)
    q = np.asarray(quantities, dtype=np.float64)
    if not (p.shape == f.shape == q.shape) or p.ndim != 1:
        raise ValueError("prices, fair_values and quantities must be 1-D arrays of equal length")
    if len(p) < 3:
        raise ValueError("need at least 3 observations")
    if np.any(p <= 0) or np.any(f <= 0) or np.any(q <= 0):
        raise ValueError("prices, fair values and quantities must be positive")
    if not (np.all(np.isfinite(p)) and np.all(np.isfinite(f)) and np.all(np.isfinite(q))):
        raise ValueError("inputs must be finite")
    x = np.log(p / f)
    yv = np.log(q)
    xc = x - x.mean()
    sxx = float(xc @ xc)
    if sxx <= 1e-18:
        raise ValueError("no price variation: elasticity is not identifiable")
    slope = float(xc @ (yv - yv.mean())) / sxx
    intercept = float(yv.mean() - slope * x.mean())
    resid = yv - intercept - slope * x
    n = len(p)
    # HC1 robust variance of the slope
    var = n / (n - 2) * float(np.sum(xc**2 * resid**2)) / sxx**2
    se = float(np.sqrt(var))
    sst = float(np.sum((yv - yv.mean()) ** 2))
    r2 = 1.0 - float(resid @ resid) / sst if sst > 0 else 1.0
    eps = -slope
    return DemandModel(
        log_a=intercept,
        elasticity=eps,
        std_err=se,
        ci95=(eps - Z_95 * se, eps + Z_95 * se),
        r_squared=r2,
        n_obs=n,
    )


def yield_elasticity_of_demand(price_elasticity: float, modified_duration: float, y: float) -> float:
    """Chain rule: dlnQ/dlny = (dlnQ/dlnP)(dlnP/dlny) = (-eps)(-D_mod y)."""
    return price_elasticity * modified_duration * y


def simulate_rfqs(
    n: int,
    elasticity: float,
    fair_value: float = 100.0,
    base_size: float = 50.0,
    price_spread: float = 0.01,
    noise: float = 0.25,
    seed: int = 7,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Synthetic RFQ fills with a known elasticity (seeded, deterministic)."""
    rng = np.random.default_rng(seed)
    rel = np.exp(rng.normal(0.0, price_spread, n))
    prices = fair_value * rel
    q = base_size * rel ** (-elasticity) * np.exp(rng.normal(0.0, noise, n))
    return prices, np.full(n, fair_value), q
