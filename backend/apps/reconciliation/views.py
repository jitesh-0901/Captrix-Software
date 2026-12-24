from rest_framework import viewsets, status
from rest_framework.response import Response
from rest_framework.decorators import action
from apps.core.security import TenantScopedModelViewSet, accessible_engagements
from .models import ReconciliationRun, ReconciliationItem
from .serializers import ReconciliationRunSerializer, ReconciliationItemSerializer
from .services import BankReconciliationEngine, GstItcReconciliationEngine
from apps.companies.models import Engagement
from decimal import Decimal

class ReconciliationRunViewSet(TenantScopedModelViewSet):
    queryset = ReconciliationRun.objects.all().select_related('engagement').prefetch_related('items')
    serializer_class = ReconciliationRunSerializer

    def get_queryset(self):
        qs = super().get_queryset()
        engagement_id = self.request.query_params.get('engagement')
        recon_type = self.request.query_params.get('type')
        if engagement_id:
            qs = qs.filter(engagement_id=engagement_id)
        if recon_type:
            qs = qs.filter(recon_type=recon_type)
        return qs

    @action(detail=True, methods=['post'])
    def approve_match(self, request, pk=None):
        item_id = request.data.get('item_id')
        item = ReconciliationItem.objects.filter(
            reconciliation_run_id=pk,
            id=item_id,
            reconciliation_run__in=self.get_queryset(),
        ).first()
        if not item:
            return Response({'error': 'Item not found'}, status=status.HTTP_404_NOT_FOUND)
        item.is_approved = True
        item.match_notes = request.data.get('notes', item.match_notes)
        item.save()

        # Update run unresolved count
        run = item.reconciliation_run
        unapproved = run.items.filter(is_matched=False, match_type='SUGGESTED', is_approved=False).count()
        run.unresolved_count = unapproved
        if run.unreconciled_difference < Decimal('0.01') and unapproved == 0:
            run.status = 'BALANCED'
        run.save(update_fields=['unresolved_count', 'status'])

        return Response({'message': 'Match approved successfully', 'item_id': item.id, 'run_status': run.status})

    @action(detail=False, methods=['post'])
    def run_cross_document(self, request):
        """Triggers complete suite of cross-document reconciliations"""
        engagement_id = request.data.get('engagement')
        engagement_qs = accessible_engagements(request.user)
        engagement = engagement_qs.filter(id=engagement_id).first() if engagement_id else engagement_qs.first()
        if not engagement:
            return Response({'error': 'No engagement found'}, status=status.HTTP_404_NOT_FOUND)

        from .services import CrossDocumentReconciliationEngine
        runs = CrossDocumentReconciliationEngine.run_all_cross_reconciliations(engagement)
        serializer = self.get_serializer(runs, many=True)
        return Response({
            'message': f"Executed {len(runs)} cross-document reconciliations",
            'runs': serializer.data
        }, status=status.HTTP_201_CREATED)

    @action(detail=False, methods=['post'])
    def recalculate_brs(self, request):
        """Re-executes Bank Reconciliation with a custom matching date tolerance window."""
        engagement_id = request.data.get('engagement')
        engagement_qs = accessible_engagements(request.user)
        engagement = engagement_qs.filter(id=engagement_id).first() if engagement_id else engagement_qs.first()
        if not engagement:
            return Response({'error': 'No engagement found'}, status=status.HTTP_404_NOT_FOUND)

        try:
            tolerance_days = int(request.data.get('date_tolerance_days', 5))
        except (TypeError, ValueError):
            return Response({'error': 'Invalid date_tolerance_days value'}, status=status.HTTP_400_BAD_REQUEST)
        tolerance_days = max(1, min(30, tolerance_days))

        existing_run = self.get_queryset().filter(engagement=engagement, recon_type='BANK').order_by('-id').first()
        if not existing_run:
            return Response(
                {'error': 'No Bank Reconciliation data found for this engagement. Upload Bank Statement & General Ledger first.'},
                status=status.HTTP_404_NOT_FOUND,
            )

        cb_items = []
        bank_items = []
        for it in existing_run.items.all():
            item_dict = {
                'date': it.item_date,
                'ref': it.reference_number,
                'desc': it.description,
                'party': it.party_name,
                'amount': str(it.amount),
                'source_ref': it.raw_source_ref,
            }
            if it.source_type == 'CASHBOOK':
                item_dict['type'] = 'DEPOSIT' if it.debit_amount > Decimal('0.00') else 'WITHDRAWAL'
                cb_items.append(item_dict)
            else:
                item_dict['type'] = 'DEPOSIT' if it.credit_amount > Decimal('0.00') else 'WITHDRAWAL'
                bank_items.append(item_dict)

        new_run = BankReconciliationEngine.execute_reconciliation(
            engagement=engagement,
            as_of_date=existing_run.as_of_date,
            cashbook_items=cb_items,
            bank_items=bank_items,
            starting_cashbook_balance=existing_run.balance_per_books,
            actual_statement_balance=existing_run.balance_per_statement,
            date_tolerance_days=tolerance_days,
        )
        serializer = self.get_serializer(new_run)
        return Response({'message': f'BRS recalculated with ±{tolerance_days} day matching tolerance.', 'run': serializer.data})

class ReconciliationItemViewSet(TenantScopedModelViewSet):
    queryset = ReconciliationItem.objects.all()
    serializer_class = ReconciliationItemSerializer

    def get_queryset(self):
        qs = super().get_queryset()
        run_id = self.request.query_params.get('run_id')
        is_matched = self.request.query_params.get('is_matched')
        if run_id:
            qs = qs.filter(reconciliation_run_id=run_id)
        if is_matched is not None:
            qs = qs.filter(is_matched=is_matched.lower() in ['true', '1'])
        return qs
