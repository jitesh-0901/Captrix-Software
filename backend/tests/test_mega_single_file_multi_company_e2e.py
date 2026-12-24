import io
from datetime import date, timedelta
from decimal import Decimal
import openpyxl
import pytest
from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile

from apps.companies.models import Company, Engagement, EntityType
from apps.core.models import UserProfile, UserRole
from apps.ingestion.models import Document, ProcessingRunStatus
from apps.ingestion.orchestrator import AutomationOrchestratorService
from apps.reconciliation.models import ReconciliationRun, ReconciliationStatus, ReconciliationType
from apps.reporting.models import Workpaper, WorkpaperStatus
from apps.reporting.report_builder import ConsolidatedAuditReportBuilder
from apps.reporting.exporters import ReportExporterService
from apps.audit.models import ExceptionItem, ExceptionSeverity, ExceptionStatus
from apps.audit.finalization_service import AuditFinalizationService


def _build_bharat_master_workbook_bytes() -> bytes:
    """
    Creates ONE single master multi-sheet .xlsx file containing full-year accounting
    and statutory audit schedules (11 sheets, >1,100 rows) for Bharat Heavy Forgings Pvt. Ltd.
    """
    wb = openpyxl.Workbook()
    # 1. Vertical Key-Value Metadata sheet
    ws_meta = wb.active
    ws_meta.title = "Metadata"
    ws_meta.append(["Field", "Value"])
    meta_rows = [
        ("Company Name", "Bharat Heavy Forgings Private Limited"),
        ("CIN", "U28910MH2016PTC284910"),
        ("PAN", "AABCB7429K"),
        ("GSTIN", "27AABCB7429K1Z5"),
        ("Financial Year", "FY 2025-26"),
        ("Period Start", "2025-04-01"),
        ("Period End", "2026-03-31"),
        ("Currency", "INR"),
        ("Jurisdiction", "IN"),
    ]
    for k, v in meta_rows:
        ws_meta.append([k, v])

    # 2. Balanced Trial Balance (Debits == Credits == Rs 5,00,00,000.00)
    # Assets & Expenses:
    #   Plant & Machinery (Gross)  1,20,00,000
    #   HDFC Bank (100100)           45,00,000
    #   Trade Receivables            40,00,000
    #   Inventories                  60,00,000
    #   Other Current Assets         15,00,000
    #   Cost of Raw Materials      1,20,00,000
    #   Employee Benefits            50,00,000
    #   Depreciation Expense         11,40,000
    #   Finance Costs                 8,60,000
    #   Power & Fuel Expenses        30,00,000
    # Total Dr = 5,00,00,000.00
    # Equity, Liabilities & Revenue:
    #   Share Capital              1,00,00,000
    #   Reserves and Surplus         70,00,000
    #   Long Term Borrowings         30,00,000
    #   Accumulated Depreciation     15,00,000
    #   Trade Payables               35,00,000
    #   Domestic Sales Turnover    2,50,00,000
    # Total Cr = 5,00,00,000.00
    ws_tb = wb.create_sheet("Trial_Balance")
    ws_tb.append(["Account Code", "Account Name", "Closing Debit", "Closing Credit"])
    tb_rows = [
        ("100100", "HDFC Bank - Main Current Account", "45,00,000.00", "0.00"),
        ("100200", "Trade Receivables - Domestic", "40,00,000.00", "0.00"),
        ("100300", "Inventories - Forged Steel", "60,00,000.00", "0.00"),
        ("100400", "Other Current Assets & Advances", "15,00,000.00", "0.00"),
        ("100500", "Plant & Machinery (Gross Block)", "1,20,00,000.00", "0.00"),
        ("200100", "Equity Share Capital", "0.00", "1,00,00,000.00"),
        ("200200", "Reserves and Surplus", "0.00", "70,00,000.00"),
        ("200300", "Long Term Borrowings (SBI Term Loan)", "0.00", "30,00,000.00"),
        ("200400", "Accumulated Depreciation", "0.00", "15,00,000.00"),
        ("200500", "Trade Payables", "0.00", "35,00,000.00"),
        ("300100", "Domestic Sales", "0.00", "2,50,00,000.00"),
        ("400100", "Raw Materials Consumed (Purchases)", "1,20,00,000.00", "0.00"),
        ("400200", "Employee Benefit Expenses", "50,00,000.00", "0.00"),
        ("400300", "Depreciation Expense", "11,40,000.00", "0.00"),
        ("400400", "Finance Costs", "8,60,000.00", "0.00"),
        ("400500", "Power & Factory Utilities", "30,00,000.00", "0.00"),
    ]
    for r in tb_rows:
        ws_tb.append(list(r))

    # 3. General Ledger (400 vouchers: 120 Bank rows + 280 Sales/Purchase/Expense rows)
    ws_gl = wb.create_sheet("General_Ledger")
    ws_gl.append(["Voucher_No", "Posting_Date", "Account_Code", "Account_Name", "Narration", "Debit_INR", "Credit_INR", "Document_Ref"])

    # 4. Bank Statement (120 matching rows closing at Rs 45,00,000.00)
    ws_bank = wb.create_sheet("Bank_Statement")
    ws_bank.append(["Txn Date", "Description", "Chq / Ref No", "Withdrawal (Debit)", "Deposit (Credit)", "Running Balance"])

    running_bal = Decimal("0.00")
    start_dt = date(2025, 4, 5)
    # 60 receipts of 1,50,000 = 90,00,000 deposit; 60 payments of 75,000 = 45,00,000 withdrawal -> net = 45,00,000.00
    for i in range(60):
        d_rec = (start_dt + timedelta(days=i * 5)).isoformat()
        utr_rec = f"UTRIN25{1000 + i}"
        ws_gl.append([f"RV-{2001 + i}", d_rec, "100100", "HDFC Bank - Main Current Account", f"NEFT Receipt from Customer {i+1}", "150000.00", "0.00", utr_rec])
        ws_gl.append([f"RV-{2001 + i}", d_rec, "100200", "Trade Receivables - Domestic", f"NEFT Receipt from Customer {i+1}", "0.00", "150000.00", utr_rec])
        running_bal += Decimal("150000.00")
        ws_bank.append([d_rec, f"NEFT-CR-CUST-{i+1}", utr_rec, "0.00", "150000.00", f"{running_bal:.2f}"])

        d_pay = (start_dt + timedelta(days=i * 5 + 2)).isoformat()
        utr_pay = f"UTROUT25{2000 + i}"
        ws_gl.append([f"PV-{3001 + i}", d_pay, "100100", "HDFC Bank - Main Current Account", f"RTGS Vendor Settlement {i+1}", "0.00", "75000.00", utr_pay])
        ws_gl.append([f"PV-{3001 + i}", d_pay, "200500", "Trade Payables", f"RTGS Vendor Settlement {i+1}", "75000.00", "0.00", utr_pay])
        running_bal -= Decimal("75000.00")
        ws_bank.append([d_pay, f"RTGS-DR-VEND-{i+1}", utr_pay, "75000.00", "0.00", f"{running_bal:.2f}"])

    assert running_bal == Decimal("4500000.00")

    # Additional 280 balanced GL operating pairs (Sales, Purchases, Salaries)
    for i in range(140):
        d_op = (start_dt + timedelta(days=(i * 2) % 340)).isoformat()
        ws_gl.append([f"JV-{4001 + i}", d_op, "300100", "Domestic Sales", f"Sales invoice batch {i+1}", "0.00", "178571.43" if i < 139 else "178571.23", f"INV-S-{i+1}"])
        ws_gl.append([f"JV-{4001 + i}", d_op, "400100", "Raw Materials Consumed (Purchases)", f"Steel billet batch {i+1}", "178571.43" if i < 139 else "178571.23", "0.00", f"INV-P-{i+1}"])

    # 5. Sales Register (100 invoices = Rs 2,50,00,000.00 taxable)
    ws_sr = wb.create_sheet("Sales_Register")
    ws_sr.append(["Invoice_No", "Invoice_Date", "Customer Name", "Recipient GSTIN", "Taxable_Value_INR", "GST_INR", "Invoice_Total_INR"])

    # 6. GSTR_1 (100 matching outward supplies = Rs 2,50,00,000.00 taxable)
    ws_g1 = wb.create_sheet("GSTR_1")
    ws_g1.append(["Invoice_No", "Invoice_Date", "Recipient GSTIN", "Taxable_Value", "CGST", "SGST", "IGST", "Tax_Period"])

    # 7. EWay_Bill (100 corroborating dispatch records)
    ws_ewb = wb.create_sheet("EWay_Bill")
    ws_ewb.append(["EWB_No", "EWay_Bill_Date", "Invoice_No", "Vehicle_No", "Transporter", "Taxable_Value_INR"])

    for i in range(100):
        inv_dt = (date(2025, 4, 10) + timedelta(days=i * 3)).isoformat()
        inv_no = f"BHF/25-26/{1001 + i}"
        taxable = Decimal("250000.00")
        cgst = Decimal("22500.00")
        sgst = Decimal("22500.00")
        tot_gst = cgst + sgst
        ws_sr.append([inv_no, inv_dt, f"Auto OEM Customer {i+1}", f"27AAACA{1000+i}A1Z2", f"{taxable:.2f}", f"{tot_gst:.2f}", f"{taxable + tot_gst:.2f}"])
        ws_g1.append([inv_no, inv_dt, f"27AAACA{1000+i}A1Z2", f"{taxable:.2f}", f"{cgst:.2f}", f"{sgst:.2f}", "0.00", "FY2025-26"])
        ws_ewb.append([f"33100{80000 + i}", inv_dt, inv_no, f"MH12AB{1000+i}", "BlueDart Logistics Ltd", f"{taxable:.2f}"])

    # 8. Purchase Register & 9. GSTR_2B (100 invoices = Rs 1,20,00,000.00 taxable, Rs 21,60,000.00 GST)
    ws_pr = wb.create_sheet("Purchase_Register")
    ws_pr.append(["Invoice_No", "Invoice_Date", "Supplier", "Supplier_GSTIN", "Taxable_Value_INR", "GST_INR", "Invoice_Total_INR"])

    ws_g2b = wb.create_sheet("GSTR_2B")
    ws_g2b.append(["Invoice_No", "Invoice_Date", "Supplier", "Supplier_GSTIN", "Taxable_Value_INR", "GST_INR", "Invoice_Total_INR"])

    for i in range(100):
        inv_dt = (date(2025, 4, 12) + timedelta(days=i * 3)).isoformat()
        inv_no = f"SUP/25-26/{5001 + i}"
        gstin = f"27AABCS{2000+i}B1Z8"
        taxable = Decimal("120000.00")
        gst = Decimal("21600.00")
        ws_pr.append([inv_no, inv_dt, f"Alloy Suppliers {i+1}", gstin, f"{taxable:.2f}", f"{gst:.2f}", f"{taxable + gst:.2f}"])
        ws_g2b.append([inv_no, inv_dt, f"Alloy Suppliers {i+1}", gstin, f"{taxable:.2f}", f"{gst:.2f}", f"{taxable + gst:.2f}"])

    # 10. Fixed Asset Register (Gross Block = 1,20,00,000; Sch II SLM 10 yrs 5% = 11,40,000.00 == Booked Dep)
    ws_far = wb.create_sheet("Fixed_Asset_Register")
    ws_far.append([
        "Asset_ID", "Asset_Description", "Asset_Category", "Acquisition_Date", "Put_To_Use_Date",
        "Capitalized_Cost_INR", "Opening_Accumulated_Depreciation_INR", "Useful_Life_Years",
        "Residual_Pct", "Depreciation_Method", "Accounting_Framework", "Booked_Depreciation_INR",
        "Depreciation_Rate_Percent"
    ])
    ws_far.append(["FA-BHF-01", "Hydraulic Forging Hammer 2500T", "PLANT & MACHINERY", "2025-04-01", "2025-04-01", "8000000.00", "0.00", "10", "5", "SLM", "Companies Act 2013 Schedule II", "760000.00", "15%"])
    ws_far.append(["FA-BHF-02", "Induction Furnace Unit 4", "PLANT & MACHINERY", "2025-04-01", "2025-04-01", "4000000.00", "0.00", "10", "5", "SLM", "Companies Act 2013 Schedule II", "380000.00", "15%"])

    # 11. Subledger Aging (Debtors = 40,00,000.00, Creditors = 35,00,000.00; non-overdue/within 45 days)
    ws_sub = wb.create_sheet("Subledger_Aging")
    ws_sub.append(["Subledger_Type", "Party Name", "Invoice No", "Invoice Date", "Due Date", "Outstanding_Amount_INR", "MSME_Registered"])
    for i in range(40):
        ws_sub.append(["RECEIVABLE", f"Auto OEM Customer {i+1}", f"AR-{100+i}", "2026-03-10", "2026-04-09", "100000.00", "NO"])
    for i in range(20):
        ws_sub.append(["PAYABLE", f"Alloy Suppliers {i+1}", f"AP-{200+i}", "2026-03-15", "2026-04-14", "175000.00", "YES" if i < 5 else "NO"])

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _build_coastal_agro_workbook_bytes() -> bytes:
    """
    Creates ONE single master .xlsx file for a second, completely independent entity
    (Coastal Agro Exports LLP, FY 2024-25) with variant column headers and an intentional
    MSME >45-day Sec 43B(h) overdue creditor.
    """
    wb = openpyxl.Workbook()
    ws_meta = wb.active
    ws_meta.title = "Client_Info"
    ws_meta.append(["Company", "Financial_Year", "Currency", "Jurisdiction", "PAN", "GSTIN"])
    ws_meta.append(["Coastal Agro Exports LLP", "FY 2024-25", "INR", "IN", "AABFC9988M", "32AABFC9988M1Z1"])

    # Variant headers: Ledger Name / Debit / Credit
    ws_tb = wb.create_sheet("TB")
    ws_tb.append(["Code", "Ledger Name", "Debit", "Credit"])
    for r in [
        ("100100", "ICICI Current Bank Account", "12,00,000.00", "0.00"),
        ("100200", "Trade Receivables - Export", "18,00,000.00", "0.00"),
        ("200100", "Partners Capital Account", "0.00", "20,00,000.00"),
        ("200200", "Trade Payables - MSME Farmers", "0.00", "10,00,000.00"),
        ("300100", "Export Sales", "0.00", "1,00,00,000.00"),
        ("400100", "Procurement of Spices & Agro", "80,00,000.00", "0.00"),
        ("400200", "Export Freight & Forwarding", "20,00,000.00", "0.00"),
    ]:
        ws_tb.append(list(r))

    ws_gl = wb.create_sheet("GL")
    ws_gl.append(["Voucher No", "Voucher Date", "Code", "Particulars", "Narration", "Debit", "Credit", "Ref No"])
    for i in range(20):
        d = (date(2024, 5, 1) + timedelta(days=i * 14)).isoformat()
        ws_gl.append([f"IC-{i+1}", d, "100100", "ICICI Current Bank Account", f"Export remittance {i+1}", "60000.00", "0.00", f"FIRC-{900+i}"])
        ws_gl.append([f"IC-{i+1}", d, "100200", "Trade Receivables - Export", f"Export remittance {i+1}", "0.00", "60000.00", f"FIRC-{900+i}"])

    ws_bank = wb.create_sheet("Bank_Stmt")
    ws_bank.append(["Date", "Narration", "Ref No", "Withdrawal Amt", "Deposit Amt", "Balance"])
    bal = Decimal("0.00")
    for i in range(20):
        d = (date(2024, 5, 1) + timedelta(days=i * 14)).isoformat()
        bal += Decimal("60000.00")
        ws_bank.append([d, f"SWIFT-REMIT-{i+1}", f"FIRC-{900+i}", "0.00", "60000.00", f"{bal:.2f}"])

    ws_sr = wb.create_sheet("Sales_Register")
    ws_sr.append(["Invoice No", "Invoice Date", "Customer Name", "Taxable_Value_INR", "Invoice_Total_INR"])
    for i in range(10):
        ws_sr.append([f"EXP-{101+i}", (date(2024, 6, 1) + timedelta(days=i * 25)).isoformat(), "EuroSpice GmbH", "1000000.00", "1000000.00"])

    ws_g1 = wb.create_sheet("GSTR_1")
    ws_g1.append(["Invoice_No", "Invoice_Date", "Recipient GSTIN", "Taxable_Value_INR", "IGST"])
    for i in range(10):
        ws_g1.append([f"EXP-{101+i}", (date(2024, 6, 1) + timedelta(days=i * 25)).isoformat(), "URP-EXPORT", "1000000.00", "0.00"])

    ws_ewb = wb.create_sheet("EWay_Bill")
    ws_ewb.append(["EWB_No", "EWay_Bill_Date", "Invoice_No", "Vehicle_No", "Taxable_Value_INR"])
    for i in range(10):
        ws_ewb.append([f"44100{i}", (date(2024, 6, 1) + timedelta(days=i * 25)).isoformat(), f"EXP-{101+i}", f"KL07CD{400+i}", "1000000.00"])

    # Intentional MSME overdue > 45 days (invoice 2024-10-01 -> 182 days old on 2025-03-31)
    ws_sub = wb.create_sheet("Subledger_Aging")
    ws_sub.append(["Account_Type", "Party Name", "Invoice No", "Invoice Date", "Due Date", "Outstanding_Amount_INR", "MSME_Registered", "MSME_Type"])
    ws_sub.append(["RECEIVABLE", "EuroSpice GmbH", "EXP-110", "2025-03-20", "2025-04-20", "1800000.00", "NO", "NON_MSME"])
    ws_sub.append(["PAYABLE", "Kochi Spice Growers Co-op", "KSG-88", "2024-10-01", "2024-11-15", "1000000.00", "YES", "MICRO"])

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


@pytest.mark.django_db(transaction=True)
def test_mega_single_file_multi_company_e2e_and_finalization():
    """
    End-to-end verification using ONE massive multi-sheet master file per company
    across multiple independent entities (Manufacturing Pvt Ltd & Agro Export LLP).
    Verifies:
    - Multi-sheet unpacking into Trial Balance, GL, Bank, Sales, GSTR-1, E-Way Bill, Purchase, GSTR-2B, FAR, Subledger
    - Metadata extraction (CIN, PAN, GSTIN, FY, Currency)
    - Deterministic Schedule III Balance Sheet & P&L, BRS, GST ITC, GSTR-1, FAR, Subledger 43B(h)
    - Complete multi-company isolation
    - Full Partner Finalization & Consolidated 14-section report + ZIP + PDF/XLSX/CSV export
    """
    preparer = User.objects.create_user(username="audit_senior_e2e", password="pw")
    partner = User.objects.create_user(username="ca_partner_e2e", password="pw")
    UserProfile.objects.update_or_create(
        user=partner,
        defaults={
            'role': UserRole.PARTNER,
            'membership_number': '512345',
            'firm_name': 'Iyer & Associates Chartered Accountants',
        },
    )

    # 1. Process Company 1 via ONE single master workbook (11 sheets, >1,100 rows)
    bharat_file = SimpleUploadedFile(
        "Bharat_Heavy_Forgings_MasterPack_FY2025_26.xlsx",
        _build_bharat_master_workbook_bytes(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    run_bharat = AutomationOrchestratorService.create_run(files=[bharat_file], user=partner)
    completed_bharat = AutomationOrchestratorService.execute_pipeline(run=run_bharat, uploaded_files=[bharat_file])

    crit_excs = list(completed_bharat.engagement.exceptions.filter(severity=ExceptionSeverity.CRITICAL).values('rule_code', 'title', 'amount_involved', 'explanation'))
    assert completed_bharat.status == ProcessingRunStatus.COMPLETED, f"Status={completed_bharat.status}; critical_excs={crit_excs}"
    eng_bharat = completed_bharat.engagement
    comp_bharat = eng_bharat.company
    assert comp_bharat.name == "Bharat Heavy Forgings Private Limited"
    assert comp_bharat.cin == "U28910MH2016PTC284910"
    assert comp_bharat.pan == "AABCB7429K"
    assert comp_bharat.gstin == "27AABCB7429K1Z5"
    assert eng_bharat.financial_year.label == "FY 2025-26"

    # Verify all sheets unpacked into verified Documents including GSTR_1 & EWAY_BILL
    bharat_doc_types = set(Document.objects.filter(engagement=eng_bharat).values_list('document_type', flat=True))
    for expected_dt in (
        'TRIAL_BALANCE', 'GENERAL_LEDGER', 'BANK_STATEMENT',
        'SALES_REGISTER', 'GSTR_1', 'EWAY_BILL',
        'PURCHASE_REGISTER', 'GSTR_2B', 'FIXED_ASSET_REGISTER', 'SUBLEDGER_AGING'
    ):
        assert expected_dt in bharat_doc_types, f"Missing unpacked sheet type: {expected_dt}"

    # Verify Balance Sheet & P&L arithmetic
    fin_b = completed_bharat.summary_metrics['schedule_iii_financial_statements']
    assert fin_b['balance_sheet']['is_balanced'] is True
    assert Decimal(fin_b['balance_sheet']['assets']['total_assets']) == Decimal('26500000.00')
    assert Decimal(fin_b['balance_sheet']['equity_and_liabilities']['total_equity_and_liabilities']) == Decimal('26500000.00')
    assert Decimal(fin_b['profit_and_loss']['revenue_from_operations']) == Decimal('25000000.00')

    # Verify all automated reconciliations balanced
    for r_type in (
        ReconciliationType.BANK,
        ReconciliationType.GST_ITC,
        ReconciliationType.SALES_VS_LEDGER,
        ReconciliationType.GSTR1_VS_BOOKS,
        ReconciliationType.PURCHASE_VS_LEDGER,
        ReconciliationType.FAR_VS_LEDGER,
        ReconciliationType.AR_VS_CONTROL,
        ReconciliationType.AP_VS_CONTROL,
        ReconciliationType.FS_VS_TB,
    ):
        rec = ReconciliationRun.objects.filter(engagement=eng_bharat, recon_type=r_type).first()
        assert rec is not None, f"Reconciliation missing: {r_type}"
        assert rec.status == ReconciliationStatus.BALANCED, f"{r_type} status was {rec.status}: {rec.summary_data}"

    # Verify FAR input was complete and produced zero open high-severity exceptions
    open_high = ExceptionItem.objects.filter(
        engagement=eng_bharat,
        severity__in=[ExceptionSeverity.CRITICAL, ExceptionSeverity.HIGH],
        status__in=[ExceptionStatus.OPEN, ExceptionStatus.AJE_PROPOSED, ExceptionStatus.IN_REVIEW, ExceptionStatus.EVIDENCE_REQUESTED],
    )
    assert open_high.count() == 0, list(open_high.values('rule_code', 'title'))

    # Independent partner workpaper review & sign-off -> Full Finalization MUST succeed!
    Workpaper.objects.filter(engagement=eng_bharat).update(
        preparer=preparer,
        reviewer=partner,
        reviewed_by=partner,
        evidence_verified=True,
        status=WorkpaperStatus.APPROVED,
    )
    eng_bharat.clause_audits.update(compliance_status='COMPLIANT', evidence_status='AVAILABLE')

    readiness = AuditFinalizationService.evaluate_finalization_readiness(
        eng_bharat,
        user=partner,
        ca_credentials={
            'ca_member_no': '512345',
            'ca_firm_no': '012345N',
            'udin': '26512345ABCDEF1234',
            'ca_name': 'CA Rajeshwar Iyer',
            'partner_affirmation': True,
            'membership_externally_verified': True,
            'frn_externally_verified': True,
            'udin_externally_verified': True,
            'authorization_record_id': f'AUTH-{eng_bharat.id}',
        },
    )
    assert readiness['can_finalize'] is True, f"Unexpected finalization blockers: {readiness['blockers']}"

    # Exports & 14-section report
    report_b = ConsolidatedAuditReportBuilder.build_report(eng_bharat)
    assert report_b['section_c']['has_data'] is True
    assert len(ReportExporterService.export_consolidated_pdf(eng_bharat)) > 1000
    assert len(ReportExporterService.export_consolidated_excel(eng_bharat)) > 1000
    assert len(ReportExporterService.export_consolidated_csv(eng_bharat)) > 200

    # 2. Process Company 2 (Coastal Agro Exports LLP) in same DB via single file
    coastal_file = SimpleUploadedFile(
        "Coastal_Agro_Full_FY2024_25.xlsx",
        _build_coastal_agro_workbook_bytes(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    run_coastal = AutomationOrchestratorService.create_run(files=[coastal_file], user=partner)
    completed_coastal = AutomationOrchestratorService.execute_pipeline(run=run_coastal, uploaded_files=[coastal_file])

    assert completed_coastal.status in (ProcessingRunStatus.COMPLETED, ProcessingRunStatus.REVIEW_REQUIRED)
    eng_coastal = completed_coastal.engagement
    assert eng_coastal.company.name == "Coastal Agro Exports LLP"
    assert eng_coastal.company.entity_type == EntityType.LLP
    assert eng_coastal.financial_year.label == "FY 2024-25"

    # MSME Sec 43B(h) overdue creditor flagged honestly
    msme_excs = ExceptionItem.objects.filter(engagement=eng_coastal, rule_code='RULE_MSME_OVERDUE_43BH')
    assert msme_excs.exists()

    # Complete tenant & numerical isolation between Company 1 & Company 2
    report_c = ConsolidatedAuditReportBuilder.build_report(eng_coastal)
    assert report_c['company_name'] == "Coastal Agro Exports LLP"
    assert Decimal(completed_coastal.summary_metrics['turnover_inr']) == Decimal('10000000.00')
    assert Decimal(completed_bharat.summary_metrics['turnover_inr']) == Decimal('25000000.00')
    assert eng_bharat.company_id != eng_coastal.company_id
