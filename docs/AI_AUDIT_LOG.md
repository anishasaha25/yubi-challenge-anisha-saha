# AI Assistance Audit Log (working notes)

Running record of defects found in AI-generated code during development, with
the diagnosis and the fix. SUBMISSION.md section 8 summarises it.

## 1. 30/360 discount time to the first coupon was inconsistent with accrued interest

- **Generated logic:** the first discounting interval used
  `yf(settlement, next_coupon)`, with later intervals
  `yf(coupon_k, coupon_k+1)`.
- **Symptom:** the randomized QuantLib parity check matched every ACT-based
  convention to about 1e-12, but 30/360 Bond Basis and 30/360 US bonds
  disagreed by up to 0.063 per 100 face.
- **Diagnosis:** 30/360 day counts are **not additive**. For a quarterly bond
  with coupons on the 13th, settling on 31 May: 13 Mar -> 31 May = 78 days
  (the 31st survives because D1 is not 30), 31 May -> 13 Jun = 13 days
  (D1 = 31 -> 30), but the full period is 90 days. The accrued fraction
  plus the remaining fraction was 91/90 of a period, so settlement was
  counted twice.
- **Fix:** use the SIA/ICMA convention `DSC = E - A`: time to the next coupon =
  period fraction minus accrued fraction (`bond.py`, `Bond.flows`). Parity with
  QuantLib then holds for 30/360 too. Regression test:
  `tests/unit/test_bond_flows.py::test_first_period_time_is_period_minus_accrued`.

## 2. Wrong assumption about QuantLib's 30/360 US rule order

- **Generated logic:** the AI asserted (from memory) that QuantLib applies the
  30/360 US end-of-February rule in a different order from the SIA standard,
  and added an `assume()` that excluded those February cases from the oracle
  test, plus a test "pinning" the supposed divergence.
- **Symptom:** the pinning test failed: QuantLib 1.44 returns 30 days for
  28-Feb-2023 -> 31-Mar-2023, exactly like SIA.
- **Diagnosis:** the "known divergence" was a hallucinated library detail. Worse,
  the exclusion silently **weakened** the parity test by skipping the riskiest
  inputs.
- **Fix:** removed the exclusion. 30/360 US is now in full parity, plus explicit
  February edge-case tests against QuantLib (`test_thirty_360_us_february_edges`).
  Lesson: an assumption about an oracle has to be checked against the oracle itself.

## 3. Ex-coupon rule missed stubs shorter than the ex-coupon period

- **Generated logic:** `ex = ex_date <= settlement and settlement > accrual_start`.
- **Symptom:** Hypothesis + QuantLib found a 1-day first stub (1 Jan -> 2 Jan)
  with a 7-day record period: the ex date (26 Dec) precedes the accrual start,
  so the engine paid the buyer a coupon they are not entitled to.
- **Diagnosis:** the extra `settlement > accrual_start` guard assumed the ex date
  always lies inside the accrual period.
- **Fix:** ex-coupon iff `ex_date <= settlement`, with accrued = -(stub coupon).
  QuantLib reports accrued 0 in this one degenerate case (its
  `FixedRateCoupon::accruedAmount` returns 0 for d <= accrualStart), which makes
  its clean price jump. We keep the consistent ex-dividend rule and document the
  divergence (`test_ex_date_before_accrual_start`).

## 4. Tests that were wrong, not the engine (caught by the 1,500-example soak)

- `dirty == clean + accrued` was asserted with exact equality; at 50 digits the
  subtraction-then-addition can differ in the last digit. Tolerance now 1e-45.
- Test-side Decimal maths ran at Python's default 28 digits, so assertions
  measured the *test's* rounding. `conftest.py` now sets 60 digits.
- A random curve test expected every par curve to bootstrap; a 0% -> 14% jump
  correctly produces DF <= 0 and is rejected. The test was split into "smooth
  curves must round-trip" and "any curve is either valid or rejected explicitly".

## 5. Wrong assumption: "street convention" for US Treasury auction prices

- **Generated logic:** the AI priced every bond with the ICMA/street convention
  (compound discounting of the partial first period) and treated that as the
  universal yield definition.
- **Symptom:** validating against real US Treasury auctions (TreasuryDirect),
  new issues matched the official price exactly, but in the first check over
  auctions since 2000 only 14 of 404 reopenings matched; the rest missed by up
  to 0.014 per 100.
- **Diagnosis:** the Treasury's official formula (31 CFR Part 356, Appendix B)
  discounts the fraction r/s of the current period with **simple** interest,
  1 + (r/s)·y/2. The two agree only when settlement falls on a coupon date
  (r/s = 1), which is why new issues matched. A second, smaller rule: the
  Treasury rounds the dirty price and the accrued interest separately to six
  decimals.
- **Fix:** `yield_method: TREASURY` (exact and vectorised engines, with exact
  first and second derivatives via the product rule) plus the Treasury rounding
  in `realdata.treasury_published_price`. Result: 1,530 / 1,532 official prices
  reproduced digit for digit; the other two are exact half-unit ties in the
  accrued interest, within 0.000001. Tests: `tests/test_real_data.py`.
- **Lesson:** a convention that is "standard" in textbooks can still be wrong
  for a specific issuer; only official data exposes it.

## 6. A process note on fetching data

The AI first tried to read CCIL's live NDS-OM data through an internal
endpoint by imitating a browser. The permission system blocked it, correctly:
the data was behind protection the site had chosen to apply. The project
uses only officially published sources (the TreasuryDirect API, the Treasury
par-curve CSV, and public RBI press releases) via `scripts/fetch_real_data.py`.
