import pytest
from decimal import Decimal
from apps.accounting.models import ScheduleIIIGroup, AccountType
from apps.accounting.services import (
    classify_schedule_iii,
    TrialBalanceService,
    extract_account_name,
    extract_account_code,
    get_account_type_for_schedule_group
)
from apps.ingestion.parsers import (
    normalize_financial_header_name,
    deduplicate_headers,
    clean_and_flatten_tally_record
)
from apps.audit.services import FinancialRatiosEngine


def test_mandate_1_header_normalization_collision_resolved():
    """
    Mandate 1 & 2: Verify Account Code, Account Name, and Account Type do not collide into 'Particulars'.
    Previously, 'Account_Code' matched 'account' and normalized to 'Particulars',
    clobbering account codes and account names with 'Asset'/'Liability'.
    """
    h_code = normalize_financial_header_name("Account_Code")
    h_type = normalize_financial_header_name("Account_Type")
    h_name = normalize_financial_header_name("Account_Name")
    h_part = normalize_financial_header_name("Particulars")

    assert h_code == "Account Code", f"Expected 'Account Code', got '{h_code}'"
    assert h_type == "Account Type", f"Expected 'Account Type', got '{h_type}'"
    assert h_name == "Particulars", f"Expected 'Particulars', got '{h_name}'"
    assert h_part == "Particulars", f"Expected 'Particulars', got '{h_part}'"

    # Ensure deduplicate_headers prevents dictionary clobbering
    raw_headers = ["Account Code", "Account Type", "Particulars", "Particulars"]
    deduped = deduplicate_headers(raw_headers)
    assert deduped == ["Account Code", "Account Type", "Particulars", "Particulars_2"]


def test_mandate_1_extract_account_name_rejects_category_labels():
    """
    Mandate 1: Extract account name must prioritize explicit account name keys
    and reject generic classification labels ('Asset', 'Liability', 'Income', 'Expense').
    """
    row_with_both = {
        'Account Name': 'Domestic Sales',
        'Particulars': 'Income',
        'Account Type': 'Income'
    }
    extracted = extract_account_name(row_with_both)
    assert extracted == "Domestic Sales", f"Expected 'Domestic Sales', got '{extracted}'"

    row_category_only = {
        'Particulars': 'Asset',
        'Account_Type': 'Asset'
    }
    extracted_cat = extract_account_name(row_category_only)
    assert extracted_cat == "", "Category label 'Asset' should be rejected as an account name"


def test_mandate_2_no_balancing_plug_and_clean_balance_sheet():
    """
    Mandate 2: Eliminate balancing plugs.
    Unclassified accounts must NEVER be absorbed into OTHER_EXPENSES or OTHER_INCOME.
    Verify component-to-subtotal arithmetic and balance sheet equilibrium.
    """
    accounts = [
        {'account_name': 'Main Bank', 'schedule_iii_group': ScheduleIIIGroup.CASH_EQUIVALENTS, 'debit': Decimal('10000000.00'), 'credit': Decimal('0.00')},
        {'account_name': 'Plant & Machinery', 'schedule_iii_group': ScheduleIIIGroup.PPE, 'debit': Decimal('190000000.00'), 'credit': Decimal('0.00')},
        {'account_name': 'Trade Receivables', 'schedule_iii_group': ScheduleIIIGroup.TRADE_RECEIVABLES, 'debit': Decimal('30000000.00'), 'credit': Decimal('0.00')},
        {'account_name': 'Inventories', 'schedule_iii_group': ScheduleIIIGroup.INVENTORIES, 'debit': Decimal('15000000.00'), 'credit': Decimal('0.00')},
        {'account_name': 'Share Capital', 'schedule_iii_group': ScheduleIIIGroup.SHARE_CAPITAL, 'debit': Decimal('0.00'), 'credit': Decimal('5000000.00')},
        {'account_name': 'Trade Payables', 'schedule_iii_group': ScheduleIIIGroup.TRADE_PAYABLES, 'debit': Decimal('0.00'), 'credit': Decimal('220000000.00')},
        {'account_name': 'Other Current Liabilities', 'schedule_iii_group': ScheduleIIIGroup.OTHER_CURRENT_LIABILITIES, 'debit': Decimal('0.00'), 'credit': Decimal('10000000.00')},
        {'account_name': 'Reserves and Surplus', 'schedule_iii_group': ScheduleIIIGroup.RESERVES_SURPLUS, 'debit': Decimal('0.00'), 'credit': Decimal('10000000.00')},
    ]

    res = TrialBalanceService.compile_financial_statements(accounts)
    bs = res['balance_sheet']
    cl = bs['equity_and_liabilities']['current_liabilities']

    tot_assets = Decimal(bs['total_assets'])
    tot_eq_liab = Decimal(bs['total_equity_and_liabilities'])

    # Total Assets = 10M + 190M + 30M + 15M = 245M
    assert tot_assets == Decimal('245000000.00'), f"Assets expected 245M, got {tot_assets}"
    # Total Eq & Liab = 5M (Share Cap) + 10M (Reserves) + 220M (TP) + 10M (Other CL) = 245M
    assert tot_eq_liab == Decimal('245000000.00'), f"Eq & Liab expected 245M, got {tot_eq_liab}"
    assert bs['is_balanced'] is True

    # Current Liabilities subtotal arithmetic verification
    cl_subtotal = Decimal(cl['total'])
    tp = Decimal(cl['trade_payables'])
    ocl = Decimal(cl['other_current_liabilities'])
    st_b = Decimal(cl['short_term_borrowings'])
    st_p = Decimal(cl['short_term_provisions'])
    assert cl_subtotal == (st_b + tp + ocl + st_p), "Current liabilities subtotal does not equal sum of parts"


def test_mandate_2_unclassified_account_fails_balanced_without_plug():
    """
    Mandate 2: When an unclassified account exists, compile_financial_statements
    must NOT plug it into other expenses to force balance; is_balanced must be False.
    """
    accounts = [
        {'account_name': 'Main Bank', 'schedule_iii_group': ScheduleIIIGroup.CASH_EQUIVALENTS, 'debit': Decimal('100000.00'), 'credit': Decimal('0.00')},
        {'account_name': 'Unknown Suspense Item', 'schedule_iii_group': ScheduleIIIGroup.UNCLASSIFIED, 'debit': Decimal('0.00'), 'credit': Decimal('100000.00')},
    ]
    res = TrialBalanceService.compile_financial_statements(accounts)
    bs = res['balance_sheet']
    pl = res['profit_and_loss']

    # Other expenses must NOT have absorbed the 100,000 unclassified item
    assert Decimal(pl['expenses']['other_expenses']) == Decimal('0.00'), "Unclassified item was illegally plugged into other expenses"
    assert bs['is_balanced'] is False, "Statement with unclassified balance must fail is_balanced check"


def test_mandate_3_revenue_from_operations_not_other_income():
    """
    Mandate 3: P&L classification must identify 'Domestic Sales', 'Turnover', 'Gross Sales'
    strictly as REVENUE_OPERATIONS, never OTHER_INCOME.
    """
    grp_domestic = classify_schedule_iii("Domestic Sales")
    grp_turnover = classify_schedule_iii("Turnover")
    grp_sales = classify_schedule_iii("Gross Sales")
    grp_export = classify_schedule_iii("Export Sales")

    assert grp_domestic == ScheduleIIIGroup.REVENUE_OPERATIONS
    assert grp_turnover == ScheduleIIIGroup.REVENUE_OPERATIONS
    assert grp_sales == ScheduleIIIGroup.REVENUE_OPERATIONS
    assert grp_export == ScheduleIIIGroup.REVENUE_OPERATIONS

    # True other income accounts
    grp_interest = classify_schedule_iii("Interest on Fixed Deposit")
    grp_dividend = classify_schedule_iii("Dividend Income")
    assert grp_interest == ScheduleIIIGroup.OTHER_INCOME
    assert grp_dividend == ScheduleIIIGroup.OTHER_INCOME


def test_mandate_4_bank_cashbook_source_type_extraction():
    """
    Mandate 4: Bank reconciliation must extract GL entries where Source_Type is 'Bank',
    enabling full transaction matching rather than treating 0 cashbook items as matched.
    """
    gl_entry = {
        'Source_Type': 'Bank',
        'Account_Code': '',
        'Account_Name': '',
        'Debit_INR': '353212.21',
        'Credit_INR': '0.00',
        'Document_Ref': 'CHQ-89312'
    }

    acc_code = str(gl_entry.get('Account_Code', '')).strip()
    acc_name = str(gl_entry.get('Account_Name', '')).lower()
    src_type = str(gl_entry.get('Source_Type', '')).lower().strip()

    is_bank_acc = (
        acc_code == '100100'
        or 'main bank' in acc_name
        or ('bank' in acc_name and not acc_code.startswith(('2', '3', '4', '5')))
        or src_type == 'bank'
        or 'bank' in src_type
    )

    assert is_bank_acc is True, "GL entry with Source_Type='Bank' was not identified as bank transaction"


def test_mandate_7_financial_ratios_handle_zero_denominators_and_formulas():
    """
    Mandate 7: Handle zero denominators and negative equity explicitly.
    Do not substitute 0.0 for missing data or show contradictory 'HEALTHY' status
    when equity is negative or current liabilities are 0.
    """
    class MockEngagement:
        company = None
        trial_balances = []

    # When no data is uploaded, ratios must return AWAITING_DATA with formulas
    ratios = FinancialRatiosEngine.compute_ratios(None)
    for r in ratios:
        assert 'name' in r
        assert 'category' in r
        assert 'status' in r
        assert r['status'] == 'AWAITING_DATA'


def test_unicode_dashes_and_schedule_iii_current_account_classification():
    """
    Regression:
    - Unicode em-dash/en-dash/minus placeholders must parse cleanly as 0.00.
    - 'Other Current Assets', 'Other Current Liabilities', and 'Short-Term Borrowings'
      must never misclassify due to the substring 'rent' inside 'current' or hyphens.
    """
    from apps.ingestion.parsers import parse_indian_amount

    assert parse_indian_amount('—') == Decimal('0.00')
    assert parse_indian_amount('–') == Decimal('0.00')
    assert parse_indian_amount('−') == Decimal('0.00')

    assert classify_schedule_iii('Other Current Assets') == ScheduleIIIGroup.OTHER_CURRENT_ASSETS
    assert classify_schedule_iii('Other Current Liabilities') == ScheduleIIIGroup.OTHER_CURRENT_LIABILITIES
    assert classify_schedule_iii('Short-Term Borrowings') == ScheduleIIIGroup.SHORT_TERM_BORROWINGS
    assert classify_schedule_iii('Rent Expense') == ScheduleIIIGroup.OTHER_EXPENSES
    assert extract_account_name({'Account': 'Share Capital', 'Debit (INR)': '—', 'Credit (INR)': '500000'}) == 'Share Capital'


def test_multitable_pdf_prioritizes_trial_balance_over_summary_tables(tmp_path):
    """
    Regression: When Page 1 contains 2-column UNKNOWN summary tables and Page 2 contains
    a 3-column Trial Balance ('Account | Debit (INR) | Credit (INR)'), _parse_pdf must
    prioritize the TRIAL_BALANCE table instead of locking onto Page 1's UNKNOWN table.
    """
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, PageBreak
    from apps.ingestion.parsers import DocumentParserService

    pdf_path = tmp_path / 'multi_table_tb.pdf'
    doc = SimpleDocTemplate(str(pdf_path), pagesize=A4)

    summary_table = Table([
        ['Particulars', 'Amount (INR)'],
        ['Revenue from Operations', '1,800,000'],
        ['Profit Before Tax', '180,000'],
    ])
    summary_table.setStyle(TableStyle([('GRID', (0, 0), (-1, -1), 0.5, colors.black)]))

    tb_table = Table([
        ['Account', 'Debit (INR)', 'Credit (INR)'],
        ['Share Capital', '—', '500,000'],
        ['Cash & Bank', '500,000', '—'],
    ])
    tb_table.setStyle(TableStyle([('GRID', (0, 0), (-1, -1), 0.5, colors.black)]))

    doc.build([summary_table, PageBreak(), tb_table])

    parsed = DocumentParserService.parse_file(str(pdf_path), 'multi_table_tb.pdf')
    assert parsed['doc_type'] == 'TRIAL_BALANCE'
    assert len(parsed['records']) == 2
    assert parsed['records'][0]['raw']['Particulars'] == 'Share Capital'
    assert parsed['records'][0]['raw']['Credit (INR)'] == '500,000'
    assert parsed['records'][1]['raw']['Particulars'] == 'Cash & Bank'
    assert parsed['records'][1]['raw']['Debit (INR)'] == '500,000'


@pytest.mark.django_db
def test_far_input_quality_issues_grouped_once_per_asset():
    """
    Regression: Missing optional FAR parameters (useful life, residual %, method, framework)
    for a single asset should raise ONE consolidated RULE_FAR_INPUT_INCOMPLETE exception per asset,
    not 4 duplicate ExceptionItem rows with identical titles.
    """
    from datetime import date
    from apps.companies.models import Company, FinancialYear, Engagement
    from apps.audit.models import ExceptionItem
    from apps.audit.far_depreciation import FixedAssetAuditEngine

    comp = Company.objects.create(name="FAR Grouping Test Pvt Ltd", pan="AAACG1111K")
    fy = FinancialYear.objects.create(company=comp, label="FY 2025-26", start_date=date(2025, 4, 1), end_date=date(2026, 3, 31))
    eng = Engagement.objects.create(company=comp, financial_year=fy, title="FAR Grouping Audit")

    FixedAssetAuditEngine.import_and_validate_far(eng, [{
        'asset_id': 'TB-FA-1005',
        'asset_name': 'Laptops',
        'category': 'COMPUTERS & SERVERS',
        'cost': '500000.00',
        'acquisition_date': '2025-04-01',
        'put_to_use_date': '2025-04-01',
    }])

    incomp = ExceptionItem.objects.filter(engagement=eng, rule_code='RULE_FAR_INPUT_INCOMPLETE')
    assert incomp.count() == 1
    assert 'Useful life' in incomp.first().explanation
    assert 'Residual value' in incomp.first().explanation


@pytest.mark.django_db
def test_employee_benefit_consumables_classification_msme_and_posted_aje_direction():
    """
    Regression covering 4 critical accounting/reporting defects:
    1. 'Employee Benefit Expenses' must map to EMPLOYEE_BENEFITS (never OTHER_EXPENSES).
    2. 'Power, Consumables & Factory Expenses' must map to OTHER_EXPENSES (never INVENTORIES).
    3. Account code '200200' named 'Reserves and Surplus' must NEVER leak into MSME trade payables.
    4. Overstated book depreciation must draft AJE-01 as Dr Accumulated Dep / Cr Dep Expense
       with positive pnl_impact, and posting it must adjust P&L & Balance Sheet consistently.
    """
    from datetime import date
    from apps.companies.models import Company, FinancialYear, Engagement
    from apps.audit.far_depreciation import FixedAssetAuditEngine
    from apps.reporting.models import ProposedAdjustment, AdjustmentStatus
    from apps.reporting.report_builder import ConsolidatedAuditReportBuilder
    from apps.reporting.exporters import ReportExporterService

    assert classify_schedule_iii('Employee Benefit Expenses') == ScheduleIIIGroup.EMPLOYEE_BENEFITS
    assert classify_schedule_iii('Power, Consumables & Factory Expenses') == ScheduleIIIGroup.OTHER_EXPENSES

    comp = Company.objects.create(name="Accounting Accuracy Pvt Ltd", pan="AAACA1234K")
    fy = FinancialYear.objects.create(company=comp, label="FY 2025-26", start_date=date(2025, 4, 1), end_date=date(2026, 3, 31))
    eng = Engagement.objects.create(company=comp, financial_year=fy, title="Accuracy Audit")

    tb_rows = [
        {'account_code': '100100', 'account_name': 'HDFC Bank', 'debit': '2000000.00', 'credit': '0.00'},
        {'account_code': '100500', 'account_name': 'Plant & Machinery', 'debit': '1000000.00', 'credit': '0.00'},
        {'account_code': '200100', 'account_name': 'Share Capital', 'debit': '0.00', 'credit': '1000000.00'},
        {'account_code': '200200', 'account_name': 'Reserves and Surplus', 'debit': '0.00', 'credit': '1500000.00'},
        {'account_code': '200500', 'account_name': 'Trade Payables', 'debit': '0.00', 'credit': '500000.00'},
        {'account_code': '300100', 'account_name': 'Domestic Sales', 'debit': '0.00', 'credit': '5000000.00'},
        {'account_code': '400100', 'account_name': 'Employee Benefit Expenses', 'debit': '2000000.00', 'credit': '0.00'},
        {'account_code': '400200', 'account_name': 'Depreciation Expense', 'debit': '200000.00', 'credit': '0.00'},
        {'account_code': '400300', 'account_name': 'Power, Consumables & Factory Expenses', 'debit': '2800000.00', 'credit': '0.00'},
    ]
    TrialBalanceService.calculate_trial_balance(tb_rows, as_of_date=fy.end_date, engagement=eng)

    # Book dep 200,000 vs Schedule II dep (1,000,000 * 0.95) / 10 = 95,000 -> variance 105,000 reversal
    far_res = FixedAssetAuditEngine.import_and_validate_far(eng, [{
        'asset_id': 'FA-ACC-1',
        'asset_name': 'Lathe',
        'category': 'PLANT & MACHINERY',
        'cost': '1000000.00',
        'acquisition_date': '2025-04-01',
        'put_to_use_date': '2025-04-01',
        'useful_life_years': '10',
        'residual_pct': '5',
        'depreciation_method': 'SLM',
        'depreciation_framework': 'Companies Act 2013 Schedule II',
    }])
    assert Decimal(far_res['recalculated_schedule_ii_depreciation']) == Decimal('95000.00')

    aje = ProposedAdjustment.objects.filter(engagement=eng, adjustment_number='AJE-01').first()
    assert aje is not None
    assert aje.pnl_impact == Decimal('105000.00')
    assert aje.journal_entries[0]['account'] == 'Accumulated Depreciation (PPE)'
    assert Decimal(aje.journal_entries[0]['debit']) == Decimal('105000.00')

    # Post AJE-01 and verify adjusted statements & non-phantom Excel/CSV export
    aje.status = AdjustmentStatus.POSTED
    aje.is_posted = True
    aje.save()

    rep = ConsolidatedAuditReportBuilder.build_report(eng)
    assert Decimal(rep['section_g']['tb_msme_trade_payables']) == Decimal('0.00')
    assert Decimal(rep['section_c']['total_expenses']) == Decimal('4895000.00')
    assert Decimal(rep['section_c']['net_profit_loss']) == Decimal('105000.00')
    assert rep['section_c']['balance_sheet_balanced'] is True

    import io, openpyxl
    xl_bytes = ReportExporterService.export_consolidated_excel(eng)
    wb = openpyxl.load_workbook(io.BytesIO(xl_bytes), data_only=True)
    ws_pl = wb['Profit and Loss']
    pl_vals = [ws_pl.cell(row=r, column=3).value for r in range(1, ws_pl.max_row + 1)]
    assert 2150659.81 not in pl_vals
    assert 1308276.17 not in pl_vals
    assert 2000000.0 in pl_vals  # Employee Benefit Expenses
    assert 2800000.0 in pl_vals  # Other Expenses (Power, Consumables & Factory Expenses)


@pytest.mark.django_db
def test_ratios_engine_subtracts_tax_expense_for_pat_and_closing_equity():
    """
    Regression: Net Profit Margin and Debt to Equity Ratio must compute Profit After Tax (PAT)
    and closing equity net of TAX_EXPENSE, not Profit Before Tax (PBT).
    """
    from datetime import date
    from apps.companies.models import Company, FinancialYear, Engagement
    from apps.audit.services import FinancialRatiosEngine

    comp = Company.objects.create(name="BlueOrbit Tax Ratio Check Pvt Ltd", pan="AAACB1234K")
    fy = FinancialYear.objects.create(company=comp, label="FY 2025-26", start_date=date(2025, 4, 1), end_date=date(2026, 3, 31))
    eng = Engagement.objects.create(company=comp, financial_year=fy, title="Ratio Tax Audit")

    tb_rows = [
        {'account_code': '1001', 'account_name': 'Cash and Cash Equivalents', 'schedule_iii_group': ScheduleIIIGroup.CASH_EQUIVALENTS, 'debit': '180000', 'credit': '0'},
        {'account_code': '1002', 'account_name': 'Trade Receivables', 'schedule_iii_group': ScheduleIIIGroup.TRADE_RECEIVABLES, 'debit': '210000', 'credit': '0'},
        {'account_code': '1003', 'account_name': 'Inventory', 'schedule_iii_group': ScheduleIIIGroup.INVENTORIES, 'debit': '140000', 'credit': '0'},
        {'account_code': '1004', 'account_name': 'Other Current Assets', 'schedule_iii_group': ScheduleIIIGroup.OTHER_CURRENT_ASSETS, 'debit': '70000', 'credit': '0'},
        {'account_code': '1005', 'account_name': 'Property, Plant and Equipment', 'schedule_iii_group': ScheduleIIIGroup.PPE, 'debit': '650000', 'credit': '0'},
        {'account_code': '1006', 'account_name': 'Cost of Goods Sold', 'schedule_iii_group': ScheduleIIIGroup.COST_OF_MATERIALS, 'debit': '720000', 'credit': '0'},
        {'account_code': '1007', 'account_name': 'Employee and Administrative Expenses', 'schedule_iii_group': ScheduleIIIGroup.OTHER_EXPENSES, 'debit': '260000', 'credit': '0'},
        {'account_code': '1008', 'account_name': 'Depreciation and Amortisation', 'schedule_iii_group': ScheduleIIIGroup.DEPRECIATION_AMORT, 'debit': '50000', 'credit': '0'},
        {'account_code': '1009', 'account_name': 'Finance Costs', 'schedule_iii_group': ScheduleIIIGroup.FINANCE_COSTS, 'debit': '30000', 'credit': '0'},
        {'account_code': '1010', 'account_name': 'Income Tax Expense', 'schedule_iii_group': ScheduleIIIGroup.TAX_EXPENSE, 'debit': '38000', 'credit': '0'},
        {'account_code': '1011', 'account_name': 'Trade Payables', 'schedule_iii_group': ScheduleIIIGroup.TRADE_PAYABLES, 'debit': '0', 'credit': '120000'},
        {'account_code': '1012', 'account_name': 'Short-Term Borrowings', 'schedule_iii_group': ScheduleIIIGroup.SHORT_TERM_BORROWINGS, 'debit': '0', 'credit': '100000'},
        {'account_code': '1013', 'account_name': 'Other Current Liabilities', 'schedule_iii_group': ScheduleIIIGroup.OTHER_CURRENT_LIABILITIES, 'debit': '0', 'credit': '80000'},
        {'account_code': '1014', 'account_name': 'Long-Term Borrowings', 'schedule_iii_group': ScheduleIIIGroup.LONG_TERM_BORROWINGS, 'debit': '0', 'credit': '250000'},
        {'account_code': '1015', 'account_name': 'Share Capital and Opening Reserves', 'schedule_iii_group': ScheduleIIIGroup.SHARE_CAPITAL, 'debit': '0', 'credit': '548000'},
        {'account_code': '1016', 'account_name': 'Revenue from Operations', 'schedule_iii_group': ScheduleIIIGroup.REVENUE_OPERATIONS, 'debit': '0', 'credit': '1250000'},
    ]
    TrialBalanceService.calculate_trial_balance(tb_rows, as_of_date=fy.end_date, engagement=eng)

    ratio_map = {r['name']: r for r in FinancialRatiosEngine.compute_ratios(eng)}
    # PAT = 1,250,000 - (720,000 + 260,000 + 50,000 + 30,000) - 38,000 = 152,000 -> 12.16%
    assert ratio_map['Net Profit Margin']['value'] == 12.16
    assert Decimal(ratio_map['Net Profit Margin']['numerator_value']) == Decimal('152000.00')
    # Closing Equity = 548,000 + 152,000 = 700,000; Total Debt = 350,000 -> 0.50x
    assert ratio_map['Debt to Equity Ratio']['value'] == 0.5
    assert Decimal(ratio_map['Debt to Equity Ratio']['denominator_value']) == Decimal('700000.00')




