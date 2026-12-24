from decimal import Decimal
from rest_framework import viewsets, status
from rest_framework.response import Response
from rest_framework.decorators import action
from .models import (
    AuditProcedure, ProcedureExecution, ExceptionItem,
    FixedAsset, SubledgerAgingItem, RelatedParty, StatutoryClauseAudit, ExceptionStatus
)
from .serializers import (
    AuditProcedureSerializer, ProcedureExecutionSerializer, ExceptionItemSerializer,
    FixedAssetSerializer, SubledgerAgingItemSerializer, RelatedPartySerializer,
    StatutoryClauseAuditSerializer
)
from .services import AuditProcedureRunner, FinancialRatiosEngine
from .far_depreciation import FixedAssetAuditEngine
from .subledger_analytics import SubledgerAnalyticsEngine
from .forensic_scrutiny import ForensicScrutinyEngine
from .statutory_forms import StatutoryFormMatrixEngine
from .compliance_rules import ComplianceRuleRegistry
from apps.companies.models import Engagement
from datetime import date
from apps.core.security import TenantScopedModelViewSet, accessible_engagements, require_roles

class AuditProcedureViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = AuditProcedure.objects.all()
    serializer_class = AuditProcedureSerializer

class ProcedureExecutionViewSet(TenantScopedModelViewSet):
    queryset = ProcedureExecution.objects.all().select_related('procedure', 'engagement')
    serializer_class = ProcedureExecutionSerializer

    def get_queryset(self):
        qs = super().get_queryset()
        engagement_id = self.request.query_params.get('engagement')
        category = self.request.query_params.get('category')
        if engagement_id:
            qs = qs.filter(engagement_id=engagement_id)
        if category:
            qs = qs.filter(procedure__category=category)
        return qs

    @action(detail=False, methods=['post'])
    def run_all(self, request):
        engagement_id = request.data.get('engagement')
        engagement = accessible_engagements(request.user).filter(id=engagement_id).first()
        if not engagement:
            engagement = accessible_engagements(request.user).first()
        if not engagement:
            return Response({'error': 'No engagement found'}, status=status.HTTP_404_NOT_FOUND)

        results = AuditProcedureRunner.run_all_procedures(engagement)
        executions = ProcedureExecution.objects.filter(engagement=engagement)
        serializer = self.get_serializer(executions, many=True)
        return Response({
            'message': f"Executed {len(results)} procedures successfully",
            'executions': serializer.data
        })

    @action(detail=False, methods=['get'])
    def ratios(self, request):
        engagement_id = request.query_params.get('engagement')
        engagement_qs = accessible_engagements(request.user)
        engagement = engagement_qs.filter(id=engagement_id).first() if engagement_id else engagement_qs.first()
        ratios = FinancialRatiosEngine.compute_ratios(engagement)
        return Response(ratios)

    @action(detail=False, methods=['get'])
    def forensic_journals(self, request):
        engagement_id = request.query_params.get('engagement')
        engagement_qs = accessible_engagements(request.user)
        engagement = engagement_qs.filter(id=engagement_id).first() if engagement_id else engagement_qs.first()
        if not engagement:
            return Response({'error': 'No engagement found'}, status=status.HTTP_404_NOT_FOUND)
        analysis = ForensicScrutinyEngine.scrutinize_manual_journals(engagement)
        return Response(analysis)

    @action(detail=False, methods=['post'])
    def evaluate_compliance_rules(self, request):
        engagement_id = request.data.get('engagement')
        engagement_qs = accessible_engagements(request.user)
        engagement = engagement_qs.filter(id=engagement_id).first() if engagement_id else engagement_qs.first()
        if not engagement:
            return Response({'error': 'No engagement found'}, status=status.HTTP_404_NOT_FOUND)
        context_data = request.data.get('context_data', {})
        results = ComplianceRuleRegistry.evaluate_all(engagement, context_data)
        return Response(results)

    @action(detail=False, methods=['get'])
    def advanced_analytics(self, request):
        """Return Benford analysis, SA 530 MUS samples, Ind AS 7 Cash Flow, Adjusted TB, Tax Computation, and Notes."""
        engagement_id = request.query_params.get('engagement')
        engagement_qs = accessible_engagements(request.user)
        engagement = engagement_qs.filter(id=engagement_id).first() if engagement_id else engagement_qs.first()
        if not engagement:
            return Response({'error': 'No engagement found'}, status=status.HTTP_404_NOT_FOUND)

        from apps.reporting.report_builder import ConsolidatedAuditReportBuilder
        from apps.audit.advanced_engines import StatutoryDuesAuditEngine
        rep = ConsolidatedAuditReportBuilder.build_report(engagement)
        return Response({
            'engagement_id': engagement.id,
            'company_name': engagement.company.name,
            'cash_flow': rep['section_c'].get('cash_flow_statement', {}),
            'adjusted_trial_balance': rep['section_e'].get('adjusted_trial_balance', {}),
            'notes_to_accounts': rep['section_g'].get('notes_to_accounts', []),
            'tax_computation': rep['section_h'].get('tax_computation', {}),
            'benford': rep['section_i'].get('benford_analysis', {}),
            'sampling': rep['section_i'].get('audit_sampling', {}),
            'statutory_dues': StatutoryDuesAuditEngine.evaluate(engagement),
        })


class ExceptionItemViewSet(TenantScopedModelViewSet):
    queryset = ExceptionItem.objects.all().select_related('engagement', 'related_transaction', 'related_ledger')
    serializer_class = ExceptionItemSerializer

    def get_queryset(self):
        qs = super().get_queryset()
        engagement_id = self.request.query_params.get('engagement')
        severity = self.request.query_params.get('severity')
        status_filter = self.request.query_params.get('status')

        rule_code = self.request.query_params.get('rule_code')

        if engagement_id:
            qs = qs.filter(engagement_id=engagement_id)
        if severity:
            qs = qs.filter(severity=severity)
        if status_filter:
            qs = qs.filter(status=status_filter)
        if rule_code:
            qs = qs.filter(rule_code=rule_code)
        return qs

    @action(detail=True, methods=['post'])
    def resolve(self, request, pk=None):
        from django.utils import timezone
        require_roles(request.user, {'ADMIN', 'PARTNER', 'MANAGER', 'SENIOR_AUDITOR', 'REVIEWER'})
        exc = self.get_object()
        new_status = request.data.get('status', 'RESOLVED')
        notes = (request.data.get('resolution_notes') or '').strip()
        if new_status not in ExceptionStatus.values:
            return Response({'error': 'Unsupported exception status.'}, status=status.HTTP_400_BAD_REQUEST)
        if new_status in {ExceptionStatus.RESOLVED, ExceptionStatus.AJE_POSTED, ExceptionStatus.ACCEPTED_RISK} and not notes:
            return Response({'error': 'Document the performed review, evidence reference, and resolution basis before closing a finding.'}, status=status.HTTP_400_BAD_REQUEST)

        exc.status = new_status
        exc.resolution_notes = notes
        if not isinstance(exc.resolution_history, list):
            exc.resolution_history = []
        exc.resolution_history.append({
            'timestamp': timezone.now().isoformat(),
            'status': new_status,
            'notes': notes,
            'reviewer': request.user.username if request.user.is_authenticated else 'Anonymous user'
        })
        exc.save()
        from apps.core.models import AuditLog
        AuditLog.objects.create(
            user=request.user if request.user.is_authenticated else None,
            action=f'EXCEPTION_{new_status}',
            entity_type='ExceptionItem',
            entity_id=str(exc.id),
            details={'engagement_id': exc.engagement_id, 'rule_code': exc.rule_code, 'title': exc.title[:120]},
        )
        return Response({'message': 'Exception updated successfully', 'id': exc.id, 'status': exc.status, 'notes': exc.resolution_notes})

    @action(detail=False, methods=['post'])
    def resolve_all(self, request):
        from django.utils import timezone
        require_roles(request.user, {'ADMIN', 'PARTNER', 'MANAGER', 'SENIOR_AUDITOR', 'REVIEWER'})
        engagement_id = request.data.get('engagement')
        rule_code = request.data.get('rule_code')
        severity = request.data.get('severity')
        status_filter = request.data.get('status_filter')
        target_status = request.data.get('status', 'RESOLVED')
        custom_notes = request.data.get('resolution_notes')
        ids = request.data.get('ids')

        if target_status not in ExceptionStatus.values:
            return Response({'error': 'Unsupported exception status.'}, status=status.HTTP_400_BAD_REQUEST)
        if target_status in {ExceptionStatus.RESOLVED, ExceptionStatus.AJE_POSTED, ExceptionStatus.ACCEPTED_RISK} and not (custom_notes and custom_notes.strip()):
            return Response({'error': 'Provide a documented resolution basis before closing findings.'}, status=status.HTTP_400_BAD_REQUEST)

        qs = self.get_queryset()
        if engagement_id:
            qs = qs.filter(engagement_id=engagement_id)
        if ids and isinstance(ids, list) and len(ids) > 0:
            qs = qs.filter(id__in=ids)
        else:
            if status_filter and status_filter != 'ALL':
                qs = qs.filter(status=status_filter)
            else:
                # Default to open / non-resolved items if not explicitly set to ALL
                qs = qs.exclude(status='RESOLVED')
            if severity and severity != 'ALL':
                qs = qs.filter(severity=severity)
            if rule_code and rule_code != 'ALL':
                qs = qs.filter(rule_code=rule_code)

        now_iso = timezone.now().isoformat()
        reviewer = request.user.username if request.user.is_authenticated else 'Anonymous user'

        count = 0
        for exc in qs:
            note = custom_notes.strip() if custom_notes else ''

            exc.status = target_status
            exc.resolution_notes = note
            if not isinstance(exc.resolution_history, list):
                exc.resolution_history = []
            exc.resolution_history.append({
                'timestamp': now_iso,
                'status': target_status,
                'notes': note,
                'reviewer': reviewer
            })
            exc.save()
            count += 1

        from apps.core.models import AuditLog
        AuditLog.objects.create(
            user=request.user if request.user.is_authenticated else None,
            action='EXCEPTIONS_BATCH_RESOLVED',
            entity_type='ExceptionItem',
            entity_id=str(engagement_id or 'ALL'),
            details={'count': count, 'target_status': target_status},
        )

        return Response({
            'message': f'Successfully resolved {count} exception(s) with statutory audit documentation.',
            'count': count
        })

    @action(detail=True, methods=['get'])
    def evidence(self, request, pk=None):
        """Returns underlying document, ledger, and transaction source evidence"""
        exc = self.get_object()
        txn = exc.related_transaction
        ledger = exc.related_ledger
        doc = txn.document if txn else None
        extracted_rec = None

        if doc and (txn.source_reference or exc.source_reference):
            from apps.ingestion.models import ExtractedRecord
            loc = txn.source_reference if txn else exc.source_reference
            extracted_rec = ExtractedRecord.objects.filter(
                document=doc,
                source_location=loc
            ).first()

        return Response({
            'exception_id': exc.id,
            'title': exc.title,
            'rule_code': exc.rule_code,
            'category': exc.category,
            'severity': exc.severity,
            'amount_involved': str(exc.amount_involved),
            'source_reference': exc.source_reference,
            'resolution_history': exc.resolution_history,
            'transaction': {
                'id': txn.id,
                'voucher_number': txn.voucher_number,
                'date': txn.date.isoformat(),
                'debit': str(txn.debit_amount),
                'credit': str(txn.credit_amount),
                'narration': txn.narration
            } if txn else None,
            'ledger': {
                'id': ledger.id,
                'name': ledger.name,
                'closing_balance': str(ledger.closing_balance),
                'closing_balance_type': ledger.closing_balance_type
            } if ledger else None,
            'document': {
                'id': doc.id if doc else None,
                'filename': doc.original_filename if doc else 'Extracted Ledger Record',
                'file_hash': doc.file_hash if doc else None,
                'uploaded_at': doc.uploaded_at.isoformat() if doc else None
            } if doc else None,
            'extracted_record': {
                'id': extracted_rec.id,
                'source_location': extracted_rec.source_location,
                'raw_data': extracted_rec.raw_data,
                'normalized_data': extracted_rec.normalized_data,
                'confidence_score': str(extracted_rec.confidence_score)
            } if extracted_rec else None
        })


class FixedAssetViewSet(TenantScopedModelViewSet):
    queryset = FixedAsset.objects.all().select_related('engagement')
    serializer_class = FixedAssetSerializer

    def get_queryset(self):
        qs = super().get_queryset()
        engagement_id = self.request.query_params.get('engagement')
        category = self.request.query_params.get('category')
        if engagement_id:
            qs = qs.filter(engagement_id=engagement_id)
        if category:
            qs = qs.filter(category=category)
        return qs

    @action(detail=False, methods=['post'])
    def audit(self, request):
        """Processes and recalculates dual depreciation on FAR records"""
        engagement_id = request.data.get('engagement')
        engagement = accessible_engagements(request.user).filter(id=engagement_id).first() if engagement_id else accessible_engagements(request.user).first()
        if not engagement:
            return Response({'error': 'No engagement found'}, status=status.HTTP_404_NOT_FOUND)

        far_records = request.data.get('far_records', [])
        # If no records provided in payload, synthesize from existing assets or return summary
        if not far_records and FixedAsset.objects.filter(engagement=engagement).exists():
            existing = FixedAsset.objects.filter(engagement=engagement)
            far_records = [{
                'asset_id': a.asset_id,
                'asset_name': a.asset_name,
                'category': a.category,
                'cost': str(a.original_cost),
                'accumulated_depreciation': str(max(Decimal('0.00'), (a.accumulated_depreciation or Decimal('0.00')) - (a.sch_ii_depreciation or Decimal('0.00')))),
                'booked_depreciation': str(a.booked_depreciation),
                'useful_life_years': str(a.useful_life_years),
                'sec_32_rate': str(a.sec_32_rate),
                'residual_pct': str(a.residual_pct),
                'depreciation_method': 'SLM',
                'acquisition_date': a.acquisition_date.isoformat(),
                'put_to_use_date': a.put_to_use_date.isoformat() if a.put_to_use_date else a.acquisition_date.isoformat(),
                'location': a.location
            } for a in existing]

        result = FixedAssetAuditEngine.import_and_validate_far(engagement, far_records)
        assets = FixedAsset.objects.filter(engagement=engagement)
        serializer = self.get_serializer(assets, many=True)
        return Response({
            'summary': result,
            'assets': serializer.data
        })


class SubledgerAgingViewSet(TenantScopedModelViewSet):
    queryset = SubledgerAgingItem.objects.all().select_related('engagement')
    serializer_class = SubledgerAgingItemSerializer

    def get_queryset(self):
        qs = super().get_queryset()
        engagement_id = self.request.query_params.get('engagement')
        item_type = self.request.query_params.get('item_type')
        is_overdue_43bh = self.request.query_params.get('is_overdue_43bh')
        bucket = self.request.query_params.get('bucket')

        if engagement_id:
            qs = qs.filter(engagement_id=engagement_id)
        if item_type:
            qs = qs.filter(item_type=item_type.upper())
        if is_overdue_43bh is not None:
            qs = qs.filter(is_overdue_43bh=is_overdue_43bh.lower() in ['true', '1'])
        if bucket:
            qs = qs.filter(ageing_bucket=bucket)
        return qs

    @action(detail=False, methods=['post'])
    def process(self, request):
        """Processes aging records and performs Section 43B(h) MSMED compliance check"""
        engagement_id = request.data.get('engagement')
        engagement = accessible_engagements(request.user).filter(id=engagement_id).first() if engagement_id else accessible_engagements(request.user).first()
        if not engagement:
            return Response({'error': 'No engagement found'}, status=status.HTTP_404_NOT_FOUND)

        as_of_str = request.data.get('as_of_date')
        as_of = date.fromisoformat(as_of_str) if as_of_str else engagement.financial_year.end_date
        records = request.data.get('records', [])

        result = SubledgerAnalyticsEngine.process_subledger_items(engagement, records, as_of)
        items = SubledgerAgingItem.objects.filter(engagement=engagement)
        serializer = self.get_serializer(items, many=True)
        return Response({
            'analysis': result,
            'items': serializer.data
        })

    @action(detail=False, methods=['post'])
    def inventory_audit(self, request):
        """Verifies documentary inventory movements against stock equation"""
        engagement_id = request.data.get('engagement')
        engagement = accessible_engagements(request.user).filter(id=engagement_id).first() if engagement_id else accessible_engagements(request.user).first()
        if not engagement:
            return Response({'error': 'No engagement found'}, status=status.HTTP_404_NOT_FOUND)

        stock_items = request.data.get('stock_items', [])
        period_label = request.data.get('period_label', engagement.financial_year.label)
        result = SubledgerAnalyticsEngine.verify_documentary_inventory(engagement, stock_items, period_label)
        return Response(result)


class RelatedPartyViewSet(TenantScopedModelViewSet):
    queryset = RelatedParty.objects.all().select_related('engagement')
    serializer_class = RelatedPartySerializer

    def get_queryset(self):
        qs = super().get_queryset()
        engagement_id = self.request.query_params.get('engagement')
        if engagement_id:
            qs = qs.filter(engagement_id=engagement_id)
        return qs

    @action(detail=False, methods=['post', 'get'])
    def scrutinize(self, request):
        """Scrutinizes counterparties against configured Related Parties"""
        engagement_id = request.data.get('engagement') if request.method == 'POST' else request.query_params.get('engagement')
        engagement = accessible_engagements(request.user).filter(id=engagement_id).first() if engagement_id else accessible_engagements(request.user).first()
        if not engagement:
            return Response({'error': 'No engagement found'}, status=status.HTTP_404_NOT_FOUND)

        parties_data = request.data.get('parties_data') if request.method == 'POST' else None
        results = ForensicScrutinyEngine.scrutinize_related_parties(engagement, parties_data)
        return Response(results)


class StatutoryClauseAuditViewSet(TenantScopedModelViewSet):
    queryset = StatutoryClauseAudit.objects.all().select_related('engagement')
    serializer_class = StatutoryClauseAuditSerializer

    def get_queryset(self):
        qs = super().get_queryset()
        engagement_id = self.request.query_params.get('engagement')
        form_type = self.request.query_params.get('form_type')
        compliance_status = self.request.query_params.get('compliance_status')

        if engagement_id:
            qs = qs.filter(engagement_id=engagement_id)
        if form_type:
            qs = qs.filter(form_type=form_type)
        if compliance_status:
            qs = qs.filter(compliance_status=compliance_status)
        return qs

    @action(detail=False, methods=['get'])
    def applicability(self, request):
        """Returns entity-based statutory applicability (CARO 2020 exemption, Form 3CA vs 3CB)"""
        engagement_id = request.query_params.get('engagement')
        engagement = accessible_engagements(request.user).filter(id=engagement_id).first() if engagement_id else accessible_engagements(request.user).first()
        if not engagement:
            return Response({'error': 'No engagement found'}, status=status.HTTP_404_NOT_FOUND)

        applicability = StatutoryFormMatrixEngine.evaluate_statutory_applicability(engagement)
        return Response(applicability)

    @action(detail=False, methods=['post'], url_path='initialize')
    def initialize(self, request):
        """Initializes or resets CARO 2020 and Form 3CD clauses checklist and auto-solves SA 230 workpapers"""
        engagement_id = request.data.get('engagement')
        engagement = accessible_engagements(request.user).filter(id=engagement_id).first() if engagement_id else accessible_engagements(request.user).first()
        if not engagement:
            return Response({'error': 'No engagement found'}, status=status.HTTP_404_NOT_FOUND)

        # Run all applicable automated audit procedures first so clauses & workpapers reflect live findings
        from apps.audit.services import AuditProcedureRunner
        AuditProcedureRunner.run_all_procedures(engagement)

        audits = StatutoryFormMatrixEngine.initialize_and_audit_clauses(engagement)

        # Synthesize evidence-linked SA 230 workpapers based on current audit evidence
        from apps.reporting.services import WorkpaperDraftingService
        wps = WorkpaperDraftingService.draft_workpapers(engagement)

        serializer = self.get_serializer(audits, many=True)
        return Response({
            'message': f"Initialized {len(audits)} statutory clauses and drafted {len(wps)} evidence-linked SA 230 working papers awaiting human reviewer sign-off.",
            'clauses': serializer.data,
            'workpapers_count': len(wps)
        })

    @action(detail=False, methods=['post'], url_path='auto-solve-all')
    def auto_solve_all(self, request):
        """Dedicated endpoint for 100% Autonomous AI Audit execution"""
        return self.initialize(request)

