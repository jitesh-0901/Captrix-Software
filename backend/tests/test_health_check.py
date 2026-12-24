import pytest
from django.db import OperationalError, connection
from django.test import override_settings
from rest_framework.test import APIClient
from rest_framework import status


@pytest.mark.django_db
class TestHealthCheckEndpoint:
    def test_health_check_unauthenticated(self):
        client = APIClient()
        res = client.get('/api/core/health/')
        assert res.status_code == status.HTTP_200_OK
        data = res.data
        assert data['status'] == 'healthy'
        assert data['service'] == 'Captrix AI'
        assert data['version'] == '2.0.0'

    def test_root_api_health_check(self):
        client = APIClient()
        res = client.get('/api/health/')
        assert res.status_code == status.HTTP_200_OK
        assert res.data['status'] == 'healthy'

    def test_readiness_reports_database_failure_without_leaking_details(self, monkeypatch):
        monkeypatch.setattr(connection, 'cursor', lambda *args, **kwargs: (_ for _ in ()).throw(OperationalError('private db detail')))
        response = APIClient().get('/api/health/')
        assert response.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
        assert response.data['status'] == 'unhealthy'
        assert response.data['dependencies']['database'] == 'unavailable'
        assert 'private db detail' not in str(response.data)

    @override_settings(DEBUG=False, MEDIA_ROOT='Z:/captrix/media-not-mounted')
    def test_production_readiness_fails_when_persistent_media_mount_is_missing(self):
        response = APIClient().get('/api/health/')
        assert response.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
        assert response.data['dependencies']['database'] == 'healthy'
        assert response.data['dependencies']['media_storage'] == 'unavailable'
