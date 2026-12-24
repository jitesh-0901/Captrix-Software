import pytest
from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient
from rest_framework import status
from decimal import Decimal
from apps.companies.models import Company, FinancialYear, Engagement, EngagementWorkflowConfig, BusinessTier, EntityType, EngagementType
from apps.reporting.models import Workpaper, WorkpaperStatus
from apps.audit.models import ExceptionItem, AuditAssertion, ExceptionSeverity, ExceptionStatus

class EnterpriseTieringAndReviewQueueTestCase(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.partner = User.objects.create_user(username='partner_ca', password='password123')
        self.preparer = User.objects.create_user(username='preparer_user', password='password123')
        self.manager = User.objects.create_user(username='manager_user', password='password123')

        # Create multi-tier company structure
        self.parent_company = Company.objects.create(
            name='Global Conglomerate Holdings Ltd',
            cin='U72200MH2020PLC123456',
            pan='AAACG1234F',
            gstin='27AAACG1234F1Z1',
            entity_type=EntityType.PUB_LTD,
            business_tier=BusinessTier.TIER_4_ENTERPRISE,
            branch_name='Corporate Headquarters',
            branch_code='HO-01'
        )

        self.branch_company = Company.objects.create(
            name='Global Conglomerate Bangalore Branch',
            cin='U72200KA2020PLC123456',
            pan='AAACG1234F',
            gstin='29AAACG1234F1Z8',
            entity_type=EntityType.PUB_LTD,
            business_tier=BusinessTier.TIER_4_ENTERPRISE,
            parent_company=self.parent_company,
            branch_name='Bangalore Technology Hub',
            branch_code='BR-BLR-02'
        )

        self.fy = FinancialYear.objects.create(
            company=self.parent_company,
            label='FY 2024-25',
            start_date='2024-04-01',
            end_date='2025-03-31'
        )

        self.engagement = Engagement.objects.create(
            company=self.parent_company,
            financial_year=self.fy,
            title='Statutory Audit FY 2024-25',
            engagement_type=EngagementType.STATUTORY,
            overall_materiality=Decimal('1000000.00'),
            performance_materiality=Decimal('750000.00'),
            clearly_trivial_threshold=Decimal('50000.00'),
            lead_partner=self.partner,
            audit_manager=self.manager
        )

    def test_multi_branch_hierarchy_and_enterprise_tier(self):
        """Verifies enterprise parent-subsidiary/branch hierarchy and tier assignment"""
        self.assertEqual(self.branch_company.parent_company, self.parent_company)
        self.assertEqual(self.branch_company.business_tier, BusinessTier.TIER_4_ENTERPRISE)
        self.assertEqual(self.parent_company.branches_or_subsidiaries.count(), 1)
        self.assertEqual(self.parent_company.branches_or_subsidiaries.first().branch_name, 'Bangalore Technology Hub')

    def test_dynamic_document_matrix_endpoint(self):
        """Verifies GET /api/companies/engagements/{id}/document_matrix/ returns tier-tailored documents"""
        response = self.client.get(f'/api/companies/engagements/{self.engagement.id}/document_matrix/')
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        data = response.json()
        self.assertEqual(data['company_tier'], BusinessTier.TIER_4_ENTERPRISE)
        matrix = data['matrix']
        titles = [d['title'] for d in matrix]
        self.assertIn('Signed Trial Balance', titles)
        self.assertIn('General Ledger Dump', titles)
        self.assertIn('Bank Statements & BRS', titles)
        # For Tier 4 Enterprise, branch consolidation and IFC matrix are present
        self.assertIn('Branch Trial Balances & Intercompany Matrix', titles)
        self.assertIn('Internal Financial Controls (IFC) Risk Matrix', titles)

    def test_structured_exception_item_with_assertion_and_finding_id(self):
        """Verifies ExceptionItem structured fields: finding_reference, assertion, and management_response"""
        exc = ExceptionItem.objects.create(
            engagement=self.engagement,
            finding_reference='EXC-001',
            title='Unreconciled Intercompany Debit Balance',
            category='CONSOLIDATION',
            severity=ExceptionSeverity.HIGH,
            assertion=AuditAssertion.ACCURACY,
            status=ExceptionStatus.OPEN,
            amount_involved=Decimal('350000.00'),
            explanation='Branch trial balance shows mismatch against corporate control account.',
            recommended_action='Obtain confirmation of balance from Bangalore branch controller.',
            management_response='Timing difference due to transit funds cleared on April 2nd.'
        )
        self.assertEqual(exc.finding_reference, 'EXC-001')
        self.assertEqual(exc.assertion, AuditAssertion.ACCURACY)
        self.assertEqual(exc.management_response, 'Timing difference due to transit funds cleared on April 2nd.')

    def test_review_queue_endpoint_and_separation_of_duties(self):
        """Verifies /review_queue/ API and separation of duties enforcement (SA 220)"""
        wp = Workpaper.objects.create(
            engagement=self.engagement,
            wp_reference='WP-A101',
            title='Cash & Bank Balances Verification',
            audit_area='Current Assets',
            audit_objective='Verify bank balances against statements',
            scope_and_coverage='100% of operational bank accounts',
            testing_methodology='External confirmation and BRS scrutiny',
            results_summary='All accounts reconciled without exceptions',
            proposed_conclusion='Satisfactory audit evidence obtained',
            status=WorkpaperStatus.READY_FOR_REVIEW,
            preparer=self.preparer
        )

        # 1. Fetch Review Queue
        res = self.client.get(f'/api/reporting/workpapers/review_queue/?engagement={self.engagement.id}')
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        queue_data = res.json()
        self.assertEqual(queue_data['metrics']['ready_for_review'], 1)
        self.assertEqual(len(queue_data['items']), 1)

        # 2. Separation of duties violation: preparer cannot approve their own workpaper
        self.client.force_authenticate(user=self.preparer)
        fail_res = self.client.post(f'/api/reporting/workpapers/{wp.id}/review_action/', {
            'action_type': 'APPROVE',
            'reason': 'I approve my own work.'
        })
        self.assertEqual(fail_res.status_code, status.HTTP_403_FORBIDDEN)
        self.assertIn('Separation of duties violation', fail_res.json()['error'])

        # 3. Manager/Partner approval succeeds
        self.client.force_authenticate(user=self.partner)
        approve_res = self.client.post(f'/api/reporting/workpapers/{wp.id}/review_action/', {
            'action_type': 'APPROVE',
            'reason': 'Approved by engagement partner after reviewing third-party bank confirmations.',
            'verify_evidence': True
        })
        self.assertEqual(approve_res.status_code, status.HTTP_200_OK)
        wp.refresh_from_db()
        self.assertEqual(wp.status, WorkpaperStatus.APPROVED)
        self.assertTrue(wp.evidence_verified)
        self.assertEqual(wp.reviewed_by, self.partner)

    def test_auto_and_manual_business_tier_ingestion_and_scope_sync(self):
        """Verifies AUTO never corrupts Company.business_tier, syncs workflow config & materiality, and preserves manual overrides."""
        from django.core.files.uploadedfile import SimpleUploadedFile

        self.client.force_authenticate(user=self.partner)

        # Create a clean SME company (Turnover ₹320 Cr TB -> AUTO detects Tier 4 Enterprise)
        auto_co = Company.objects.create(
            name='Apex Infra Enterprises',
            jurisdiction_code='IN',
            functional_currency='INR',
            entity_type=EntityType.PVT_LTD,
            business_tier=BusinessTier.TIER_1_SMALL,
            created_by=self.partner,
        )
        tb_csv_large = (
            "Account Name,Debit,Credit\n"
            "Equity Share Capital,0.00,500000000.00\n"
            "Trade Payables,0.00,200000000.00\n"
            "Infrastructure Plant & Machinery,650000000.00,0.00\n"
            "HDFC Treasury Bank Account,650000000.00,0.00\n"
            "Revenue from Operations,0.00,3200000000.00\n"
            "Direct Project Expenses,2600000000.00,0.00\n"
        )
        tb_file_1 = SimpleUploadedFile("apex_trial_balance.csv", tb_csv_large.encode("utf-8"), content_type="text/csv")

        res_auto = self.client.post(
            "/api/ingestion/runs/",
            {
                "files": [tb_file_1],
                "company": auto_co.id,
                "fy_label": "FY 2025-26",
                "audit_type": "STATUTORY",
                "business_tier": "AUTO",
            },
            format="multipart",
        )
        self.assertEqual(res_auto.status_code, status.HTTP_201_CREATED)
        auto_data = res_auto.json()
        auto_co.refresh_from_db()

        self.assertEqual(auto_co.business_tier, BusinessTier.TIER_4_ENTERPRISE)
        self.assertIn(auto_co.business_tier, BusinessTier.values)
        self.assertEqual(auto_data["summary_metrics"]["scale_detection_mode"], "AUTO")
        self.assertEqual(auto_data["summary_metrics"]["business_tier"], BusinessTier.TIER_4_ENTERPRISE)
        self.assertEqual(auto_data["summary_metrics"]["auto_detected_business_tier"], BusinessTier.TIER_4_ENTERPRISE)

        eng_auto = Engagement.objects.get(company=auto_co)
        # Auto-calibrated SA 320 materiality for Tier 4 Enterprise (0.5% of ₹320 Cr = ₹1.60 Cr)
        self.assertEqual(eng_auto.overall_materiality, Decimal("16000000.00"))
        wf_config = EngagementWorkflowConfig.objects.get(engagement=eng_auto)
        wf_titles = [d["title"] for d in wf_config.required_documents]
        self.assertIn("Internal Financial Controls (IFC) Risk Matrix", wf_titles)

        # Manual override must NOT be clobbered by auto-detection
        manual_co = Company.objects.create(
            name='Coastal Logistics Partner',
            jurisdiction_code='IN',
            functional_currency='INR',
            entity_type=EntityType.PVT_LTD,
            business_tier=BusinessTier.TIER_3_MID,
            created_by=self.partner,
        )
        tb_file_2 = SimpleUploadedFile("coastal_trial_balance.csv", tb_csv_large.encode("utf-8"), content_type="text/csv")

        res_manual = self.client.post(
            "/api/ingestion/runs/",
            {
                "files": [tb_file_2],
                "company": manual_co.id,
                "fy_label": "FY 2025-26",
                "audit_type": "TAX",
                "business_tier": "TIER_2_SME",
            },
            format="multipart",
        )
        self.assertEqual(res_manual.status_code, status.HTTP_201_CREATED)
        manual_data = res_manual.json()
        manual_co.refresh_from_db()

        self.assertEqual(manual_co.business_tier, BusinessTier.TIER_2_SME)
        self.assertEqual(manual_data["summary_metrics"]["scale_detection_mode"], "MANUAL")
        self.assertEqual(manual_data["summary_metrics"]["business_tier"], BusinessTier.TIER_2_SME)
        self.assertEqual(manual_data["summary_metrics"]["auto_detected_business_tier"], BusinessTier.TIER_4_ENTERPRISE)

        # Invalid business_tier is rejected cleanly with 400
        tb_file_3 = SimpleUploadedFile("invalid_tier_tb.csv", tb_csv_large.encode("utf-8"), content_type="text/csv")
        res_bad = self.client.post(
            "/api/ingestion/runs/",
            {
                "files": [tb_file_3],
                "company": manual_co.id,
                "fy_label": "FY 2025-26",
                "business_tier": "INVALID_TIER",
            },
            format="multipart",
        )
        self.assertEqual(res_bad.status_code, status.HTTP_400_BAD_REQUEST)
