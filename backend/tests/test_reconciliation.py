import pytest
from decimal import Decimal
from datetime import date
from apps.companies.models import Company, FinancialYear, Engagement
from apps.reconciliation.services import BankReconciliationEngine, GstItcReconciliationEngine
from apps.reconciliation.models import ReconciliationStatus

@pytest.mark.django_db
def test_bank_reconciliation_statement():
    """Tests deterministic BRS calculation, timing difference detection, and passbook reconciliation"""
    company = Company.objects.create(name="Recon Test Ltd")
    fy = FinancialYear.objects.create(company=company, label="FY 24-25", start_date=date(2024, 4, 1), end_date=date(2025, 3, 31))
    eng = Engagement.objects.create(company=company, financial_year=fy, title="BRS Engagement")

    cashbook_items = [
        {'date': date(2025, 3, 10), 'ref': 'CHQ-101', 'desc': 'Vendor A', 'amount': '50000.00', 'type': 'WITHDRAWAL'},
        {'date': date(2025, 3, 28), 'ref': 'CHQ-102', 'desc': 'Vendor B', 'amount': '25000.00', 'type': 'WITHDRAWAL'}, # Timing: issued not presented
    ]
    bank_items = [
        {'date': date(2025, 3, 11), 'ref': 'CHQ-101', 'desc': 'CLG CHQ VENDOR A', 'amount': '50000.00', 'type': 'WITHDRAWAL'},
        {'date': date(2025, 3, 31), 'ref': 'BANK-CHG', 'desc': 'BANK SERVICE CHARGES', 'amount': '1200.00', 'type': 'WITHDRAWAL'}, # Timing: direct debit
    ]

    # Books Balance: 1,00,000.00
    # + Cheques issued not presented: 25,000.00
    # - Direct bank debits: 1,200.00
    # = Computed Statement Balance: 1,23,800.00
    starting_books_balance = Decimal('100000.00')
    actual_statement_balance = Decimal('123800.00')

    run = BankReconciliationEngine.execute_reconciliation(
        engagement=eng,
        as_of_date=date(2025, 3, 31),
        cashbook_items=cashbook_items,
        bank_items=bank_items,
        starting_cashbook_balance=starting_books_balance,
        actual_statement_balance=actual_statement_balance
    )

    assert run.status == ReconciliationStatus.BALANCED
    assert run.unreconciled_difference == Decimal('0.00')
    assert run.matched_count == 1
    assert run.summary_data['is_fully_reconciled'] is True
    assert Decimal(run.summary_data['cheques_issued_not_presented']) == Decimal('25000.00')
    assert Decimal(run.summary_data['direct_debits_by_bank']) == Decimal('1200.00')

@pytest.mark.django_db
def test_gst_itc_reconciliation():
    """Tests GSTR-2B vs Purchase Register invoice and tax matching"""
    company = Company.objects.create(name="GST Recon Ltd")
    fy = FinancialYear.objects.create(company=company, label="FY 24-25", start_date=date(2024, 4, 1), end_date=date(2025, 3, 31))
    eng = Engagement.objects.create(company=company, financial_year=fy, title="GST Audit")

    purchase_items = [
        {'date': date(2025, 2, 1), 'gstin': '27ABCDE1234F1Z5', 'invoice_no': 'INV-01', 'vendor_name': 'Cloud Corp', 'itc_amount': '18000.00'},
        {'date': date(2025, 2, 15), 'gstin': '27XYZAB9876C1Z2', 'invoice_no': 'INV-02', 'vendor_name': 'Office Mart', 'itc_amount': '5000.00'}, # Missing in 2B
    ]
    gstr2b_items = [
        {'gstin': '27ABCDE1234F1Z5', 'invoice_no': 'INV-01', 'itc_amount': '18000.00'},
    ]

    run = GstItcReconciliationEngine.execute_reconciliation(
        engagement=eng,
        as_of_date=date(2025, 2, 28),
        purchase_items=purchase_items,
        gstr2b_items=gstr2b_items
    )

    assert run.matched_count == 1
    assert run.summary_data['missing_in_gstr_2b_invoices'] == 1
    assert run.summary_data['rule_36_4_risk'] is True
    assert run.items.filter(source_type='PURCHASE_REGISTER', raw_source_ref='PURCHASE_REGISTER:row:1').exists()
    assert run.items.filter(source_type='PURCHASE_REGISTER', raw_source_ref='PURCHASE_REGISTER:row:2').exists()
    assert run.summary_data['has_complete_invoice_data'] is False


@pytest.mark.django_db
def test_recalculate_brs_far_preserve_and_change_password():
    """Verifies BRS tolerance recalculation API, FAR booked_depreciation preservation, and user password change."""
    from django.contrib.auth.models import User
    from rest_framework.test import APIClient
    from apps.audit.models import FixedAsset

    user = User.objects.create_user(username="ca_tester", password="OldPassword#123", is_staff=True)
    company = Company.objects.create(name="Recalc Test Co", created_by=user)
    fy = FinancialYear.objects.create(company=company, label="FY 2025-26", start_date=date(2025, 4, 1), end_date=date(2026, 3, 31))
    eng = Engagement.objects.create(company=company, financial_year=fy, title="BRS & FAR Audit", lead_partner=user)

    # 1. BRS tolerance recalculation: 10-day gap only matches when tolerance >= 10
    BankReconciliationEngine.execute_reconciliation(
        engagement=eng,
        as_of_date=date(2026, 3, 31),
        cashbook_items=[{'date': date(2026, 3, 1), 'ref': 'X1', 'desc': 'Vendor', 'amount': '5000.00', 'type': 'WITHDRAWAL'}],
        bank_items=[{'date': date(2026, 3, 11), 'ref': 'Y1', 'desc': 'Clearing', 'amount': '5000.00', 'type': 'WITHDRAWAL'}],
        starting_cashbook_balance=Decimal('10000.00'),
        actual_statement_balance=Decimal('10000.00'),
        date_tolerance_days=3,
    )

    client = APIClient()
    client.force_authenticate(user=user)
    r_brs = client.post(
        '/api/reconciliation/runs/recalculate_brs/',
        {'engagement': eng.id, 'date_tolerance_days': 12},
        format='json',
    )
    assert r_brs.status_code == 200
    assert r_brs.json()['run']['matched_count'] == 1
    assert r_brs.json()['run']['summary_data']['date_tolerance_days'] == 12

    # 2. FixedAssetViewSet.audit is idempotent & preserves booked_depreciation and opening accumulated depreciation
    FixedAsset.objects.create(
        engagement=eng,
        asset_id="FA-100",
        asset_name="Server Rack",
        category="COMPUTERS & SERVERS",
        acquisition_date=date(2025, 4, 1),
        put_to_use_date=date(2025, 4, 1),
        original_cost=Decimal("100000.00"),
        accumulated_depreciation=Decimal("51666.67"),  # 20,000 opening + 31,666.67 Sch II
        booked_depreciation=Decimal("31666.67"),
        useful_life_years=Decimal("3.0"),
        sec_32_rate=Decimal("40.0"),
        residual_pct=Decimal("5.00"),
        sch_ii_depreciation=Decimal("31666.67"),
        sec_32_depreciation=Decimal("40000.00"),
        carrying_amount=Decimal("48333.33"),
    )
    r_far = client.post('/api/audit/fixed-assets/audit/', {'engagement': eng.id}, format='json')
    assert r_far.status_code == 200
    asset_after = FixedAsset.objects.get(engagement=eng, asset_id="FA-100")
    assert asset_after.booked_depreciation == Decimal("31666.67")
    assert asset_after.accumulated_depreciation == Decimal("51666.67")

    # 3. ChangePasswordView validates old password and updates new password
    r_bad = client.post(
        '/api/core/change-password/',
        {'current_password': 'WrongPassword', 'new_password': 'NewStrong#Password99'},
        format='json',
    )
    assert r_bad.status_code == 400

    r_ok = client.post(
        '/api/core/change-password/',
        {'current_password': 'OldPassword#123', 'new_password': 'NewStrong#Password99'},
        format='json',
    )
    assert r_ok.status_code == 200
    user.refresh_from_db()
    assert user.check_password('NewStrong#Password99') is True
