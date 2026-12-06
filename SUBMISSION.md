# Submission

**Submission Header:** Problem 1 – High-Precision Bond Pricing Engine  
**Candidate Name:** Anisha Saha  
**Institution & Roll Identifier:** Vellore Institute of Technology | 23BCE1541  
**GitHub Repository Link:** [yubi-challenge-anisha-saha](https://github.com/anishasaha25/yubi-challenge-anisha-saha)  
**Target Commit Hash:** `e4b44b2b5dd587fd403ec9d9ddd505aac362d6af`

---

## 1. Problem Definition

Price fixed-income term sheets deterministically and quickly while respecting day counts, stubs, coupon schedules, ex-coupon rules, amortisation, and calls. Convention errors can produce plausible but wrong prices, so results are checked against independent and official figures.

## 2. Solution Approach with Use Case

1. A desk submits a JSON term sheet; strict validation rejects bad input.
2. The engine compiles it once into an exact cash-flow schedule.
3. Given settlement and a price or yield, it returns clean and dirty prices, accrued interest, yield-to-maturity and yield-to-worst, duration, convexity, DV01, and Z-spread over a bootstrapped curve.
4. The vectorised engine reprices whole books per tick.
5. From fill data, it estimates price elasticity of demand.

**Decision trade-off:** Two engines balance auditability and throughput: exact rational arithmetic with 50-digit `Decimal` for reference pricing, and float64 for book repricing. Tests enforce parity.

## 3. User Interface Design

The `make serve` browser workbench opens on an RBI G-Sec auction price. It offers a live yield slider, present-valued cash-flow and price-yield charts, coupon schedule, step-by-step mathematics, official-data views, benchmark and random-bond checks. A CLI and REST API are also available.

## 4. System Architecture & Technical Approach

- **Pricing formulation:** Dirty price = Σ CFₖ(1+y/m)^(−m·Tₖ), with Tₖ accumulated per period using each coupon's reference period. The first interval uses *DSC = E − A*. The US Treasury method discounts the current period's fraction τ with simple interest: ÷(1+τy/m).
- **Exactness:** Day-count fractions and cash flows are `Fraction` values; only discounting is inexact, within a private 50-digit `Decimal` context.
- **Yield solver:** Newton iteration inside a bisection bracket. Price is strictly decreasing and convex in yield, so the root is unique.
- **Vectorised engine:** Flat CSR cash-flow arrays use `np.add.reduceat` and per-bond safeguarded Newton, avoiding padding waste across bills and 40-year bonds.
- **Curve:** Closed-form par bootstrap with log-linear discount factors.
- **Demand:** ln Q = a − ε·ln(P/P*) via OLS with HC1-robust intervals; optimal price is P*·ε/(ε−1).

## 5. Invariants, Concurrency & Edge Conditions

- **US Treasury:** All 1,532 fixed-rate Note/Bond auctions from 2004–2026; 1,530 official prices reproduced to six decimals, and the other two within 0.000001.
- **RBI:** 18 G-Sec auction price/yield pairs (2028–2076, including a green bond); all within published precision, with 17 yields exact to four decimals.
- **Generated-bond properties:** Yield round trip to 1e-25; price decreases and is convex; duration and convexity match finite differences; par bonds price at 100 on coupon dates; principal is conserved; positive prices have unique yields; vectorised results are within 1e-9 of exact.
- **QuantLib 1.44 oracle:** About 1e-12 parity on price, accrued interest, yield, risk, schedules, and all seven day counts.
- **Edge cases:** 30/360 zero-day periods; settlement on coupon, maturity, or pre-issue dates; short stubs versus ex-coupon windows; yields ≤ −m; month-end rolls; NaN prices; arbitrage curves.
- **Determinism:** Exact output is bit-identical on amd64 and arm64; objects are immutable; parallel compilation matches serial.

## 6. Empirical Benchmarks & Performance Metrics

**Environment:** 10-CPU arm64, Python 3.12.16, NumPy 2.5.5; 20,000 seeded synthetic bonds across all conventions, averaging 52.5 cash flows each.

| Stage | Throughput / result |
|---|---:|
| Price | 3.6M bonds/s (same at 1M) |
| Yield | 330k bonds/s; 100% converged, max error 1.5e-13 |
| Full risk | 2.9M bonds/s |
| Exact compile | 9.1k bonds/s |

Single-bond timings: exact price p50 1.0 ms / p99 10.9 ms; vectorised yield p50 108 µs. Cold Docker `make run`: about 90 s.

## 7. Trade-Off Analysis & Scalability Limits

Compilation is about 1,000× slower than pricing but runs once per bond; pricing is memory-bandwidth-bound. At 10× scale (200k bonds), compilation takes about 22 s. Mitigations: cache schedules by term-sheet hash, add a float path for bullet bonds, shard work, and use Numba or GPU kernels beyond bandwidth limits.

## 8. AI Assistance Audit Log (Mandatory)

- **Tool:** Claude (Anthropic) via Claude Code; full log in `docs/AI_AUDIT_LOG.md`.
- **Bug:** Using `yf(settlement, next coupon)` for first-coupon time broke non-additive 30/360 (78 + 13 ≠ 90), causing up to 0.063 price error versus QuantLib. Fixed with DSC = E − A.
- **Wrong assumption:** AI applied street convention to US Treasury auctions. New issues matched, but reopenings did not; 31 CFR 356 App. B uses simple interest for the partial period. Added `yield_method: TREASURY`.
- **Hallucination:** A claimed QuantLib 30/360 US rule-order difference led to excluding cases from testing; the real library disproved it.
