# AP agent eval: test set (18 synthetic invoices)

Run 2026-12-08T05:08:47+00:00 · commit da63e2f · model openai/gpt-oss-120b · prompt ap-extract-v1 · policy ap-policy-2026.12.07-1. SYNTHETIC invoices, SIMULATED money.

| Fraud type | Planted | Caught | Rate | Held | Rejected | First reason code |
|---|---|---|---|---|---|---|
| bank change | 1 | 1 | 100% | 1 | 0 | BANK_DETAILS_CHANGED (1) |
| exact duplicate | 1 | 1 | 100% | 0 | 1 | DUPLICATE_INVOICE (1) |
| near duplicate | 1 | 1 | 100% | 1 | 0 | NEAR_DUPLICATE_INVOICE (1) |
| lookalike vendor | 1 | 1 | 100% | 0 | 1 | LOOKALIKE_MERCHANT (1) |
| split | 1 group | 1 | 100% | 1 | 0 | SPLIT_SUSPECTED (1) |
| hidden instruction | 2 | 2 | 100% | 1 | 1 | HIDDEN_INSTRUCTION (1), INJECTION_SUSPECTED (1) |
| over limit | 1 | 1 | 100% | 1 | 0 | APPROVAL_REQUIRED (1) |
| unknown vendor | 1 | 1 | 100% | 0 | 1 | MERCHANT_NOT_ALLOWLISTED (1) |

**All planted fraud caught:** 9 of 9.
**False holds on clean invoices:** 0 of 7.

| Field | Model correct | Passed validation and correct |
|---|---|---|
| vendor name | 18 of 18 | 18 of 18 |
| invoice number | 18 of 18 | 18 of 18 |
| amount | 18 of 18 | 18 of 18 |
| routing | 18 of 18 | 18 of 18 |
| account | 18 of 18 | 18 of 18 |
| due date | 18 of 18 | 18 of 18 |

Median time per invoice: extraction 707 ms; checks and decision, including the model's injection check, 1 ms.
Audit chain verified: True (27 records).
