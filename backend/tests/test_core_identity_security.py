import pytest
from django.test import override_settings
from django.contrib.auth.models import User
from rest_framework.test import APIClient
from apps.companies.models import Company, Engagement, FinancialYear
from apps.core.security import accessible_engagements, enforce_tenant_isolation
from apps.ingestion.models import ProcessingRun, ProcessingRunStage, ProcessingRunStatus
from apps.ingestion.orchestrator import AutomationOrchestratorService


@pytest.mark.django_db
def test_anonymous_current_user_request_does_not_create_a_fabricated_partner():
    response = APIClient().get('/api/core/me/')

    assert response.status_code in (401, 403)
    assert User.objects.count() == 0


@pytest.mark.django_db
def test_authenticated_current_user_returns_the_authenticated_identity():
    user = User.objects.create_user(username='reviewer', password='safe-test-password')
    client = APIClient()
    client.force_authenticate(user=user)

    response = client.get('/api/core/me/')

    assert response.status_code == 200
    assert response.data['username'] == 'reviewer'
    assert User.objects.count() == 1


@pytest.mark.django_db
@override_settings(DEBUG=False)
def test_production_engagement_and_company_queries_are_tenant_scoped():
    assigned = User.objects.create_user(username='assigned-reviewer')
    other = User.objects.create_user(username='other-reviewer')
    assigned_company = Company.objects.create(name='Assigned Company')
    other_company = Company.objects.create(name='Other Company')
    assigned_fy = FinancialYear.objects.create(
        company=assigned_company, label='FY 2024-25', start_date='2024-04-01', end_date='2025-03-31'
    )
    other_fy = FinancialYear.objects.create(
        company=other_company, label='FY 2024-25', start_date='2024-04-01', end_date='2025-03-31'
    )
    assigned_engagement = Engagement.objects.create(
        company=assigned_company, financial_year=assigned_fy, title='Assigned', lead_partner=assigned
    )
    Engagement.objects.create(
        company=other_company, financial_year=other_fy, title='Other', lead_partner=other
    )

    assert list(accessible_engagements(assigned).values_list('pk', flat=True)) == [assigned_engagement.pk]
    visible_companies = enforce_tenant_isolation(Company.objects.all(), assigned)
    assert list(visible_companies.values_list('pk', flat=True)) == [assigned_company.pk]
    assert not enforce_tenant_isolation(Company.objects.all(), None).exists()


@pytest.mark.django_db
def test_session_login_requires_csrf_and_logout_clears_the_session():
    User.objects.create_user(username='session-reviewer', password='valid-test-password')
    client = APIClient(enforce_csrf_checks=True)

    # Match the Vite same-origin dev proxy: it must preserve Host so the
    # browser Origin http://localhost:3000 passes Django's CSRF origin check.
    request_headers = {'HTTP_HOST': 'localhost:3000'}
    csrf_response = client.get('/api/core/csrf/', **request_headers)
    csrf_token = csrf_response.data['csrfToken']
    login_response = client.post(
        '/api/core/login/',
        {'username': 'session-reviewer', 'password': 'valid-test-password'},
        format='json',
        HTTP_X_CSRFTOKEN=csrf_token,
        HTTP_ORIGIN='http://localhost:3000',
        **request_headers,
    )

    assert login_response.status_code == 200
    assert client.get('/api/core/me/', **request_headers).status_code == 200
    logout_csrf = client.get('/api/core/csrf/', **request_headers).data['csrfToken']
    logout_response = client.post(
        '/api/core/logout/', {}, format='json', HTTP_X_CSRFTOKEN=logout_csrf,
        HTTP_ORIGIN='http://localhost:3000', **request_headers,
    )
    assert logout_response.status_code == 204
    assert client.get('/api/core/me/', **request_headers).status_code in (401, 403)


@pytest.mark.django_db
def test_unsupported_company_scope_blocks_pipeline_before_processing():
    company = Company.objects.create(name='Foreign Scope Ltd', jurisdiction_code='US', functional_currency='USD')
    fy = FinancialYear.objects.create(
        company=company, label='FY 2025', start_date='2025-01-01', end_date='2025-12-31'
    )
    engagement = Engagement.objects.create(company=company, financial_year=fy, title='US audit')
    run = ProcessingRun.objects.create(
        run_id='scope-block-test', company=company, engagement=engagement,
        status=ProcessingRunStatus.QUEUED, current_stage=ProcessingRunStage.UPLOAD_RECEIVED,
    )

    result = AutomationOrchestratorService.execute_pipeline(run)

    assert result.status == ProcessingRunStatus.BLOCKED
    assert result.current_stage == ProcessingRunStage.FILE_VALIDATION
    assert 'Unsupported jurisdiction: US' in result.blockers[0]['reason']
    assert 'Unsupported functional currency: USD' in result.blockers[0]['reason']


@pytest.mark.django_db
@override_settings(DEBUG=False)
def test_company_creation_requires_explicit_jurisdiction_and_currency():
    user = User.objects.create_user(username='company-creator')
    client = APIClient()
    client.force_authenticate(user=user)

    response = client.post('/api/companies/companies/', {'name': 'Unscoped Ltd'}, format='json')

    assert response.status_code == 400
    assert 'jurisdiction and functional currency explicitly' in response.data['scope']
    assert Company.objects.count() == 0


@pytest.mark.django_db
@override_settings(DEBUG=False)
def test_engagement_workspace_creation_is_atomic_and_assigned_to_creator():
    user = User.objects.create_user(username='workspace-owner')
    company = Company.objects.create(name='Scoped Ltd', created_by=user)
    client = APIClient()
    client.force_authenticate(user=user)

    response = client.post('/api/companies/engagements/create-workspace/', {
        'company': company.pk,
        'title': 'FY 2025 statutory audit',
        'engagement_type': 'STATUTORY',
        'fy_label': 'FY 2025',
        'start_date': '2025-01-01',
        'end_date': '2025-12-31',
    }, format='json')

    assert response.status_code == 201, response.data
    assert Engagement.objects.get(pk=response.data['id']).lead_partner == user
    assert FinancialYear.objects.filter(company=company).count() == 1
    second = client.post('/api/companies/engagements/create-workspace/', {
        'company': company.pk,
        'title': 'FY 2025 internal audit',
        'engagement_type': 'INTERNAL',
        'fy_label': 'FY 2025',
        'start_date': '2025-01-01',
        'end_date': '2025-12-31',
    }, format='json')
    assert second.status_code == 201, second.data
    assert FinancialYear.objects.filter(company=company).count() == 1
    assert Engagement.objects.filter(company=company).count() == 2


@pytest.mark.django_db
@override_settings(DEBUG=False)
def test_engagement_cannot_pair_a_company_with_another_companies_period():
    user = User.objects.create_user(username='cross-company-owner')
    first_company = Company.objects.create(name='First Ltd', created_by=user)
    second_company = Company.objects.create(name='Second Ltd', created_by=user)
    foreign_period = FinancialYear.objects.create(
        company=second_company, label='FY 2025', start_date='2025-01-01', end_date='2025-12-31'
    )
    client = APIClient()
    client.force_authenticate(user=user)

    response = client.post('/api/companies/engagements/', {
        'company': first_company.pk,
        'financial_year': foreign_period.pk,
        'title': 'Mismatched engagement',
        'engagement_type': 'STATUTORY',
    }, format='json')

    assert response.status_code == 400
    assert 'must belong to the selected company' in response.data['financial_year'][0]
    assert Engagement.objects.count() == 0


@pytest.mark.django_db
@override_settings(DEBUG=False)
def test_all_tenant_api_collection_endpoints_require_authentication(monkeypatch):
    from rest_framework.permissions import IsAuthenticated
    from rest_framework.views import APIView
    endpoints = [
        '/api/companies/companies/', '/api/companies/financial-years/',
        '/api/companies/engagements/', '/api/companies/workflow-configs/',
        '/api/ingestion/documents/', '/api/ingestion/runs/',
        '/api/accounting/coa/', '/api/accounting/ledgers/',
        '/api/accounting/transactions/', '/api/accounting/trial-balances/',
        '/api/reconciliation/runs/', '/api/reconciliation/items/',
        '/api/audit/procedures/', '/api/audit/executions/',
        '/api/audit/exceptions/', '/api/audit/fixed-assets/',
        '/api/audit/subledger-aging/', '/api/audit/related-parties/',
        '/api/audit/statutory-clauses/', '/api/reporting/workpapers/',
        '/api/reporting/adjustments/', '/api/reporting/reports/',
    ]
    anonymous = APIClient()
    # APIView's inherited default is read at class load time, so model the
    # production default directly in this test process (which otherwise runs
    # with development AllowAny settings).
    monkeypatch.setattr(APIView, 'permission_classes', [IsAuthenticated])
    for endpoint in endpoints:
        response = anonymous.get(endpoint)
        assert response.status_code in (401, 403), f'{endpoint} returned {response.status_code}'


@pytest.mark.django_db
def test_admin_overview_and_user_management_access_control_and_activity():
    from apps.core.models import AuditLog, UserProfile, UserRole

    admin = User.objects.create_user(username='admin_user', password='StrongPass#2026!', is_superuser=True, is_staff=True)
    auditor = User.objects.create_user(
        username='staff_auditor', password='StrongPass#2026!', email='auditor@captrix.test', first_name='Ravi', last_name='Kumar'
    )
    UserProfile.objects.create(user=auditor, role=UserRole.PARTNER, firm_name='Ravi & Co', membership_number='123456')

    comp = Company.objects.create(name='Admin Telemetry Pvt Ltd', created_by=auditor)
    fy = FinancialYear.objects.create(company=comp, label='FY 2025-26', start_date='2025-04-01', end_date='2026-03-31')
    eng = Engagement.objects.create(company=comp, financial_year=fy, title='Audit 25-26', lead_partner=auditor)
    ProcessingRun.objects.create(run_id='RUN-ADMIN-001', company=comp, engagement=eng, initiated_by=auditor, status=ProcessingRunStatus.COMPLETED)
    AuditLog.objects.create(user=auditor, action='USER_LOGIN', entity_type='Session', entity_id=str(auditor.id))

    # Anonymous and non-admin users are denied
    assert APIClient().get('/api/core/admin/overview/').status_code in (401, 403)
    non_admin_client = APIClient()
    non_admin_client.force_authenticate(user=auditor)
    assert non_admin_client.get('/api/core/admin/overview/').status_code == 403
    assert non_admin_client.post('/api/core/admin/users/', {'username': 'x'}, format='json').status_code == 403

    # Admin receives total user count, per-user activity, and software totals
    admin_client = APIClient()
    admin_client.force_authenticate(user=admin)
    resp = admin_client.get('/api/core/admin/overview/')
    assert resp.status_code == 200
    data = resp.data
    assert data['summary']['total_users'] == 2
    assert data['summary']['active_users'] == 2
    assert data['summary']['total_companies'] == 1
    assert data['summary']['total_engagements'] == 1
    assert data['summary']['total_processing_runs'] == 1

    users_by_name = {u['username']: u for u in data['users']}
    assert users_by_name['staff_auditor']['full_name'] == 'Ravi Kumar'
    assert users_by_name['staff_auditor']['firm_name'] == 'Ravi & Co'
    assert users_by_name['staff_auditor']['activity']['companies_created'] == 1
    assert users_by_name['staff_auditor']['activity']['runs_initiated'] == 1
    assert users_by_name['staff_auditor']['activity']['engagements_assigned'] == 1
    assert users_by_name['staff_auditor']['activity']['audit_log_events'] == 1
    assert data['recent_runs'][0]['initiated_by'] == 'staff_auditor'

    # Admin can create a new user and update role/status, but cannot self-deactivate
    create_resp = admin_client.post('/api/core/admin/users/', {
        'username': 'new_manager',
        'password': 'UniquePassword#987',
        'first_name': 'Meera',
        'last_name': 'Nair',
        'email': 'meera@captrix.test',
        'role': 'MANAGER',
        'firm_name': 'Captrix LLP',
    }, format='json')
    assert create_resp.status_code == 201
    new_uid = create_resp.data['id']

    patch_resp = admin_client.patch(f'/api/core/admin/users/{new_uid}/', {'is_active': False, 'role': 'SENIOR_AUDITOR'}, format='json')
    assert patch_resp.status_code == 200
    assert patch_resp.data['is_active'] is False
    assert patch_resp.data['role'] == 'SENIOR_AUDITOR'

    self_disable = admin_client.patch(f'/api/core/admin/users/{admin.id}/', {'is_active': False}, format='json')
    assert self_disable.status_code == 400

