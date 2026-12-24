from rest_framework import serializers
from django.contrib.auth.models import User
from .models import UserProfile, AuditLog

class UserSerializer(serializers.ModelSerializer):
    role = serializers.SerializerMethodField()
    membership_number = serializers.SerializerMethodField()
    firm_name = serializers.SerializerMethodField()
    is_admin = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = [
            'id', 'username', 'email', 'first_name', 'last_name',
            'role', 'membership_number', 'firm_name',
            'is_staff', 'is_superuser', 'is_admin', 'is_active',
            'last_login', 'date_joined',
        ]

    def get_role(self, obj):
        profile = getattr(obj, 'profile', None)
        return getattr(profile, 'role', None)

    def get_membership_number(self, obj):
        profile = getattr(obj, 'profile', None)
        return getattr(profile, 'membership_number', '') or ''

    def get_firm_name(self, obj):
        profile = getattr(obj, 'profile', None)
        return getattr(profile, 'firm_name', '') or ''

    def get_is_admin(self, obj):
        profile = getattr(obj, 'profile', None)
        return bool(obj.is_superuser or obj.is_staff or getattr(profile, 'role', None) == 'ADMIN')

class AuditLogSerializer(serializers.ModelSerializer):
    user_name = serializers.CharField(source='user.username', read_only=True)

    class Meta:
        model = AuditLog
        fields = ['id', 'user_name', 'action', 'entity_type', 'entity_id', 'details', 'timestamp']
