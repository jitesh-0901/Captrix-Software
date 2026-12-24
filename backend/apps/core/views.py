from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status, generics
from rest_framework.permissions import IsAuthenticated
from rest_framework.permissions import AllowAny
from django.conf import settings
from django.db import connection
from django.db.models import Count, Q
from django.contrib.auth import authenticate, login, logout, update_session_auth_hash
from django.contrib.auth.models import User
from django.contrib.auth.password_validation import (
    validate_password,
    UserAttributeSimilarityValidator,
    MinimumLengthValidator,
    NumericPasswordValidator,
)
from django.core.exceptions import ValidationError as DjangoValidationError
from django.middleware.csrf import get_token
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_protect, ensure_csrf_cookie
from .models import AuditLog, UserProfile, UserRole
from .serializers import UserSerializer, AuditLogSerializer

_PASSWORD_VALIDATORS = [
    UserAttributeSimilarityValidator(),
    MinimumLengthValidator(min_length=8),
    NumericPasswordValidator(),
]


def _validate_admin_password(password: str, user=None) -> None:
    if password.strip().lower() in {'password', 'password123', 'admin123', 'qwerty123', '12345678', '123456789'}:
        raise DjangoValidationError('This password is too common.')
    validate_password(password, user=user, password_validators=_PASSWORD_VALIDATORS)


def _is_admin_user(user) -> bool:
    if not user or not user.is_authenticated:
        return False
    if user.is_superuser or user.is_staff:
        return True
    profile = getattr(user, 'profile', None)
    return getattr(profile, 'role', None) == UserRole.ADMIN


@method_decorator(ensure_csrf_cookie, name='dispatch')
class CsrfTokenView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def get(self, request):
        return Response({'csrfToken': get_token(request)})


@method_decorator(csrf_protect, name='dispatch')
class LoginView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        username = request.data.get('username', '').strip()
        password = request.data.get('password', '')
        if not username or not password:
            return Response({'detail': 'Username and password are required.'}, status=status.HTTP_400_BAD_REQUEST)

        user = authenticate(request=request._request, username=username, password=password)
        if user is None or not user.is_active:
            return Response({'detail': 'Invalid username or password.'}, status=status.HTTP_400_BAD_REQUEST)

        login(request._request, user)
        AuditLog.objects.create(
            user=user,
            action='USER_LOGIN',
            entity_type='Session',
            entity_id=str(user.id),
            details={'username': user.username},
        )
        return Response(UserSerializer(user).data)


class LogoutView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        AuditLog.objects.create(
            user=request.user,
            action='USER_LOGOUT',
            entity_type='Session',
            entity_id=str(request.user.id),
            details={'username': request.user.username},
        )
        logout(request._request)
        return Response(status=status.HTTP_204_NO_CONTENT)


class CurrentUserView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        serializer = UserSerializer(request.user)
        return Response(serializer.data)


class ChangePasswordView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        current_password = str(request.data.get('current_password') or '')
        new_password = str(request.data.get('new_password') or '')
        if not current_password or not new_password:
            return Response(
                {'detail': 'Both current_password and new_password are required.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if not request.user.check_password(current_password):
            return Response(
                {'detail': 'Current password is incorrect.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            _validate_admin_password(new_password, user=request.user)
        except DjangoValidationError as exc:
            return Response({'detail': ' '.join(exc.messages)}, status=status.HTTP_400_BAD_REQUEST)

        request.user.set_password(new_password)
        request.user.save(update_fields=['password'])
        update_session_auth_hash(request._request, request.user)
        AuditLog.objects.create(
            user=request.user,
            action='USER_CHANGE_PASSWORD',
            entity_type='User',
            entity_id=str(request.user.id),
            details={'username': request.user.username},
        )
        return Response({'detail': 'Password updated successfully.'})

class AuditLogListView(generics.ListAPIView):
    serializer_class = AuditLogSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        if self.request.user.is_staff or self.request.user.is_superuser:
            return AuditLog.objects.all()
        profile = getattr(self.request.user, 'profile', None)
        if profile and profile.role == 'ADMIN':
            return AuditLog.objects.all()
        return AuditLog.objects.filter(user=self.request.user)


class HealthCheckView(APIView):
    authentication_classes = []
    permission_classes = []

    def get(self, request):
        dependencies = {}
        try:
            with connection.cursor() as cursor:
                cursor.execute('SELECT 1')
                cursor.fetchone()
            dependencies['database'] = 'healthy'
        except Exception:
            dependencies['database'] = 'unavailable'

        if not settings.DEBUG:
            import os
            from pathlib import Path
            media_root = Path(settings.MEDIA_ROOT)
            dependencies['media_storage'] = (
                'healthy' if media_root.is_dir() and os.access(media_root, os.R_OK | os.W_OK)
                else 'unavailable'
            )
        else:
            dependencies['media_storage'] = 'healthy'

        is_healthy = all(value == 'healthy' for value in dependencies.values())
        return Response({
            'status': 'healthy' if is_healthy else 'unhealthy',
            'service': 'Captrix AI',
            'version': '2.0.0',
            'environment': 'production' if not settings.DEBUG else 'development',
            'dependencies': dependencies,
        }, status=status.HTTP_200_OK if is_healthy else status.HTTP_503_SERVICE_UNAVAILABLE)


def _serialize_admin_user(u, logs_by_user, runs_by_user):
    profile = getattr(u, 'profile', None)
    role_code = getattr(profile, 'role', None) or (UserRole.ADMIN if (u.is_superuser or u.is_staff) else 'UNASSIGNED')
    role_labels = dict(UserRole.choices)
    role_display = role_labels.get(role_code, role_code.replace('_', ' ').title())

    user_logs = logs_by_user.get(u.id, [])
    user_runs = runs_by_user.get(u.id, [])

    timestamps = [dt for dt in [u.last_login, user_logs[0]['timestamp'] if user_logs else None, user_runs[0]['started_at'] if user_runs else None] if dt is not None]
    last_activity_at = max(timestamps).isoformat() if timestamps else None

    engagements_assigned = getattr(u, 'partner_engagements_count', 0) + getattr(u, 'manager_engagements_count', 0)
    workpapers_reviewed = getattr(u, 'workpapers_reviewed_count', 0) + getattr(u, 'workpapers_signed_count', 0)
    total_actions = (
        getattr(u, 'companies_created_count', 0)
        + getattr(u, 'runs_initiated_count', 0)
        + getattr(u, 'finalized_engagements_count', 0)
        + getattr(u, 'workpapers_prepared_count', 0)
        + workpapers_reviewed
        + getattr(u, 'audit_log_count', 0)
    )

    full_name = f"{u.first_name} {u.last_name}".strip() or u.username
    return {
        'id': u.id,
        'username': u.username,
        'full_name': full_name,
        'first_name': u.first_name,
        'last_name': u.last_name,
        'email': u.email,
        'role': role_code,
        'role_display': role_display,
        'membership_number': getattr(profile, 'membership_number', '') or '',
        'firm_name': getattr(profile, 'firm_name', '') or '',
        'is_active': u.is_active,
        'is_staff': u.is_staff,
        'is_superuser': u.is_superuser,
        'is_admin': bool(u.is_superuser or u.is_staff or role_code == UserRole.ADMIN),
        'date_joined': u.date_joined.isoformat() if u.date_joined else None,
        'last_login': u.last_login.isoformat() if u.last_login else None,
        'last_activity_at': last_activity_at,
        'activity': {
            'companies_created': getattr(u, 'companies_created_count', 0),
            'runs_initiated': getattr(u, 'runs_initiated_count', 0),
            'engagements_assigned': engagements_assigned,
            'engagements_finalized': getattr(u, 'finalized_engagements_count', 0),
            'workpapers_prepared': getattr(u, 'workpapers_prepared_count', 0),
            'workpapers_reviewed': workpapers_reviewed,
            'audit_log_events': getattr(u, 'audit_log_count', 0),
            'total_actions': total_actions,
        },
        'recent_runs': [
            {
                'run_id': r['run_id'],
                'company_name': r['company_name'],
                'status': r['status'],
                'started_at': r['started_at'].isoformat() if r['started_at'] else None,
            }
            for r in user_runs[:5]
        ],
        'recent_actions': [
            {
                'id': l['id'],
                'action': l['action'],
                'entity_type': l['entity_type'],
                'entity_id': l['entity_id'],
                'details': l['details'],
                'timestamp': l['timestamp'].isoformat() if l['timestamp'] else None,
            }
            for l in user_logs[:5]
        ],
    }


class AdminOverviewView(APIView):
    """Administrator dashboard returning user directory, user counts, and platform activity."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        if not _is_admin_user(request.user):
            return Response(
                {'detail': 'Administrator privileges are required to view the admin dashboard.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        from apps.companies.models import Company, Engagement
        from apps.ingestion.models import ProcessingRun, Document
        from apps.audit.models import ExceptionItem
        from apps.reporting.models import Workpaper, WorkpaperStatus

        users_qs = (
            User.objects.select_related('profile')
            .annotate(
                companies_created_count=Count('created_companies', distinct=True),
                runs_initiated_count=Count('initiated_runs', distinct=True),
                partner_engagements_count=Count('partner_engagements', distinct=True),
                manager_engagements_count=Count('manager_engagements', distinct=True),
                finalized_engagements_count=Count('finalized_engagements', distinct=True),
                workpapers_prepared_count=Count('prepared_workpapers', distinct=True),
                workpapers_reviewed_count=Count('reviewed_workpapers', distinct=True),
                workpapers_signed_count=Count('signed_off_workpapers', distinct=True),
                audit_log_count=Count('audit_logs', distinct=True),
            )
            .order_by('id')
        )

        recent_logs_qs = AuditLog.objects.select_related('user', 'user__profile').order_by('-timestamp')[:100]
        logs_by_user = {}
        recent_activity = []
        for log in recent_logs_qs:
            uid = log.user_id
            if uid is not None:
                logs_by_user.setdefault(uid, []).append({
                    'id': log.id,
                    'action': log.action,
                    'entity_type': log.entity_type,
                    'entity_id': log.entity_id,
                    'details': log.details,
                    'timestamp': log.timestamp,
                })
            user_profile = getattr(log.user, 'profile', None) if log.user else None
            recent_activity.append({
                'id': log.id,
                'user_id': uid,
                'user_name': log.user.username if log.user else 'System',
                'user_role': (
                    getattr(user_profile, 'role', None)
                    or ('ADMIN' if (log.user and (log.user.is_superuser or log.user.is_staff)) else 'SYSTEM')
                ) if log.user else 'SYSTEM',
                'action': log.action,
                'entity_type': log.entity_type,
                'entity_id': log.entity_id,
                'details': log.details,
                'timestamp': log.timestamp.isoformat() if log.timestamp else None,
            })

        recent_runs_qs = (
            ProcessingRun.objects.select_related('company', 'engagement', 'initiated_by')
            .annotate(document_count=Count('documents', distinct=True))
            .order_by('-started_at')[:50]
        )
        runs_by_user = {}
        recent_runs = []
        for idx, run in enumerate(recent_runs_qs):
            row = {
                'id': run.id,
                'run_id': run.run_id,
                'company_name': run.company.name if run.company else 'Unassigned',
                'engagement_id': run.engagement_id,
                'engagement_title': run.engagement.title if run.engagement else 'General Run',
                'initiated_by': run.initiated_by.username if run.initiated_by else 'System',
                'status': run.status,
                'current_stage': run.current_stage,
                'progress_percent': run.progress_percent,
                'document_count': run.document_count,
                'started_at': run.started_at,
                'completed_at': run.completed_at,
            }
            if run.initiated_by_id is not None:
                runs_by_user.setdefault(run.initiated_by_id, []).append(row)
            if idx < 20:
                recent_runs.append({
                    **row,
                    'started_at': run.started_at.isoformat() if run.started_at else None,
                    'completed_at': run.completed_at.isoformat() if run.completed_at else None,
                })

        serialized_users = [_serialize_admin_user(u, logs_by_user, runs_by_user) for u in users_qs]
        role_breakdown = {}
        for u in serialized_users:
            role_breakdown[u['role']] = role_breakdown.get(u['role'], 0) + 1

        open_excs = ExceptionItem.objects.filter(status__in=['OPEN', 'IN_REVIEW', 'AJE_PROPOSED']).count()
        approved_wps = Workpaper.objects.filter(
            status__in=[WorkpaperStatus.APPROVED, WorkpaperStatus.PARTNER_AUTHORIZED]
        ).count()

        return Response({
            'summary': {
                'total_users': len(serialized_users),
                'active_users': sum(1 for u in serialized_users if u['is_active']),
                'inactive_users': sum(1 for u in serialized_users if not u['is_active']),
                'admin_users': sum(1 for u in serialized_users if u['is_admin']),
                'role_breakdown': role_breakdown,
                'total_companies': Company.objects.count(),
                'total_engagements': Engagement.objects.count(),
                'finalized_engagements': Engagement.objects.filter(is_finalized=True).count(),
                'total_processing_runs': ProcessingRun.objects.count(),
                'completed_runs': ProcessingRun.objects.filter(status='COMPLETED').count(),
                'failed_runs': ProcessingRun.objects.filter(status__in=['FAILED', 'BLOCKED']).count(),
                'total_documents': Document.objects.count(),
                'total_workpapers': Workpaper.objects.count(),
                'approved_workpapers': approved_wps,
                'total_exceptions': ExceptionItem.objects.count(),
                'open_exceptions': open_excs,
                'total_audit_logs': AuditLog.objects.count(),
            },
            'available_roles': [{'value': val, 'label': label} for val, label in UserRole.choices],
            'users': serialized_users,
            'recent_runs': recent_runs,
            'recent_activity': recent_activity[:50],
        })


class AdminUserCreateView(APIView):
    """Allow admins to create new user accounts and assign Captrix roles."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        if not _is_admin_user(request.user):
            return Response(
                {'detail': 'Administrator privileges are required to create users.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        username = str(request.data.get('username', '')).strip()
        password = str(request.data.get('password', ''))
        email = str(request.data.get('email', '')).strip()
        first_name = str(request.data.get('first_name', '')).strip()
        last_name = str(request.data.get('last_name', '')).strip()
        role = str(request.data.get('role', UserRole.MANAGER)).strip().upper()
        firm_name = str(request.data.get('firm_name', '')).strip()
        membership_number = str(request.data.get('membership_number', '')).strip()
        is_active = bool(request.data.get('is_active', True))

        if not username or not password:
            return Response({'detail': 'Username and password are required.'}, status=status.HTTP_400_BAD_REQUEST)
        if User.objects.filter(username=username).exists():
            return Response({'detail': f"Username '{username}' already exists."}, status=status.HTTP_400_BAD_REQUEST)
        if role not in UserRole.values:
            return Response({'detail': f'Unsupported role: {role}'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            _validate_admin_password(password)
        except DjangoValidationError as exc:
            return Response({'detail': ' '.join(exc.messages)}, status=status.HTTP_400_BAD_REQUEST)

        user = User.objects.create_user(
            username=username,
            password=password,
            email=email,
            first_name=first_name,
            last_name=last_name,
            is_active=is_active,
            is_staff=(role == UserRole.ADMIN),
        )
        UserProfile.objects.update_or_create(
            user=user,
            defaults={
                'role': role,
                'firm_name': firm_name,
                'membership_number': membership_number,
            },
        )
        AuditLog.objects.create(
            user=request.user,
            action='ADMIN_CREATE_USER',
            entity_type='User',
            entity_id=str(user.id),
            details={'created_username': user.username, 'role': role, 'firm_name': firm_name},
        )
        return Response(UserSerializer(user).data, status=status.HTTP_201_CREATED)


class AdminUserDetailView(APIView):
    """Allow admins to update user role, profile details, or active status."""
    permission_classes = [IsAuthenticated]

    def patch(self, request, user_id):
        if not _is_admin_user(request.user):
            return Response(
                {'detail': 'Administrator privileges are required to modify users.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        target_user = User.objects.select_related('profile').filter(pk=user_id).first()
        if not target_user:
            return Response({'detail': 'User not found.'}, status=status.HTTP_404_NOT_FOUND)

        if 'is_active' in request.data:
            new_active = bool(request.data.get('is_active'))
            if target_user.pk == request.user.pk and not new_active:
                return Response(
                    {'detail': 'You cannot deactivate your own currently signed-in admin account.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            target_user.is_active = new_active

        if 'email' in request.data:
            target_user.email = str(request.data.get('email', '')).strip()
        if 'first_name' in request.data:
            target_user.first_name = str(request.data.get('first_name', '')).strip()
        if 'last_name' in request.data:
            target_user.last_name = str(request.data.get('last_name', '')).strip()

        new_password = request.data.get('password')
        if new_password:
            try:
                _validate_admin_password(str(new_password), user=target_user)
            except DjangoValidationError as exc:
                return Response({'detail': ' '.join(exc.messages)}, status=status.HTTP_400_BAD_REQUEST)
            target_user.set_password(str(new_password))

        profile, _ = UserProfile.objects.get_or_create(user=target_user)
        if 'role' in request.data:
            new_role = str(request.data.get('role', '')).strip().upper()
            if new_role not in UserRole.values:
                return Response({'detail': f'Unsupported role: {new_role}'}, status=status.HTTP_400_BAD_REQUEST)
            if target_user.pk == request.user.pk and new_role != UserRole.ADMIN and not target_user.is_superuser:
                return Response(
                    {'detail': 'You cannot remove administrator privileges from your own account.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            profile.role = new_role
            target_user.is_staff = bool(target_user.is_superuser or new_role == UserRole.ADMIN)

        if 'firm_name' in request.data:
            profile.firm_name = str(request.data.get('firm_name', '')).strip()
        if 'membership_number' in request.data:
            profile.membership_number = str(request.data.get('membership_number', '')).strip()

        target_user.save()
        profile.save()
        target_user.refresh_from_db()

        AuditLog.objects.create(
            user=request.user,
            action='ADMIN_UPDATE_USER',
            entity_type='User',
            entity_id=str(target_user.id),
            details={'updated_username': target_user.username, 'role': profile.role, 'is_active': target_user.is_active},
        )
        return Response(UserSerializer(target_user).data)
