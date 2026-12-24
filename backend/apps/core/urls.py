from django.urls import path
from .views import (
    CsrfTokenView,
    CurrentUserView,
    AuditLogListView,
    HealthCheckView,
    LoginView,
    LogoutView,
    AdminOverviewView,
    AdminUserCreateView,
    AdminUserDetailView,
    ChangePasswordView,
)

urlpatterns = [
    path('csrf/', CsrfTokenView.as_view(), name='csrf-token'),
    path('login/', LoginView.as_view(), name='login'),
    path('logout/', LogoutView.as_view(), name='logout'),
    path('me/', CurrentUserView.as_view(), name='current-user'),
    path('change-password/', ChangePasswordView.as_view(), name='change-password'),
    path('logs/', AuditLogListView.as_view(), name='audit-logs'),
    path('health/', HealthCheckView.as_view(), name='health-check'),
    path('admin/overview/', AdminOverviewView.as_view(), name='admin-overview'),
    path('admin/users/', AdminUserCreateView.as_view(), name='admin-user-create'),
    path('admin/users/<int:user_id>/', AdminUserDetailView.as_view(), name='admin-user-detail'),
]
