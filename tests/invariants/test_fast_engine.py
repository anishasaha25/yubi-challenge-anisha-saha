"""Vectorised engine: numerical parity with the exact engine, robustness, determinism."""

import hashlib
import random
from datetime import date

import numpy as np
import pytest
from hypothesis import given

from bondengine import fast, pricing
from bondengine.bond import Bond
from bondengine.synthetic import random_book, settlement_inside
from tests.strategies import bond_settlement, yields

SETTLE = date(2026, 12, 7)


@pytest.fixture(scope="module")
def book_and_bonds():
    sheets = [t for t in random_book(1500, seed=3) if t.issue_date <= SETTLE < t.maturity_date]
    bonds = [Bond(t) for t in sheets]
    return fast.compile_book(bonds, SETTLE), bonds


@given(bond_settlement(), yields)
def test_single_bond_parity_with_exact_engine(bs, y):
    ts, s = bs
    b = Bond(ts)
    book = fast.compile_book([b], s)
    exact = pricing.analytics(b, s, y)
    r = fast.risk(book, np.array([float(y)]))
    assert abs(r["clean"][0] - float(exact.clean)) <= 1e-9 * max(1.0, float(exact.dirty))
    assert abs(r["modified_duration"][0] - float(exact.modified_duration)) <= 1e-9 * max(
        1.0, float(exact.modified_duration)
    )
    assert abs(r["convexity"][0] - float(exact.convexity)) <= 1e-8 * max(1.0, float(exact.convexity))


def test_book_parity_and_round_trip(book_and_bonds):
    book, bonds = book_and_bonds
    rng = np.random.default_rng(1)
    y = rng.uniform(-0.01, 0.2, book.size)
    clean = fast.clean_prices(book, y)
    # exact engine on a deterministic sample of the book
    for i in range(0, book.size, 37):
        ex = float(pricing.clean_price(bonds[i], SETTLE, repr(float(y[i]))))
        assert abs(ex - clean[i]) <= 1e-9 * max(1.0, abs(ex)), bonds[i].id
    y_back, ok = fast.solve_yields(book, clean)
    assert ok.all()
    assert np.max(np.abs(y_back - y)) < 1e-11


def test_solver_flags_unpriceable_inputs(book_and_bonds):
    book, _ = book_and_bonds
    clean = fast.clean_prices(book, np.full(book.size, 0.05))
    clean[0] = np.nan
    clean[1] = -10.0 - book.accrued[1]  # dirty price <= 0
    y, ok = fast.solve_yields(book, clean)
    assert not ok[0] and not ok[1] and np.isnan(y[0]) and np.isnan(y[1])
    assert ok[2:].all()


def test_extreme_but_valid_yields_converge(book_and_bonds):
    book, _ = book_and_bonds
    for level in (-0.015, 0.0, 0.45):
        y = np.full(book.size, level)
        y_back, ok = fast.solve_yields(book, fast.clean_prices(book, y))
        assert ok.all(), level
        assert np.max(np.abs(y_back - y)) < 1e-10


def test_price_monotone_in_yield_vectorised(book_and_bonds):
    book, _ = book_and_bonds
    p1 = fast.dirty_prices(book, np.full(book.size, 0.05))
    p2 = fast.dirty_prices(book, np.full(book.size, 0.0501))
    assert np.all(p2 < p1)


def test_tiling_is_exact(book_and_bonds):
    book, _ = book_and_bonds
    y = np.linspace(0.0, 0.1, book.size)
    big = fast.tile(book, 3)
    np.testing.assert_array_equal(fast.clean_prices(big, np.tile(y, 3)), np.tile(fast.clean_prices(book, y), 3))


def test_parallel_compile_is_bitwise_identical_to_serial():
    sheets = [t for t in random_book(600, seed=9) if t.issue_date <= SETTLE < t.maturity_date]
    serial = fast.compile_book([Bond(t) for t in sheets], SETTLE)
    par = fast.compile_book_parallel(sheets, SETTLE, workers=2, chunk=100)
    assert serial.ids == par.ids
    for f in ("amounts", "times", "owner", "offsets", "accrued", "m"):
        np.testing.assert_array_equal(getattr(serial, f), getattr(par, f))


def test_fast_engine_is_deterministic(book_and_bonds):
    book, _ = book_and_bonds
    y = np.random.default_rng(5).uniform(0, 0.1, book.size)
    h = {hashlib.sha256(fast.risk(book, y)["clean"].tobytes()).hexdigest() for _ in range(3)}
    assert len(h) == 1


def test_seeded_sweep_round_trip_exact_engine():
    """Realistic long-dated sweep (complements Hypothesis, which favours small cases)."""
    rng = random.Random(2026)
    for ts in random_book(120, seed=77):
        b = Bond(ts)
        s = settlement_inside(ts, rng)
        if not any(t > 0 for t in b.flows(s).times):
            continue
        y = f"{rng.uniform(-0.01, 0.2):.6f}"
        clean = pricing.clean_price(b, s, y)
        assert abs(pricing.yield_from_clean(b, s, clean) - pricing.to_decimal(y)) < pricing.to_decimal("1e-25")
