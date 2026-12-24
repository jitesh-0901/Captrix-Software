from rest_framework import serializers
from .models import Company, FinancialYear, Engagement, EngagementWorkflowConfig

class EngagementWorkflowConfigSerializer(serializers.ModelSerializer):
    class Meta:
        model = EngagementWorkflowConfig
        fields = '__all__'

class FinancialYearSerializer(serializers.ModelSerializer):
    class Meta:
        model = FinancialYear
        fields = '__all__'

class EngagementSerializer(serializers.ModelSerializer):
    company_name = serializers.CharField(source='company.name', read_only=True)
    fy_label = serializers.CharField(source='financial_year.label', read_only=True)
    workflow_config = EngagementWorkflowConfigSerializer(read_only=True)

    class Meta:
        model = Engagement
        fields = '__all__'

    def validate(self, attrs):
        company = attrs.get('company', getattr(self.instance, 'company', None))
        financial_year = attrs.get('financial_year', getattr(self.instance, 'financial_year', None))
        if company and financial_year and financial_year.company_id != company.pk:
            raise serializers.ValidationError({
                'financial_year': 'The selected financial year must belong to the selected company.'
            })
        return attrs


class CompanySerializer(serializers.ModelSerializer):
    financial_years = FinancialYearSerializer(many=True, read_only=True)
    engagements = EngagementSerializer(many=True, read_only=True)

    class Meta:
        model = Company
        fields = '__all__'
        read_only_fields = ('created_by',)
