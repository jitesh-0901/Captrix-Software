from decimal import Decimal
import io
import openpyxl
from django.test import TestCase
from django.core.files.uploadedfile import SimpleUploadedFile

from apps.accounting.coa_datasets import INDUSTRY_COA_TRAINING_DATASET
from apps.accounting.services import classify_schedule_iii
from apps.audit.far_depreciation import FixedAssetAuditEngine
from apps.audit.models import ExceptionItem
from apps.audit.statutory_datasets import (
    COMMON_HSN_SAC_RATES,
    FORM_3CD_ALL_CLAUSES,
    GST_BLOCKED_CREDIT_17_5_CATALOG,
    TDS_SECTION_MASTER,
    detect_gst_blocked_credit,
    match_tds_section,
)
from apps.companies.models import Company, Engagement
from apps.companies.completion_service import EngagementCompletionService
from apps.ingestion.orchestrator import AutomationOrchestratorService
from apps.ingestion.models import ProcessingRunStatus


class InbuiltDatasetsVerificationTests(TestCase):
    """Verifies completeness and deterministic lookup accuracy of Captrix's inbuilt datasets."""

    def test_tds_section_master_and_matching(self):
        self.assertGreaterEqual(len(TDS_SECTION_MASTER), 16)
        self.assertEqual(match_tds_section("Subcontractor Fabrication Charges")["section"], "194C")
        self.assertEqual(match_tds_section("Statutory Audit Fee")["section"], "194J(b)")
        self.assertEqual(match_tds_section("Software Development Technical Fee")["section"], "194J(a)")
        self.assertEqual(match_tds_section("Office Rent - Mumbai")["section"], "194I(b)")
        self.assertEqual(match_tds_section("Sales Commission Paid")["section"], "194H")
        self.assertEqual(match_tds_section("Purchase of Goods > 50L")["section"], "194Q")
        self.assertIsNone(match_tds_section("Unrelated Miscellaneous Stationery"))

    def test_gst_blocked_credit_catalog_and_hsn_sac_rates(self):
        self.assertGreaterEqual(len(GST_BLOCKED_CREDIT_17_5_CATALOG), 9)
        self.assertGreaterEqual(len(COMMON_HSN_SAC_RATES), 12)

        hit_food = detect_gst_blocked_credit("Team Lunch & Outdoor Catering", hsn_sac="9963")
        self.assertIsNotNone(hit_food)
        self.assertEqual(hit_food["clause"], "Sec 17(5)(b)(i)")

        hit_car = detect_gst_blocked_credit("Executive Sedan Purchase", hsn_sac="8703")
        self.assertIsNotNone(hit_car)
        self.assertEqual(hit_car["clause"], "Sec 17(5)(a)")

        hit_works = detect_gst_blocked_credit("Factory Shed Works Contract", hsn_sac="9954")
        self.assertIsNotNone(hit_works)
        self.assertEqual(hit_works["clause"], "Sec 17(5)(c)")

        self.assertIsNone(detect_gst_blocked_credit("Cloud Hosting Services", hsn_sac="9983"))

    def test_form_3cd_complete_clause_matrix(self):
        # Covers Clauses 1 through 44
        self.assertGreaterEqual(len(FORM_3CD_ALL_CLAUSES), 45)
        clause_ids = {c[0] for c in FORM_3CD_ALL_CLAUSES}
        for required in ("Clause 1", "Clause 18", "Clause 21(a)", "Clause 22", "Clause 26", "Clause 34", "Clause 44"):
            self.assertIn(required, clause_ids)

    def test_far_depreciation_18_class_dataset_and_normalization(self):
        self.assertGreaterEqual(len(FixedAssetAuditEngine.SCHEDULE_II_USEFUL_LIVES), 18)
        self.assertEqual(
            set(FixedAssetAuditEngine.SCHEDULE_II_USEFUL_LIVES.keys()),
            set(FixedAssetAuditEngine.SECTION_32_RATES.keys()),
        )
        self.assertEqual(FixedAssetAuditEngine.normalize_asset_category("MacBook Pro Laptops"), "LAPTOPS & END-USER DEVICES")
        self.assertEqual(FixedAssetAuditEngine.normalize_asset_category("SAP ERP Software"), "INTANGIBLE ASSETS / SOFTWARE")
        self.assertEqual(FixedAssetAuditEngine.normalize_asset_category("Factory Shed"), "BUILDINGS (FACTORY / INDUSTRIAL)")
        self.assertEqual(FixedAssetAuditEngine.normalize_asset_category("Rooftop Solar Panel"), "SOLAR & RENEWABLE ENERGY")
        self.assertEqual(FixedAssetAuditEngine.normalize_asset_category("DG Set & Transformer"), "ELECTRICAL INSTALLATIONS")
        self.assertEqual(FixedAssetAuditEngine.normalize_asset_category("ROU Asset - Office"), "LEASEHOLD IMPROVEMENTS / ROU ASSET")

    def test_industry_coa_training_dataset_classification(self):
        self.assertGreaterEqual(len(INDUSTRY_COA_TRAINING_DATASET), 65)
        for ledger_name, expected_group in INDUSTRY_COA_TRAINING_DATASET.items():
            self.assertEqual(
                classify_schedule_iii(ledger_name),
                expected_group,
                msg=f"Schedule III mismatch for inbuilt training ledger '{ledger_name}'",
            )

    def test_live_pipeline_auto_flags_tds_and_gst_17_5_from_inbuilt_datasets(self):
        company = Company.objects.create(name="Live Dataset Audit Co Pvt Ltd", pan="AABCL1234M")
        fy = company.financial_years.create(label="FY 2024-25", start_date="2024-04-01", end_date="2025-03-31")
        engagement = Engagement.objects.create(company=company, financial_year=fy, title="Statutory Audit FY25")

        wb = openpyxl.Workbook()
        ws_tb = wb.active
        ws_tb.title = "Trial Balance"
        ws_tb.append(["Particulars", "Closing Debit", "Closing Credit"])
        ws_tb.append(["Share Capital", "", "5,00,000.00"])
        ws_tb.append(["Revenue from Operations - IT Services", "", "5,00,000.00"])
        ws_tb.append(["HDFC Bank Current Account", "7,00,000.00", ""])
        ws_tb.append(["Office Rent - Mumbai", "2,50,000.00", ""])
        ws_tb.append(["Input GST - Staff Outdoor Catering", "50,000.00", ""])

        ws_gl = wb.create_sheet("General Ledger")
        ws_gl.append(["Voucher Date", "Voucher No", "Particulars", "Description", "Debit", "Credit"])
        ws_gl.append(["2025-03-31", "JV-101", "Office Rent - Mumbai", "Annual Mumbai Office Lease", "2,50,000.00", "0"])
        ws_gl.append(["2025-03-31", "JV-102", "Input GST - Staff Outdoor Catering", "GST Input on Team Lunch Catering", "50,000.00", "0"])

        buf = io.BytesIO()
        wb.save(buf)
        upload = SimpleUploadedFile(
            "Live_Dataset_Test_Accounts.xlsx",
            buf.getvalue(),
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )

        run = AutomationOrchestratorService.create_run(
            files=[upload],
            company_name=company.name,
            financial_year_label=fy.label,
            engagement_id=engagement.id,
        )
        completed = AutomationOrchestratorService.execute_pipeline(
            run=run,
            uploaded_files=[upload],
            company_hint=company.name,
            fy_hint=fy.label,
        )
        self.assertIn(completed.status, (ProcessingRunStatus.COMPLETED, ProcessingRunStatus.REVIEW_REQUIRED))

        tds_exc = ExceptionItem.objects.filter(
            engagement=engagement,
            rule_code="RULE_TDS_SECTION_THRESHOLD",
            title__contains="194I(b)",
        ).first()
        self.assertIsNotNone(tds_exc, "Expected RULE_TDS_SECTION_THRESHOLD (194I(b)) to be raised for Office Rent > ₹2.4L")

        gst_exc = ExceptionItem.objects.filter(engagement=engagement, rule_code="RULE_GST_BLOCKED_CREDIT_17_5").first()
        self.assertIsNotNone(gst_exc, "Expected RULE_GST_BLOCKED_CREDIT_17_5 to be raised for Outdoor Catering ITC")
        self.assertIn("17(5)", gst_exc.title)

    def test_completion_blockers_never_emit_contradictory_zero_counts_on_fresh_engagement(self):
        company = Company.objects.create(name="Fresh Engagement Co Pvt Ltd", pan="AABCF1234K")
        fy = company.financial_years.create(label="FY 2025-26", start_date="2025-04-01", end_date="2026-03-31")
        engagement = Engagement.objects.create(company=company, financial_year=fy, title="Fresh Audit")

        res = EngagementCompletionService.evaluate_checklist(engagement)
        blockers = res.get("blockers", [])
        joined = " | ".join(blockers)
        self.assertNotIn("unbalanced with variance ₹0.00", joined)
        self.assertNotIn("0 audit procedure(s)", joined)
        self.assertNotIn("0 workpaper(s)", joined)
        self.assertIn("Trial Balance record is missing", joined)
        self.assertIn("Audit procedures have not been executed yet", joined)
        self.assertIn("SA 230 working papers have not been drafted yet", joined)

    def test_auto_solve_all_runs_procedures_and_aje_post_marks_reports_stale(self):
        from django.contrib.auth.models import User
        from rest_framework.test import APIClient
        from apps.audit.models import ProcedureExecution, StatutoryClauseAudit
        from apps.core.models import UserProfile
        from apps.reporting.models import GeneratedReport, ProposedAdjustment, Workpaper

        partner = User.objects.create_user(username="partner_e2e_check", password="StrongPass!123")
        UserProfile.objects.create(user=partner, role="PARTNER")
        company = Company.objects.create(name="Integrated Flow Pvt Ltd", pan="AABCI1234L", created_by=partner)
        fy = company.financial_years.create(label="FY 2025-26", start_date="2025-04-01", end_date="2026-03-31")
        engagement = Engagement.objects.create(company=company, financial_year=fy, title="Integrated Audit")

        client = APIClient()
        client.force_authenticate(user=partner)

        # 1. Calling auto-solve-all executes audit procedures, CARO/3CD clauses, and drafts SA 230 workpapers
        resp = client.post("/api/audit/statutory-clauses/auto-solve-all/", {"engagement": engagement.id}, format="json")
        self.assertEqual(resp.status_code, 200)
        self.assertGreater(ProcedureExecution.objects.filter(engagement=engagement).count(), 0)
        self.assertGreater(StatutoryClauseAudit.objects.filter(engagement=engagement).count(), 0)
        self.assertGreater(Workpaper.objects.filter(engagement=engagement).count(), 0)

        # 2. Posting an AJE marks any existing GeneratedReport rows as stale
        rep = GeneratedReport.objects.create(
            engagement=engagement,
            report_type="AUDIT_REPORT",
            title="Draft Report",
            is_stale=False,
        )
        aje = ProposedAdjustment.objects.create(
            engagement=engagement,
            adjustment_number="AJE-99",
            title="Test Depreciation AJE",
            total_debit=Decimal("1000.00"),
            total_credit=Decimal("1000.00"),
            is_balanced=True,
        )
        post_resp = client.post(f"/api/reporting/adjustments/{aje.id}/post_adjustment/", {}, format="json")
        self.assertEqual(post_resp.status_code, 200)
        rep.refresh_from_db()
        self.assertTrue(rep.is_stale)
