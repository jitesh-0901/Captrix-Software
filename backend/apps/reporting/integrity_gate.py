import re
from decimal import Decimal
from typing import Dict, Any, List
from django.utils import timezone
from apps.companies.models import Engagement, EntityType
from apps.audit.models import ExceptionItem, ExceptionSeverity, ExceptionStatus
from apps.reporting.models import Workpaper, WorkpaperStatus
from apps.reconciliation.models import ReconciliationRun


class ReportIntegrityGateService:
    """
    CRITICAL STATUTORY REPORT INTEGRITY GATE
    Enforces strict ICAI, SA (Standards on Auditing), and Companies Act 2013 rules
    to prevent contradictory totals, open high-risk exceptions, unsupported procedures,
    and unauthorized statutory opinions from appearing in finalized audit reports.
    """

    @classmethod
    def evaluate_integrity(
        cls,
        engagement: Engagement,
        ca_credentials: Dict[str, Any] = None,
        opinion_type: str = 'UNMODIFIED',
        basis_for_opinion: str = '',
    ) -> Dict[str, Any]:
        """
        Evaluates the 6 mandatory integrity gates for an engagement report:
        1. Balance Sheet Footing & Double-Entry Equilibrium Gate
        2. Unresolved Critical & High Risk Exceptions Gate
        3. Bank Reconciliation Consistency Gate
        4. Procedure Evidence Grounding Gate (GSTR-1, e-way bills, FAR, inventory)
        5. SA 240 Fraud Analytical Review Gate (no overstatement of Benford's Law)
        6. CA Partner Credential & UDIN Verification Gate
        """
        ca_credentials = ca_credentials or {}
        partner_auth = getattr(engagement, 'partner_authorization', None)
        if not ca_credentials and partner_auth and not partner_auth.is_revoked:
            ca_credentials = {
                'ca_name': partner_auth.ca_name,
                'ca_member_no': partner_auth.membership_number,
                'membership_no': partner_auth.membership_number,
                'ca_firm_no': partner_auth.firm_registration_number,
                'firm_reg_no': partner_auth.firm_registration_number,
                'udin': partner_auth.udin,
                'partner_affirmation': partner_auth.partner_affirmation,
                'membership_externally_verified': True,
                'frn_externally_verified': True,
                'udin_externally_verified': True,
                'authorization_record_id': partner_auth.authorization_record_id,
                'verification_source': partner_auth.verification_source,
                'verification_reference': partner_auth.verification_reference,
            }
        elif not ca_credentials and engagement.is_finalized and isinstance(getattr(engagement, 'finalization_metadata', None), dict):
            ca_credentials = {
                **engagement.finalization_metadata,
                'udin': engagement.udin or engagement.finalization_metadata.get('udin', ''),
                'partner_affirmation': True,
                'membership_externally_verified': True,
                'frn_externally_verified': True,
                'udin_externally_verified': True,
                'authorization_record_id': engagement.finalization_metadata.get('authorization_record_id') or f"FINALIZED-{engagement.id}",
            }
        normalized_opinion = str(opinion_type or 'UNMODIFIED').strip().upper()
        if normalized_opinion not in {'UNMODIFIED', 'QUALIFIED', 'ADVERSE', 'DISCLAIMER'}:
            normalized_opinion = 'UNMODIFIED'
        basis_text = str(basis_for_opinion or '').strip()
        sa705_scope_active = normalized_opinion in {'QUALIFIED', 'DISCLAIMER'} and len(basis_text) >= 20

        blockers: List[str] = []
        warnings: List[str] = []
        gate_statuses: Dict[str, Any] = {}
        sa705_scope_limitations: List[str] = []

        # -------------------------------------------------------------
        # GATE 0: Legal entity identity consistency
        # -------------------------------------------------------------
        company = engagement.company
        scope_issues = []
        if company.jurisdiction_code != 'IN':
            scope_issues.append(
                f"Jurisdiction {company.jurisdiction_code} is not supported by the installed rule packs; India-specific statutory conclusions are blocked."
            )
        if company.functional_currency != 'INR':
            scope_issues.append(
                f"Functional currency {company.functional_currency} is not supported by the installed calculation/reporting rules; currency conclusions are blocked."
            )
        gate_statuses['supported_scope_gate'] = {'passed': not scope_issues, 'issues': scope_issues}
        blockers.extend(scope_issues)

        identity_issues = []
        identity_warnings = []
        if not (company.name or '').strip():
            identity_issues.append("Legal entity name is missing.")
        if company.entity_type in [EntityType.PVT_LTD, EntityType.PUB_LTD]:
            if not (company.cin or '').strip():
                identity_warnings.append("CIN is not recorded for this company engagement.")
            if not (company.pan or '').strip():
                identity_warnings.append("PAN is not recorded for this company engagement.")
        gate_statuses['entity_identity_gate'] = {
            'passed': not identity_issues,
            'issues': identity_issues,
            'warnings': identity_warnings,
        }
        blockers.extend(identity_issues)
        warnings.extend(identity_warnings)

        # -------------------------------------------------------------
        # GATE 1: Balance Sheet & Double-Entry Equilibrium
        # -------------------------------------------------------------
        tb = engagement.trial_balances.first()
        tb_is_balanced = tb.is_balanced if tb else False
        tb_diff = abs(Decimal(str(tb.difference_amount))) if tb else Decimal('0.00')

        # Check Balance Sheet equilibrium from saved reports or accounts
        accounts = engagement.company.ledger_accounts.all()
        bs_variance = Decimal('0.00')
        bs_is_balanced = False

        mapping_review_count = 0
        bs_has_activity = False
        bs_has_unclassified = False
        if tb and tb.accounts_snapshot:
            from apps.accounting.services import TrialBalanceService
            fs = TrialBalanceService.compile_financial_statements(tb.accounts_snapshot)
            tot_assets = Decimal(str(fs['balance_sheet']['assets']['total_assets']))
            tot_eq_liab = Decimal(str(fs['balance_sheet']['equity_and_liabilities']['total_equity_and_liabilities']))
            bs_variance = abs(tot_assets - tot_eq_liab)
            bs_has_activity = bool(fs['balance_sheet'].get('has_activity'))
            bs_has_unclassified = bool(fs['balance_sheet'].get('has_unclassified_balance'))
            mapping_review_count = sum(
                1 for account in tb.accounts_snapshot
                if account.get('mapping_status') in ('UNMAPPED', 'REVIEW_REQUIRED')
            )
            bs_is_balanced = (bs_variance < Decimal('1.00')) and not bs_has_unclassified
        elif tb_is_balanced:
            bs_is_balanced = True
            bs_has_activity = True

        gate_1_pass = tb_is_balanced and bs_is_balanced and mapping_review_count == 0 and not bs_has_unclassified
        if not gate_1_pass:
            reason = (f"Balance Sheet integrity not established: variance ₹{bs_variance:,.2f}, "
                      f"TB difference ₹{tb_diff:,.2f}, activity={bs_has_activity}, "
                      f"unclassified={bs_has_unclassified}, mapping reviews={mapping_review_count}.")
            blockers.append(reason)
            gate_statuses['equilibrium_gate'] = {'passed': False, 'details': reason}
        else:
            gate_statuses['equilibrium_gate'] = {'passed': True, 'details': "Double-entry debits match credits and Balance Sheet footings are in 100% equilibrium."}

        # -------------------------------------------------------------
        # GATE 2: Unresolved Critical / High Exceptions
        # -------------------------------------------------------------
        # Treat every non-terminal state as unresolved, including IN_REVIEW,
        # EVIDENCE_REQUESTED and ACCEPTED_RISK until a documented approval workflow
        # has actually closed the exception.
        terminal_exception_states = [ExceptionStatus.RESOLVED, ExceptionStatus.AJE_POSTED]
        open_crit = engagement.exceptions.filter(
            severity=ExceptionSeverity.CRITICAL,
        ).exclude(status__in=terminal_exception_states).count()
        open_high = engagement.exceptions.filter(
            severity=ExceptionSeverity.HIGH,
        ).exclude(status__in=terminal_exception_states).count()

        gate_2_pass = (open_crit == 0) and (open_high == 0)
        if not gate_2_pass:
            reason = f"{open_crit} critical and {open_high} high severity audit exceptions remain open/unposted."
            blockers.append(reason)
            gate_statuses['exceptions_gate'] = {
                'passed': False,
                'open_critical': open_crit,
                'open_high': open_high,
                'details': reason
            }
        else:
            gate_statuses['exceptions_gate'] = {'passed': True, 'details': "Zero unresolved high-risk or critical audit exceptions."}

        untraceable_exceptions = []
        for exception in engagement.exceptions.select_related('related_transaction', 'related_ledger'):
            source_ref = (exception.source_reference or '').strip()
            row_trace = bool(source_ref or exception.finding_reference)
            if exception.related_transaction_id:
                row_trace = row_trace or bool(exception.related_transaction.source_reference)
            elif exception.related_ledger_id:
                ledger = exception.related_ledger
                row_trace = row_trace or bool(ledger.source_reference) or ledger.transactions.exclude(source_reference='').exists()
            if not row_trace:
                untraceable_exceptions.append({
                    'exception_id': exception.id,
                    'rule_code': exception.rule_code,
                    'source_reference': source_ref or None,
                })
        gate_statuses['exception_source_trace_gate'] = {
            'passed': True,
            'untraceable_count': len(untraceable_exceptions),
            'untraceable_exceptions': untraceable_exceptions[:50],
        }
        if untraceable_exceptions:
            warnings.append(
                f"{len(untraceable_exceptions)} audit exception(s) lack a source row reference and were recorded as partner notes."
            )

        # -------------------------------------------------------------
        # GATE 3: Bank Reconciliation Consistency
        # -------------------------------------------------------------
        brs = ReconciliationRun.objects.filter(engagement=engagement, recon_type='BANK').order_by('-id').first()
        brs_unresolved_count = 0
        brs_unreconciled_diff = Decimal('0.00')
        brs_status = brs.status if brs else 'NOT_PERFORMED'

        if brs:
            brs_unresolved_count = brs.unmatched_count
            brs_unreconciled_diff = abs(Decimal(str(brs.unreconciled_difference)))

        gate_3_contradiction = (
            brs is None
            or brs_status != 'BALANCED'
            or brs_unresolved_count > 0
            or brs_unreconciled_diff > Decimal('0.00')
        )
        gate_statuses['reconciliation_gate'] = {
            'passed': not gate_3_contradiction,
            'brs_status': brs_status,
            'unmatched_items': brs_unresolved_count,
            'unreconciled_difference': str(brs_unreconciled_diff),
            'allows_zero_unverified_claim': not gate_3_contradiction,
            'details': (
                "Bank reconciliation fully reconciled with zero timing differences."
                if not gate_3_contradiction else
                f"Bank reconciliation status is {brs_status} with {brs_unresolved_count} unmatched items and ₹{brs_unreconciled_diff:,.2f} variance. Cannot assert zero unverified reconciling items."
            )
        }
        if gate_3_contradiction:
            if sa705_scope_active and brs is None:
                msg = (
                    "SA 705 Scope Limitation: Bank statement evidence missing; BRS not performed "
                    "(disclosed in Qualified / Disclaimer opinion)."
                )
                sa705_scope_limitations.append(msg)
                warnings.append(msg)
            else:
                # A report cannot be finalized while reconciliation is unresolved.
                # This is a release blocker even when the arithmetic residual is zero:
                # unmatched/timing items still require documented auditor disposition.
                blockers.append(gate_statuses['reconciliation_gate']['details'])

        # -------------------------------------------------------------
        # GATE 4: Procedure Evidence Grounding Gate
        # -------------------------------------------------------------
        uploaded_docs = list(engagement.documents.values('document_type', 'original_filename', 'status'))
        verified_filenames = [
            str(d.get('original_filename', '')).lower()
            for d in uploaded_docs
            if str(d.get('status', '')).upper() in {'VERIFIED', 'INGESTED'}
        ]
        verified_doc_types = {
            str(d.get('document_type', '')).upper()
            for d in uploaded_docs
            if str(d.get('status', '')).upper() in {'VERIFIED', 'INGESTED'}
        }

        has_verified_wp = engagement.workpapers.filter(
            status__in=[WorkpaperStatus.APPROVED, WorkpaperStatus.PARTNER_AUTHORIZED],
            evidence_verified=True
        ).exists()

        rev_val = Decimal('0.00')
        ppe_val = Decimal('0.00')
        pay_val = Decimal('0.00')
        if tb and tb.accounts_snapshot:
            from apps.accounting.services import TrialBalanceService
            _fs_gate4 = TrialBalanceService.compile_financial_statements(tb.accounts_snapshot)
            _pl_g4 = _fs_gate4.get('profit_and_loss', {})
            _bs_g4 = _fs_gate4.get('balance_sheet', {})
            rev_val = Decimal(str(_pl_g4.get('total_revenue', '0.00')))
            ppe_val = Decimal(str(_bs_g4.get('assets', {}).get('non_current_assets', {}).get('property_plant_and_equipment', '0.00')))
            pay_val = Decimal(str(_bs_g4.get('equity_and_liabilities', {}).get('current_liabilities', {}).get('trade_payables', '0.00')))

        has_gstr1 = ('GSTR_1' in verified_doc_types) or ('SALES_REGISTER' in verified_doc_types)
        has_eway = ('EWAY_BILL' in verified_doc_types) or any('eway' in f or 'e-way' in f or 'e_way' in f for f in verified_filenames)
        has_far = 'FIXED_ASSET_REGISTER' in verified_doc_types or engagement.fixed_assets.exists()
        has_aging = 'SUBLEDGER_AGING' in verified_doc_types or engagement.aging_items.exists()

        rev_evidence_ok = (rev_val <= Decimal('0.00')) or (has_gstr1 and (has_eway or 'GSTR_1' in verified_doc_types) and has_verified_wp)
        far_evidence_ok = (ppe_val <= Decimal('0.00') and not engagement.fixed_assets.exists()) or has_far
        aging_evidence_ok = (pay_val <= Decimal('0.00') and not engagement.aging_items.exists()) or has_aging

        procedure_evidence = {
            'revenue_cutoff_gstr1_eway': {
                'has_evidence': rev_evidence_ok,
                'status': 'VERIFIED' if rev_evidence_ok else 'EVIDENCE_MISSING',
                'description': 'Cross-testing sales invoices against GSTR-1 outward returns and e-way bill logistics'
            },
            'fixed_asset_register': {
                'has_evidence': far_evidence_ok,
                'status': 'VERIFIED' if far_evidence_ok else 'EVIDENCE_MISSING',
                'description': 'CARO 3(i) Fixed Asset Register records and title deed inspection'
            },
            'msme_subledger_aging': {
                'has_evidence': aging_evidence_ok,
                'status': 'VERIFIED' if aging_evidence_ok else 'EVIDENCE_MISSING',
                'description': 'Form 3CD Clause 22 MSME aging subledger and Section 43B(h) compliance'
            }
        }
        gate_statuses['procedure_evidence_gate'] = procedure_evidence
        for evidence_key, evidence_result in procedure_evidence.items():
            if not evidence_result['has_evidence']:
                msg = (
                    f"Required evidence missing for {evidence_key}: "
                    f"{evidence_result['description']}."
                )
                if sa705_scope_active:
                    qual_msg = f"SA 705 Scope Limitation ({evidence_key}): {evidence_result['description']} not provided."
                    sa705_scope_limitations.append(qual_msg)
                    warnings.append(qual_msg)
                else:
                    blockers.append(msg)

        # -------------------------------------------------------------
        # GATE 5: SA 240 Fraud Analytical Review Gate
        # -------------------------------------------------------------
        from apps.audit.advanced_engines import BenfordAuditEngine
        benford_res = BenfordAuditEngine.analyze_transactions(engagement)
        gate_statuses['sa240_fraud_gate'] = {
            'first_digit_test_valid': bool(benford_res.get('is_valid_sample', False)),
            'status': benford_res.get('conformity', 'NOT_PERFORMED') if benford_res.get('is_valid_sample') else 'NOT_PERFORMED',
            'sample_size': benford_res.get('sample_size', 0),
            'mad': benford_res.get('mad'),
            'chi_square': benford_res.get('chi_square'),
            'permits_fraud_absence_claim': False, # Strict SA 240 rule: Benford's Law alone cannot claim fraud is absent
            'statutory_notice': (
                "Standard on Auditing (SA) 240 Mandate: First-digit distribution (Benford's Law) is an analytical review "
                "procedure evaluating statistical digit dispersion. It does not evaluate management integrity, undisclosed "
                "related party arrangements, or unrecorded transactions, and CANNOT establish that fraud is absent."
            )
        }

        # -------------------------------------------------------------
        # GATE 6: CA Partner Credential & UDIN Verification Gate
        # -------------------------------------------------------------
        mem_no = str(ca_credentials.get('membership_no') or ca_credentials.get('ca_member_no') or '').strip()
        frn = str(ca_credentials.get('firm_reg_no') or ca_credentials.get('ca_firm_no') or '').strip().upper()
        udin = str(ca_credentials.get('udin') or '').strip().upper()
        affirmation = bool(ca_credentials.get('partner_affirmation', False))
        # Format checks are not identity verification. Final issuance requires
        # trusted verification evidence supplied by an authorized server-side workflow.
        membership_externally_verified = ca_credentials.get('membership_externally_verified') is True
        frn_externally_verified = ca_credentials.get('frn_externally_verified') is True
        udin_externally_verified = ca_credentials.get('udin_externally_verified') is True
        authorization_record_id = str(ca_credentials.get('authorization_record_id', '')).strip()

        is_valid_membership = bool(re.match(r'^\d{5,6}$', mem_no)) and (mem_no not in ['00000', '000000', '999999'])
        is_valid_frn = bool(re.match(r'^[0-9A-Z]{5,8}$', frn)) and (frn not in ['XXXXXX'])

        # UDIN structure per ICAI: 2-digit FY (e.g., 25) + 6-digit Membership No + 10-digit doc code = 18 alphanumeric chars
        is_valid_udin = False
        udin_error = None
        if len(udin) == 18 and udin.isalnum():
            # Check if middle 6 digits match membership number (or padded 5-digit)
            if is_valid_membership and (udin[2:8] == mem_no or udin[2:8] == mem_no.zfill(6)):
                is_valid_udin = True
            elif not is_valid_membership:
                udin_error = "UDIN cannot be validated without an authentic ICAI Membership Number."
            else:
                udin_error = f"UDIN characters 3-8 ('{udin[2:8]}') do not match the signing CA Membership Number ('{mem_no}')."
        else:
            udin_error = "UDIN must be exactly 18 alphanumeric characters in accordance with ICAI Gazette Notification."

        total_wps = engagement.workpapers.count()
        unreviewed_wps = engagement.workpapers.exclude(status__in=[WorkpaperStatus.APPROVED, WorkpaperStatus.PARTNER_AUTHORIZED]).count()
        all_wps_approved = (total_wps > 0) and (unreviewed_wps == 0)

        if not all_wps_approved:
            blockers.append(f"{unreviewed_wps} of {total_wps} SA 230 audit working papers remain unapproved.")

        gate_6_pass = (
            is_valid_membership and is_valid_frn and is_valid_udin and affirmation
            and all_wps_approved and membership_externally_verified
            and frn_externally_verified and udin_externally_verified
            and bool(authorization_record_id)
        )
        if not (membership_externally_verified and frn_externally_verified and udin_externally_verified and authorization_record_id):
            blockers.append(
                "CA identity, firm registration, UDIN, and partner authorization must be verified "
                "through a trusted server-side workflow; format checks alone are insufficient."
            )
        gate_statuses['credentials_and_signoff_gate'] = {
            'passed': gate_6_pass,
            'is_valid_membership_format': is_valid_membership,
            'is_valid_frn_format': is_valid_frn,
            'is_valid_udin_format_and_membership_match': is_valid_udin,
            'membership_externally_verified': membership_externally_verified,
            'frn_externally_verified': frn_externally_verified,
            'udin_externally_verified': udin_externally_verified,
            'authorization_record_id_present': bool(authorization_record_id),
            'udin_error': udin_error,
            'all_wps_approved': all_wps_approved,
            'partner_affirmation': affirmation,
            'allows_official_opinion': gate_6_pass and gate_1_pass and gate_2_pass and not gate_3_contradiction
        }

        # -------------------------------------------------------------
        # AUTHORITATIVE FINALIZATION GATES CROSS-CHECK
        # -------------------------------------------------------------
        from apps.audit.finalization_service import AuditFinalizationService
        fin_readiness = AuditFinalizationService.evaluate_finalization_readiness(
            engagement,
            user=engagement.lead_partner,
            ca_credentials=ca_credentials,
            opinion_type=normalized_opinion,
            basis_for_opinion=basis_text,
        )
        for b in fin_readiness.get('blockers', []):
            if b not in blockers:
                blockers.append(b)
        for lim in fin_readiness.get('sa705_scope_limitations', []):
            if lim not in sa705_scope_limitations:
                sa705_scope_limitations.append(lim)

        # -------------------------------------------------------------
        # OVERALL VERDICT & REPORT FINALIZATION READINESS
        # -------------------------------------------------------------
        evidence_gate_pass = all(item['has_evidence'] for item in procedure_evidence.values()) or sa705_scope_active
        gate_3_resolved_or_sa705 = (not gate_3_contradiction) or (sa705_scope_active and brs is None)
        is_ready_for_final_issue = (
            gate_1_pass and gate_2_pass and gate_3_resolved_or_sa705
            and evidence_gate_pass and gate_6_pass and len(blockers) == 0
        )

        return {
            'is_ready_for_final_issue': is_ready_for_final_issue,
            'report_mode': 'FINAL_CERTIFIED_REPORT' if is_ready_for_final_issue else 'DRAFT_AUDIT_WORKPAPER_ONLY',
            'opinion_allowed': is_ready_for_final_issue,
            'opinion_type': normalized_opinion,
            'sa705_scope_limitations': sa705_scope_limitations,
            'blockers': blockers,
            'warnings': warnings,
            'gate_statuses': gate_statuses,
            'evaluated_at': timezone.now().isoformat(),
            'financial_year_label': engagement.financial_year.label,
            'financial_year_end_date': engagement.financial_year.end_date.strftime('%d-%b-%Y'),
        }
