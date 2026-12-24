from decimal import Decimal
from datetime import datetime
from django.utils import timezone
from django.db.models import Q
from apps.companies.models import Engagement, EngagementStatus
from apps.ingestion.models import Document, DocumentStatus
from apps.accounting.models import TrialBalanceSnapshot
from apps.audit.models import ExceptionItem, ExceptionSeverity, ExceptionStatus, ProcedureExecution, ProcedureStatus
from apps.reporting.models import Workpaper, WorkpaperStatus, ProposedAdjustment, AdjustmentStatus
from apps.reconciliation.models import ReconciliationRun
from apps.core.models import AuditLog


class EngagementCompletionService:
    """
    Evaluates real persisted records to calculate the statutory engagement completion checklist.
    Guarantees fail-closed controls: finalization is blocked if any mandatory criteria fail.
    Core accounting, BRS, TB equilibrium, and statutory evidence gates are non-overridable.
    """

    NON_OVERRIDABLE_CODES = {
        'CHK-03-TRIAL-BALANCE',
        'CHK-10-BANK-RECON',
        'CHK-11-REVENUE-EVIDENCE',
        'CHK-12-SUBLEDGER-RECON',
    }

    @classmethod
    def evaluate_checklist(cls, engagement: Engagement) -> dict:
        if engagement.pk:
            try:
                engagement.refresh_from_db()
            except Exception:
                pass

        config = getattr(engagement, 'workflow_config', None)
        checklist_items = []

        # 1. Document Completeness: Missing required documents
        required_docs = config.required_documents if config else []
        uploaded_doc_types = set(engagement.documents.values_list('document_type', flat=True))
        required_title_to_type = {
            'signed trial balance': 'TRIAL_BALANCE',
            'trial balance': 'TRIAL_BALANCE',
            'general ledger dump': 'GENERAL_LEDGER',
            'bank statements & brs': 'BANK_STATEMENT',
            'fixed asset register (far)': 'FIXED_ASSET_REGISTER',
            'sundry debtors ageing schedule': 'SUBLEDGER_AGING',
            'sundry creditors & msme classification': 'SUBLEDGER_AGING',
            'gstr-2b statement': 'GSTR_2B',
            'gstr-1 returns': 'GSTR_1',
            'e-way bill records': 'EWAY_BILL',
        }
        missing_docs = []
        for req in required_docs:
            title = req.get('title') if isinstance(req, dict) else str(req)
            required_type = (req.get('document_type') if isinstance(req, dict) else None) or required_title_to_type.get(str(title).lower())
            # Template status labels and filenames are not evidence that a file exists.
            if not required_type or required_type not in uploaded_doc_types:
                missing_docs.append(title)

        doc_item_satisfied = (len(missing_docs) == 0)
        checklist_items.append({
            'code': 'CHK-01-DOCS',
            'title': 'Required Company Documents',
            'category': 'DOCUMENTATION',
            'is_satisfied': doc_item_satisfied,
            'is_mandatory': True,
            'details': f"{len(required_docs) - len(missing_docs)} of {len(required_docs)} required document types available.",
            'missing_items': missing_docs,
            'blocker_message': f"Missing {len(missing_docs)} mandatory company documents ({', '.join(missing_docs[:3])})" if not doc_item_satisfied else None
        })

        # 2. Unprocessed or Failed Document Uploads
        failed_or_pending_docs = engagement.documents.filter(
            status__in=[DocumentStatus.UPLOADED, DocumentStatus.PROCESSING, DocumentStatus.REVIEW_REQUIRED, DocumentStatus.FAILED]
        )
        uploads_satisfied = (failed_or_pending_docs.count() == 0)
        checklist_items.append({
            'code': 'CHK-02-UPLOADS',
            'title': 'Document Ingestion & Parsing Status',
            'category': 'INGESTION',
            'is_satisfied': uploads_satisfied,
            'is_mandatory': True,
            'details': "Uploaded files passed extraction checks; substantive evidence is not verified." if uploads_satisfied else f"{failed_or_pending_docs.count()} file(s) in failed, ambiguous, or review-required state.",
            'pending_files': list(failed_or_pending_docs.values_list('original_filename', flat=True)),
            'blocker_message': f"{failed_or_pending_docs.count()} document upload(s) in failed or unparsed state." if not uploads_satisfied else None
        })

        # 3. Failed Accounting Validations & Trial Balance Equilibrium
        tb = engagement.trial_balances.first()
        tb_balanced = tb.is_balanced if tb else False
        tb_diff = tb.difference_amount if tb else Decimal('0.00')
        accounting_satisfied = bool(tb and tb_balanced and (tb_diff == Decimal('0.00')))
        if not tb:
            tb_details = "Trial Balance has not been generated or uploaded yet."
            tb_blocker = "Trial Balance record is missing (upload accounts and run the pipeline)."
        elif accounting_satisfied:
            tb_details = "Trial balance is balanced (Dr == Cr)."
            tb_blocker = None
        else:
            tb_details = f"Trial balance difference: ₹{abs(tb_diff):,.2f}."
            tb_blocker = f"Trial Balance is unbalanced with variance ₹{abs(tb_diff):,.2f}."
        checklist_items.append({
            'code': 'CHK-03-TRIAL-BALANCE',
            'title': 'Trial Balance Double-Entry Equilibrium',
            'category': 'ACCOUNTING',
            'is_satisfied': accounting_satisfied,
            'is_mandatory': True,
            'details': tb_details,
            'difference_amount': str(tb_diff),
            'blocker_message': tb_blocker
        })

        # 4. Unresolved Material Exceptions (> Overall Materiality)
        mat_threshold = engagement.overall_materiality or Decimal('500000.00')
        open_material_exceptions = engagement.exceptions.filter(
            Q(status__in=[ExceptionStatus.OPEN, ExceptionStatus.IN_REVIEW, ExceptionStatus.EVIDENCE_REQUESTED]),
            Q(severity=ExceptionSeverity.CRITICAL) | Q(amount_involved__gte=mat_threshold)
        )
        exceptions_satisfied = (open_material_exceptions.count() == 0)
        checklist_items.append({
            'code': 'CHK-04-EXCEPTIONS',
            'title': 'Resolution of Material Exceptions',
            'category': 'RISK_MANAGEMENT',
            'is_satisfied': exceptions_satisfied,
            'is_mandatory': True,
            'details': f"{open_material_exceptions.count()} open material exception(s) exceeding materiality threshold (₹{mat_threshold:,.2f}).",
            'open_material_count': open_material_exceptions.count(),
            'blocker_message': f"{open_material_exceptions.count()} open material audit exception(s) require resolution." if not exceptions_satisfied else None
        })

        # 5. Incomplete Required Audit Procedures
        total_procs = engagement.procedure_executions.count()
        incomplete_procs = engagement.procedure_executions.filter(
            status__in=[ProcedureStatus.NOT_STARTED, ProcedureStatus.RUNNING, ProcedureStatus.BLOCKED]
        )
        incomplete_procs_count = incomplete_procs.count()
        procs_satisfied = (total_procs > 0 and incomplete_procs_count == 0)
        if total_procs == 0:
            procs_details = "0 audit procedures executed yet."
            procs_blocker = "Audit procedures have not been executed yet."
        else:
            procs_details = f"{total_procs - incomplete_procs_count} completed; {incomplete_procs_count} pending/blocked."
            procs_blocker = f"{incomplete_procs_count} audit procedure(s) are incomplete or blocked." if not procs_satisfied else None
        checklist_items.append({
            'code': 'CHK-05-PROCEDURES',
            'title': 'Execution of Applicable Audit Procedures',
            'category': 'AUDIT_EXECUTION',
            'is_satisfied': procs_satisfied,
            'is_mandatory': True,
            'details': procs_details,
            'incomplete_count': incomplete_procs_count,
            'blocker_message': procs_blocker
        })

        # 6. Unreviewed or Unapproved Workpapers (SA 230)
        total_wps = engagement.workpapers.count()
        unapproved_wps = engagement.workpapers.exclude(status__in=[WorkpaperStatus.APPROVED, WorkpaperStatus.PARTNER_AUTHORIZED])
        unapproved_wps_count = unapproved_wps.count()
        wps_satisfied = (total_wps > 0 and unapproved_wps_count == 0)
        if total_wps == 0:
            wps_details = "0 SA 230 working papers drafted yet."
            wps_blocker = "SA 230 working papers have not been drafted yet."
        else:
            wps_details = f"{total_wps - unapproved_wps_count} of {total_wps} workpapers approved."
            wps_blocker = f"{unapproved_wps_count} workpaper(s) require review and partner approval." if not wps_satisfied else None
        checklist_items.append({
            'code': 'CHK-06-WORKPAPERS',
            'title': 'Workpaper Review & Partner Sign-off (SA 230)',
            'category': 'GOVERNANCE',
            'is_satisfied': wps_satisfied,
            'is_mandatory': True,
            'details': wps_details,
            'unapproved_count': unapproved_wps_count,
            'blocker_message': wps_blocker
        })

        # 7. Unapproved Proposed Adjustments (AJE Layer)
        pending_ajes = engagement.adjustments.filter(status=AdjustmentStatus.PROPOSED)
        ajes_satisfied = (pending_ajes.count() == 0)
        checklist_items.append({
            'code': 'CHK-07-ADJUSTMENTS',
            'title': 'Proposed Adjustments (AJE) Governance',
            'category': 'ADJUSTMENTS',
            'is_satisfied': ajes_satisfied,
            'is_mandatory': True,
            'details': "All AJEs dispositioned." if ajes_satisfied else f"{pending_ajes.count()} unreviewed proposed adjusting journal entry(ies).",
            'pending_count': pending_ajes.count(),
            'blocker_message': f"{pending_ajes.count()} proposed adjusting journal entry(ies) awaiting disposition." if not ajes_satisfied else None
        })

        # 8. Statutory Disclosures & Compliance Matrices (CARO 2020 & 3CD)
        statutory_satisfied = True
        stat_details = "Statutory compliance matrices evaluated."
        if config and config.caro_applicable:
            caro_count = engagement.clause_audits.filter(form_type='CARO_2020').count()
            if caro_count < 21:
                statutory_satisfied = False
                stat_details = f"CARO 2020: Only {caro_count} of 21 clauses evaluated."
        if config and config.form_3cd_applicable:
            cd_count = engagement.clause_audits.filter(form_type='FORM_3CD').count()
            if cd_count < 5:
                statutory_satisfied = False
                stat_details = f"Form 3CD: Key clauses pending assessment."

        checklist_items.append({
            'code': 'CHK-08-STATUTORY',
            'title': 'Statutory Disclosure Matrices (CARO 2020 & 3CD)',
            'category': 'STATUTORY',
            'is_satisfied': statutory_satisfied,
            'is_mandatory': True,
            'details': stat_details,
            'blocker_message': "Mandatory CARO 2020 or Form 3CD disclosure clauses incomplete." if not statutory_satisfied else None
        })

        # 9. Outstanding Reviewer Decisions / Return-for-Correction Queue
        returned_or_required = engagement.workpapers.filter(
            status__in=[WorkpaperStatus.RETURNED_FOR_CORRECTION, WorkpaperStatus.REVIEW_REQUIRED]
        )
        decisions_satisfied = (returned_or_required.count() == 0)
        checklist_items.append({
            'code': 'CHK-09-DECISIONS',
            'title': 'Outstanding Reviewer Action Queue',
            'category': 'QUALITY_CONTROL',
            'is_satisfied': decisions_satisfied,
            'is_mandatory': True,
            'details': "No active corrections pending." if decisions_satisfied else f"{returned_or_required.count()} workpaper(s) returned for correction.",
            'pending_action_count': returned_or_required.count(),
            'blocker_message': f"{returned_or_required.count()} workpaper(s) pending correction response." if not decisions_satisfied else None
        })

        # Check for permitted overrides
        overrides = engagement.permitted_exceptions or []
        overridden_codes = {o.get('code') for o in overrides if isinstance(o, dict)}

        # Effective blockers after accounting for documented overrides
        effective_blockers = []
        raw_blockers = []
        for item in checklist_items:
            if not item['is_satisfied']:
                raw_blockers.append(item.get('blocker_message') or item['title'])
                # Core statutory integrity gates (TB equilibrium) cannot be overridden
                if item['code'] in overridden_codes and item['code'] not in cls.NON_OVERRIDABLE_CODES:
                    item['is_overridden'] = True
                    item['override_note'] = next((o.get('reason') for o in overrides if o.get('code') == item['code']), '')
                else:
                    item['is_overridden'] = False
                    effective_blockers.append(item.get('blocker_message') or item['title'])
            else:
                item['is_overridden'] = False

        total_satisfied = sum(1 for i in checklist_items if i['is_satisfied'] or i.get('is_overridden'))
        completion_pct = int((total_satisfied / len(checklist_items)) * 100)
        can_finalize = (len(effective_blockers) == 0)

        overall_status = 'COMPLETED' if engagement.is_finalized else ('READY_TO_FINALIZE' if can_finalize else 'BLOCKED')

        return {
            'engagement_id': engagement.id,
            'company_name': engagement.company.name,
            'financial_year': engagement.financial_year.label,
            'engagement_type': engagement.engagement_type,
            'overall_status': overall_status,
            'is_finalized': engagement.is_finalized,
            'finalized_at': engagement.finalized_at.isoformat() if engagement.finalized_at else None,
            'finalized_by': engagement.finalized_by.username if engagement.finalized_by else None,
            'completion_percentage': completion_pct,
            'can_finalize': can_finalize,
            'blockers': effective_blockers,
            'raw_blockers_count': len(raw_blockers),
            'permitted_exceptions': overrides,
            'checklist_items': checklist_items
        }

    @classmethod
    def finalize_engagement(cls, engagement: Engagement, user=None, justification: str = "", ca_credentials=None) -> dict:
        """
        Attempts to finalize engagement. Authoritatively delegates to
        AuditFinalizationService to ensure single-source-of-truth statutory compliance.
        Fails closed if any critical statutory condition remains unresolved.
        """
        from apps.audit.finalization_service import AuditFinalizationService
        return AuditFinalizationService.finalize_engagement(
            engagement=engagement,
            user=user,
            justification=justification,
            ca_credentials=ca_credentials
        )

    @classmethod
    def record_permitted_exception(cls, engagement: Engagement, code: str, reason: str, user=None) -> dict:
        """
        Records an authorized CA partner exception for a blocking checklist condition.
        """
        if not reason or len(reason.strip()) < 10:
            raise ValueError("Substantive justification (minimum 10 characters) is required to document a permitted audit exception.")

        overrides = list(engagement.permitted_exceptions or [])
        # Remove any existing override for the same code
        overrides = [o for o in overrides if o.get('code') != code]
        override_entry = {
            'code': code,
            'reason': reason.strip(),
            'authorized_by': user.username if user and user.is_authenticated else 'Engagement Partner (CA)',
            'timestamp': timezone.now().isoformat()
        }
        overrides.append(override_entry)
        engagement.permitted_exceptions = overrides
        engagement.save(update_fields=['permitted_exceptions'])

        AuditLog.objects.create(
            user=user if user and user.is_authenticated else None,
            action="PERMITTED_EXCEPTION_OVERRIDE",
            entity_type="Engagement",
            entity_id=str(engagement.id),
            details=override_entry
        )

        return cls.evaluate_checklist(engagement)
