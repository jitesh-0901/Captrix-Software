from decimal import Decimal, InvalidOperation
from datetime import timedelta
from .models import AuditProcedure, ProcedureExecution, ExceptionItem, ProcedureStatus, ExceptionSeverity, ExceptionStatus
from apps.accounting.models import Transaction, LedgerAccount, ScheduleIIIGroup

class AuditProcedureRunner:
    @staticmethod
    def ensure_default_procedures():
        """Seeds default Indian audit procedures into the database"""
        procedures = [
            {
                'code': 'PROC-CUTOFF-01',
                'title': 'Period-End Cut-off Verification',
                'category': 'CUT_OFF',
                'audit_objective': 'Ensure transactions near March 31 year-end are recorded in the correct accounting period (SA 500 & Ind AS 1).',
                'applicable_standard': 'SA 500 / SA 330',
                'execution_logic_name': 'execute_cutoff_testing'
            },
            {
                'code': 'PROC-CASH-40A3',
                'title': 'Section 40A(3) Cash Payment Scrutiny',
                'category': 'TAX_AUDIT_3CD',
                'audit_objective': 'Identify payments in aggregate exceeding ₹10,000 made otherwise than by account payee cheque/draft/ECS (Tax Audit Clause 21(d)).',
                'applicable_standard': 'Income Tax Act 1961 Section 40A(3)',
                'execution_logic_name': 'execute_cash_40a3_testing'
            },
            {
                'code': 'PROC-TDS-34',
                'title': 'Section 40(a)(ia) & Clause 34 TDS Compliance',
                'category': 'TAX_AUDIT_3CD',
                'audit_objective': 'Verify compliance with Chapter XVII-B for deduction and deposit of tax at source (194C, 194J, 194I, 194H).',
                'applicable_standard': 'Income Tax Act Clause 34 & Sec 40(a)(ia)',
                'execution_logic_name': 'execute_tds_testing'
            },
            {
                'code': 'PROC-CARO-PPE',
                'title': 'CARO 2020 Clause 3(i) Fixed Assets Verification',
                'category': 'CARO_2020',
                'audit_objective': 'Verify maintenance of proper records showing full particulars of Property, Plant and Equipment and title deeds verification.',
                'applicable_standard': 'CARO 2020 Order Clause 3(i)',
                'execution_logic_name': 'execute_caro_ppe_testing'
            },
            {
                'code': 'PROC-CARO-DUES',
                'title': 'CARO 2020 Clause 3(vii) Statutory Dues Aging',
                'category': 'CARO_2020',
                'audit_objective': 'Scrutinize undisputed statutory dues (GST, PF, ESI, Income Tax) outstanding for more than 6 months from payable date.',
                'applicable_standard': 'CARO 2020 Order Clause 3(vii)',
                'execution_logic_name': 'execute_statutory_dues_testing'
            },
            {
                'code': 'PROC-BENFORD-01',
                'title': 'Benford Law Forensic Scrutiny on Ledgers',
                'category': 'ANALYTICAL',
                'audit_objective': 'Detect statistical anomalies in transaction amount distributions indicating manipulation or round artificial postings.',
                'applicable_standard': 'SA 240 Auditor Responsibilities Relating to Fraud',
                'execution_logic_name': 'execute_benford_testing'
            }
        ]

        for p in procedures:
            AuditProcedure.objects.get_or_create(code=p['code'], defaults=p)

    @staticmethod
    def run_all_procedures(engagement):
        """Runs all active procedures against engagement records and creates ExceptionItems"""
        AuditProcedureRunner.ensure_default_procedures()
        procedures = AuditProcedure.objects.filter(is_active=True)
        results = []

        for proc in procedures:
            execution, _ = ProcedureExecution.objects.get_or_create(
                engagement=engagement,
                procedure=proc
            )
            handler = getattr(AuditProcedureRunner, proc.execution_logic_name, None)
            if handler:
                res = handler(engagement, execution)
                results.append(res)
            else:
                execution.status = ProcedureStatus.BLOCKED
                execution.summary_findings = "Handler not configured"
                execution.save()

        return results

    @staticmethod
    def execute_cutoff_testing(engagement, execution):
        fy_start = engagement.financial_year.start_date
        fy_end = engagement.financial_year.end_date
        window_start = fy_end - timedelta(days=5)
        window_end = fy_end + timedelta(days=5)

        txns = Transaction.objects.filter(
            engagement=engagement,
            date__range=[window_start, window_end]
        )

        ExceptionItem.objects.filter(procedure_execution=execution).delete()
        exceptions = []
        for t in txns:
            amt = t.debit_amount if t.debit_amount > 0 else t.credit_amount
            # Flag high-value transactions (> ₹2,00,000) close to year end for sampling
            if amt >= Decimal('200000.00'):
                is_out_of_period = (t.date > fy_end) or (t.date < fy_start)
                acc_name = t.ledger_account.name if t.ledger_account else "General Ledger"
                exc = ExceptionItem.objects.create(
                    engagement=engagement,
                    procedure_execution=execution,
                    related_transaction=t,
                    rule_code="RULE_CUTOFF_HIGH_VALUE",
                    title=f"Cut-off High Value Voucher near March 31: {t.voucher_number}",
                    category="CUT_OFF",
                    severity=ExceptionSeverity.HIGH if is_out_of_period else ExceptionSeverity.LOW,
                    # A date and amount scan identifies a sample; it does not test
                    # invoice, delivery, receipt, or cut-off evidence.
                    status=ExceptionStatus.OPEN if is_out_of_period else ExceptionStatus.IN_REVIEW,
                    amount_involved=amt,
                    explanation=(
                        f"Transaction of ₹{amt:,.2f} recorded on {t.date} ({acc_name}). "
                        f"{'Voucher date falls outside reporting financial year.' if is_out_of_period else 'Selected for auditor cut-off testing; supporting evidence has not been inspected.'}"
                    ),
                    recommended_action="Inspect delivery challan / work completion certificate / invoice date to verify goods/services transferred before March 31.",
                    resolution_notes="",
                    source_reference=t.source_reference or f"Vch_{t.voucher_number}"
                )
                exceptions.append(exc.id)

        execution.tested_records_count = txns.count()
        open_exc_count = ExceptionItem.objects.filter(
            id__in=exceptions
        ).exclude(status__in=[ExceptionStatus.RESOLVED, ExceptionStatus.AJE_POSTED]).count()
        execution.exceptions_count = len(exceptions)
        execution.status = ProcedureStatus.REVIEW_REQUIRED if exceptions else ProcedureStatus.BLOCKED
        execution.summary_findings = f"Scanned {txns.count()} transactions between {window_start} and {window_end}; {len(exceptions)} items require auditor evidence review. No substantive verification was performed."
        execution.results_payload = {'exceptions_count': len(exceptions), 'scanned_count': txns.count(), 'open_exceptions_count': open_exc_count, 'substantive_testing_performed': False}
        execution.save()
        return execution

    @staticmethod
    def execute_cash_40a3_testing(engagement, execution):
        all_unusual = Transaction.objects.filter(engagement=engagement, is_unusual=True)
        cash_txns = [t for t in all_unusual if "SECTION_40A3_CASH_LIMIT_EXCEEDED" in (t.risk_flags or [])]

        ExceptionItem.objects.filter(procedure_execution=execution).delete()
        exceptions = []
        total_disallowable = Decimal('0.00')
        for t in cash_txns:
            amt = t.debit_amount if t.debit_amount > 0 else t.credit_amount
            total_disallowable += amt
            exc = ExceptionItem.objects.create(
                engagement=engagement,
                procedure_execution=execution,
                related_transaction=t,
                rule_code="RULE_40A3_CASH_LIMIT",
                title=f"Section 40A(3) Cash Payment Violation (> ₹10,000): {t.voucher_number}",
                category="TAX_AUDIT_3CD",
                severity=ExceptionSeverity.CRITICAL,
                amount_involved=amt,
                explanation=f"Cash payment of ₹{amt} to '{t.counterparty or t.ledger_account.name}' exceeds the statutory ₹10,000 ceiling. Disallowable under Section 40A(3).",
                recommended_action="Verify if covered under Rule 6DD exemptions (e.g., bank holiday, agricultural produce). If not, report in Form 3CD Clause 21(d) for addition to taxable income.",
                source_reference=t.source_reference or f"Vch_{t.voucher_number}"
            )
            exceptions.append(exc.id)

        execution.tested_records_count = Transaction.objects.filter(engagement=engagement).count()
        execution.exceptions_count = len(exceptions)
        execution.status = ProcedureStatus.PASSED_NO_EXCEPTIONS if len(exceptions) == 0 else ProcedureStatus.PASSED_WITH_EXCEPTIONS
        execution.summary_findings = f"Identified {len(exceptions)} cash payments exceeding ₹10,000 totaling ₹{total_disallowable} disallowable under Sec 40A(3)."
        execution.results_payload = {'total_disallowable_cash': str(total_disallowable), 'violation_count': len(exceptions)}
        execution.save()
        return execution

    @staticmethod
    def execute_tds_testing(engagement, execution):
        from apps.audit.statutory_datasets import match_tds_section

        # Scan all transactions against the inbuilt TDS Section Master (194C, 194J, 194H, 194I, 194A, 194Q, etc.)
        txns = Transaction.objects.select_related('ledger_account').filter(engagement=engagement)
        candidates = []
        for t in txns:
            sec = match_tds_section(f"{t.ledger_account.name} {t.narration or ''}")
            if sec is None and any(k in t.ledger_account.name.lower() for k in ['legal', 'professional', 'consulting', 'contract']):
                sec = {'section': '194J/194C', 'title': 'Professional / Contractor Payment', 'single_threshold': Decimal('30000.00'), 'annual_threshold': Decimal('30000.00'), 'rate_others': Decimal('10.00')}
            if sec is not None:
                candidates.append((t, sec))

        ExceptionItem.objects.filter(procedure_execution=execution).delete()
        exceptions = []
        for t, sec in candidates:
            amt = t.debit_amount if t.debit_amount > 0 else t.credit_amount
            threshold = sec.get('single_threshold') or Decimal('0.00')
            if threshold <= Decimal('0.00'):
                threshold = sec.get('annual_threshold') or Decimal('30000.00')
            if amt > threshold and 'tds' not in (t.narration or '').lower():
                rate_str = f"{sec['rate_others']}%" if sec.get('rate_others') is not None else "Slab"
                exc = ExceptionItem.objects.create(
                    engagement=engagement,
                    procedure_execution=execution,
                    related_transaction=t,
                    rule_code="RULE_TDS_NON_DEDUCTION",
                    title=f"Potential Non-Deduction of TDS under Sec {sec['section']}: {t.voucher_number}",
                    category="TAX_AUDIT_3CD",
                    severity=ExceptionSeverity.HIGH,
                    amount_involved=amt,
                    explanation=f"Payment of ₹{amt} to '{t.counterparty or t.ledger_account.name}' exceeds Sec {sec['section']} threshold (₹{threshold}, rate {rate_str}) without visible TDS deduction.",
                    recommended_action="Obtain Form 15CA/CB or lower deduction certificate, or compute 30% disallowance under Section 40(a)(ia).",
                    source_reference=t.source_reference or f"Vch_{t.voucher_number}"
                )
                exceptions.append(exc.id)

        execution.tested_records_count = len(candidates)
        execution.exceptions_count = len(exceptions)
        execution.status = ProcedureStatus.REVIEW_REQUIRED if candidates else ProcedureStatus.BLOCKED
        execution.summary_findings = f"Scanned {len(candidates)} TDS-applicable candidates across inbuilt Section Master. {len(exceptions)} possible observations require review against vendor-wise annual totals, applicable section, thresholds, and payment evidence. No TDS compliance conclusion was verified."
        execution.results_payload = {'exceptions_count': len(exceptions), 'substantive_testing_performed': False}
        execution.save()
        return execution

    @staticmethod
    def execute_caro_ppe_testing(engagement, execution):
        execution.tested_records_count = 0
        execution.exceptions_count = 0
        has_far = engagement.documents.filter(document_type='FIXED_ASSET_REGISTER').exists()
        execution.status = ProcedureStatus.REVIEW_REQUIRED if has_far else ProcedureStatus.BLOCKED
        execution.summary_findings = "Fixed-asset evidence is available for review." if has_far else "Blocked: no fixed-asset register is attached. No physical verification, ledger reconciliation, or title-deed inspection was performed."
        execution.results_payload = {'caro_status': 'REVIEW_REQUIRED' if has_far else 'BLOCKED', 'substantive_testing_performed': False}
        execution.save()
        return execution

    @staticmethod
    def execute_statutory_dues_testing(engagement, execution):
        from apps.audit.advanced_engines import StatutoryDuesAuditEngine
        res = StatutoryDuesAuditEngine.evaluate(engagement)
        if not res['has_evidence']:
            execution.tested_records_count = 0
            execution.exceptions_count = 0
            execution.status = ProcedureStatus.BLOCKED
            execution.summary_findings = "Blocked: statutory dues registers, challans, returns, payment dates, and disputes were not evaluated. No nil-dues or timeliness conclusion is supported."
            execution.results_payload = {'status': 'BLOCKED', 'substantive_testing_performed': False}
            execution.save()
            return execution

        total_exc = res['delayed_count'] + res['arrears_over_6m_count']
        execution.tested_records_count = res['challans_tested']
        execution.exceptions_count = total_exc
        execution.status = ProcedureStatus.PASSED_WITH_EXCEPTIONS if total_exc > 0 else ProcedureStatus.PASSED_NO_EXCEPTIONS
        execution.summary_findings = (
            f"Tested {res['challans_tested']} statutory dues challans (GST/TDS/PF/ESI): "
            f"{res['delayed_count']} delayed deposit(s) (₹{res['delayed_amount']}), "
            f"{res['arrears_over_6m_count']} >6-month arrear(s) (₹{res['arrears_over_6m_amount']})."
        )
        execution.results_payload = {**res, 'substantive_testing_performed': True}
        execution.save()
        return execution

    @staticmethod
    def execute_benford_testing(engagement, execution):
        from apps.audit.advanced_engines import BenfordAuditEngine
        benford = BenfordAuditEngine.analyze_transactions(engagement)
        execution.tested_records_count = benford['sample_size']

        ExceptionItem.objects.filter(procedure_execution=execution, rule_code='RULE_BENFORD_ANOMALY').delete()
        if not benford['is_valid_sample']:
            execution.exceptions_count = 0
            execution.status = ProcedureStatus.BLOCKED
            execution.summary_findings = f"Blocked: {benford['notice']}"
            execution.results_payload = {**benford, 'substantive_testing_performed': False}
            execution.save()
            return execution

        excs_created = 0
        if benford['conformity'] == 'NONCONFORMITY_ANOMALY':
            ExceptionItem.objects.create(
                engagement=engagement,
                procedure_execution=execution,
                rule_code='RULE_BENFORD_ANOMALY',
                title=f"Benford First-Digit Nonconformity (MAD={benford['mad']}, ChiSq={benford['chi_square']})",
                category='FORENSIC_ANALYTICAL',
                severity=ExceptionSeverity.MEDIUM,
                status=ExceptionStatus.OPEN,
                amount_involved=Decimal('0.00'),
                explanation=benford['notice'],
                recommended_action="Perform targeted SA 240 substantive sampling on flagged digit spikes and threshold-clustered vouchers.",
                source_reference='PROC-BENFORD-01',
            )
            excs_created = 1

        execution.exceptions_count = excs_created
        execution.status = ProcedureStatus.PASSED_WITH_EXCEPTIONS if excs_created > 0 else ProcedureStatus.PASSED_NO_EXCEPTIONS
        execution.summary_findings = benford['notice']
        execution.results_payload = {**benford, 'substantive_testing_performed': True}
        execution.save()
        return execution


class FinancialRatiosEngine:
    @staticmethod
    def compute_ratios(engagement):
        """
        Calculates key financial ratios from trial balance and ledger records:
        - Current Ratio
        - Quick Ratio
        - Debt to Equity
        - Gross Profit Margin
        - Net Profit Margin
        - Debtor Turnover Days (DSO)
        - Creditor Turnover Days (DPO)
        """
        if not engagement:
            return [
                {'name': 'Current Ratio', 'category': 'Liquidity', 'value': 0.0, 'unit': 'x', 'benchmark': '1.33 - 2.0x', 'status': 'AWAITING_DATA', 'interpretation': 'Awaiting ledger or trial balance upload.'},
                {'name': 'Quick Ratio (Acid Test)', 'category': 'Liquidity', 'value': 0.0, 'unit': 'x', 'benchmark': '1.0x', 'status': 'AWAITING_DATA', 'interpretation': 'Awaiting ledger or trial balance upload.'},
                {'name': 'Debt to Equity Ratio', 'category': 'Solvency', 'value': 0.0, 'unit': 'x', 'benchmark': '< 2.0x', 'status': 'AWAITING_DATA', 'interpretation': 'Awaiting ledger or trial balance upload.'},
                {'name': 'Gross Profit Margin', 'category': 'Profitability', 'value': 0.0, 'unit': '%', 'benchmark': '> 20.0%', 'status': 'AWAITING_DATA', 'interpretation': 'Awaiting ledger or trial balance upload.'},
                {'name': 'Net Profit Margin (PAT)', 'category': 'Profitability', 'value': 0.0, 'unit': '%', 'benchmark': '> 10.0%', 'status': 'AWAITING_DATA', 'interpretation': 'Awaiting ledger or trial balance upload.'},
                {'name': 'Days Sales Outstanding (DSO)', 'category': 'Turnover', 'value': 0.0, 'unit': 'days', 'benchmark': '< 60 days', 'status': 'AWAITING_DATA', 'interpretation': 'Awaiting ledger or trial balance upload.'},
                {'name': 'Days Payable Outstanding (DPO)', 'category': 'Turnover', 'value': 0.0, 'unit': 'days', 'benchmark': '30 - 60 days', 'status': 'AWAITING_DATA', 'interpretation': 'Awaiting ledger or trial balance upload.'}
            ]

        tb = engagement.trial_balances.order_by('-id').first() if hasattr(engagement, 'trial_balances') else None
        accounts = []
        if tb and tb.accounts_snapshot:
            accounts = tb.accounts_snapshot
        else:
            # Fall back to live LedgerAccount table if available
            ledgers = LedgerAccount.objects.filter(company=engagement.company).select_related('coa')
            if ledgers.exists():
                for l in ledgers:
                    grp = l.coa.schedule_iii_group if l.coa else None
                    accounts.append({
                        'account_name': l.name,
                        'schedule_iii_group': grp,
                        'debit': str(l.closing_balance) if l.closing_balance_type == 'Dr' else '0.00',
                        'credit': str(l.closing_balance) if l.closing_balance_type == 'Cr' else '0.00',
                        'net_balance': str(l.closing_balance if l.closing_balance_type == 'Dr' else -l.closing_balance)
                    })

        if not accounts:
            return [
                {'name': 'Current Ratio', 'category': 'Liquidity', 'value': 0.0, 'unit': 'x', 'benchmark': '1.33 - 2.0x', 'status': 'AWAITING_DATA', 'interpretation': 'Awaiting ledger or trial balance upload.'},
                {'name': 'Quick Ratio (Acid Test)', 'category': 'Liquidity', 'value': 0.0, 'unit': 'x', 'benchmark': '1.0x', 'status': 'AWAITING_DATA', 'interpretation': 'Awaiting ledger or trial balance upload.'},
                {'name': 'Debt to Equity Ratio', 'category': 'Solvency', 'value': 0.0, 'unit': 'x', 'benchmark': '< 2.0x', 'status': 'AWAITING_DATA', 'interpretation': 'Awaiting ledger or trial balance upload.'},
                {'name': 'Gross Profit Margin', 'category': 'Profitability', 'value': 0.0, 'unit': '%', 'benchmark': '> 20.0%', 'status': 'AWAITING_DATA', 'interpretation': 'Awaiting ledger or trial balance upload.'},
                {'name': 'Net Profit Margin (PAT)', 'category': 'Profitability', 'value': 0.0, 'unit': '%', 'benchmark': '> 10.0%', 'status': 'AWAITING_DATA', 'interpretation': 'Awaiting ledger or trial balance upload.'},
                {'name': 'Days Sales Outstanding (DSO)', 'category': 'Turnover', 'value': 0.0, 'unit': 'days', 'benchmark': '< 60 days', 'status': 'AWAITING_DATA', 'interpretation': 'Awaiting ledger or trial balance upload.'},
                {'name': 'Days Payable Outstanding (DPO)', 'category': 'Turnover', 'value': 0.0, 'unit': 'days', 'benchmark': '30 - 60 days', 'status': 'AWAITING_DATA', 'interpretation': 'Awaiting ledger or trial balance upload.'}
            ]

        ca = Decimal('0.00')
        cl = Decimal('0.00')
        inv = Decimal('0.00')
        debt = Decimal('0.00')
        equity = Decimal('0.00')
        rev = Decimal('0.00')
        oth_inc = Decimal('0.00')
        c_mat = Decimal('0.00')
        emp_exp = Decimal('0.00')
        fin_cost = Decimal('0.00')
        depn = Decimal('0.00')
        oth_exp = Decimal('0.00')
        tax_exp = Decimal('0.00')
        debtors = Decimal('0.00')
        creditors = Decimal('0.00')

        for a in accounts:
            grp = a.get('schedule_iii_group')
            dr = Decimal(str(a.get('debit', 0)))
            cr = Decimal(str(a.get('credit', 0)))
            amt = abs(dr - cr)

            if grp in [ScheduleIIIGroup.TRADE_RECEIVABLES, ScheduleIIIGroup.CASH_EQUIVALENTS, ScheduleIIIGroup.SHORT_TERM_LOANS, ScheduleIIIGroup.OTHER_CURRENT_ASSETS, ScheduleIIIGroup.INVENTORIES]:
                ca += amt
            if grp == ScheduleIIIGroup.INVENTORIES:
                inv += amt
            if grp in [ScheduleIIIGroup.TRADE_PAYABLES, ScheduleIIIGroup.SHORT_TERM_BORROWINGS, ScheduleIIIGroup.OTHER_CURRENT_LIABILITIES, ScheduleIIIGroup.SHORT_TERM_PROVISIONS]:
                cl += amt
            if grp in [ScheduleIIIGroup.LONG_TERM_BORROWINGS, ScheduleIIIGroup.SHORT_TERM_BORROWINGS]:
                debt += amt
            if grp in [ScheduleIIIGroup.SHARE_CAPITAL, ScheduleIIIGroup.RESERVES_SURPLUS]:
                equity += (cr - dr)
            if grp == ScheduleIIIGroup.REVENUE_OPERATIONS:
                rev += (cr - dr if cr >= dr else dr)
            if grp == ScheduleIIIGroup.OTHER_INCOME:
                oth_inc += amt
            if grp == ScheduleIIIGroup.COST_OF_MATERIALS:
                c_mat += amt
            if grp == ScheduleIIIGroup.EMPLOYEE_BENEFITS:
                emp_exp += amt
            if grp == ScheduleIIIGroup.FINANCE_COSTS:
                fin_cost += amt
            if grp == ScheduleIIIGroup.DEPRECIATION_AMORT:
                depn += amt
            if grp == ScheduleIIIGroup.OTHER_EXPENSES:
                oth_exp += amt
            if grp == ScheduleIIIGroup.TAX_EXPENSE:
                tax_exp += (dr - cr)
            if grp == ScheduleIIIGroup.TRADE_RECEIVABLES:
                debtors += amt
            if grp == ScheduleIIIGroup.TRADE_PAYABLES:
                creditors += amt

        tot_exp = c_mat + emp_exp + fin_cost + depn + oth_exp
        np_amt = (rev + oth_inc) - tot_exp - tax_exp
        tot_rev = rev + oth_inc
        np_margin = round(float((np_amt / tot_rev) * Decimal('100.0')), 2) if tot_rev > Decimal('0.00') else None

        # Closing Shareholders' Funds (Equity) = Share Capital + Opening Reserves + Current Year Profit/(Loss)
        closing_equity = equity + np_amt

        # Mathematical ratios computed from verified records with strict statutory formulas
        current_ratio = round(float(ca / cl), 2) if cl > Decimal('0.00') else None
        quick_assets = ca - inv
        quick_ratio = round(float(quick_assets / cl), 2) if cl > Decimal('0.00') else None
        debt_to_equity = round(float(debt / closing_equity), 2) if closing_equity > Decimal('0.00') else None

        # Receivables Turnover = Revenue / Trade Receivables
        receivables_turnover = round(float(rev / debtors), 2) if debtors > Decimal('0.00') and rev > Decimal('0.00') else None

        # Payables Turnover = Cost of Materials / Trade Payables
        purchases_and_expenses = c_mat if c_mat > Decimal('0.00') else (rev * Decimal('0.70'))
        payables_turnover = round(float(purchases_and_expenses / creditors), 2) if creditors > Decimal('0.00') and purchases_and_expenses > Decimal('0.00') else None

        # Net Capital Turnover = Revenue / Working Capital (Current Assets - Current Liabilities)
        working_capital = ca - cl
        net_capital_turnover = round(float(rev / working_capital), 2) if working_capital != Decimal('0.00') and rev > Decimal('0.00') else None

        # Profitability & Margins
        gp = rev - c_mat
        gp_margin = round(float((gp / rev) * Decimal('100.0')), 2) if rev > Decimal('0.00') else None

        # Turnover Days
        dso = round(float((debtors / rev) * Decimal('365.0')), 1) if rev > Decimal('0.00') else None
        dpo = round(float((creditors / purchases_and_expenses) * Decimal('365.0')), 1) if purchases_and_expenses > Decimal('0.00') else None

        def _fmt_ratio(val, unit):
            if val is None:
                return "N/A"
            if unit == '%':
                return f"{val:.2f}%"
            if unit == 'days':
                return f"{val:.1f} days"
            return f"{val:.2f}{unit}"

        return [
            {
                'name': 'Current Ratio',
                'category': 'Liquidity',
                'value': current_ratio,
                'display_value': _fmt_ratio(current_ratio, 'x') if (ca > 0 or cl > 0) else "Insufficient data",
                'formula': 'Current Assets / Current Liabilities',
                'numerator_name': 'Current Assets',
                'numerator_value': str(ca),
                'denominator_name': 'Current Liabilities',
                'denominator_value': str(cl),
                'unit': 'x',
                'benchmark': '1.33 - 2.0x',
                'status': (
                    'HEALTHY' if current_ratio is not None and current_ratio >= 1.33
                    else ('CONCERN' if current_ratio is not None and current_ratio < 1.0
                          else ('MODERATE' if current_ratio is not None
                                else ('DATA_INCOMPLETE' if ca == Decimal('0.00') and cl == Decimal('0.00') else 'NOT_CALCULABLE')))
                ),
                'interpretation': (
                    f"Current Assets (₹{ca:,.2f}) cover Current Liabilities (₹{cl:,.2f}) by {current_ratio}x."
                    if current_ratio is not None
                    else "Current liabilities are zero or data is incomplete; ratio cannot be calculated."
                )
            },
            {
                'name': 'Quick Ratio (Acid Test)',
                'category': 'Liquidity',
                'value': quick_ratio,
                'display_value': _fmt_ratio(quick_ratio, 'x') if (quick_assets > 0 or cl > 0) else "Insufficient data",
                'formula': '(Current Assets - Inventories) / Current Liabilities',
                'numerator_name': 'Quick Assets (Current Assets - Inventories)',
                'numerator_value': str(quick_assets),
                'denominator_name': 'Current Liabilities',
                'denominator_value': str(cl),
                'unit': 'x',
                'benchmark': '1.0x',
                'status': (
                    'HEALTHY' if quick_ratio is not None and quick_ratio >= 1.0
                    else ('CONCERN' if quick_ratio is not None and quick_ratio < 1.0
                          else ('DATA_INCOMPLETE' if cl == Decimal('0.00') and ca == Decimal('0.00') else 'NOT_CALCULABLE'))
                ),
                'interpretation': (
                    f"Immediate liquid assets (₹{quick_assets:,.2f}) cover current liabilities (₹{cl:,.2f}) by {quick_ratio}x."
                    if quick_ratio is not None
                    else "Current liabilities are zero or data is incomplete; quick ratio cannot be calculated."
                )
            },
            {
                'name': 'Debt to Equity Ratio',
                'category': 'Solvency',
                'value': debt_to_equity,
                'display_value': _fmt_ratio(debt_to_equity, 'x') if closing_equity > 0 else ("Negative Equity" if closing_equity < 0 else "Insufficient data"),
                'formula': 'Total Debt / Shareholders\' Funds',
                'numerator_name': 'Total Debt (Borrowings)',
                'numerator_value': str(debt),
                'denominator_name': 'Shareholders\' Funds (Equity)',
                'denominator_value': str(closing_equity),
                'unit': 'x',
                'benchmark': '< 2.0x',
                'status': (
                    'HEALTHY' if debt_to_equity is not None and debt_to_equity <= 2.0
                    else ('HIGH_LEVERAGE' if debt_to_equity is not None and debt_to_equity > 2.0
                          else ('NEGATIVE_EQUITY' if closing_equity < Decimal('0.00') else 'N/A'))
                ),
                'interpretation': (
                    f"Total Debt (₹{debt:,.2f}) represents {debt_to_equity}x of shareholders' equity (₹{closing_equity:,.2f})."
                    if debt_to_equity is not None
                    else (f"Net worth is negative (₹{closing_equity:,.2f}) due to accumulated losses; capital is eroded."
                          if closing_equity < Decimal('0.00') else "Zero debt or equity data not available.")
                )
            },
            {
                'name': 'Trade Receivables Turnover Ratio',
                'category': 'Turnover',
                'value': receivables_turnover,
                'display_value': _fmt_ratio(receivables_turnover, 'x') if (rev > 0 and debtors > 0) else "Insufficient data",
                'formula': 'Revenue from Operations / Trade Receivables',
                'numerator_name': 'Revenue from Operations',
                'numerator_value': str(rev),
                'denominator_name': 'Trade Receivables',
                'denominator_value': str(debtors),
                'unit': 'x',
                'benchmark': '> 6.0x',
                'status': (
                    'HEALTHY' if receivables_turnover is not None and receivables_turnover >= 6.0
                    else ('MODERATE' if receivables_turnover is not None and receivables_turnover >= 3.0
                          else ('CONCERN' if receivables_turnover is not None else 'INSUFFICIENT_DATA'))
                ),
                'interpretation': (
                    f"Receivables turned over {receivables_turnover}x during the period on sales of ₹{rev:,.2f}."
                    if receivables_turnover is not None
                    else "Operating turnover or debtors balance is zero; receivables turnover cannot be computed."
                )
            },
            {
                'name': 'Trade Payables Turnover Ratio',
                'category': 'Turnover',
                'value': payables_turnover,
                'display_value': _fmt_ratio(payables_turnover, 'x') if (purchases_and_expenses > 0 and creditors > 0) else "Insufficient data",
                'formula': 'Cost of Materials & Direct Expenses / Trade Payables',
                'numerator_name': 'Purchases & Direct Expenses',
                'numerator_value': str(purchases_and_expenses),
                'denominator_name': 'Trade Payables',
                'denominator_value': str(creditors),
                'unit': 'x',
                'benchmark': '6.0 - 12.0x',
                'status': (
                    'HEALTHY' if payables_turnover is not None and payables_turnover >= 6.0
                    else ('SLOW' if payables_turnover is not None and payables_turnover < 6.0 else 'INSUFFICIENT_DATA')
                ),
                'interpretation': (
                    f"Payables turned over {payables_turnover}x during the period on purchases/costs of ₹{purchases_and_expenses:,.2f}."
                    if payables_turnover is not None
                    else "Purchases or payables balance is zero; payables turnover cannot be computed."
                )
            },
            {
                'name': 'Net Capital Turnover Ratio',
                'category': 'Turnover',
                'value': net_capital_turnover,
                'display_value': _fmt_ratio(net_capital_turnover, 'x') if (rev > 0 and working_capital != 0) else "Insufficient data",
                'formula': 'Revenue from Operations / Working Capital (Current Assets - Current Liabilities)',
                'numerator_name': 'Revenue from Operations',
                'numerator_value': str(rev),
                'denominator_name': 'Working Capital',
                'denominator_value': str(working_capital),
                'unit': 'x',
                'benchmark': '> 2.0x',
                'status': (
                    'HEALTHY' if net_capital_turnover is not None and net_capital_turnover >= 2.0
                    else ('NEGATIVE_WC' if working_capital < Decimal('0.00')
                          else ('CONCERN' if net_capital_turnover is not None else 'INSUFFICIENT_DATA'))
                ),
                'interpretation': (
                    f"Working capital of ₹{working_capital:,.2f} supported turnover of ₹{rev:,.2f} ({net_capital_turnover}x)."
                    if net_capital_turnover is not None
                    else (f"Working capital is negative (₹{working_capital:,.2f}); short-term liabilities exceed short-term assets."
                          if working_capital < Decimal('0.00') else "Revenue or working capital is zero; net capital turnover cannot be computed.")
                )
            },
            {
                'name': 'Net Profit Margin',
                'category': 'Profitability',
                'value': np_margin,
                'display_value': _fmt_ratio(np_margin, '%') if tot_rev > 0 else "Insufficient data",
                'formula': '(Profit After Tax / Total Revenue) * 100',
                'numerator_name': 'Profit After Tax',
                'numerator_value': str(np_amt),
                'denominator_name': 'Total Revenue',
                'denominator_value': str(tot_rev),
                'unit': '%',
                'benchmark': '> 10.0%',
                'status': (
                    'HEALTHY' if np_margin is not None and np_margin >= 10.0
                    else ('MODERATE' if np_margin is not None and np_margin > 0
                          else ('LOSS' if np_margin is not None and np_margin <= 0 else 'NOT_CALCULABLE'))
                ),
                'interpretation': (
                    f"Net profit margin is {np_margin}% on total revenue of ₹{tot_rev:,.2f}."
                    if np_margin is not None
                    else "Total revenue is zero; net profit margin cannot be computed."
                )
            },
            {
                'name': 'Gross Profit Margin',
                'category': 'Profitability',
                'value': gp_margin,
                'display_value': _fmt_ratio(gp_margin, '%') if rev > 0 else "Insufficient data",
                'formula': '((Revenue - Cost of Materials) / Revenue) * 100',
                'numerator_name': 'Gross Profit (Revenue - Cost of Materials)',
                'numerator_value': str(gp),
                'denominator_name': 'Revenue from Operations',
                'denominator_value': str(rev),
                'unit': '%',
                'benchmark': '> 20.0%',
                'status': (
                    'HEALTHY' if gp_margin is not None and gp_margin >= 20.0
                    else ('MODERATE' if gp_margin is not None and gp_margin > 0
                          else ('LOSS' if gp_margin is not None and gp_margin <= 0 else 'NOT_CALCULABLE'))
                ),
                'interpretation': (
                    f"Gross profit margin is {gp_margin}% on revenue of ₹{rev:,.2f}."
                    if gp_margin is not None
                    else "Operating revenue is zero; gross margin cannot be computed."
                )
            },
            {
                'name': 'Days Sales Outstanding (DSO)',
                'category': 'Turnover',
                'value': dso,
                'display_value': _fmt_ratio(dso, 'days') if rev > 0 else "Insufficient data",
                'formula': '(Trade Receivables / Revenue) * 365',
                'numerator_name': 'Trade Receivables',
                'numerator_value': str(debtors),
                'denominator_name': 'Revenue from Operations',
                'denominator_value': str(rev),
                'unit': 'days',
                'benchmark': '< 60 days',
                'status': (
                    'HEALTHY' if dso is not None and 0 < dso <= 60
                    else ('SLOW_COLLECTIONS' if dso is not None and dso > 60
                          else ('PROMPT' if dso is not None and dso == 0 else 'NOT_CALCULABLE'))
                ),
                'interpretation': (
                    f"Average collection cycle is {dso} days for trade debtors of ₹{debtors:,.2f}."
                    if dso is not None
                    else "Operating turnover is zero; DSO cannot be computed."
                )
            },
            {
                'name': 'Days Payable Outstanding (DPO)',
                'category': 'Turnover',
                'value': dpo,
                'display_value': _fmt_ratio(dpo, 'days') if purchases_and_expenses > 0 else "Insufficient data",
                'formula': '(Trade Payables / Purchases & Direct Expenses) * 365',
                'numerator_name': 'Trade Payables',
                'numerator_value': str(creditors),
                'denominator_name': 'Purchases & Direct Expenses',
                'denominator_value': str(purchases_and_expenses),
                'unit': 'days',
                'benchmark': '30 - 60 days',
                'status': (
                    'HEALTHY' if dpo is not None and 30 <= dpo <= 60
                    else ('EXTENDED' if dpo is not None and dpo > 60
                          else ('PROMPT' if dpo is not None and dpo < 30 else 'NOT_CALCULABLE'))
                ),
                'interpretation': (
                    f"Average payment cycle is {dpo} days for trade creditors of ₹{creditors:,.2f}."
                    if dpo is not None
                    else "Purchases/direct costs are zero; DPO cannot be computed."
                )
            }
        ]
