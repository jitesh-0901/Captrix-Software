import math
from decimal import Decimal, ROUND_HALF_UP
from datetime import date, timedelta
from typing import Dict, Any, List, Optional

from django.db.models import Sum

from apps.accounting.models import LedgerAccount, ScheduleIIIGroup, Transaction
from apps.accounting.services import TrialBalanceService
from apps.audit.models import (
    ExceptionItem, ExceptionSeverity, ExceptionStatus,
    FixedAsset, ProcedureStatus, RelatedParty, SubledgerAgingItem,
)
from apps.ingestion.models import Document, DocumentType
from apps.ingestion.parsers import parse_flexible_date, parse_indian_amount
from apps.reporting.models import ProposedAdjustment


def _q2(val: Decimal) -> Decimal:
    return val.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)


class BenfordAuditEngine:
    """
    Statistical First-Digit Benford's Law & Threshold-Clustering Analyzer (SA 240).
    Always discloses that statistical conformity does not establish the absence of fraud.
    """

    EXPECTED_PROBS = {
        str(d): math.log10(1.0 + 1.0 / d)
        for d in range(1, 10)
    }

    @classmethod
    def analyze_transactions(cls, engagement) -> Dict[str, Any]:
        txns = Transaction.objects.filter(engagement=engagement).order_by('date', 'id')
        valid_amounts: List[Decimal] = []
        threshold_clusters = {
            'below_10k_sec_40a3': 0,   # ₹9,000 - ₹9,999.99
            'below_30k_sec_194j': 0,   # ₹28,500 - ₹29,999.99
            'below_50k_eway_pan': 0,   # ₹48,000 - ₹49,999.99
        }

        for t in txns:
            amt = t.debit_amount if t.debit_amount > Decimal('0.00') else t.credit_amount
            if amt >= Decimal('100.00'):
                valid_amounts.append(amt)
                if Decimal('9000.00') <= amt < Decimal('10000.00'):
                    threshold_clusters['below_10k_sec_40a3'] += 1
                elif Decimal('28500.00') <= amt < Decimal('30000.00'):
                    threshold_clusters['below_30k_sec_194j'] += 1
                elif Decimal('48000.00') <= amt < Decimal('50000.00'):
                    threshold_clusters['below_50k_eway_pan'] += 1

        n = len(valid_amounts)
        if n < 30:
            return {
                'is_valid_sample': False,
                'sample_size': n,
                'minimum_required': 30,
                'conformity': 'INSUFFICIENT_SAMPLE',
                'mad': None,
                'chi_square': None,
                'digits': [],
                'flagged_digits': [],
                'threshold_clusters': threshold_clusters,
                'permits_fraud_absence_claim': False,
                'notice': (
                    f"Only {n} voucher(s) >= ₹100 available (minimum 30 required for valid Benford distribution test). "
                    "Benford analysis cannot establish absence of fraud (SA 240)."
                ),
            }

        counts = {str(d): 0 for d in range(1, 10)}
        for amt in valid_amounts:
            digits_only = ''.join(ch for ch in str(amt).lstrip('0') if ch.isdigit())
            if digits_only and digits_only[0] in counts:
                counts[digits_only[0]] += 1

        chi_square = 0.0
        abs_dev_sum = 0.0
        digits_table = []
        flagged_digits = []

        for d in range(1, 10):
            key = str(d)
            obs_count = counts[key]
            obs_pct = obs_count / n
            exp_pct = cls.EXPECTED_PROBS[key]
            exp_count = exp_pct * n
            diff_pct = obs_pct - exp_pct
            abs_dev_sum += abs(diff_pct)
            if exp_count > 0:
                chi_square += ((obs_count - exp_count) ** 2) / exp_count

            is_spike = abs(diff_pct) > 0.05 and obs_count >= 5
            if is_spike:
                flagged_digits.append({
                    'digit': key,
                    'observed_pct': round(obs_pct * 100, 2),
                    'expected_pct': round(exp_pct * 100, 2),
                    'variance_pct': round(diff_pct * 100, 2),
                })

            digits_table.append({
                'digit': key,
                'observed_count': obs_count,
                'observed_pct': round(obs_pct * 100, 2),
                'expected_pct': round(exp_pct * 100, 2),
                'variance_pct': round(diff_pct * 100, 2),
                'flagged': is_spike,
            })

        mad = abs_dev_sum / 9.0
        # Nigrini MAD bands for First-Digit test
        if mad <= 0.006:
            conformity = 'CLOSE_CONFORMITY'
        elif mad <= 0.012:
            conformity = 'ACCEPTABLE_CONFORMITY'
        elif mad <= 0.015:
            conformity = 'MARGINALLY_ACCEPTABLE'
        else:
            conformity = 'NONCONFORMITY_ANOMALY'

        return {
            'is_valid_sample': True,
            'sample_size': n,
            'minimum_required': 30,
            'conformity': conformity,
            'mad': round(mad, 5),
            'chi_square': round(chi_square, 2),
            'chi_square_critical_95': 15.51,
            'digits': digits_table,
            'flagged_digits': flagged_digits,
            'threshold_clusters': threshold_clusters,
            'permits_fraud_absence_claim': False,
            'notice': (
                f"Tested {n} transactions >= ₹100. MAD = {mad:.4f} ({conformity}), "
                f"Chi-Square = {chi_square:.2f} (df=8, 95% threshold 15.51). "
                "Statistical conformity does NOT prove absence of fraud (SA 240)."
            ),
        }


class AuditSamplingEngine:
    """
    SA 530 Audit Sampling: Stratifies general ledger population into:
    1) Key Items (>= performance_materiality) — 100% tested
    2) Risk-Flagged / Unusual vouchers — 100% tested
    3) Systematic Monetary Unit Sample (MUS) over the remaining population.
    """

    @classmethod
    def generate_samples(cls, engagement, max_mus_samples: int = 25) -> Dict[str, Any]:
        txns = list(Transaction.objects.filter(engagement=engagement).select_related('ledger_account').order_by('date', 'id'))
        perf_mat = engagement.performance_materiality or Decimal('375000.00')

        if not txns:
            return {
                'has_data': False,
                'population_count': 0,
                'population_value': '0.00',
                'performance_materiality': str(perf_mat),
                'sample_count': 0,
                'sample_value': '0.00',
                'coverage_percent': 0.0,
                'key_items_count': 0,
                'risk_items_count': 0,
                'mus_items_count': 0,
                'samples': [],
            }

        key_items = []
        risk_items = []
        residual_pool = []
        pop_total = Decimal('0.00')

        for t in txns:
            amt = t.debit_amount if t.debit_amount > Decimal('0.00') else t.credit_amount
            if amt <= Decimal('0.00'):
                continue
            pop_total += amt
            entry = {
                'id': t.id,
                'voucher_number': t.voucher_number,
                'date': t.date.isoformat() if t.date else None,
                'account': t.ledger_account.name if t.ledger_account else '',
                'counterparty': t.counterparty or '',
                'narration': (t.narration or '')[:120],
                'amount': str(_q2(amt)),
            }
            if amt >= perf_mat:
                key_items.append({**entry, 'stratum': 'KEY_ITEM_ABOVE_PM'})
            elif t.is_unusual or (t.risk_flags and len(t.risk_flags) > 0):
                risk_items.append({**entry, 'stratum': 'RISK_FLAGGED'})
            else:
                residual_pool.append((amt, entry))

        # Systematic MUS over residual_pool
        mus_items = []
        residual_total = sum((a for a, _ in residual_pool), Decimal('0.00'))
        if residual_pool and residual_total > Decimal('0.00'):
            interval = max(Decimal('1.00'), (residual_total / Decimal(max_mus_samples)).quantize(Decimal('0.01')))
            cum = Decimal('0.00')
            next_hit = interval / Decimal('2.0')
            for amt, entry in residual_pool:
                cum += amt
                if cum >= next_hit and len(mus_items) < max_mus_samples:
                    mus_items.append({**entry, 'stratum': 'MUS_SYSTEMATIC'})
                    while next_hit <= cum:
                        next_hit += interval

        combined = key_items + risk_items + mus_items
        sample_value = sum((Decimal(s['amount']) for s in combined), Decimal('0.00'))
        coverage_pct = float((sample_value / pop_total) * Decimal('100.0')) if pop_total > Decimal('0.00') else 0.0

        return {
            'has_data': True,
            'standard': 'SA 530 Audit Sampling (Stratified + Monetary Unit Sampling)',
            'population_count': len(txns),
            'population_value': str(_q2(pop_total)),
            'performance_materiality': str(_q2(perf_mat)),
            'sample_count': len(combined),
            'sample_value': str(_q2(sample_value)),
            'coverage_percent': round(coverage_pct, 2),
            'key_items_count': len(key_items),
            'risk_items_count': len(risk_items),
            'mus_items_count': len(mus_items),
            'samples': combined[:40],
        }


class StatutoryDuesAuditEngine:
    """
    CARO 2020 Clause 3(vii) & Income Tax Sec 43B / Sec 36(1)(va) Challan Verifier.
    Checks uploaded STATUTORY_CHALLAN documents for delayed deposits and >6 month arrears.
    """

    @classmethod
    def evaluate(cls, engagement) -> Dict[str, Any]:
        challan_docs = Document.objects.filter(engagement=engagement, document_type=DocumentType.STATUTORY_CHALLAN)
        if not challan_docs.exists():
            return {
                'has_evidence': False,
                'challans_tested': 0,
                'delayed_count': 0,
                'arrears_over_6m_count': 0,
                'delayed_amount': '0.00',
                'arrears_over_6m_amount': '0.00',
                'exceptions': [],
            }

        as_of_date = engagement.financial_year.end_date
        records = []
        for doc in challan_docs:
            for rec in doc.extracted_records.all():
                data = {**(rec.raw_data or {}), **(rec.normalized_data or {})}
                data['_source_reference'] = f"{doc.original_filename}:{rec.source_location}"
                records.append(data)

        delayed_count = 0
        arrears_over_6m_count = 0
        delayed_amount = Decimal('0.00')
        arrears_amount = Decimal('0.00')
        items = []

        ExceptionItem.objects.filter(
            engagement=engagement,
            rule_code__in=['RULE_STATUTORY_DUES_DELAY', 'RULE_CARO_STATUTORY_DUES_ARREARS'],
        ).delete()

        for rec in records:
            tax_type = str(
                rec.get('Tax_Type') or rec.get('tax_type') or rec.get('Statutory_Type') or rec.get('Particulars') or 'Statutory Due'
            ).strip()
            period = str(rec.get('Period') or rec.get('period') or rec.get('Return_Period') or '').strip()
            amt = (
                parse_indian_amount(rec.get('Amount_INR') or rec.get('Amount') or rec.get('Challan_Amount') or rec.get('amount'), allow_blank_zero=False)
                or Decimal('0.00')
            )
            due_str = parse_flexible_date(rec.get('Due Date') or rec.get('Due_Date') or rec.get('due_date') or rec.get('Statutory_Due_Date'))
            paid_str = parse_flexible_date(rec.get('Payment Date') or rec.get('Payment_Date') or rec.get('payment_date') or rec.get('Paid_Date') or rec.get('Challan_Date') or rec.get('Date'))

            if amt <= Decimal('0.00') or not due_str:
                continue

            due_dt = date.fromisoformat(due_str)
            paid_dt = date.fromisoformat(paid_str) if paid_str else None
            ref = rec.get('_source_reference', 'STATUTORY_CHALLAN')

            if paid_dt is None:
                unpaid_days = (as_of_date - due_dt).days
                if unpaid_days > 180:
                    arrears_over_6m_count += 1
                    arrears_amount += amt
                    ExceptionItem.objects.create(
                        engagement=engagement,
                        rule_code='RULE_CARO_STATUTORY_DUES_ARREARS',
                        title=f"CARO 3(vii)(a) Arrears > 6 Months: {tax_type} ({period or due_str})",
                        category='STATUTORY_COMPLIANCE',
                        severity=ExceptionSeverity.CRITICAL,
                        status=ExceptionStatus.OPEN,
                        amount_involved=amt,
                        explanation=f"Unpaid {tax_type} liability of ₹{amt:,.2f} (due {due_dt}) remained outstanding for {unpaid_days} days (>6 months) as of {as_of_date}.",
                        recommended_action="Report undisputed arrears > 6 months under CARO 2020 Clause 3(vii)(a) and disallow unpaid liabilities under Section 43B.",
                        source_reference=ref[:255],
                    )
                elif unpaid_days > 0:
                    delayed_count += 1
                    delayed_amount += amt
                items.append({'tax_type': tax_type, 'period': period, 'amount': str(amt), 'due_date': due_str, 'payment_date': 'UNPAID', 'delay_days': max(0, unpaid_days)})
            else:
                delay_days = (paid_dt - due_dt).days
                if delay_days > 0:
                    delayed_count += 1
                    delayed_amount += amt
                    is_pf_esi = any(k in tax_type.lower() for k in ['pf', 'epf', 'esi', 'esic', 'provident'])
                    ExceptionItem.objects.create(
                        engagement=engagement,
                        rule_code='RULE_STATUTORY_DUES_DELAY',
                        title=f"Late Statutory Deposit ({delay_days}d): {tax_type} ({period or due_str})",
                        category='STATUTORY_COMPLIANCE',
                        severity=ExceptionSeverity.HIGH,
                        status=ExceptionStatus.OPEN,
                        amount_involved=amt,
                        explanation=(
                            f"{tax_type} of ₹{amt:,.2f} (due {due_dt}) was paid late on {paid_dt} ({delay_days} days delay). "
                            + ("Employee PF/ESI deposited after statutory due date is permanently disallowable under Section 36(1)(va)." if is_pf_esi else "Report delay under CARO 2020 Clause 3(vii) and verify interest/Sec 43B payment before ITR due date.")
                        ),
                        recommended_action="Reconcile challan BSR/CIN, compute interest/Section 36(1)(va) disallowance in Form 3CD Clause 20(b)/26.",
                        source_reference=ref[:255],
                    )
                items.append({'tax_type': tax_type, 'period': period, 'amount': str(amt), 'due_date': due_str, 'payment_date': paid_str, 'delay_days': max(0, delay_days)})

        return {
            'has_evidence': True,
            'challans_tested': len(items),
            'delayed_count': delayed_count,
            'arrears_over_6m_count': arrears_over_6m_count,
            'delayed_amount': str(_q2(delayed_amount)),
            'arrears_over_6m_amount': str(_q2(arrears_amount)),
            'items': items,
        }


class CashFlowEngine:
    """
    Ind AS 7 / AS-3 Cash Flow Statement builder & Cash Reconciliation Check.
    Uses uploaded CASH_FLOW document when provided, otherwise derives Indirect Method
    from compiled financial statements, FAR additions, and cash ledgers.
    """

    @classmethod
    def compute_cash_flow(cls, engagement, section_c: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        cf_doc = Document.objects.filter(engagement=engagement, document_type=DocumentType.CASH_FLOW).first()
        if cf_doc and cf_doc.extracted_records.exists():
            cfo = Decimal('0.00')
            cfi = Decimal('0.00')
            cff = Decimal('0.00')
            opening_cash = Decimal('0.00')
            line_items = []
            for rec in cf_doc.extracted_records.all():
                data = {**(rec.raw_data or {}), **(rec.normalized_data or {})}
                label = str(data.get('Particulars') or data.get('particulars') or data.get('Description') or data.get('Line_Item') or '').strip()
                amt = parse_indian_amount(data.get('Amount_INR') or data.get('Amount') or data.get('amount') or data.get('INR'), allow_blank_zero=False)
                if not label or amt is None:
                    continue
                low = label.lower()
                line_items.append({'particulars': label, 'amount': str(_q2(amt))})
                if 'opening cash' in low:
                    opening_cash = amt
                elif 'operating' in low:
                    cfo += amt
                elif 'investing' in low or 'purchase of property' in low or 'capex' in low:
                    cfi += amt
                elif 'financing' in low or 'borrowing' in low or 'dividend' in low:
                    cff += amt

            net_change = cfo + cfi + cff
            derived_closing = opening_cash + net_change
            bs_cash = Decimal(str((section_c or {}).get('cash_and_bank_balances', '0.00')))
            variance = abs(derived_closing - bs_cash) if bs_cash > Decimal('0.00') else Decimal('0.00')
            return {
                'has_data': bool(line_items),
                'standard': 'Ind AS 7 / AS-3 Cash Flow Statement',
                'computation_basis': 'SUPPLIED_CASH_FLOW_STATEMENT',
                'operating_cash_flow': str(_q2(cfo)),
                'investing_cash_flow': str(_q2(cfi)),
                'financing_cash_flow': str(_q2(cff)),
                'net_change_in_cash': str(_q2(net_change)),
                'opening_cash_and_equivalents': str(_q2(opening_cash)),
                'derived_closing_cash': str(_q2(derived_closing)),
                'balance_sheet_closing_cash': str(_q2(bs_cash)),
                'cash_reconciliation_variance': str(_q2(variance)),
                'is_cash_reconciled': variance < Decimal('1.00'),
                'line_items': line_items,
            }

        # Indirect Method derivation from audited/compiled Financial Statements + FAR
        sec_c = section_c or {}
        fin = sec_c.get('fin_statements') or {}
        pl = fin.get('profit_and_loss') or {}
        bs = fin.get('balance_sheet') or {}
        exp = pl.get('expenses') or {}

        pbt = Decimal(str(pl.get('profit_before_tax', sec_c.get('net_profit_loss', '0.00'))))
        tax_paid = Decimal(str(pl.get('tax_expense', '0.00')))
        depn = Decimal(str(exp.get('depreciation_and_amortization', exp.get('depreciation_amortization', '0.00'))))
        fin_cost = Decimal(str(exp.get('finance_costs', '0.00')))
        bs_cash = Decimal(str(sec_c.get('cash_and_bank_balances', '0.00')))

        # Capex additions during current FY from FixedAsset register
        fy_start = engagement.financial_year.start_date
        fy_end = engagement.financial_year.end_date
        far_additions = sum(
            (fa.original_cost for fa in FixedAsset.objects.filter(engagement=engagement, acquisition_date__gte=fy_start, acquisition_date__lte=fy_end)),
            Decimal('0.00'),
        )
        # Opening cash from LedgerAccount.opening_balance if available
        cash_ledgers = LedgerAccount.objects.filter(
            company=engagement.company,
            coa__schedule_iii_group__in=[ScheduleIIIGroup.CASH_EQUIVALENTS, 'CASH_CASH_EQUIVALENTS'],
        )
        opening_cash = sum(
            (l.opening_balance if l.opening_balance_type == 'Dr' else -l.opening_balance for l in cash_ledgers),
            Decimal('0.00'),
        )

        # Operating cash before working capital adjustments
        operating_cash_before_wc = pbt + depn + fin_cost - tax_paid
        investing_cf = -far_additions
        financing_cf = -fin_cost
        net_change = operating_cash_before_wc + investing_cf + financing_cf
        derived_closing = opening_cash + net_change
        variance = abs(derived_closing - bs_cash)

        has_data = bool(fin)
        return {
            'has_data': has_data,
            'standard': 'Ind AS 7 / AS-3 Indirect Method (Derived Draft — Requires Prior-Year Working Capital Comparatives)',
            'computation_basis': 'INDIRECT_METHOD_DERIVED',
            'operating_cash_flow': str(_q2(operating_cash_before_wc)),
            'investing_cash_flow': str(_q2(investing_cf)),
            'financing_cash_flow': str(_q2(financing_cf)),
            'net_change_in_cash': str(_q2(net_change)),
            'opening_cash_and_equivalents': str(_q2(opening_cash)),
            'derived_closing_cash': str(_q2(derived_closing)),
            'balance_sheet_closing_cash': str(_q2(bs_cash)),
            'cash_reconciliation_variance': str(_q2(variance)),
            'is_cash_reconciled': (variance < Decimal('1.00')) and has_data,
            'components': {
                'profit_before_tax': str(_q2(pbt)),
                'add_depreciation': str(_q2(depn)),
                'add_finance_costs': str(_q2(fin_cost)),
                'less_income_tax_expense': str(_q2(tax_paid)),
                'less_far_capex_additions': str(_q2(far_additions)),
                'less_finance_costs_paid': str(_q2(fin_cost)),
            },
            'limitation_note': (
                'Derived without prior-year balance sheet comparatives for working capital and debt movements; '
                'upload opening balances or prior-year TB to eliminate working-capital residual.'
            ),
        }


class AdjustedTrialBalanceEngine:
    """
    Merges ProposedAdjustment (AJE) journal lines onto TrialBalanceSnapshot rows
    to produce an explicit Unadjusted -> AJE -> Audited Trial Balance schedule.
    """

    @classmethod
    def build(cls, engagement) -> Dict[str, Any]:
        tb = engagement.trial_balances.order_by('-id').first()
        if not tb or not tb.accounts_snapshot:
            return {'has_data': False, 'rows': [], 'totals': {}}

        posted_ajes = list(engagement.adjustments.filter(is_posted=True))
        proposed_ajes = list(engagement.adjustments.filter(is_posted=False))

        # Build normalized mutable ledger buckets from TB snapshot
        rows_by_key: Dict[str, Dict[str, Any]] = {}
        ordered_keys: List[str] = []
        for idx, acc in enumerate(tb.accounts_snapshot):
            name = str(acc.get('account_name') or acc.get('name') or f'Account {idx + 1}')
            code = str(acc.get('account_code') or acc.get('code') or '')
            unadj_dr = Decimal(str(acc.get('debit') or '0.00'))
            unadj_cr = Decimal(str(acc.get('credit') or '0.00'))
            key = f"{code}|{name.lower()}"
            rows_by_key[key] = {
                'account_code': code,
                'account_name': name,
                'schedule_iii_group': acc.get('schedule_iii_group', ''),
                'unadjusted_debit': unadj_dr,
                'unadjusted_credit': unadj_cr,
                'aje_debit': Decimal('0.00'),
                'aje_credit': Decimal('0.00'),
            }
            ordered_keys.append(key)

        def _match_row_key(je_account_name: str) -> Optional[str]:
            low = je_account_name.lower()
            if 'accumulated dep' in low:
                for k in ordered_keys:
                    if 'accumulated' in rows_by_key[k]['account_name'].lower() and 'dep' in rows_by_key[k]['account_name'].lower():
                        return k
                for k in ordered_keys:
                    if rows_by_key[k]['schedule_iii_group'] == ScheduleIIIGroup.PPE:
                        return k
            elif 'depreciation' in low:
                for k in ordered_keys:
                    if rows_by_key[k]['schedule_iii_group'] == ScheduleIIIGroup.DEPRECIATION_AMORT or 'depreciation expense' in rows_by_key[k]['account_name'].lower():
                        return k
            for k in ordered_keys:
                if rows_by_key[k]['account_name'].lower() in low or low in rows_by_key[k]['account_name'].lower():
                    return k
            return None

        for aje in posted_ajes:
            for leg in (aje.journal_entries or []):
                acc_label = str(leg.get('account') or '').strip()
                dr = Decimal(str(leg.get('debit') or '0.00'))
                cr = Decimal(str(leg.get('credit') or '0.00'))
                target_key = _match_row_key(acc_label)
                if not target_key:
                    target_key = f"AJE|{acc_label.lower()}"
                    if target_key not in rows_by_key:
                        rows_by_key[target_key] = {
                            'account_code': 'AJE',
                            'account_name': acc_label,
                            'schedule_iii_group': 'ADJUSTMENT_LEDGER',
                            'unadjusted_debit': Decimal('0.00'),
                            'unadjusted_credit': Decimal('0.00'),
                            'aje_debit': Decimal('0.00'),
                            'aje_credit': Decimal('0.00'),
                        }
                        ordered_keys.append(target_key)
                rows_by_key[target_key]['aje_debit'] += dr
                rows_by_key[target_key]['aje_credit'] += cr

        output_rows = []
        tot_unadj_dr = Decimal('0.00')
        tot_unadj_cr = Decimal('0.00')
        tot_aje_dr = Decimal('0.00')
        tot_aje_cr = Decimal('0.00')
        tot_adj_dr = Decimal('0.00')
        tot_adj_cr = Decimal('0.00')

        for k in ordered_keys:
            r = rows_by_key[k]
            net_unadj = r['unadjusted_debit'] - r['unadjusted_credit']
            net_aje = r['aje_debit'] - r['aje_credit']
            net_adj = net_unadj + net_aje
            adj_dr = net_adj if net_adj > Decimal('0.00') else Decimal('0.00')
            adj_cr = -net_adj if net_adj < Decimal('0.00') else Decimal('0.00')

            tot_unadj_dr += r['unadjusted_debit']
            tot_unadj_cr += r['unadjusted_credit']
            tot_aje_dr += r['aje_debit']
            tot_aje_cr += r['aje_credit']
            tot_adj_dr += adj_dr
            tot_adj_cr += adj_cr

            output_rows.append({
                'account_code': r['account_code'],
                'account_name': r['account_name'],
                'schedule_iii_group': r['schedule_iii_group'],
                'unadjusted_debit': str(_q2(r['unadjusted_debit'])),
                'unadjusted_credit': str(_q2(r['unadjusted_credit'])),
                'aje_debit': str(_q2(r['aje_debit'])),
                'aje_credit': str(_q2(r['aje_credit'])),
                'adjusted_debit': str(_q2(adj_dr)),
                'adjusted_credit': str(_q2(adj_cr)),
            })

        return {
            'has_data': True,
            'posted_adjustments_count': len(posted_ajes),
            'unposted_proposed_count': len(proposed_ajes),
            'rows': output_rows,
            'totals': {
                'unadjusted_debit': str(_q2(tot_unadj_dr)),
                'unadjusted_credit': str(_q2(tot_unadj_cr)),
                'aje_debit': str(_q2(tot_aje_dr)),
                'aje_credit': str(_q2(tot_aje_cr)),
                'adjusted_debit': str(_q2(tot_adj_dr)),
                'adjusted_credit': str(_q2(tot_adj_cr)),
                'is_adjusted_balanced': abs(tot_adj_dr - tot_adj_cr) < Decimal('0.01'),
                'adjusted_difference': str(_q2(abs(tot_adj_dr - tot_adj_cr))),
            },
        }


class IncomeTaxAndDisclosureEngine:
    """
    Computes Income Tax Act 1961 Computation (Sec 115BAA 25.168% / MAT/Normal),
    Deferred Tax (Ind AS 12 / AS 22 timing difference between Sch II & Sec 32 + Sec 43B),
    and Schedule III Division I Notes to Accounts.
    """

    SEC_115BAA_EFFECTIVE_RATE = Decimal('0.25168')  # 22% + 10% Surcharge + 4% Cess

    @classmethod
    def compute(cls, engagement, section_c: Dict[str, Any], section_g: Dict[str, Any]) -> Dict[str, Any]:
        fin = section_c.get('fin_statements') or {}
        pl = fin.get('profit_and_loss') or {}
        bs = fin.get('balance_sheet') or {}

        # Audited PBT = PAT + Tax Expense (from compiled statements which already apply posted AJEs)
        pat_audited = Decimal(str(pl.get('profit_after_tax', section_c.get('net_profit_loss', '0.00'))))
        book_tax_exp = Decimal(str(pl.get('tax_expense', '0.00')))
        pbt_audited = Decimal(str(pl.get('profit_before_tax', pat_audited + book_tax_exp)))

        sch_ii_dep = Decimal(str(section_g.get('schedule_ii_recalculated_depreciation', '0.00')))
        sec_32_dep = Decimal(str(section_g.get('section_32_tax_depreciation', '0.00')))
        book_dep_pl = Decimal(str((pl.get('expenses') or {}).get('depreciation_and_amortization', section_g.get('book_depreciation_recorded', '0.00'))))
        effective_book_dep = sch_ii_dep if (sch_ii_dep > 0 and engagement.adjustments.filter(is_posted=True).exists()) else book_dep_pl

        sec_40a3_excs = ExceptionItem.objects.filter(
            engagement=engagement,
            rule_code__in=['RULE_40A3_CASH_LIMIT', 'SEC-40A3'],
        )
        if sec_40a3_excs.exists():
            sec_40a3_disallowance = sum((e.amount_involved for e in sec_40a3_excs), Decimal('0.00'))
        else:
            sec_40a3_disallowance = sum(
                (
                    (t.debit_amount if t.debit_amount > Decimal('0.00') else t.credit_amount)
                    for t in Transaction.objects.filter(engagement=engagement, is_unusual=True)
                    if 'SECTION_40A3_CASH_LIMIT_EXCEEDED' in (t.risk_flags or [])
                ),
                Decimal('0.00'),
            )
        sec_43bh_disallowance = Decimal(str(section_g.get('msme_overdue_section_43bh_total', '0.00')))
        pf_esi_late = sum(
            (
                e.amount_involved
                for e in ExceptionItem.objects.filter(engagement=engagement, rule_code='RULE_STATUTORY_DUES_DELAY')
                if any(k in e.title.lower() for k in ('pf', 'epf', 'esi', 'provident'))
            ),
            Decimal('0.00'),
        )
        tds_40aia_base = sum(
            (e.amount_involved for e in ExceptionItem.objects.filter(engagement=engagement, rule_code='RULE_TDS_NON_DEDUCTION')),
            Decimal('0.00'),
        )
        tds_30pct_disallowance = _q2(tds_40aia_base * Decimal('0.30'))

        taxable_income = max(
            Decimal('0.00'),
            pbt_audited
            + effective_book_dep
            + sec_40a3_disallowance
            + sec_43bh_disallowance
            + pf_esi_late
            + tds_30pct_disallowance
            - sec_32_dep,
        )
        estimated_current_tax = _q2(taxable_income * cls.SEC_115BAA_EFFECTIVE_RATE) if taxable_income > Decimal('0.00') else Decimal('0.00')

        # Timing differences: Book Dep > Sec 32 Dep creates DTA; Sec 32 > Book Dep creates DTL; Sec 43B(h) creates DTA
        dep_timing_diff = effective_book_dep - sec_32_dep
        net_timing_diff = dep_timing_diff + sec_43bh_disallowance + tds_30pct_disallowance
        dt_amount = _q2(abs(net_timing_diff) * cls.SEC_115BAA_EFFECTIVE_RATE)
        dt_type = 'DEFERRED_TAX_ASSET' if net_timing_diff >= Decimal('0.00') else 'DEFERRED_TAX_LIABILITY'

        tax_computation = {
            'regime': 'Section 115BAA (22% + 10% Surcharge + 4% Cess = 25.168%)',
            'audited_profit_before_tax': str(_q2(pbt_audited)),
            'add_book_depreciation_disallowed': str(_q2(effective_book_dep)),
            'add_sec_40a3_cash_disallowance': str(_q2(sec_40a3_disallowance)),
            'add_sec_43bh_msme_overdue_disallowance': str(_q2(sec_43bh_disallowance)),
            'add_sec_36_1_va_pf_esi_late_deposit': str(_q2(pf_esi_late)),
            'add_sec_40a_ia_30pct_tds_disallowance': str(_q2(tds_30pct_disallowance)),
            'less_sec_32_it_depreciation': str(_q2(sec_32_dep)),
            'computed_net_taxable_income': str(_q2(taxable_income)),
            'estimated_current_tax_liability': str(estimated_current_tax),
            'book_tax_provision_recorded': str(_q2(book_tax_exp)),
            'tax_provision_variance': str(_q2(estimated_current_tax - book_tax_exp)),
            'deferred_tax': {
                'type': dt_type,
                'timing_difference_base': str(_q2(net_timing_diff)),
                'amount': str(dt_amount),
                'standard': 'AS 22 / Ind AS 12 Income Taxes',
            },
        }

        eq_liab = bs.get('equity_and_liabilities') or {}
        sf = eq_liab.get('shareholders_funds') or {}
        ncl = eq_liab.get('non_current_liabilities') or {}
        cl = eq_liab.get('current_liabilities') or {}
        assets_bs = bs.get('assets') or {}
        nca = assets_bs.get('non_current_assets') or {}
        ca = assets_bs.get('current_assets') or {}
        exp_pl = pl.get('expenses') or {}

        rpts = list(RelatedParty.objects.filter(engagement=engagement).values(
            'party_name', 'relationship_type', 'pan', 'applicable_standard', 'notes', 'is_active'
        ))
        notes_to_accounts = [
            {
                'note_no': 'Note 1',
                'title': 'Corporate Information & Significant Accounting Policies',
                'content': (
                    f"{engagement.company.name} ({engagement.company.get_entity_type_display()}) prepares financial statements under Schedule III "
                    "to the Companies Act, 2013 on historical cost and accrual basis (Ind AS / AS accounting standards)."
                ),
            },
            {
                'note_no': 'Note 2',
                'title': "Shareholders' Funds (Share Capital & Reserves and Surplus)",
                'items': [
                    {'particulars': 'Share Capital', 'amount': str(sf.get('share_capital', '0.00'))},
                    {'particulars': 'Reserves and Surplus (incl. Current Year PAT)', 'amount': str(sf.get('reserves_and_surplus', '0.00'))},
                    {'particulars': "Total Shareholders' Funds", 'amount': str(sf.get('total', '0.00'))},
                ],
            },
            {
                'note_no': 'Note 3',
                'title': 'Borrowings (Long-Term & Short-Term)',
                'items': [
                    {'particulars': 'Long-Term Borrowings', 'amount': str(ncl.get('long_term_borrowings', '0.00'))},
                    {'particulars': 'Short-Term Borrowings', 'amount': str(cl.get('short_term_borrowings', '0.00'))},
                ],
            },
            {
                'note_no': 'Note 4',
                'title': 'Trade Payables — MSME (MSMED Act 2006) vs Others',
                'items': [
                    {'particulars': 'Total Outstanding Dues of Micro & Small Enterprises (MSME)', 'amount': str(section_g.get('tb_msme_trade_payables', '0.00'))},
                    {'particulars': 'Overdue > 45 Days Disallowable u/s 43B(h)', 'amount': str(section_g.get('msme_overdue_section_43bh_total', '0.00'))},
                    {'particulars': 'Total Outstanding Dues of Creditors Other Than MSME', 'amount': str(section_g.get('tb_other_trade_payables', cl.get('trade_payables', '0.00')))},
                ],
            },
            {
                'note_no': 'Note 5',
                'title': 'Property, Plant & Equipment (Schedule II vs Tax Section 32)',
                'items': [
                    {'particulars': 'Gross Block', 'amount': str(section_g.get('fixed_assets_gross_block', nca.get('property_plant_and_equipment', '0.00')))},
                    {'particulars': 'Schedule II Book Depreciation (FY)', 'amount': str(section_g.get('schedule_ii_recalculated_depreciation', '0.00'))},
                    {'particulars': 'Income Tax Section 32 Depreciation (FY)', 'amount': str(section_g.get('section_32_tax_depreciation', '0.00'))},
                    {'particulars': 'Net Carrying Block (Balance Sheet PPE)', 'amount': str(nca.get('property_plant_and_equipment', '0.00'))},
                ],
            },
            {
                'note_no': 'Note 6',
                'title': 'Current Assets, Revenue & Expenses Summary',
                'items': [
                    {'particulars': 'Inventories', 'amount': str(ca.get('inventories', '0.00'))},
                    {'particulars': 'Trade Receivables', 'amount': str(ca.get('trade_receivables', '0.00'))},
                    {'particulars': 'Cash and Cash Equivalents', 'amount': str(ca.get('cash_and_cash_equivalents', '0.00'))},
                    {'particulars': 'Revenue from Operations', 'amount': str(pl.get('revenue_from_operations', '0.00'))},
                    {'particulars': 'Cost of Materials / COGS', 'amount': str(exp_pl.get('cost_of_materials_consumed', '0.00'))},
                    {'particulars': 'Employee Benefit Expenses', 'amount': str(exp_pl.get('employee_benefits_expense', '0.00'))},
                    {'particulars': 'Finance Costs', 'amount': str(exp_pl.get('finance_costs', '0.00'))},
                ],
            },
            {
                'note_no': 'Note 7',
                'title': 'Related Party Disclosures (AS 18 / Ind AS 24)',
                'related_parties': rpts,
                'note_text': (
                    f"{len(rpts)} related party relationship(s) identified for Section 188 / AS 18 verification."
                    if rpts else
                    "No related party register records supplied; management representation confirmation required."
                ),
            },
        ]

        return {
            'tax_computation': tax_computation,
            'notes_to_accounts': notes_to_accounts,
        }
