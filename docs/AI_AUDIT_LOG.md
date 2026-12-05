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
