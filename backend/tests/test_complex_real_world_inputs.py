import io
import os
import zipfile
from decimal import Decimal
import openpyxl
from django.conf import settings
from django.test import TestCase
from django.core.files.uploadedfile import SimpleUploadedFile

from apps.companies.models import Company, Engagement
from apps.ingestion.parsers import (
    parse_indian_amount,
    parse_flexible_date,
    normalize_financial_header_name,
)
from apps.ingestion.orchestrator import AutomationOrchestratorService
from apps.ingestion.models import ProcessingRunStatus
from apps.accounting.models import ScheduleIIIGroup, LedgerAccount, TrialBalanceSnapshot
from apps.accounting.services import classify_schedule_iii
from apps.audit.models import ExceptionItem, ProcedureExecution
from apps.reconciliation.models import ReconciliationRun, ReconciliationType, ReconciliationStatus


class ComplexRealWorldParsersAndScheduleIIITests(TestCase):
    """Stress tests for messy Indian ERP/Tally formats, Excel serial dates, and Ind AS Schedule III ledgers."""

    def test_messy_indian_and_erp_amount_parsing(self):
        self.assertEqual(parse_indian_amount("INR 1,25,000.00"), Decimal("125000.00"))
        self.assertEqual(parse_indian_amount("inr 45,000.50"), Decimal("45000.50"))
        self.assertEqual(parse_indian_amount("₹ 50,000/-"), Decimal("50000.00"))
        self.assertEqual(parse_indian_amount("Rs. 2,50,000/-"), Decimal("250000.00"))
        self.assertEqual(parse_indian_amount("75,000.00 (Cr)"), Decimal("75000.00"))
        self.assertEqual(parse_indian_amount("75,000.00 (Dr)"), Decimal("75000.00"))
        self.assertEqual(parse_indian_amount("(42,500.00)"), Decimal("-42500.00"))
        self.assertEqual(parse_indian_amount("₹(1,50,000.00)"), Decimal("-150000.00"))
        self.assertEqual(parse_indian_amount("-₹1,50,000.00"), Decimal("-150000.00"))
        self.assertEqual(parse_indian_amount("₹ -1,50,000.00"), Decimal("-150000.00"))

        # Strict accounting invariant: omitted transaction fields must return None when allow_blank_zero=False
        self.assertIsNone(parse_indian_amount("", allow_blank_zero=False))
        self.assertIsNone(parse_indian_amount("-", allow_blank_zero=False))
        self.assertIsNone(parse_indian_amount(None, allow_blank_zero=False))
        self.assertEqual(parse_indian_amount("", allow_blank_zero=True), Decimal("0.00"))

    def test_flexible_date_excel_serial_and_compact_formats(self):
        # Excel serial 45747 -> 2025-03-31
        self.assertEqual(parse_flexible_date(45747), "2025-03-31")
        self.assertEqual(parse_flexible_date(45747.0), "2025-03-31")
        self.assertEqual(parse_flexible_date("45747"), "2025-03-31")
        self.assertEqual(parse_flexible_date("45747.0"), "2025-03-31")
        # Compact YYYYMMDD
        self.assertEqual(parse_flexible_date("20250331"), "2025-03-31")
        self.assertEqual(parse_flexible_date(20250331), "2025-03-31")
        # Standard Indian DD/MM/YYYY & ISO
        self.assertEqual(parse_flexible_date("31/03/2025"), "2025-03-31")
        self.assertEqual(parse_flexible_date("2025-03-31"), "2025-03-31")
        # Invalid / blank
        self.assertIsNone(parse_flexible_date(None))
        self.assertIsNone(parse_flexible_date(""))
        self.assertIsNone(parse_flexible_date("20250230"))

    def test_header_normalization_for_tally_and_erp_exports(self):
        self.assertEqual(normalize_financial_header_name("Dr/Cr"), "Dr/Cr")
        self.assertEqual(normalize_financial_header_name("Cr / Dr"), "Dr/Cr")
        self.assertEqual(normalize_financial_header_name("Closing Bal"), "Balance")
        self.assertEqual(normalize_financial_header_name("Ledger Name"), "Particulars")
        self.assertEqual(normalize_financial_header_name("Voucher Date"), "Date")
        self.assertEqual(normalize_financial_header_name("Instrument No"), "Chq / Ref No")

    def test_complex_ind_as_and_statutory_schedule_iii_classification(self):
        expected = {
            "Right of Use Asset - Office": ScheduleIIIGroup.PPE,
            "ROU Asset - Building": ScheduleIIIGroup.PPE,
            "Lease Liability - Non Current": ScheduleIIIGroup.LONG_TERM_BORROWINGS,
            "Lease Liability - Current": ScheduleIIIGroup.OTHER_CURRENT_LIABILITIES,
            "Capital Work in Progress": ScheduleIIIGroup.PPE,
            "CWIP - Factory Shed": ScheduleIIIGroup.PPE,
            "Deferred Tax Asset (Net)": ScheduleIIIGroup.DEFERRED_TAX_ASSET,
            "Deferred Tax Liability": ScheduleIIIGroup.DEFERRED_TAX_LIABILITY,
            "Provision for Doubtful Debts": ScheduleIIIGroup.SHORT_TERM_PROVISIONS,
            "Allowance for Expected Credit Loss": ScheduleIIIGroup.OTHER_EXPENSES,
            "CSR Expenditure": ScheduleIIIGroup.OTHER_EXPENSES,
            "Corporate Social Responsibility Expense": ScheduleIIIGroup.OTHER_EXPENSES,
            "Foreign Exchange Loss (Net)": ScheduleIIIGroup.OTHER_EXPENSES,
            "Forex Gain - Realised": ScheduleIIIGroup.OTHER_INCOME,
            "RCM Output CGST Payable": ScheduleIIIGroup.OTHER_CURRENT_LIABILITIES,
            "RCM Input IGST Credit": ScheduleIIIGroup.OTHER_CURRENT_ASSETS,
            "Rounding Off": ScheduleIIIGroup.OTHER_INCOME,
            "TDS Payable - 194C": ScheduleIIIGroup.OTHER_CURRENT_LIABILITIES,
            "TDS Payable - 194J": ScheduleIIIGroup.OTHER_CURRENT_LIABILITIES,
            "TDS Receivable 194J": ScheduleIIIGroup.OTHER_CURRENT_ASSETS,
            "Unclaimed Dividend": ScheduleIIIGroup.OTHER_CURRENT_LIABILITIES,
            "ESOP Reserve": ScheduleIIIGroup.RESERVES_SURPLUS,
        }
        for ledger_name, expected_group in expected.items():
            self.assertEqual(
                classify_schedule_iii(ledger_name),
                expected_group,
                msg=f"Mismatch for ledger '{ledger_name}'",
            )


class ComplexMultiSheetWorkbookE2ETest(TestCase):
    """End-to-end pipeline test with messy multi-sheet Excel workbook combining Ind AS, GST, BRS, FAR & MSME."""

    def _build_complex_workbook_bytes(self) -> bytes:
        wb = openpyxl.Workbook()

        # 1. Trial Balance sheet (balanced: Dr = 25,00,000.00, Cr = 25,00,000.00)
        ws_tb = wb.active
        ws_tb.title = "Trial Balance"
        ws_tb.append(["Particulars", "Closing Debit", "Closing Credit"])
        tb_rows = [
            ["Share Capital", "", "INR 10,00,000.00"],
            ["ESOP Reserve", "", "₹ 2,00,000/-"],
            ["Lease Liability - Non Current", "", "3,00,000.00 (Cr)"],
            ["Lease Liability - Current", "", "50,000.00"],
            ["TDS Payable - 194C", "", "25,000.00"],
            ["Sundry Creditors - Micro Enterprises", "", "1,25,000.00"],
            ["Revenue from Operations - IT Services", "", "8,00,000.00"],
            ["Right of Use Asset - Office", "₹ 3,20,000/-", ""],
            ["Capital Work in Progress", "INR 1,80,000.00", ""],
            ["Deferred Tax Asset (Net)", "50,000.00 (Dr)", ""],
            ["HDFC Bank Current Account", "Rs. 7,50,000/-", ""],
            ["Sundry Debtors - Domestic", "4,00,000.00", ""],
            ["RCM Input IGST Credit", "20,000.00", ""],
            ["CSR Expenditure", "80,000.00", ""],
            ["Basic Salary & Allowances", "5,00,000.00", ""],
            ["Depreciation & Amortization", "2,00,000.00", ""],
        ]
        for r in tb_rows:
            ws_tb.append(r)

        # 2. General Ledger sheet (with Excel serial dates & compact YYYYMMDD)
        ws_gl = wb.create_sheet("General Ledger")
        ws_gl.append(["Voucher Date", "Voucher No", "Particulars", "Description", "Debit", "Credit"])
        ws_gl.append([45747, "JV-001", "HDFC Bank Current Account", "Collection from Client", "₹ 7,50,000/-", "0"])
        ws_gl.append(["20250331", "JV-002", "Revenue from Operations - IT Services", "Q4 SaaS Billing", "0", "INR 8,00,000.00"])
        ws_gl.append(["31/03/2025", "JV-003", "CSR Expenditure", "CSR Contribution Sec 135", "80,000.00", "0"])

        # 3. Bank Statement sheet (matching HDFC Bank balance 7,50,000.00)
        ws_bs = wb.create_sheet("Bank Statement")
        ws_bs.append(["Txn Date", "Chq / Ref No", "Description", "Withdrawal (Debit)", "Deposit (Credit)", "Balance"])
        ws_bs.append([45747, "UTR998877", "NEFT Client Receipt", "0", "₹ 7,50,000/-", "INR 7,50,000.00"])

        # 4. Fixed Asset Register
        ws_far = wb.create_sheet("Fixed Asset Register")
        ws_far.append(["Asset Name", "Asset Category", "Purchase Date", "Gross Block", "Accumulated Depreciation", "Net Block"])
        ws_far.append(["Office Fitout ROU", "Buildings", "2024-04-01", "4,00,000.00", "80,000.00", "3,20,000.00"])

        # 5. Creditors Ageing (with MSME overdue >45 days)
        ws_ap = wb.create_sheet("Creditors Ageing")
        ws_ap.append(["Party Name", "MSME Status", "Invoice No", "Invoice Date", "Due Date", "Balance", "Overdue Days"])
        ws_ap.append(["Alpha Precision Micro Pvt Ltd", "Micro", "INV-M-101", "2024-12-01", "2025-01-15", "1,25,000.00", 75])

        buf = io.BytesIO()
        wb.save(buf)
        return buf.getvalue()

    def test_complex_multi_sheet_workbook_end_to_end(self):
        company = Company.objects.create(name="Complex IndAS Tech Pvt Ltd", pan="AABCC9988K")
        fy = company.financial_years.create(label="FY 2024-25", start_date="2024-04-01", end_date="2025-03-31")
        engagement = Engagement.objects.create(
            company=company,
            financial_year=fy,
            title="Complex IndAS & Statutory Audit FY 2024-25",
        )

        xlsx_bytes = self._build_complex_workbook_bytes()
        upload = SimpleUploadedFile(
            "Complex_IndAS_Accounts_FY24_25.xlsx",
            xlsx_bytes,
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )

        run = AutomationOrchestratorService.create_run(
            files=[upload],
            company_name=company.name,
            financial_year_label=fy.label,
            engagement_id=engagement.id,
        )
        completed_run = AutomationOrchestratorService.execute_pipeline(
            run=run,
            uploaded_files=[upload],
            company_hint=company.name,
            fy_hint=fy.label,
        )

        self.assertIn(
            completed_run.status,
            (ProcessingRunStatus.COMPLETED, ProcessingRunStatus.REVIEW_REQUIRED),
        )

        # Verify Trial Balance Snapshot was created and balanced
        tb = TrialBalanceSnapshot.objects.filter(engagement=engagement).first()
        self.assertIsNotNone(tb)
        self.assertTrue(tb.is_balanced)
        self.assertEqual(tb.total_debits, Decimal("2500000.00"))
        self.assertEqual(tb.total_credits, Decimal("2500000.00"))

        # Verify complex Ind AS ledgers were persisted with correct Schedule III groups
        rou = LedgerAccount.objects.select_related("coa").get(company=company, name="Right of Use Asset - Office")
        self.assertEqual(rou.coa.schedule_iii_group, ScheduleIIIGroup.PPE)

        lease_nc = LedgerAccount.objects.select_related("coa").get(company=company, name="Lease Liability - Non Current")
        self.assertEqual(lease_nc.coa.schedule_iii_group, ScheduleIIIGroup.LONG_TERM_BORROWINGS)

        dta = LedgerAccount.objects.select_related("coa").get(company=company, name="Deferred Tax Asset (Net)")
        self.assertEqual(dta.coa.schedule_iii_group, ScheduleIIIGroup.DEFERRED_TAX_ASSET)

        csr = LedgerAccount.objects.select_related("coa").get(company=company, name="CSR Expenditure")
        self.assertEqual(csr.coa.schedule_iii_group, ScheduleIIIGroup.OTHER_EXPENSES)

        # Verify Bank Reconciliation was executed (not BLOCKED)
        brs = ReconciliationRun.objects.filter(
            engagement=engagement,
            recon_type=ReconciliationType.BANK,
        ).first()
        self.assertIsNotNone(brs)
        self.assertNotEqual(brs.status, ReconciliationStatus.BLOCKED)

    def test_novaprecision_11_sheet_mistake_workbook_full_package(self):
        xlsx_path = os.path.join(settings.BASE_DIR, "test_data", "NovaPrecision_Mistake_Input_FY2025-26.xlsx")
        if not os.path.exists(xlsx_path):
            self.skipTest("NovaPrecision_Mistake_Input_FY2025-26.xlsx not present")

        company = Company.objects.create(name="NovaPrecision Engineering Pvt Ltd", pan="AABCN1234P")
        fy = company.financial_years.create(label="FY 2025-26", start_date="2025-04-01", end_date="2026-03-31")
        engagement = Engagement.objects.create(
            company=company,
            financial_year=fy,
            title="NovaPrecision Statutory Audit FY 2025-26",
        )

        with open(xlsx_path, "rb") as fh:
            upload = SimpleUploadedFile(
                "NovaPrecision_Mistake_Input_FY2025-26.xlsx",
                fh.read(),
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
        self.assertEqual(completed.status, ProcessingRunStatus.REVIEW_REQUIRED)
        self.assertEqual(completed.progress_percent, 100)
        self.assertTrue(bool(completed.zip_package_hash))

        # Verify key reconciliations
        gst_recon = ReconciliationRun.objects.get(engagement=engagement, recon_type=ReconciliationType.GST_ITC)
        self.assertEqual(gst_recon.status, ReconciliationStatus.REVIEW_REQUIRED)
        self.assertEqual(gst_recon.unreconciled_difference, Decimal("36000.00"))

        bank_recon = ReconciliationRun.objects.get(engagement=engagement, recon_type=ReconciliationType.BANK)
        self.assertEqual(bank_recon.status, ReconciliationStatus.BALANCED)

        # Verify key exceptions detected
        rule_codes = set(ExceptionItem.objects.filter(engagement=engagement).values_list("rule_code", flat=True))
        self.assertTrue(
            {"RULE_MSME_OVERDUE_43BH", "RULE_DEPRECIATION_VARIANCE", "RULE_40A3_CASH_LIMIT", "RULE_BENFORD_ANOMALY"}.issubset(rule_codes)
        )

        # Verify ZIP package contains valid PDF, XLSX, CSV, Evidence Index & Manifest
        completed.zip_package.open("rb")
        with zipfile.ZipFile(completed.zip_package, "r") as zf:
            names = set(zf.namelist())
            self.assertEqual(
                names,
                {
                    "Consolidated_Audit_Report.pdf",
                    "Consolidated_Audit_Schedules.xlsx",
                    "Financial_Summary_Extract.csv",
                    "Source_Evidence_Index.json",
                    "Audit_Run_Manifest.json",
                },
            )
            self.assertTrue(zf.read("Consolidated_Audit_Report.pdf").startswith(b"%PDF"))
            self.assertTrue(zf.read("Consolidated_Audit_Schedules.xlsx").startswith(b"PK"))
        completed.zip_package.close()
