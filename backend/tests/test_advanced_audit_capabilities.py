import io
from datetime import date
from decimal import Decimal

import openpyxl
import pytest
from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from rest_framework.test import APIClient

from apps.audit.models import ExceptionItem, ProcedureExecution, ProcedureStatus
from apps.ingestion.models import ProcessingRunStatus
from apps.ingestion.orchestrator import AutomationOrchestratorService
from apps.ingestion.parsers import classify_document_by_name_and_headers
from apps.reconciliation.models import ReconciliationRun, ReconciliationStatus, ReconciliationType
from apps.reporting.exporters import ReportExporterService
from apps.reporting.models import AdjustmentStatus
from apps.reporting.report_builder import ConsolidatedAuditReportBuilder


def _build_full_advanced_workbook() -> bytes:
    wb = openpyxl.Workbook()

    ws_meta = wb.active
    ws_meta.title = "Metadata"
    ws_meta.append(["Field", "Value"])
    ws_meta.append(["Company Name", "Zenith Precision Engineering Pvt Ltd"])
    ws_meta.append(["CIN", "U28900MH2020PTC345678"])
    ws_meta.append(["PAN", "AAACZ9876M"])
    ws_meta.append(["GSTIN", "27AAACZ9876M1Z2"])
    ws_meta.append(["Financial Year", "FY 2025-26"])
    ws_meta.append(["Period Start", "2025-04-01"])
    ws_meta.append(["Period End", "2026-03-31"])
    ws_meta.append(["Currency", "INR"])
    ws_meta.append(["Jurisdiction", "IN"])

    ws_tb = wb.create_sheet("Trial_Balance")
    ws_tb.append(["Account Code", "Account Name", "Closing Debit", "Closing Credit"])
    tb_rows = [
        ("100100", "HDFC Bank - Current Account", "1500000.00", "0.00"),
        ("100200", "Trade Receivables", "2400000.00", "0.00"),
        ("100300", "Inventories", "1600000.00", "0.00"),
        ("100400", "TDS Receivable (Form 26AS)", "120000.00", "0.00"),
        ("100500", "Plant & Machinery", "4000000.00", "0.00"),
        ("200100", "Share Capital", "0.00", "3000000.00"),
        ("200200", "Reserves and Surplus", "0.00", "2500000.00"),
        ("200400", "Accumulated Depreciation", "0.00", "500000.00"),
        ("200500", "Trade Payables", "0.00", "1500000.00"),
        ("300100", "Domestic Sales", "0.00", "10000000.00"),
        ("400100", "Raw Materials Consumed", "5000000.00", "0.00"),
        ("400200", "Employee Benefit Expenses", "2000000.00", "0.00"),
        ("400300", "Depreciation Expense", "500000.00", "0.00"),
        ("400500", "Factory & Admin Expenses", "380000.00", "0.00"),
    ]
    for r in tb_rows:
        ws_tb.append(list(r))

    ws_gl = wb.create_sheet("General_Ledger")
    ws_gl.append(["Voucher_No", "Posting_Date", "Account_Code", "Account_Name", "Narration", "Debit_INR", "Credit_INR"])
    # 36 varied-leading-digit vouchers >= 100 for valid Benford & MUS sampling
    sample_amts = [
        "12500.00", "14200.00", "16800.00", "18400.00", "19500.00",
        "21300.00", "23900.00", "27400.00", "29100.00", "31500.00",
        "34800.00", "37200.00", "41600.00", "44900.00", "47200.00",
        "51800.00", "56300.00", "61200.00", "64900.00", "71400.00",
        "78200.00", "83500.00", "89100.00", "94200.00", "112500.00",
        "134000.00", "158000.00", "172000.00", "195000.00", "218000.00",
        "245000.00", "289000.00", "312000.00", "425000.00", "560000.00",
    ]
    for i, amt in enumerate(sample_amts, start=1):
        ws_gl.append([f"JV-{i:03d}", "2025-10-15", "400100", "Raw Materials Consumed", f"Material batch {i}", amt, "0.00"])
    ws_gl.append(["PV-CASH-40A3", "2026-02-10", "400500", "Factory & Admin Expenses", "Cash paid above 10k limit", "25000.00", "0.00"])

    ws_far = wb.create_sheet("Fixed_Asset_Register")
    ws_far.append([
        "Asset_ID", "Asset_Description", "Asset_Category", "Acquisition_Date", "Put_To_Use_Date",
        "Capitalized_Cost_INR", "Opening_Accumulated_Depreciation_INR", "Useful_Life_Years",
        "Residual_Pct", "Depreciation_Method", "Accounting_Framework", "Booked_Depreciation_INR"
    ])
    ws_far.append([
        "FA-ZP-01", "Hydraulic Press", "PLANT & MACHINERY", "2025-04-01", "2025-04-01",
        "4000000.00", "500000.00", "10", "5", "SLM", "Companies Act 2013 Schedule II", "500000.00"
    ])

    ws_3b = wb.create_sheet("GSTR_3B")
    ws_3b.append(["Return_Period", "Taxable_Value", "Tax_Paid", "ITC_Claimed"])
    ws_3b.append(["Apr 2025 - Sep 2025", "4500000.00", "810000.00", "300000.00"])
    ws_3b.append(["Oct 2025 - Mar 2026", "5500000.00", "990000.00", "350000.00"])

    ws_26as = wb.create_sheet("Form_26AS")
    ws_26as.append(["TAN", "Deductor", "Section", "TDS_Deposited"])
    ws_26as.append(["MUMZ12345A", "Alpha Auto Ltd", "Section 194C", "70000.00"])
    ws_26as.append(["DELZ54321B", "Beta Motors Pvt Ltd", "Section 194J", "50000.00"])

    ws_chal = wb.create_sheet("Statutory_Challans")
    ws_chal.append(["Tax_Type", "Period", "Due_Date", "Payment_Date", "Amount_INR", "BSR_Code"])
    ws_chal.append(["EPF / PF", "Dec 2025", "2026-01-15", "2026-01-22", "85000.00", "0510001"])
    ws_chal.append(["GST", "Jul 2025", "2025-08-20", "", "45000.00", ""])  # Unpaid > 6 months as of 2026-03-31

    ws_cf = wb.create_sheet("Cash_Flow")
    ws_cf.append(["Particulars", "Amount_INR"])
    ws_cf.append(["Opening Cash and Cash Equivalents", "600000.00"])
    ws_cf.append(["Net Cash from Operating Activities", "1400000.00"])
    ws_cf.append(["Net Cash from Investing Activities", "-300000.00"])
    ws_cf.append(["Net Cash from Financing Activities", "-200000.00"])

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_new_document_type_classification_rules():
    assert classify_document_by_name_and_headers("GSTR_3B", ["Return_Period", "Taxable_Value", "Tax_Paid", "ITC_Claimed"]) == "GSTR_3B"
    assert classify_document_by_name_and_headers("Form_26AS", ["TAN", "Deductor", "Section", "TDS_Deposited"]) == "TDS_26AS"
    assert classify_document_by_name_and_headers("Statutory_Challans", ["Tax_Type", "Due_Date", "Payment_Date", "Amount_INR", "BSR_Code"]) == "STATUTORY_CHALLAN"
    assert classify_document_by_name_and_headers("Cash_Flow", ["Particulars", "Amount_INR"]) == "CASH_FLOW"


@pytest.mark.django_db
def test_advanced_engines_end_to_end_recons_benford_sampling_cashflow_tax_and_api():
    wb_bytes = _build_full_advanced_workbook()
    uploaded = SimpleUploadedFile(
        "Zenith_Advanced_Audit.xlsx",
        wb_bytes,
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )

    user = User.objects.create_user(username="adv_partner", password="StrongPass#2026!", is_staff=True)
    run = AutomationOrchestratorService.create_run(files=[uploaded], user=user)
    AutomationOrchestratorService.execute_pipeline(run=run, uploaded_files=[uploaded])
    run.refresh_from_db()

    assert run.status in (ProcessingRunStatus.COMPLETED, ProcessingRunStatus.REVIEW_REQUIRED), f"blockers={run.blockers}"
    eng = run.engagement
    assert eng.company.name == "Zenith Precision Engineering Pvt Ltd"

    # 1. GSTR-3B & Form 26AS reconciliations balanced dynamically
    recon_3b = ReconciliationRun.objects.get(engagement=eng, recon_type=ReconciliationType.GSTR3B_VS_BOOKS)
    assert recon_3b.status == ReconciliationStatus.BALANCED
    assert recon_3b.balance_per_statement == Decimal("10000000.00")

    recon_26as = ReconciliationRun.objects.get(engagement=eng, recon_type=ReconciliationType.TDS_26AS)
    assert recon_26as.status == ReconciliationStatus.BALANCED, recon_26as.summary_data
    assert recon_26as.balance_per_statement == Decimal("120000.00")

    # 2. Statutory dues procedure tested real challan delay + >6m arrears
    dues_exec = ProcedureExecution.objects.get(engagement=eng, procedure__code="PROC-CARO-DUES")
    assert dues_exec.status == ProcedureStatus.PASSED_WITH_EXCEPTIONS
    assert dues_exec.tested_records_count == 2
    assert ExceptionItem.objects.filter(engagement=eng, rule_code="RULE_STATUTORY_DUES_DELAY").exists()
    assert ExceptionItem.objects.filter(engagement=eng, rule_code="RULE_CARO_STATUTORY_DUES_ARREARS").exists()

    # 3. Benford's Law & SA 530 sampling executed cleanly
    benford_exec = ProcedureExecution.objects.get(engagement=eng, procedure__code="PROC-BENFORD-01")
    assert benford_exec.status in (ProcedureStatus.PASSED_NO_EXCEPTIONS, ProcedureStatus.PASSED_WITH_EXCEPTIONS)
    assert benford_exec.tested_records_count >= 35
    assert benford_exec.results_payload["permits_fraud_absence_claim"] is False

    # Post AJE-01 and verify Adjusted TB + Tax Computation + Cash Flow + Excel export
    aje = eng.adjustments.filter(adjustment_number="AJE-01").first()
    assert aje is not None
    # Sch II = (4,000,000 * 0.95) / 10 = 380,000 vs Book 500,000 -> +120,000 reversal
    assert aje.pnl_impact == Decimal("120000.00")
    aje.status = AdjustmentStatus.POSTED
    aje.is_posted = True
    aje.save()

    rep = ConsolidatedAuditReportBuilder.build_report(eng)

    cf = rep["section_c"]["cash_flow_statement"]
    assert cf["computation_basis"] == "SUPPLIED_CASH_FLOW_STATEMENT"
    assert cf["is_cash_reconciled"] is True
    assert Decimal(cf["derived_closing_cash"]) == Decimal("1500000.00")

    adj_tb = rep["section_e"]["adjusted_trial_balance"]
    assert adj_tb["totals"]["is_adjusted_balanced"] is True
    assert Decimal(adj_tb["totals"]["aje_debit"]) == Decimal("120000.00")

    tax_comp = rep["section_h"]["tax_computation"]
    assert Decimal(tax_comp["add_sec_40a3_cash_disallowance"]) == Decimal("25000.00")
    assert Decimal(tax_comp["add_sec_36_1_va_pf_esi_late_deposit"]) == Decimal("85000.00")
    assert Decimal(tax_comp["less_sec_32_it_depreciation"]) == Decimal("600000.00")
    assert Decimal(tax_comp["estimated_current_tax_liability"]) > Decimal("0.00")

    assert len(rep["section_g"]["notes_to_accounts"]) == 7
    assert rep["section_i"]["audit_sampling"]["coverage_percent"] > 0.0

    # API endpoint check
    client = APIClient()
    client.force_authenticate(user=user)
    api_resp = client.get(f"/api/audit/executions/advanced_analytics/?engagement={eng.id}")
    assert api_resp.status_code == 200
    assert api_resp.data["cash_flow"]["is_cash_reconciled"] is True
    assert api_resp.data["benford"]["is_valid_sample"] is True

    # Excel export contains new sheets
    xl_bytes = ReportExporterService.export_consolidated_excel(eng)
    wb_out = openpyxl.load_workbook(io.BytesIO(xl_bytes), data_only=True)
    for sheet_name in ["Cash Flow Statement", "Adjusted Trial Balance", "Tax & Notes Disclosures"]:
        assert sheet_name in wb_out.sheetnames


def test_scanned_pdf_and_image_rapidocr_extracts_tb_and_metadata(tmp_path):
    from PIL import Image, ImageDraw, ImageFont
    from apps.ingestion.parsers import DocumentParserService

    img = Image.new("RGB", (1400, 700), color="white")
    draw = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("C:/Windows/Fonts/arial.ttf", 26)
    except Exception:
        font = ImageFont.load_default()

    lines = [
        "ScanTech Systems Private Limited",
        "PAN: AAACS1234K   GSTIN: 27AAACS1234K1Z5",
        "Particulars                 Debit           Credit",
        "HDFC Bank                   500000.00       0.00",
        "Share Capital               0.00            500000.00",
    ]
    y = 40
    for ln in lines:
        draw.text((40, y), ln, fill="black", font=font)
        y += 65

    png_path = tmp_path / "scanned_trial_balance.png"
    pdf_path = tmp_path / "scanned_trial_balance.pdf"
    img.save(str(png_path), format="PNG")
    img.save(str(pdf_path), format="PDF", resolution=150.0)

    png_res = DocumentParserService.parse_file(str(png_path), "scanned_trial_balance.png")
    assert png_res["ocr_engine_used"] == "RapidOCR-ONNX"
    assert png_res["doc_type"] == "TRIAL_BALANCE"
    assert len(png_res["records"]) >= 2
    assert png_res.get("summary_metadata", {}).get("pan") == "AAACS1234K"

    pdf_res = DocumentParserService.parse_file(str(pdf_path), "scanned_trial_balance.pdf")
    assert pdf_res["is_scanned_pdf"] is True
    assert pdf_res["ocr_engine_used"] == "RapidOCR-ONNX"
    assert pdf_res["doc_type"] == "TRIAL_BALANCE"
    assert len(pdf_res["records"]) >= 2


@pytest.mark.django_db
def test_server_side_partner_authorization_workflow_satisfies_gate_6():
    from apps.accounting.models import ScheduleIIIGroup
    from apps.accounting.services import TrialBalanceService
    from apps.companies.models import Company, Engagement, EntityType, FinancialYear
    from apps.core.models import PartnerAuthorizationRecord, UserProfile, UserRole
    from apps.ingestion.models import Document, DocumentStatus, DocumentType, ExtractedRecord
    from apps.reporting.models import Workpaper, WorkpaperStatus

    preparer = User.objects.create_user(username="wp_prep_u", password="StrongPass#2026!")
    partner = User.objects.create_user(username="ca_sign_u", password="StrongPass#2026!", first_name="Ramesh", last_name="Iyer")
    UserProfile.objects.create(user=partner, role=UserRole.PARTNER, membership_number="514829", firm_name="012345N")

    comp = Company.objects.create(name="GateSix Verified Pvt Ltd", cin="U29100MH2020PTC123456", pan="AAACG1234K", entity_type=EntityType.PVT_LTD)
    fy = FinancialYear.objects.create(company=comp, label="FY 2025-26", start_date=date(2025, 4, 1), end_date=date(2026, 3, 31))
    eng = Engagement.objects.create(company=comp, financial_year=fy, title="Statutory Audit FY 2025-26", lead_partner=partner)

    TrialBalanceService.calculate_trial_balance([
        {"account_code": "1001", "account_name": "Main Bank", "schedule_iii_group": ScheduleIIIGroup.CASH_EQUIVALENTS, "debit": "500000.00", "credit": "0.00"},
        {"account_code": "2001", "account_name": "Share Capital", "schedule_iii_group": ScheduleIIIGroup.SHARE_CAPITAL, "debit": "0.00", "credit": "500000.00"},
        {"account_code": "3001", "account_name": "Domestic Sales", "schedule_iii_group": ScheduleIIIGroup.REVENUE_OPERATIONS, "debit": "0.00", "credit": "1000000.00"},
        {"account_code": "4001", "account_name": "Operating Expenses", "schedule_iii_group": ScheduleIIIGroup.OTHER_EXPENSES, "debit": "1000000.00", "credit": "0.00"},
    ], as_of_date=fy.end_date, engagement=eng)

    for dtype, fname in [
        (DocumentType.TRIAL_BALANCE, "tb.xlsx"),
        (DocumentType.BANK_STATEMENT, "bank.xlsx"),
        (DocumentType.GSTR_1, "gstr1.xlsx"),
        (DocumentType.EWAY_BILL, "eway.xlsx"),
    ]:
        doc_obj = Document.objects.create(
            engagement=eng, original_filename=fname, file_hash=fname * 4,
            file_size_bytes=1024, mime_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            document_type=dtype, status=DocumentStatus.VERIFIED,
        )
        ExtractedRecord.objects.create(
            document=doc_obj, row_index=1, source_location=f"{fname}:Row2",
            raw_data={"Particulars": "Verified record"}, normalized_data={"Particulars": "Verified record"},
            validation_status="VALID",
        )

    ReconciliationRun.objects.create(
        engagement=eng, recon_type=ReconciliationType.BANK, status=ReconciliationStatus.BALANCED,
        as_of_date=fy.end_date, matched_count=5, unmatched_count=0, unreconciled_difference=Decimal("0.00"),
    )
    Workpaper.objects.create(
        engagement=eng, wp_reference="WP-B201", title="Revenue Verification",
        audit_area="Revenue", status=WorkpaperStatus.APPROVED,
        preparer=preparer, reviewer=partner, reviewed_by=partner,
        evidence_verified=True, evidence_reference="gstr1.xlsx:Row2",
    )

    partner_client = APIClient()
    partner_client.force_authenticate(user=partner)
    prep_client = APIClient()
    prep_client.force_authenticate(user=preparer)

    # 1. Before server verification -> Gate 6 blocks
    g_before = partner_client.get(f"/api/reporting/reports/integrity_gate/?engagement={eng.id}")
    assert g_before.status_code == 200
    assert g_before.data["is_ready_for_final_issue"] is False
    assert any("trusted server-side workflow" in b for b in g_before.data["blockers"])

    # 2. Preparer cannot verify credentials (403)
    bad_role = prep_client.post(f"/api/companies/engagements/{eng.id}/verify-partner-authorization/", {
        "ca_name": "Prep", "membership_number": "514829", "firm_registration_number": "012345N",
        "udin": "26514829AAAA123456", "verification_reference": "REF-1234", "partner_affirmation": True,
    }, format="json")
    assert bad_role.status_code == 403

    # 3. Mismatched UDIN rejected (400)
    bad_udin = partner_client.post(f"/api/companies/engagements/{eng.id}/verify-partner-authorization/", {
        "ca_name": "CA Ramesh Iyer", "membership_number": "514829", "firm_registration_number": "012345N",
        "udin": "26999999AAAA123456", "verification_reference": "REF-1234", "partner_affirmation": True,
    }, format="json")
    assert bad_udin.status_code == 400

    # 4. Valid server verification succeeds & clears Gate 6
    ok_ver = partner_client.post(f"/api/companies/engagements/{eng.id}/verify-partner-authorization/", {
        "ca_name": "CA Ramesh Iyer", "membership_number": "514829", "firm_registration_number": "012345N",
        "udin": "26514829AAAA123456", "verification_reference": "ICAI-UDIN-RCPT-2026", "partner_affirmation": True,
    }, format="json")
    assert ok_ver.status_code == 200
    assert ok_ver.data["verified"] is True
    assert PartnerAuthorizationRecord.objects.filter(engagement=eng).exists()

    g_after = partner_client.get(f"/api/reporting/reports/integrity_gate/?engagement={eng.id}")
    assert g_after.status_code == 200
    assert g_after.data["is_ready_for_final_issue"] is True, g_after.data["blockers"]
    assert g_after.data["blockers"] == []

