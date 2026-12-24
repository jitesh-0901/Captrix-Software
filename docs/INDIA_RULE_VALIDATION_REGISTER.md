# India rule validation register

Status: engineering regression cases exist; independent professional approval is **pending**. Synthetic cases prove the code returns expected outputs for chosen inputs; they do not prove the expected values correctly interpret current law.

## Coverage and evidence

| Area | Current test evidence | Status before release |
|---|---|---|
| Trial balance debit/credit equality and no balancing plug | `test_mathematical_accuracy_and_truth.py`; `test_phase7_acceptance_suite.py` | Independent source case and reviewer sign-off required |
| Schedule III statement totals and ratios | `test_mathematical_accuracy_and_truth.py` | Confirm entity division, classification, and statutory presentation with a CA |
| Schedule II / Income-tax depreciation | `test_phase7_acceptance_suite.py` and FAR tests | Validate asset classes, dates, rates, residual values, additions/disposals, and current-year law |
| MSME Section 43B(h) | `test_phase7_acceptance_suite.py` and subledger tests | Validate applicable micro/small classification, agreement terms, due-date logic, and law effective for the year |
| Section 40A(3) | Synthetic acceptance fixture | Existing acceptance case records expected exception data; add independently sourced voucher cases and reviewer approval |
| Bank reconciliation | `test_mathematical_accuracy_and_truth.py`, `test_phase7_acceptance_suite.py` | Validate real statement/cashbook edge cases and difference classification |
| GST ITC matching | `test_mathematical_accuracy_and_truth.py` | Validate legal eligibility and current tolerance rules separately from matching arithmetic |
| Evidence, review separation, and finalization | `test_finalization_gate_and_accounting_integrity.py`, `test_phase7_acceptance_suite.py` | Workflow tests do not establish audit sufficiency or opinion appropriateness |

## Synthetic expected dataset

`backend/test_data/synthetic_company/expected_ground_truth.json` is used by the acceptance suite. Its reference values include totals for the trial balance, statements, tax/disallowance checks, depreciation, and reconciliation. Treat these as engineering fixtures until an independent CA recomputes them from source records and approves each expected value.

Before approval, record the evidence here:

| Required review record | Value |
|---|---|
| Reviewer name, designation, and license/jurisdiction | Pending |
| Applicable laws/rules and official source links | Pending |
| Financial year/version effective date | FY 2024-25 fixture; current rule update pending |
| Source dataset provenance and authorization | Synthetic data; not external client evidence |
| Independent recalculation and variance resolution | Pending |
| Approval date and signed validation artifact | Pending |

## Release rule

Do not enable statutory rule conclusions when the jurisdiction/currency is unsupported, source records are incomplete, a reference case is unresolved, or the rule version has not been checked for the engagement year. Keep the current IN/INR scope visibly limited until the required review records are complete.
