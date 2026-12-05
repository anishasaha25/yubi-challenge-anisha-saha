**Submission Header:** Problem 1 – High-Precision Bond Pricing Engine
**Candidate Name:** Anisha Saha
**Institution & Roll Identifier:** VIT Chennai | 23BCE1541
**GitHub Repository Link:** https://github.com/anishasaha25/yubi-challenge-anisha-saha
**Target Commit Hash:** `bb604275dc09b0648c84316c262fe3ad5978e748` (code freeze; the next commit only fills in this header)

## 1. Problem Definition
Turn a term sheet and market data into price, yield and risk that are deterministic, convention-exact and fast enough to revalue books every tick. Convention errors (day counts, stubs, month-end rolls, ex-coupon, amortisation, calls) give plausible but wrong prices, so correctness must be proven against independent and official numbers.

## 2. Solution Approach with Use Case
1. A desk submits a JSON term sheet; strict validation rejects bad input.
2. The engine compiles it once into an exact cash-flow schedule.
3. Given settlement and a price or yield, it returns clean/dirty price, accrued, yield-to-maturity and to-worst, duration, convexity, DV01 and Z-spread over a bootstrapped curve.
4. The vectorised engine reprices whole books per tick.
5. From fill data it estimates the price elasticity of demand.

**Trade-off:** two engines: exact (rational and 50-digit Decimal) for auditability, float64 for throughput, with parity enforced by tests.

## 3. User Interface
Browser workbench (`make serve`), opening on a real G-Sec at its official RBI auction price: live yield slider, cash flows shrinking to present values, price–yield curve with duration tangent; a Mathematics view working every formula on the selected bond (including each Newton iteration); a Real-data view; live benchmark and random-bond self-check. Also a CLI and REST API.

## 4. System Architecture & Technical Approach
**Formulation:** Dirty = Σ CFₖ(1+y/m)^(−m·Tₖ), Tₖ accumulated per period with each coupon's reference period; the first interval uses *DSC = E − A*. The US Treasury method discounts the current period's fraction τ with simple interest: ÷(1+τy/m).
- **Exactness:** day-count fractions and cash flows are `Fraction`s; only discounting is inexact, in a private 50-digit Decimal context.
- **Yield solver:** Newton inside a bisection bracket; price is strictly decreasing and convex in yield, so the root is unique.
- **Vectorised engine:** flat (CSR) cash-flow arrays priced with `np.add.reduceat` and a per-bond safeguarded Newton; no padding waste mixing bills with 40-year bonds.
- **Curve:** closed-form par bootstrap, log-linear discount factors.
- **Demand:** ln Q = a − ε·ln(P/P\*) via OLS with HC1-robust intervals; optimal price P\*·ε/(ε−1).

## 5. Invariants, Concurrency & Edge Conditions
**Real market data** (official sources, stored with provenance in `data/real/`):
- **US Treasury:** all 1,532 fixed-rate Note/Bond auctions, 2004–2026: **1,530 official prices reproduced to the 6th decimal**, the rest within 0.000001.
- **RBI:** 18 G-Sec auction price/yield pairs (2028–2076, incl. a green bond): **all within published precision**, 17 yields exact to 4 decimals.

**Property tests on generated bonds:** yield round trip to 1e-25; price strictly decreasing and convex; duration and convexity match finite differences; par at 100 on coupon dates; principal conserved; unique yield; vectorised within 1e-9 of exact.

**QuantLib 1.44 oracle** (about 1e-12) on price, accrued, yield, risk, schedules and all seven day counts.

**Edge cases:** 30/360 zero-day intervals; settlement on coupon date, at maturity or before issue; stubs shorter than the ex-coupon period; yields at or below −m; month-end rolls; NaN prices (flagged); arbitrage curves (rejected).

**Determinism:** exact output bit-identical on amd64 and arm64; immutable objects; parallel compilation matches serial.

## 6. Empirical Benchmarks
10-CPU arm64, Python 3.12.16, NumPy 2.5.5; 20,000 seeded synthetic bonds across all conventions (52.5 cash flows each).

| Stage | Throughput |
|---|---|
| Price | 3.6M bonds/s (same at 1M) |
| Yield (100% converged, max error 1.5e-13) | 330k bonds/s |
| Full risk | 2.9M bonds/s |
| Exact compile | 9.1k bonds/s |

Single bond: exact price p50 1.0 ms / p99 10.9 ms; vectorised yield p50 108 µs. Cold Docker `make run`: about 90 s.

## 7. Trade-Off Analysis & Scalability Limits
Exact compilation is about 1,000× slower than the kernel but runs once per bond; pricing is memory-bandwidth-bound. **At 10× scale (200k bonds)** compiling takes about 22 s. **Fixes:** cache schedules by term-sheet hash (they don't depend on settlement), a float compile path for bullet bonds, sharding, and Numba or GPU kernels past the bandwidth limit.

## 8. AI Assistance Audit Log
**Tool:** Claude (Anthropic) via Claude Code; full log in `docs/AI_AUDIT_LOG.md`.
- **Bug:** first-coupon time used `yf(settlement, next coupon)`; 30/360 isn't additive (78 + 13 ≠ 90 days), so prices missed QuantLib by up to 0.063. Fixed with DSC = E − A.
- **Wrong assumption:** the AI applied the street convention to US Treasury auctions. Real data showed new issues matching but reopenings missing; the Treasury formula (31 CFR 356 App. B) uses simple interest for the partial period. Added `yield_method: TREASURY`.
- **Hallucination:** a claimed QuantLib 30/360 US rule-order difference that excluded cases from testing; the real library disproved it.
