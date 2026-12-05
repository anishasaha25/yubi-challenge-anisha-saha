**Submission Header:** Problem 1 – High-Precision Bond Pricing Engine
**Candidate Name:** Anisha Saha
**Institution & Roll Identifier:** VIT Chennai | 23BCE1541
**GitHub Repository Link:** https://github.com/anishasaha25/yubi-challenge-anisha-saha
**Target Commit Hash:** `753a508a829ac65e4099d65884057dd4bb8cf7be` (code freeze; the next commit only fills in this header)

## 1. Problem Definition
Turn a term sheet and a quote into price, yield and risk that are deterministic, convention-exact, and fast enough to revalue books every tick. Convention errors (day counts, stubs, month-end rolls, ex-coupon, amortisation, calls) give plausible but wrong prices.

## 2. Solution Approach with Use Case
1. A desk submits a JSON term sheet. Strict validation rejects bad input up front.
2. The engine compiles it once into an exact cash-flow schedule.
3. Given a settlement date and a price or yield, it returns clean and dirty price, accrued interest, yield-to-maturity and yield-to-worst, duration, convexity, DV01, and Z-spread over a bootstrapped curve.
4. The vectorised engine reprices books per tick.
5. From fill data, it estimates the price elasticity of demand.

**Trade-off:** two engines: exact (rational and 50-digit Decimal) for auditability, float64 for throughput, with parity enforced by tests.

## 3. User Interface
Browser workbench (`make serve`): price any bond with a live yield slider, cash flows shrinking to present values, and the price–yield curve with its duration tangent; plus the sample book, a live benchmark and a live random-bond self-check. Also a CLI and REST API.

## 4. System Architecture & Technical Approach
**Formulation (ICMA street convention):** Dirty = Σ CFₖ(1+y/m)^(−m·Tₖ). Tₖ adds up day-count fractions period by period, each using its coupon's reference period; the first interval uses *DSC = E − A*.
- **Exactness:** day-count fractions and cash flows are `Fraction`s. Only discounting is inexact, and it runs in a private 50-digit Decimal context.
- **Yield solver:** Newton inside a bisection bracket; price is strictly decreasing and convex in yield, so the root is unique and convergence guaranteed.
- **Vectorised engine:** a flat (CSR) cash-flow array priced with `np.add.reduceat`, and a per-bond safeguarded Newton. No padding waste when bills share a book with 40-year bonds.
- **Curve:** closed-form par bootstrap; log-linear discount factors stay positive.
- **Demand:** ln Q = a − ε·ln(P/P\*) via OLS with HC1-robust intervals; revenue-optimal price P\*·ε/(ε−1).

## 5. Invariants, Concurrency & Edge Conditions
**Tested on generated bonds (Hypothesis plus seeded sweeps):** yield round trip to 1e-25; price strictly decreasing and convex in yield; duration and convexity match finite differences; par bonds price at exactly 100 on coupon dates; principal is conserved; every positive price has one yield; bit-identical reruns; vectorised engine within 1e-9 of exact.

**QuantLib 1.44 oracle** (about 1e-12): price, accrued, yield, duration, convexity, schedules, all seven day counts.

**Edge cases tested:** 30/360 zero-day intervals; settlement on a coupon date, at maturity or before issue; stubs shorter than the ex-coupon period; negative yields and yields at or below −m; February and month-end rolls; NaN or negative prices (flagged); arbitrage curves (rejected).

**Determinism and concurrency:** exact-engine output is bit-identical on amd64 and arm64 (verified in Docker); objects are immutable; parallel compilation matches serial exactly.

## 6. Empirical Benchmarks
10-CPU arm64 machine, Python 3.12.16, NumPy 2.5.5; 20,000 seeded synthetic bonds across all conventions (52.5 cash flows each on average).

| Stage | Throughput |
|---|---|
| Price | 3.6M bonds/s (same at 1M bonds) |
| Yield (100% converged, max error 1.5e-13) | 330k bonds/s |
| Full risk | 2.9M bonds/s |
| Exact compile | 9.1k bonds/s |

Single bond: exact price p50 1.0 ms / p99 10.9 ms; vectorised yield p50 108 µs / p99 146 µs (about 2,900× faster per bond). A cold `make run` in Docker takes 86 s.

## 7. Trade-Off Analysis & Scalability Limits
Exact compilation is about 1,000× slower than the kernel but runs once per bond; pricing is memory-bandwidth-bound. **At 10× scale (200k bonds),** compiling takes about 22 s, blocking repricing. **Fixes:** cache schedules by term-sheet hash (they don't depend on settlement), add a float compile path for bullet bonds, shard books across workers, and use Numba or a GPU past the bandwidth limit.

## 8. AI Assistance Audit Log
**Tool:** Claude (Anthropic) via Claude Code; full log in `docs/AI_AUDIT_LOG.md`.
- **Bug:** generated code discounted the first coupon over `yf(settlement, next coupon)`. 30/360 isn't additive (13 Mar → 31 May is 78 days, 31 May → 13 Jun is 13, the period is 90), so prices differed from QuantLib by up to 0.063. The randomized oracle test isolated it; fixed with DSC = E − A plus a regression test.
- **Hallucination:** the AI claimed QuantLib orders the 30/360 US February rules differently and excluded those cases from testing. The real library disproved it; the exclusion was removed.
- **Edge case:** Hypothesis found the ex-coupon check wrongly assumed the ex-date lies inside the accrual period; fixed.
