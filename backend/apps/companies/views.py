from rest_framework import viewsets, status
from rest_framework.response import Response
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from .models import Company, FinancialYear, Engagement, EngagementWorkflowConfig, EntityType, EngagementType
from .serializers import (
    CompanySerializer, FinancialYearSerializer, EngagementSerializer,
    EngagementWorkflowConfigSerializer
)
from decimal import Decimal
from django.db import transaction
from django.conf import settings
from apps.core.security import TenantScopedModelViewSet, is_production_mode, require_roles


class CompanyViewSet(TenantScopedModelViewSet):
    queryset = Company.objects.all().prefetch_related('financial_years', 'engagements')
    serializer_class = CompanySerializer

    def perform_create(self, serializer):
        if 'jurisdiction_code' not in self.request.data or 'functional_currency' not in self.request.data:
            raise ValidationError({
                'scope': 'Set the legal jurisdiction and functional currency explicitly; support checks depend on them.'
            })
        self._validate_tenant_relations(serializer.validated_data)
        if not self.request.user.is_authenticated:
            serializer.save()
            return
        serializer.save(created_by=self.request.user)

    @action(detail=True, methods=['get'])
    def summary(self, request, pk=None):
        company = self.get_object()
        fys = company.financial_years.all()
        engagements = company.engagements.all()
        return Response({
            'id': company.id,
            'name': company.name,
            'cin': company.cin,
            'pan': company.pan,
            'gstin': company.gstin,
            'financial_years_count': fys.count(),
            'engagements_count': engagements.count(),
        })

    def perform_destroy(self, instance):
        require_roles(self.request.user, {'ADMIN'}, 'Only an administrator can delete a company.')
        from apps.ingestion.models import ProcessingRun, Document
        ProcessingRun.objects.filter(company=instance).delete()
        eng_ids = list(instance.engagements.values_list('id', flat=True))
        Document.objects.filter(engagement_id__in=eng_ids).delete()
        instance.delete()

    @action(detail=False, methods=['delete', 'post'])
    def clear_all(self, request):
        require_roles(request.user, {'ADMIN'}, 'Only an administrator can clear company records.')
        companies = self.get_queryset()
        count = companies.count()
        companies.delete()
        return Response({
            'message': f'Successfully removed {count} client entities',
            'deleted_count': count
        }, status=status.HTTP_200_OK)

class FinancialYearViewSet(TenantScopedModelViewSet):
    queryset = FinancialYear.objects.all()
    serializer_class = FinancialYearSerializer

    def get_queryset(self):
        qs = super().get_queryset()
        company_id = self.request.query_params.get('company')
        if company_id:
            qs = qs.filter(company_id=company_id)
        return qs

class EngagementViewSet(TenantScopedModelViewSet):
    queryset = Engagement.objects.all().select_related('company', 'financial_year')
    serializer_class = EngagementSerializer

    @action(detail=False, methods=['post'], url_path='create-workspace')
    def create_workspace(self, request):
        """Create a financial period and engagement as one scoped transaction."""
        company_id = request.data.get('company')
        company = Company.objects.filter(pk=company_id).first()
        if not company:
            return Response({'company': 'Select an existing company.'}, status=status.HTTP_400_BAD_REQUEST)
        self._validate_tenant_relations({'company': company})
        with transaction.atomic():
            fy_label = request.data.get('fy_label')
            financial_year = FinancialYear.objects.filter(company=company, label=fy_label).first()
            if financial_year:
                if (str(financial_year.start_date) != request.data.get('start_date') or
                        str(financial_year.end_date) != request.data.get('end_date')):
                    return Response(
                        {'financial_year': 'That label already exists for this company with different dates.'},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
            else:
                fy_serializer = FinancialYearSerializer(data={
                    'company': company.pk,
                    'label': fy_label,
                    'start_date': request.data.get('start_date'),
                    'end_date': request.data.get('end_date'),
                })
                if not fy_serializer.is_valid():
                    transaction.set_rollback(True)
                    return Response(fy_serializer.errors, status=status.HTTP_400_BAD_REQUEST)
                financial_year = fy_serializer.save()
            engagement_data = {
                'company': company.pk,
                'financial_year': financial_year.pk,
                'title': request.data.get('title'),
                'engagement_type': request.data.get('engagement_type'),
            }
            engagement_serializer = EngagementSerializer(data=engagement_data)
            if not engagement_serializer.is_valid():
                transaction.set_rollback(True)
                return Response(engagement_serializer.errors, status=status.HTTP_400_BAD_REQUEST)
            user = request.user
            if is_production_mode() and user.is_authenticated and not (user.is_staff or user.is_superuser):
                engagement = engagement_serializer.save(lead_partner=user)
            else:
                engagement = engagement_serializer.save()
        return Response(EngagementSerializer(engagement).data, status=status.HTTP_201_CREATED)

    def perform_create(self, serializer):
        user = self.request.user
        if is_production_mode() and user.is_authenticated and not (user.is_staff or user.is_superuser):
            self._validate_tenant_relations(serializer.validated_data)
            serializer.save(lead_partner=user)
            return
        super().perform_create(serializer)

    def get_queryset(self):
        qs = super().get_queryset()
        company_id = self.request.query_params.get('company')
        if company_id:
            qs = qs.filter(company_id=company_id)
        return qs

    def get_object(self):
        from rest_framework.exceptions import NotFound
        lookup = self.kwargs.get('pk')
        if str(lookup).lower() in ['latest', 'current', 'active', '0']:
            obj = self.get_queryset().first()
            if obj:
                return obj
            raise NotFound("No active audit engagement found. Please upload documents or select a client.")

        if str(lookup).isdigit():
            obj = self.get_queryset().filter(pk=lookup).first()
            if obj:
                return obj
            raise NotFound(f"Engagement with ID {lookup} not found.")

        raise NotFound("No active audit engagement found.")

    @action(detail=True, methods=['get', 'post', 'patch'])
    def workflow_config(self, request, pk=None):
        engagement = self.get_object()
        config, created = EngagementWorkflowConfig.objects.get_or_create(
            engagement=engagement,
            defaults=self._get_default_workflow_params(engagement)
        )
        if request.method in ['POST', 'PATCH']:
            serializer = EngagementWorkflowConfigSerializer(config, data=request.data, partial=True)
            if serializer.is_valid():
                serializer.save()
                return Response(serializer.data)
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        serializer = EngagementWorkflowConfigSerializer(config)
        return Response(serializer.data)

    def _get_default_workflow_params(self, engagement):
        e_type = engagement.engagement_type
        is_corporate = engagement.company.entity_type in [EntityType.PVT_LTD, EntityType.PUB_LTD]

        if e_type == EngagementType.STATUTORY:
            return {
                'scope_description': "Statutory audit of financial statements under Companies Act 2013.",
                'applicable_framework': 'COMPANIES_ACT_2013',
                'caro_applicable': is_corporate,
                'form_3cd_applicable': True,
                'form_type': '3CA' if is_corporate else '3CB',
                'msmed_applicable': True,
                'schedule_iii_division': 'DIVISION_I',
                'required_documents': [
                    {'title': 'Signed Trial Balance', 'status': 'RECEIVED'},
                    {'title': 'General Ledger Dump', 'status': 'RECEIVED'},
                    {'title': 'Bank Statements & BRS', 'status': 'RECEIVED'},
                    {'title': 'Fixed Asset Register (FAR)', 'status': 'RECEIVED'},
                    {'title': 'Sundry Debtors Ageing Schedule', 'status': 'RECEIVED'},
                    {'title': 'Sundry Creditors & MSME Classification', 'status': 'RECEIVED'},
                    {'title': 'Inventory Valuation & Stock Sheets', 'status': 'RECEIVED'},
                    {'title': 'Statutory Dues Challans (PF/ESI/GST/TDS)', 'status': 'RECEIVED'}
                ],
                'milestones': {'planning': 'COMPLETED', 'risk_assessment': 'COMPLETED', 'fieldwork': 'IN_PROGRESS', 'final_review': 'PENDING'},
                'completion_criteria': {'all_wps_approved': False, 'zero_critical_exceptions': False, 'tb_balanced': True},
                'completion_status': 'IN_PROGRESS'
            }
        elif e_type == EngagementType.TAX_AUDIT:
            return {
                'scope_description': "Tax audit under Section 44AB of Income Tax Act 1961.",
                'applicable_framework': 'INCOME_TAX_ACT_1961',
                'caro_applicable': False,
                'form_3cd_applicable': True,
                'form_type': '3CA' if is_corporate else '3CB',
                'msmed_applicable': True,
                'schedule_iii_division': 'NOT_APPLICABLE',
                'required_documents': [
                    {'title': 'Form 3CD Clause 21(d) Cash Payments Sheet', 'status': 'RECEIVED'},
                    {'title': 'Section 43B(h) MSME Payables Schedule', 'status': 'RECEIVED'},
                    {'title': 'Chapter XVII-B TDS Scrutiny Register', 'status': 'RECEIVED'},
                    {'title': 'Form 26AS & AIS Statements', 'status': 'RECEIVED'},
                    {'title': 'Section 269SS/269T Loan Verification Schedule', 'status': 'RECEIVED'}
                ],
                'milestones': {'clause_scoping': 'COMPLETED', 'testing': 'IN_PROGRESS', 'report_drafting': 'PENDING'},
                'completion_criteria': {'clauses_verified': False, 'challans_matched': True},
                'completion_status': 'IN_PROGRESS'
            }
        elif e_type == EngagementType.STOCK_AUDIT:
            return {
                'scope_description': "Stock & Book Debts inspection for bank working capital hypothecation.",
                'applicable_framework': 'RBI_WORKING_CAPITAL_LENDING_NORMS',
                'caro_applicable': False,
                'form_3cd_applicable': False,
                'form_type': 'NONE',
                'msmed_applicable': False,
                'schedule_iii_division': 'NOT_APPLICABLE',
                'required_documents': [
                    {'title': 'Monthly Stock Statements submitted to Bank', 'status': 'RECEIVED'},
                    {'title': 'Stock Physical Verification Tally Sheets', 'status': 'RECEIVED'},
                    {'title': 'Age-wise Book Debts (Sundry Debtors)', 'status': 'RECEIVED'},
                    {'title': 'Drawing Power (DP) Calculation Ledger', 'status': 'RECEIVED'},
                    {'title': 'Stock Insurance Policy with Bank Clause', 'status': 'RECEIVED'}
                ],
                'milestones': {'stock_verification': 'IN_PROGRESS', 'dp_recalculation': 'PENDING'},
                'completion_criteria': {'dp_reconciled': True, 'insurance_adequate': True},
                'completion_status': 'IN_PROGRESS'
            }
        elif e_type == EngagementType.LLP_AUDIT:
            return {
                'scope_description': "Statutory audit of LLP under Rule 24 of LLP Rules 2009.",
                'applicable_framework': 'LLP_ACT_2008',
                'caro_applicable': False, # Exempt!
                'form_3cd_applicable': False,
                'form_type': '3CB',
                'msmed_applicable': True,
                'schedule_iii_division': 'NOT_APPLICABLE',
                'required_documents': [
                    {'title': 'LLP Agreement and Supplements', 'status': 'RECEIVED'},
                    {'title': 'Statement of Account & Solvency (Form 8)', 'status': 'RECEIVED'},
                    {'title': 'Partner Contribution & Current Accounts', 'status': 'RECEIVED'}
                ],
                'milestones': {'solvency_check': 'IN_PROGRESS', 'form_8_review': 'PENDING'},
                'completion_criteria': {'partner_accounts_reconciled': True},
                'completion_status': 'IN_PROGRESS'
            }
        elif e_type == EngagementType.BANK_AUDIT:
            return {
                'scope_description': "Concurrent / Statutory bank branch audit under RBI guidelines.",
                'applicable_framework': 'RBI_PRUDENTIAL_NORMS_IRAC',
                'caro_applicable': False,
                'form_3cd_applicable': False,
                'form_type': 'NONE',
                'msmed_applicable': False,
                'schedule_iii_division': 'NOT_APPLICABLE',
                'required_documents': [
                    {'title': 'Loan Sanction Files & Security Documents', 'status': 'RECEIVED'},
                    {'title': 'IRAC NPA Classification Report', 'status': 'RECEIVED'},
                    {'title': 'Early Warning Signals (SMA 0/1/2) Report', 'status': 'RECEIVED'}
                ],
                'milestones': {'irac_testing': 'IN_PROGRESS', 'npa_review': 'PENDING'},
                'completion_criteria': {'irac_classification_verified': True},
                'completion_status': 'IN_PROGRESS'
            }
        else: # INTERNAL or other
            return {
                'scope_description': "Internal audit of risk management and operational controls.",
                'applicable_framework': 'ICAI_STANDARDS_ON_INTERNAL_AUDIT_SIA',
                'caro_applicable': False,
                'form_3cd_applicable': False,
                'form_type': 'NONE',
                'msmed_applicable': False,
                'schedule_iii_division': 'NOT_APPLICABLE',
                'required_documents': [
                    {'title': 'Internal Financial Controls (IFC) Matrix', 'status': 'RECEIVED'},
                    {'title': 'Delegation of Authority (DoA) Manual', 'status': 'RECEIVED'}
                ],
                'milestones': {'process_walkthrough': 'IN_PROGRESS', 'remediation': 'PENDING'},
                'completion_criteria': {'findings_reviewed': True},
                'completion_status': 'IN_PROGRESS'
            }

    @action(detail=True, methods=['post'])
    def calculate_materiality(self, request, pk=None):
        """Calculates SA 320 materiality based on input benchmark figure"""
        engagement = self.get_object()
        benchmark = request.data.get('benchmark', engagement.materiality_benchmark)
        benchmark_amount = Decimal(str(request.data.get('benchmark_amount', '10000000.00')))
        percentage = Decimal(str(request.data.get('percentage', str(engagement.benchmark_percentage))))

        overall = (benchmark_amount * percentage) / Decimal('100.00')
        performance = overall * Decimal('0.75')
        clearly_trivial = overall * Decimal('0.05')

        engagement.materiality_benchmark = benchmark
        engagement.benchmark_percentage = percentage
        engagement.overall_materiality = overall
        engagement.performance_materiality = performance
        engagement.clearly_trivial_threshold = clearly_trivial
        engagement.save()

        return Response({
            'benchmark': benchmark,
            'benchmark_amount': str(benchmark_amount),
            'benchmark_percentage': str(percentage),
            'overall_materiality': str(overall),
            'performance_materiality': str(performance),
            'clearly_trivial_threshold': str(clearly_trivial)
        })

    @action(detail=True, methods=['get'])
    def document_matrix(self, request, pk=None):
        """Returns the dynamic document requirements checklist matrix tailored to business tier and engagement"""
        engagement = self.get_object()
        company = engagement.company
        matrix = EngagementWorkflowConfig.get_document_matrix_for(
            entity_type=company.entity_type,
            business_tier=company.business_tier,
            engagement_type=engagement.engagement_type
        )
        return Response({
            'company_tier': company.business_tier,
            'entity_type': company.entity_type,
            'engagement_type': engagement.engagement_type,
            'matrix': matrix
        })

    @action(detail=True, methods=['get'])
    def completion_checklist(self, request, pk=None):
        """Returns the real-time 9-point statutory engagement completion checklist"""
        from .completion_service import EngagementCompletionService
        engagement = self.get_object()
        result = EngagementCompletionService.evaluate_checklist(engagement)
        return Response(result)

    @action(detail=True, methods=['get'])
    def readiness(self, request, pk=None):
        """Returns deduplicated finalization blockers and structured UI resolution actions."""
        from apps.audit.finalization_service import AuditFinalizationService
        engagement = self.get_object()
        opinion_type = request.query_params.get('opinion_type', 'UNMODIFIED')
        basis_for_opinion = request.query_params.get('basis_for_opinion', '')
        result = AuditFinalizationService.get_actionable_readiness(
            engagement=engagement,
            user=request.user,
            opinion_type=opinion_type,
            basis_for_opinion=basis_for_opinion,
        )
        return Response(result)

    @action(detail=True, methods=['post'])
    def finalize(self, request, pk=None):
        """Attempts to finalize the engagement. Fails closed if mandatory blockers remain."""
        from apps.audit.finalization_service import AuditFinalizationService

        engagement = self.get_object()

        has_ca_input = any(
            request.data.get(k) for k in [
                'ca_name', 'caName', 'ca_member_no', 'caMemberNo',
                'ca_firm_no', 'caFirmNo', 'udin', 'recordedUdin'
            ]
        )

        user = request.user
        if not user or not user.is_authenticated:
            return Response({
                'success': False,
                'message': 'Authentication required. Anonymous users cannot finalize an engagement.',
                'blockers': ['Authentication required. Please sign in with an authorized Senior CA Partner account.']
            }, status=status.HTTP_401_UNAUTHORIZED)

        profile = getattr(user, 'profile', None)
        role = getattr(profile, 'role', None) if profile else None
        is_authorized = (
            user.is_staff
            or user.is_superuser
            or role in ['PARTNER', 'SENIOR_AUDITOR', 'ADMIN']
            or engagement.lead_partner_id == user.id
        )
        if not is_authorized:
            return Response({
                'success': False,
                'message': f"User '{user.username}' is not authorized to finalize the statutory engagement.",
                'blockers': ['Unauthorized finalization attempt. Lead Partner or Senior CA authorization required.']
            }, status=status.HTTP_403_FORBIDDEN)

        justification = request.data.get('justification', '')
        opinion_type = request.data.get('opinion_type', 'UNMODIFIED')
        basis_for_opinion = request.data.get('basis_for_opinion', '')
        ca_credentials = None
        if has_ca_input or (profile and getattr(profile, 'membership_number', None)):
            ca_credentials = {
                'ca_name': (request.data.get('ca_name') or request.data.get('caName') or f"{user.first_name} {user.last_name}".strip() or user.username).strip(),
                'ca_member_no': str(request.data.get('ca_member_no') or request.data.get('caMemberNo') or getattr(profile, 'membership_number', '')).strip(),
                'ca_firm_no': str(request.data.get('ca_firm_no') or request.data.get('caFirmNo') or '').strip(),
                'udin': str(request.data.get('udin') or request.data.get('recordedUdin') or '').strip(),
            }

        result = AuditFinalizationService.finalize_engagement(
            engagement=engagement,
            user=user,
            justification=justification,
            ca_credentials=ca_credentials,
            auto_resolve_blockers=False,
            opinion_type=opinion_type,
            basis_for_opinion=basis_for_opinion,
        )
        if not result['success']:
            return Response(result, status=status.HTTP_400_BAD_REQUEST)
        return Response(result)

    @action(detail=True, methods=['get', 'post'], url_path='verify-partner-authorization')
    def verify_partner_authorization(self, request, pk=None):
        """
        Server-side workflow to register and verify CA identity, FRN, and ICAI UDIN portal receipt.
        Strictly requires authenticated Partner or Admin (separate from workpaper preparer).
        """
        import re
        import uuid
        from apps.core.models import PartnerAuthorizationRecord, AuditLog
        from apps.reporting.models import Workpaper

        engagement = self.get_object()
        if request.method == 'GET':
            auth_rec = getattr(engagement, 'partner_authorization', None)
            if not auth_rec or auth_rec.is_revoked:
                return Response({'verified': False})
            return Response({
                'verified': True,
                'authorization_record_id': auth_rec.authorization_record_id,
                'ca_name': auth_rec.ca_name,
                'membership_number': auth_rec.membership_number,
                'firm_registration_number': auth_rec.firm_registration_number,
                'udin': auth_rec.udin,
                'verification_source': auth_rec.verification_source,
                'verification_reference': auth_rec.verification_reference,
                'verified_at': auth_rec.verified_at.isoformat() if auth_rec.verified_at else None,
            })

        user = request.user
        if not user or not user.is_authenticated:
            return Response({'detail': 'Authentication required.'}, status=status.HTTP_401_UNAUTHORIZED)

        profile = getattr(user, 'profile', None)
        role = getattr(profile, 'role', None) if profile else None
        is_allowed = user.is_staff or user.is_superuser or role in {'PARTNER', 'ADMIN'}
        if not is_allowed:
            return Response(
                {'detail': 'Only an authorized CA Partner or System Administrator can verify partner credentials.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        # SA 220 Separation of Duties: preparer of engagement workpapers cannot self-certify
        if Workpaper.objects.filter(engagement=engagement, preparer=user).exists() and not user.is_superuser:
            return Response(
                {'detail': 'Separation of duties (SA 220): A workpaper preparer cannot verify CA sign-off credentials for their own engagement.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        ca_name = str(request.data.get('ca_name') or f"{user.first_name} {user.last_name}".strip() or user.username).strip()
        mem_no = str(request.data.get('membership_number') or request.data.get('ca_member_no') or '').strip()
        frn = str(request.data.get('firm_registration_number') or request.data.get('ca_firm_no') or '').strip().upper()
        udin = str(request.data.get('udin') or '').strip().upper()
        ver_source = str(request.data.get('verification_source') or 'ICAI_UDIN_PORTAL_RECEIPT').strip()
        ver_ref = str(request.data.get('verification_reference') or '').strip()
        affirmation = bool(request.data.get('partner_affirmation', False))

        if not ca_name:
            return Response({'detail': 'Signing CA Partner full name is required.'}, status=status.HTTP_400_BAD_REQUEST)
        if not re.match(r'^\d{5,6}$', mem_no) or mem_no in {'00000', '000000', '999999'}:
            return Response({'detail': 'Valid 5 or 6 digit ICAI Membership Number is required.'}, status=status.HTTP_400_BAD_REQUEST)
        if not re.match(r'^[0-9A-Z]{5,8}$', frn) or frn in {'XXXXXX'}:
            return Response({'detail': 'Valid ICAI Firm Registration Number (FRN) is required.'}, status=status.HTTP_400_BAD_REQUEST)
        if len(udin) != 18 or not udin.isalnum() or udin[2:8] != mem_no.zfill(6):
            return Response(
                {'detail': 'Valid 18-character ICAI UDIN whose characters 3-8 match the CA Membership Number is required.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if len(ver_ref) < 4:
            return Response(
                {'detail': 'External ICAI UDIN portal / firm compliance verification reference ID (>= 4 chars) is required.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if not affirmation:
            return Response({'detail': 'Statutory Partner Affirmation is required.'}, status=status.HTTP_400_BAD_REQUEST)

        record_uid = f"CA-AUTH-{engagement.id}-{uuid.uuid4().hex[:10].upper()}"
        auth_rec, _ = PartnerAuthorizationRecord.objects.update_or_create(
            engagement=engagement,
            defaults={
                'verified_by': user,
                'ca_name': ca_name,
                'membership_number': mem_no,
                'firm_registration_number': frn,
                'udin': udin,
                'verification_source': ver_source,
                'verification_reference': ver_ref,
                'authorization_record_id': record_uid,
                'partner_affirmation': True,
                'is_revoked': False,
            },
        )
        engagement.udin = udin
        meta = dict(engagement.finalization_metadata or {})
        meta.update({
            'ca_name': ca_name,
            'ca_member_no': mem_no,
            'ca_firm_no': frn,
            'udin': udin,
            'authorization_record_id': auth_rec.authorization_record_id,
            'verification_source': ver_source,
            'verification_reference': ver_ref,
        })
        engagement.finalization_metadata = meta
        engagement.save(update_fields=['udin', 'finalization_metadata'])

        AuditLog.objects.create(
            user=user,
            action='PARTNER_AUTHORIZATION_VERIFIED',
            entity_type='Engagement',
            entity_id=str(engagement.id),
            details={
                'authorization_record_id': auth_rec.authorization_record_id,
                'membership_number': mem_no,
                'firm_registration_number': frn,
                'verification_source': ver_source,
            },
        )

        return Response({
            'verified': True,
            'authorization_record_id': auth_rec.authorization_record_id,
            'ca_name': auth_rec.ca_name,
            'membership_number': auth_rec.membership_number,
            'firm_registration_number': auth_rec.firm_registration_number,
            'udin': auth_rec.udin,
            'verification_source': auth_rec.verification_source,
            'verification_reference': auth_rec.verification_reference,
            'verified_at': auth_rec.verified_at.isoformat() if auth_rec.verified_at else None,
        })

    @action(detail=True, methods=['post'])
    def override_exception(self, request, pk=None):
        """Allows authorized CA partner to record a permitted exception with written justification"""
        from apps.audit.finalization_service import AuditFinalizationService

        if not request.user or not request.user.is_authenticated:
            return Response({'error': 'Authentication required. Anonymous users cannot override exceptions.'}, status=status.HTTP_401_UNAUTHORIZED)

        engagement = self.get_object()
        profile = getattr(request.user, 'profile', None)
        role = getattr(profile, 'role', None) if profile else None
        is_authorized = (
            request.user.is_staff
            or request.user.is_superuser
            or role in ['PARTNER', 'SENIOR_AUDITOR', 'ADMIN']
            or engagement.lead_partner_id == request.user.id
        )
        if not is_authorized:
            return Response({'error': 'Only authorized CA Partners or System Administrators can record permitted audit exceptions.'}, status=status.HTTP_403_FORBIDDEN)

        code = request.data.get('code')
        reason = request.data.get('reason')
        if not code or not reason:
            return Response({'error': 'Both code and reason are required'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            result = AuditFinalizationService.record_permitted_exception(engagement, code=code, reason=reason, user=request.user)
            return Response(result)
        except ValueError as e:
            return Response({'error': str(e)}, status=status.HTTP_400_BAD_REQUEST)


class EngagementWorkflowConfigViewSet(TenantScopedModelViewSet):
    queryset = EngagementWorkflowConfig.objects.all().select_related('engagement')
    serializer_class = EngagementWorkflowConfigSerializer

    def get_queryset(self):
        qs = super().get_queryset()
        engagement_id = self.request.query_params.get('engagement')
        if engagement_id:
            qs = qs.filter(engagement_id=engagement_id)
        return qs

