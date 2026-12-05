import numpy as np
import pytest

from bondengine.demand import fit_constant_elasticity, simulate_rfqs, yield_elasticity_of_demand


def test_recovers_true_elasticity():
    p, f, q = simulate_rfqs(2000, elasticity=45.0, seed=1)
    m = fit_constant_elasticity(p, f, q)
    assert m.ci95[0] < 45.0 < m.ci95[1]
    assert m.elasticity == pytest.approx(45.0, rel=0.05)


def test_confidence_interval_coverage_is_calibrated():
    """Across 300 independent seeds the 95% CI should cover the truth ~95% of the time."""
    hits = 0
    for seed in range(300):
        p, f, q = simulate_rfqs(200, elasticity=30.0, seed=seed)
        lo, hi = fit_constant_elasticity(p, f, q).ci95
        hits += lo < 30.0 < hi
    assert 0.91 <= hits / 300 <= 0.985


def test_clearing_price_inverts_demand_curve():
    p, f, q = simulate_rfqs(500, elasticity=20.0, seed=2)
    m = fit_constant_elasticity(p, f, q)
    rel = m.clearing_rel_price(35.0)
    assert float(m.quantity(rel)) == pytest.approx(35.0, rel=1e-12)
    assert m.optimal_markup() == pytest.approx(m.elasticity / (m.elasticity - 1))


def test_yield_elasticity_chain_rule():
    assert yield_elasticity_of_demand(50.0, 6.0, 0.07) == pytest.approx(21.0)


@pytest.mark.parametrize(
    "args",
    [
        ([100.0, 101.0], [100.0, 100.0], [10.0, 9.0]),  # < 3 observations
        ([100.0] * 5, [100.0] * 5, [1.0, 2, 3, 4, 5]),  # no price variation
        ([100.0, -1, 99], [100.0] * 3, [1.0, 2, 3]),  # negative price
        ([100.0, 101, 99], [100.0] * 3, [1.0, 0, 3]),  # zero quantity
        ([100.0, np.inf, 99], [100.0] * 3, [1.0, 2, 3]),
    ],
)
def test_invalid_inputs(args):
    with pytest.raises(ValueError):
        fit_constant_elasticity(*map(np.array, args))


def test_markup_undefined_for_inelastic_demand():
    p, f, q = simulate_rfqs(500, elasticity=0.5, seed=3, price_spread=0.1)
    m = fit_constant_elasticity(p, f, q)
    with pytest.raises(ValueError, match="inelastic"):
        m.optimal_markup()
