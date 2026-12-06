# Bondengine: a deterministic, high-throughput bond pricing engine

Yubi Engineering Campus Challenge, **Problem 1: High-Precision Bond Pricing Engine**.

bondengine takes a bond term sheet and market data and returns clean and dirty prices, accrued interest, yield, yield-to-worst, duration, convexity, DV01 and Z-spread. It has two engines that always agree:

| Engine | Arithmetic | Use |
|---|---|---|
| **Exact** (`pricing.py`) | Day counts as exact rationals, discounting in 50-digit `Decimal` | Single-bond pricing; ground truth |
| **Vectorised** (`fast.py`) | NumPy float64 over a flat cash-flow book | Repricing whole books on every market tick |

The tests prove that the two engines agree with each other (to 1e-9 or better) and with **QuantLib 1.44** as an independent oracle, across every supported convention.

**Checked against real market data.** The engine reproduces official figures from two sovereign issuers:

| Source | What is checked | Result |
|---|---|---|
| **US Treasury** auctions (TreasuryDirect API), all 1,532 fixed-rate Note and Bond auctions from Sep 2004 to Nov 2026 | Price each bond at its official high yield and compare with the officially published price (6 decimals) | **1,530 exact to the last digit**; the other 2 are within 0.000001 (exact half-unit ties) |
| **Reserve Bank of India** G-Sec auction results (public press releases), 18 price/yield pairs across 9 securities, 2028–2076 maturities, including a sovereign green bond | Solve the yield from the official price; price at the official yield | **18 / 18 within published precision**; 17 yields match RBI to all 4 decimals |
| **US Treasury** daily par yield curve | Bootstrapped into a zero curve; every input reprices to par | Used for Z-spreads of the real US bonds |

Matching the Treasury taught the engine something: Treasury auction prices use **simple** interest for the partial first period (31 CFR 356, Appendix B), not the compound street convention. That is now a term-sheet option (`yield_method: TREASURY`). See [Real market data](#real-market-data).

---

## One-command run

```bash
make run            # docker build (pinned) + test suite + sample book + benchmarks
```

This builds the pinned image and runs `scripts/run_all.sh`:
1. The full test suite: 156 tests, covering unit, invariant, QuantLib oracle and API tests. The property tests run on about 3,000 generated bonds.
2. Prices the sample evaluation book in `data/sample/` and writes `out/report.json`.
3. Runs the benchmarks and writes `out/bench.json`.

Verified with Docker 29.10 on a 10-CPU Apple Silicon laptop: a **cold** `make run` (pull, build and run with nothing cached) takes **86 s** in total, and a warm run about 41 s, inside the 3-minute limit. The image was also built and run for **linux/amd64**: all tests pass there too.

Without Docker you need [uv](https://docs.astral.sh/uv/). This gives the same run against the same lockfile:

```bash
make local
```

Other targets: `make test`, `make test-thorough` (1,500 examples per property), `make demo`, `make bench`, `make serve` (browser workbench and REST API), `make docker-serve` (production image).

---

## Browser workbench (for demos)

```bash
make serve            # then open http://127.0.0.1:8000
make docker-serve     # same, from the production Docker image
```

A single page served by the API itself, with no build step and no extra dependencies. It opens on a real Government of India bond at its latest official RBI auction price. It has six views:

| View | What it shows |
|---|---|
| **Price a bond** | Choose a real bond (RBI G-Secs and recent US Treasuries at their official auction prices) or an illustrative sample bond, or edit the term sheet as JSON; quote a clean price or a yield. Shows the full analytics, a **yield slider** that reprices live, a **cash-flow chart** (each payment and its present value, which add up to the dirty price), a **price–yield curve** with the duration tangent (the gap is convexity), and the coupon schedule with the current period highlighted. |
| **Mathematics** | Every formula the engine uses (day count, accrued interest, time to each payment, price, Newton yield solve, duration and convexity, curve bootstrap and Z-spread, demand elasticity), worked with the selected bond's own numbers, including each Newton iteration. Formulas are native MathML, so it works offline. |
| **Real data** | The US Treasury and RBI validations above, row by row, each RBI row linked to its official press release, plus the official US par curve and its bootstrapped zero rates. |
| **Sample book** | All 13 sample bonds priced, with yield-to-worst and Z-spreads over each currency's bootstrapped curve. Click a row to open it. |
| **Performance** | Runs the real benchmark on the machine, live. |
| **Correctness** | Generates fresh random bonds across every convention and checks the exact engine (yield round trip) and the vectorised engine against it, live; a new seed each run, or re-run a seed. |

---

## Real market data

```bash
uv run bondengine realdata --rows 5          # run both validations from data/real/
uv run python scripts/fetch_real_data.py     # rebuild data/real/ from the official sources (needs network)
```

| File in `data/real/` | Source | Contents |
|---|---|---|
| `us_treasury_auctions.json` | TreasuryDirect securities API (`/TA_WS/securities/search`) | 1,532 fixed-rate Note and Bond auctions since 2004-09-29 (the first with a 6-decimal price): CUSIP, coupon, dated, issue and maturity dates, official high yield and price |
| `us_treasury_par_yield_curve.csv` | home.treasury.gov daily par yield curve | Official par yields, 1 month to 30 years, for 2026 |
| `rbi_gsec_auctions.json` | rbi.org.in press releases | 9 G-Secs (coupon, maturity, issue date when published) and 20 official auction observations, each with links to its result and announcement releases |

Each file records its retrieval time, source URLs and SHA-256 hashes. The engine and tests never touch the network; they read these files.

How each source is used:
- **US Treasury.** Term sheet: ACT/ACT ICMA, semi-annual, end-of-month roll when maturity is month-end, accrual from the dated date, settlement on the issue date, `yield_method: TREASURY`. Price at the official yield, then round the dirty price and accrued interest separately to 6 decimals, as the Treasury does.
- **RBI.** Term sheet: 30/360, semi-annual coupons on the maturity day, Indian holiday calendar. Maturity and settlement dates come from the auction announcement; prices and yields from the auction result. For an older bond whose issue date isn't in the releases, accrual starts at the last coupon date before settlement, which gives the identical price.
- **No public trade sizes** exist for the demand-elasticity model, so it stays on simulated fills with a known elasticity, and says so wherever it appears.

---

## Execution flow

```
 term sheet (JSON) ──► TermSheet (pydantic, strict validation; bad input rejected here)
                          │
                          ▼
              schedule.build_periods          exact rationals, compiled ONCE per bond
   (stubs, EOM, BDC, ex-dates, amortisation, step-ups, calls, ICMA reference periods)
                          │
                          ▼
            Bond.flows(settlement) ──► FlowSet   single source of truth for what is paid, when
             (accrued, DSC = E − A, ex-coupon,      per 100 outstanding)
              ┌───────────┴──────────────┬─────────────────────────┐
              ▼                          ▼                         ▼
     pricing.py (exact)          fast.py (vectorised)        curve.py (market data)
     50-digit Decimal            CSR book: amounts/times/     par-curve bootstrap (closed form),
     safeguarded Newton          offsets; reduceat kernels;   log-linear DFs, Z-spread
     risk, YTW                   vectorised safeguarded Newton
              │                          │                         │
              └──────────► engine.py (service layer) ◄─────────────┘
                              │                  │
                       cli.py (CLI)       api.py (FastAPI REST)          demand.py: price elasticity
                                                                          of demand (OLS + HC1 CI)
```

**Design principle: compile once, reprice many.** Term sheets change rarely, but quotes change constantly. Schedules are built once, in exact arithmetic. After that, each market tick only runs a few fused NumPy passes over a flat array of cash flows, with no Python loop over bonds.

---

## Features

- **Day counts:** 30/360 (ISDA Bond Basis), 30E/360, 30/360 US (SIA, with the end-of-February rules), ACT/360, ACT/365F, ACT/ACT ISDA, and ACT/ACT ICMA (handling long and short stubs through notional reference periods).
- **Schedules:**
  - generated backward (short or long first stub) or forward (short or long last stub), or from an explicit first coupon date;
  - end-of-month roll;
  - dates computed from an anchor, so a 31st never decays to the 28th after February.
- **Business days:**
  - five rolling conventions: Following, Modified Following, Preceding, Modified Preceding, Unadjusted;
  - calendars: `NULL`, `WEEKENDS`, and `IN` (Indian fixed-date settlement holidays);
  - extra holidays can be added per term sheet.
- **Term-sheet features:**
  - zero-coupon bonds;
  - amortisation (coupons accrue on the outstanding notional);
  - coupon step-ups;
  - call schedules with yield-to-worst;
  - ex-coupon (record-date) periods with negative accrued interest;
  - redemption at a premium or discount.
- **Yield conventions:** periodic compounding at any frequency, or continuous compounding; street convention (compound, ICMA/SIFMA, Indian G-Secs) or US Treasury method (simple interest to the next coupon, 31 CFR 356 Appendix B).
- **Accrued interest and discounting:** the time to the next coupon is the period fraction minus the accrued fraction (SIA/ICMA *DSC = E − A*). This keeps 30/360 bonds consistent; see the [AI audit log](docs/AI_AUDIT_LOG.md).
- **Risk measures:**
  - Macaulay and modified duration;
  - convexity;
  - DV01;
  - price-yield elasticity (the percentage change in price for a percentage change in yield).
- **Market data:**
  - builds a zero curve from par yields (bootstrapping);
  - prices bonds off the curve;
  - solves for the Z-spread.
- **Price elasticity of demand:** a constant-elasticity demand model, Q = A·(P/P\*)^(−ε), fitted by OLS with a robust 95% confidence interval. From it the engine derives:
  - the price that clears a target size;
  - the revenue-optimal markup, ε/(ε−1);
  - the demand elasticity with respect to yield, ε·D_mod·y.

---

## CLI and REST API

```bash
uv run bondengine schedule --termsheet bond.json
uv run bondengine price    --termsheet bond.json --settlement 2026-12-07 --yield 0.0712
uv run bondengine yield    --termsheet bond.json --settlement 2026-12-07 --clean-price 101.25
uv run bondengine serve    # workbench at http://127.0.0.1:8000, OpenAPI docs at /docs
```

| Endpoint | Purpose |
|---|---|
| `POST /v1/analytics` | Term sheet + settlement + (`clean_price` or `yield`), optional `curve` and `include_flows` → full analytics, Z-spread, per-flow present values |
| `POST /v1/schedule` | Term sheet → cash-flow schedule |
| `POST /v1/batch/price` | Many term sheets + yields → prices and risk, using the vectorised engine |
| `POST /v1/price-yield-curve` | Term sheet + list of yields → clean prices, in one vectorised call |
| `GET /v1/sample` | The sample book: term sheets, quotes and par curves |
| `GET /v1/selfcheck?n=&seed=` | Live check on n random bonds: exact round trip and vectorised vs exact |
| `GET /v1/bench?n=&scale=` | Live benchmark at small sizes |
| `GET /healthz` | Liveness check |

Numbers are returned as strings, so 50-digit results don't lose precision when converted to binary floats on the way out.

Minimal term sheet:

```json
{"id": "IN-GSEC-7.18-2033", "coupon_rate": 0.0718, "frequency": 2,
 "issue_date": "2023-08-14", "maturity_date": "2033-08-14",
 "day_count": "30/360", "calendar": "IN"}
```

The full schema, with every optional field, is in `src/bondengine/termsheet.py`. The sample book is in `data/sample/termsheets.json`. All sample bonds, quotes and curves are **illustrative**, not live market data.

---

## Tests: invariants as evidence

| Suite | What it proves |
|---|---|
| `tests/unit` | Hand-derived ISDA/ICMA day-count fractions, calendars, schedule generation, term-sheet rejection, ex-coupon handling, the settlement window, yield-to-worst |
| `tests/invariants` | Hypothesis properties on random bonds across all conventions: see the list below |
| `tests/oracle` | Parity with **QuantLib 1.44** (test-only dependency): clean price, accrued, yield, modified and Macaulay duration, convexity, schedule dates and regularity flags, every day count |
| `tests/test_real_data.py` | Official US Treasury auction prices (1,530 / 1,532 exact) and RBI G-Sec auction yields; the Treasury method in the vectorised engine; the official par curve |
| `tests/api`, `tests/test_cli_and_sample.py` | REST and CLI contracts, including the workbench endpoints; closed-form checks on the sample book |

The invariant properties are:
- solving for yield then repricing returns the same price to 1e-25;
- price falls strictly as yield rises, and the price-yield curve is strictly convex;
- duration and convexity match finite differences;
- a par bond prices at exactly 100 on coupon dates;
- the second-order Taylor error is third-order in the yield move;
- principal is conserved;
- every positive price has exactly one yield;
- periodic and continuous compounding agree at equivalent rates;
- results are deterministic;
- the vectorised engine matches the exact one;
- parallel compilation is bit-identical to serial;
- the curve bootstrap reprices its inputs to par.

Hypothesis runs derandomised, so every run sees the same examples and the suite is deterministic. `make test-thorough` raises it to 1,500 examples per property; this soak test is how the edge cases in the audit log were found.

---

## Benchmarks (`make bench`)

**Environment:**
- Apple M-series arm64 laptop with 10 CPUs.
- Python 3.12.16 and NumPy 2.5.5.
- A synthetic book of 20,000 random bonds across all conventions, averaging 52.5 cash flows per bond.
- The 1M-bond row repeats the compiled 20,000-bond book 50 times (`tile`). That is valid for throughput, because kernel cost depends only on the number of cash flows.

| Stage | 20k bonds | 1M bonds |
|---|---|---|
| Price (clean and dirty) | 3.6M bonds/s | 3.6M bonds/s |
| Yield (safeguarded Newton; 100% converged; max error 1.5e-13) | 332k bonds/s | 326k bonds/s |
| Full risk (price, durations, convexity, DV01) | 2.9M bonds/s | 2.8M bonds/s |
| Compile (exact schedules, 10 processes) | 9.1k bonds/s | n/a |

| Single bond | p50 | p99 |
|---|---|---|
| Exact 50-digit price | 1.0 ms | 10.9 ms |
| Exact 50-digit yield | 8.9 ms | 107 ms (40-year monthly bonds) |
| Vectorised yield (1-bond book) | 108 µs | 146 µs |

Amortised over a book, the vectorised yield solve is about 2,900× faster per bond than the exact engine. Your numbers will vary by machine; `out/bench.json` records the environment for every run.

Inside the Docker container on the same laptop (Linux VM, aarch64), the hot path is about 30% slower: pricing 2.4–2.6M bonds/s, yields 230–240k bonds/s, compile 6.7k bonds/s.

**Cross-architecture determinism (verified).** The exact engine's output for the whole sample book is **bit-identical on linux/amd64 and linux/arm64**: 171 fields, compared as 50-digit strings. Float64 paths (the vectorised engine and the demand fit) differ across architectures by at most 1–2 units in the last digit (about 4e-16 relative), because `exp` and `log` are implemented differently on each CPU. That is exactly why the exact engine is the reference.

---

## Repository layout

```
src/bondengine/
  conventions/   dates.py, calendar.py, daycount.py
  termsheet.py   validated input schema
  schedule.py    coupon schedule + exact cash flows
  bond.py        compiled bond, settlement-date flows (accrued, ex-coupon, DSC = E - A)
  pricing.py     exact engine: price, yield, risk, yield-to-worst
  fast.py        vectorised engine, parallel compile
  curve.py       bootstrap, curve pricing, Z-spread
  demand.py      price elasticity of demand
  engine.py      service layer      cli.py / api.py   interfaces
  static/        index.html: the browser workbench
  realdata.py    real-data loaders, Treasury/RBI term sheets and validations
  demo.py        sample-book run    bench.py          benchmarks
  synthetic.py   seeded random term sheets
tests/           unit / invariants / oracle / api
data/sample/     illustrative term sheets, quotes, curves
data/real/       official US Treasury and RBI data, with provenance
scripts/         run_all.sh (one-command run), fetch_real_data.py
docs/            AI_AUDIT_LOG.md
```

## Reproducibility

- Every Python dependency is pinned in `pyproject.toml`, and `uv.lock` pins the full dependency tree with sha256 hashes. Installs use `--frozen`, so the lock can't drift.
- The base images (`python:3.12.16-slim-trixie` and `uv:0.13.13`) are pinned by content digest.
- The build backend is pinned (`uv_build==0.13.13`).
- `PYTHONHASHSEED=0`. All synthetic data and Hypothesis examples are seeded.
