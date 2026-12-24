import os
import re
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.viewsets import ModelViewSet
from django.conf import settings

ALLOWED_EXTENSIONS = {'.xlsx', '.xls', '.csv', '.pdf', '.png', '.jpg', '.jpeg', '.zip'}
MAX_FILE_SIZE_BYTES = 100 * 1024 * 1024 # 100 MB


def is_production_mode():
    return not settings.DEBUG

def sanitize_filename(filename: str) -> str:
    """
    Strips directory traversal sequences (../, ..\\) and dangerous shell/path characters.
    """
    clean_name = os.path.basename(filename)
    clean_name = re.sub(r'[^\w\.\-\s]', '_', clean_name)
    return clean_name.strip()

def validate_uploaded_file(file_obj) -> None:
    """
    Validates file extension, size, and prevents 0-byte or path traversal payloads.
    """
    if not file_obj or file_obj.size == 0:
        raise ValidationError("Uploaded file is empty (0 bytes).")
    
    if file_obj.size > MAX_FILE_SIZE_BYTES:
        raise ValidationError(f"File exceeds maximum permissible size of {MAX_FILE_SIZE_BYTES / (1024*1024)} MB.")

    _, ext = os.path.splitext(file_obj.name)
    if ext.lower() not in ALLOWED_EXTENSIONS:
        raise ValidationError(f"Unsupported file extension '{ext}'. Permitted extensions: {', '.join(sorted(ALLOWED_EXTENSIONS))}")

from django.db.models import Q

def enforce_tenant_isolation(queryset, user, company_field='company'):
    """
    Enforces multi-company tenant boundary check.
    Ensures users can only access their authorized company and engagement data.
    Superusers and system administrators can view all records.
    """
    if not is_production_mode():
        return queryset

    if user is None:
        return queryset.none()

    if not user.is_authenticated:
        return queryset.none()

    if user.is_superuser or user.is_staff:
        return queryset

    profile = getattr(user, 'profile', None)
    role = getattr(profile, 'role', None) if profile else None
    if role == 'ADMIN':
        return queryset

    model = queryset.model
    model_name = model.__name__

    if model_name == 'Company':
        return queryset.filter(
            Q(created_by=user) | Q(engagements__lead_partner=user) | Q(engagements__audit_manager=user)
        ).distinct()

    if model_name == 'Engagement':
        return queryset.filter(
            Q(lead_partner=user) | Q(audit_manager=user)
        ).distinct()

    if model_name == 'FinancialYear':
        return queryset.filter(
            Q(company__created_by=user) |
            Q(company__engagements__lead_partner=user) |
            Q(company__engagements__audit_manager=user)
        ).distinct()

    if hasattr(model, 'engagement'):
        return queryset.filter(
            Q(engagement__lead_partner=user) | Q(engagement__audit_manager=user)
        ).distinct()

    if model_name == 'ReconciliationItem':
        return queryset.filter(
            Q(reconciliation_run__engagement__lead_partner=user) |
            Q(reconciliation_run__engagement__audit_manager=user)
        ).distinct()

    if hasattr(model, company_field):
        return queryset.filter(
            Q(**{f"{company_field}__created_by": user}) |
            Q(**{f"{company_field}__engagements__lead_partner": user}) |
            Q(**{f"{company_field}__engagements__audit_manager": user})
        ).distinct()

    # Models without a known tenant relationship fail closed. Shared reference
    # data must be exposed through an explicit read-only endpoint instead.
    return queryset.none()


class TenantScopedModelViewSet(ModelViewSet):
    """Apply engagement ownership to every production queryset by default."""

    def get_queryset(self):
        queryset = super().get_queryset()
        if not is_production_mode():
            return queryset
        return enforce_tenant_isolation(queryset, self.request.user)

    def _validate_tenant_relations(self, validated_data):
        if not is_production_mode():
            return

        relation_models = {
            'engagement': 'Engagement',
            'company': 'Company',
            'financial_year': 'FinancialYear',
            'document': 'Document',
            'reconciliation_run': 'ReconciliationRun',
            'parent_company': 'Company',
        }
        for field_name, model_name in relation_models.items():
            instance = validated_data.get(field_name)
            if instance is None:
                continue

            if model_name == 'Engagement':
                allowed = accessible_engagements(self.request.user).filter(pk=instance.pk).exists()
            elif model_name == 'Company':
                allowed = enforce_tenant_isolation(instance.__class__.objects.all(), self.request.user).filter(pk=instance.pk).exists()
            elif model_name == 'FinancialYear':
                allowed = enforce_tenant_isolation(instance.__class__.objects.all(), self.request.user).filter(pk=instance.pk).exists()
            else:
                allowed = enforce_tenant_isolation(instance.__class__.objects.all(), self.request.user).filter(pk=instance.pk).exists()

            if not allowed:
                raise PermissionDenied(f'You are not assigned to the selected {field_name.replace("_", " ")}.')

    def perform_create(self, serializer):
        self._validate_tenant_relations(serializer.validated_data)
        serializer.save()

    def perform_update(self, serializer):
        self._validate_tenant_relations(serializer.validated_data)
        serializer.save()

def check_engagement_access(user, engagement) -> bool:
    """
    Verifies if user has permission to access an engagement.
    """
    if not user or not user.is_authenticated:
        return False
    if user.is_superuser or user.is_staff:
        return True
    profile = getattr(user, 'profile', None)
    role = getattr(profile, 'role', None) if profile else None
    if role == 'ADMIN':
        return True
    return bool(engagement.lead_partner_id == user.id or engagement.audit_manager_id == user.id)


def require_roles(user, allowed_roles, message='You are not authorized to perform this action.'):
    """Raise a permission error unless the production user has an allowed role."""
    if not is_production_mode():
        return
    if not user or not user.is_authenticated:
        raise PermissionDenied('Authentication is required.')
    if user.is_staff or user.is_superuser:
        return
    profile = getattr(user, 'profile', None)
    if not profile or profile.role not in set(allowed_roles):
        raise PermissionDenied(message)


def accessible_engagements(user):
    """Return only engagements the current user is assigned to in production."""
    from apps.companies.models import Engagement

    queryset = Engagement.objects.all()
    if not is_production_mode():
        return queryset
    if not user or not user.is_authenticated:
        return queryset.none()
    if user.is_superuser or user.is_staff:
        return queryset
    profile = getattr(user, 'profile', None)
    if profile and profile.role == 'ADMIN':
        return queryset
    return queryset.filter(Q(lead_partner=user) | Q(audit_manager=user)).distinct()
