from datetime import date
from decimal import Decimal

import pytest
from django.contrib.auth.models import User
from django.test import override_settings
from rest_framework.test import APIClient

from apps.accounting.models import (
    AccountType, ChartOfAccounts, LedgerAccount, Transaction, TrialBalanceSnapshot,
)
from apps.audit.models import (
    AuditProcedure, ExceptionItem, FixedAsset, ProcedureCategory,
    ProcedureExecution, SubledgerAgingItem,
)
from apps.companies.models import Company, Engagement, FinancialYear
from apps.ingestion.models import Document, ProcessingRun
from apps.reconciliation.models import ReconciliationItem, ReconciliationRun
from apps.reporting.models import GeneratedReport, ProposedAdjustment, Workpaper


@pytest.mark.django_db
@override_settings(DEBUG=False)
def test_unassigned_user_cannot_read_any_tenant_financial_api_family():
    owner = User.objects.create_user(username='matrix-owner')
    outsider = User.objects.create_user(username='matrix-outsider')
    company = Company.objects.create(name='Tenant Matrix Ltd', created_by=owner)
    period = FinancialYear.objects.create(
        company=company, label='FY 2025', start_date=date(2025, 1, 1), end_date=date(2025, 12, 31)
    )
    engagement = Engagement.objects.create(
        company=company, financial_year=period, title='Tenant Matrix Audit', lead_partner=owner
    )

    coa = ChartOfAccounts.objects.create(
        company=company, account_code='1000', account_name='Cash', account_type=AccountType.ASSET
    )
    ledger = LedgerAccount.objects.create(company=company, coa=coa, name='Bank')
    Transaction.objects.create(
        engagement=engagement, ledger_account=ledger, voucher_number='V-1',
        date=date(2025, 3, 31), debit_amount=Decimal('100.00'),
    )
    TrialBalanceSnapshot.objects.create(
        engagement=engagement, as_of_date=date(2025, 3, 31),
        total_debits=Decimal('100.00'), total_credits=Decimal('100.00'),
        difference_amount=Decimal('0.00'), is_balanced=True,
    )
    doc = Document.objects.create(
        engagement=engagement, original_filename='tb.csv', file='', file_hash='a' * 64,
        file_size_bytes=1, mime_type='text/csv',
    )
    ProcessingRun.objects.create(
        run_id='MATRIX-RUN', company=company, engagement=engagement, initiated_by=owner,
    )
    reconciliation = ReconciliationRun.objects.create(engagement=engagement, as_of_date=date(2025, 3, 31))
    ReconciliationItem.objects.create(
        reconciliation_run=reconciliation, source_type='BANK_STATEMENT', item_date=date(2025, 3, 31),
    )
    procedure = AuditProcedure.objects.create(
        code='MATRIX-PROC', title='Matrix procedure', category=ProcedureCategory.ACCURACY,
        audit_objective='Test tenant scoping', execution_logic_name='matrix_test',
    )
    ProcedureExecution.objects.create(engagement=engagement, procedure=procedure)
    ExceptionItem.objects.create(
        engagement=engagement, title='Matrix finding', category='TEST', explanation='Test',
        recommended_action='Review evidence',
    )
    FixedAsset.objects.create(
        engagement=engagement, asset_id='A-1', asset_name='Machine', acquisition_date=date(2025, 1, 1),
    )
    SubledgerAgingItem.objects.create(
        engagement=engagement, item_type='RECEIVABLE', party_name='Customer',
        invoice_number='INV-1', invoice_date=date(2025, 1, 1), due_date=date(2025, 2, 1),
    )
    Workpaper.objects.create(engagement=engagement, wp_reference='WP-1', title='Matrix paper')
    ProposedAdjustment.objects.create(
        engagement=engagement, adjustment_number='AJE-1', title='Matrix adjustment', reason='Test',
    )
    GeneratedReport.objects.create(engagement=engagement, title='Matrix report')

    client = APIClient()
    client.force_authenticate(user=outsider)
    endpoints = [
        f'/api/companies/companies/?id={company.pk}',
        f'/api/companies/financial-years/?company={company.pk}',
        f'/api/companies/engagements/?company={company.pk}',
        f'/api/accounting/coa/?company={company.pk}',
        f'/api/accounting/ledgers/?company={company.pk}',
        f'/api/accounting/transactions/?engagement={engagement.pk}',
        f'/api/accounting/trial-balances/?engagement={engagement.pk}',
        f'/api/ingestion/documents/?engagement={engagement.pk}',
        f'/api/ingestion/runs/?engagement={engagement.pk}',
        f'/api/reconciliation/runs/?engagement={engagement.pk}',
        f'/api/reconciliation/items/?engagement={engagement.pk}',
        f'/api/audit/executions/?engagement={engagement.pk}',
        f'/api/audit/exceptions/?engagement={engagement.pk}',
        f'/api/audit/fixed-assets/?engagement={engagement.pk}',
        f'/api/audit/subledger-aging/?engagement={engagement.pk}',
        f'/api/reporting/workpapers/?engagement={engagement.pk}',
        f'/api/reporting/adjustments/?engagement={engagement.pk}',
        f'/api/reporting/reports/?engagement={engagement.pk}',
    ]

    for endpoint in endpoints:
        response = client.get(endpoint)
        assert response.status_code == 200, f'{endpoint} returned {response.status_code}: {response.data}'
        rows = response.data.get('results', response.data) if isinstance(response.data, dict) else response.data
        assert rows == [], f'{endpoint} exposed records for an unassigned user: {rows}'
