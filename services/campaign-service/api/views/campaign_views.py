from django.db.models import Count, Q
from django_filters.rest_framework import DjangoFilterBackend
from django.db import transaction
from rest_framework import generics, status
from rest_framework.filters import OrderingFilter, SearchFilter
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response
from rest_framework.views import APIView

from ..access import visible_campaigns_for_user
from ..audit import build_changes, build_instance_snapshot, log_audit_event
from ..filter_validation import get_date_filter, get_datetime_filter, get_int_filter
from ..models import AuditLog, Campaign
from ..permissions import IsAdmin, IsAuthenticated, IsCampaignManagerOrAdmin, IsLocalGovernment, is_admin_user
from ..serializers import AuditLogReadSerializer, CampaignListSerializer, CampaignSerializer


class CampaignPagination(PageNumberPagination):
    """
    Custom pagination for campaigns to support lazy loading
    """

    page_size = 10  # Default: 10 items per page
    page_size_query_param = "page_size"  # Allow client to override: ?page_size=20
    max_page_size = 100  # Prevent abuse: max 100 items per page
    page_query_param = "page"  # Use ?page=1


class AuditLogPagination(PageNumberPagination):
    page_size = 50
    page_size_query_param = "page_size"
    max_page_size = 100
    page_query_param = "page"


class CampaignListView(generics.ListAPIView):
    """
    List campaigns with comprehensive filtering and search support.

    Supports simultaneous filtering by:
    - Search: ?search=<query> (title OR description)
    - Location: ?region_id=<id>
    - Categories: ?categories=community,charity (comma-separated, any match)
    - Date Range: ?min_start_date=YYYY-MM-DD&max_end_date=YYYY-MM-DD
    - My Campaigns: ?my_campaigns=true (campaigns you participate in)
    - Sorting: ?ordering=-created_at (newest), -activities_count (most active)
    - Pagination: ?page=1&page_size=20

    Examples:
    - GET /api/campaign/?search=cleanup&region_id=1&ordering=-created_at
    - GET /api/campaign/?my_campaigns=true&categories=community&ordering=-activities_count
    - GET /api/campaign/?min_start_date=2024-01-01&max_end_date=2024-12-31&page=1&page_size=15
    """

    serializer_class = CampaignListSerializer
    permission_classes = [IsAuthenticated]
    pagination_class = CampaignPagination
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]

    # Search fields
    search_fields = ["title", "description"]

    # Ordering fields
    ordering_fields = ["created_at", "start_at", "end_at", "title", "activities_count"]
    ordering = ["-created_at"]  # Default: newest first

    def get_queryset(self):
        """
        Build optimized queryset with all filters applied
        """
        user = self.request.user
        queryset = visible_campaigns_for_user(user)

        # Annotate with activities count (avoids N+1 queries in serializer)
        queryset = queryset.annotate(
            activities_count=Count("activities", distinct=True)
        )

        # 1. Filter by "my campaigns" (campaigns user participates in)
        my_campaigns = self.request.query_params.get("my_campaigns", None)
        if my_campaigns and my_campaigns.lower() == "true":
            user_id = getattr(self.request.user, "id", None)
            if user_id:
                # Uses indexed fields on Participant for fast lookup
                # Filter: campaigns where user is a participant
                queryset = queryset.filter(
                    activities__participants__user_id=user_id
                ).distinct()
            else:
                # Unauthenticated users get empty result
                queryset = queryset.none()

        # 2. Search by title or description (partial match, case-insensitive)
        search_query = self.request.query_params.get("search", None)
        if search_query:
            queryset = queryset.filter(
                Q(title__icontains=search_query)
                | Q(description__icontains=search_query)
            )

        # 3. Filter by region_id (location filter)
        region_id = get_int_filter(self.request.query_params, "region_id")
        if region_id is not None:
            queryset = queryset.filter(region_id=region_id)

        # 4. Filter by categories (comma-separated, any match)
        # Example: ?categories=community,charity
        categories = self.request.query_params.get("categories", None)
        if categories:
            category_list = [
                category.strip() for category in categories.split(",") if category.strip()
            ]
            if category_list:
                category_query = Q()
                for category in category_list:
                    category_query |= Q(categories=category)
                queryset = queryset.filter(category_query)

        # 5. Filter by date range
        # min_start_date: campaigns starting on or after this date
        min_start_date = get_date_filter(self.request.query_params, "min_start_date")
        if min_start_date:
            queryset = queryset.filter(start_at__gte=min_start_date)

        # max_end_date: campaigns ending on or before this date
        max_end_date = get_date_filter(self.request.query_params, "max_end_date")
        if max_end_date:
            queryset = queryset.filter(end_at__lte=max_end_date)

        # 6. Ordering/Sorting
        ordering = self.request.query_params.get("ordering", None)
        allowed_ordering = {"created_at", "start_at", "end_at", "title", "activities_count"}
        if ordering and ordering.lstrip("-") in allowed_ordering:
            queryset = queryset.order_by(ordering)
        else:
            # Default: newest first
            queryset = queryset.order_by("-created_at")

        # Optimization: prefetch related activities to avoid N+1
        queryset = queryset.prefetch_related("activities").distinct()

        return queryset


class CampaignCreateView(generics.CreateAPIView):
    """
    Create a new campaign.
    Only authenticated local government users can create campaigns.
    """

    queryset = Campaign.objects.all()
    serializer_class = CampaignSerializer
    permission_classes = [IsLocalGovernment]

    def perform_create(self, serializer):
        campaign = serializer.save()
        log_audit_event(
            request=self.request,
            action_code="campaign.create",
            target_entity="Campaign",
            target_id=campaign.id,
            changes_json={
                "after": build_instance_snapshot(campaign),
            },
        )


class CampaignRetrieveUpdateDestroyView(generics.RetrieveUpdateDestroyAPIView):
    """
    Retrieve, update, or delete a campaign.
    Only the campaign creator (owner) can update/delete.
    """

    queryset = Campaign.objects.all()
    serializer_class = CampaignSerializer
    permission_classes = [IsCampaignManagerOrAdmin]

    def get_queryset(self):
        return visible_campaigns_for_user(self.request.user)

    def perform_update(self, serializer):
        campaign = self.get_object()
        before_snapshot = build_instance_snapshot(campaign)
        updated_campaign = serializer.save()
        after_snapshot = build_instance_snapshot(updated_campaign)
        log_audit_event(
            request=self.request,
            action_code="campaign.update",
            target_entity="Campaign",
            target_id=updated_campaign.id,
            changes_json=build_changes(before_snapshot, after_snapshot),
        )

    def perform_destroy(self, instance):
        before_snapshot = build_instance_snapshot(instance)
        target_id = instance.id
        instance.delete()
        log_audit_event(
            request=self.request,
            action_code="campaign.delete",
            target_entity="Campaign",
            target_id=target_id,
            changes_json={"before": before_snapshot},
        )


class CampaignDetailView(generics.RetrieveAPIView):
    """
    Retrieve a single campaign by ID (read-only).
    Anyone can view campaign details.
    """

    serializer_class = CampaignSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        return visible_campaigns_for_user(self.request.user)


class AuditLogListView(generics.ListAPIView):
    """Allow admins to query and filter campaign audit logs."""

    serializer_class = AuditLogReadSerializer
    permission_classes = [IsAdmin]
    pagination_class = AuditLogPagination

    def get_queryset(self):
        queryset = AuditLog.objects.all().order_by("-created_at")
        params = self.request.query_params

        actor_id = params.get("actor_id")
        if actor_id:
            queryset = queryset.filter(actor_id=actor_id)

        action_code = params.get("action_code")
        if action_code:
            queryset = queryset.filter(action_code=action_code)

        service_name = params.get("service_name")
        if service_name:
            queryset = queryset.filter(service_name=service_name)

        target_entity = params.get("target_entity")
        if target_entity:
            queryset = queryset.filter(target_entity=target_entity)

        target_id = params.get("target_id")
        if target_id:
            queryset = queryset.filter(target_id=target_id)

        created_from = get_datetime_filter(params, "created_from")
        if created_from:
            queryset = queryset.filter(created_at__gte=created_from)

        created_to = get_datetime_filter(params, "created_to")
        if created_to:
            queryset = queryset.filter(created_at__lte=created_to)

        return queryset


class CampaignStatusTransitionView(APIView):
    permission_classes = [IsCampaignManagerOrAdmin]
    throttle_scope = "campaign_write"

    ALLOWED_TRANSITIONS = {
        "draft": {"published"},
        "published": {"cancelled", "completed"},
    }

    def post(self, request, pk, target_status):
        with transaction.atomic():
            campaign = Campaign.objects.select_for_update().filter(id=pk).first()
            if campaign is None:
                from rest_framework.exceptions import NotFound
                raise NotFound("Campaign not found")
            self.check_object_permissions(request, campaign)
            if target_status not in self.ALLOWED_TRANSITIONS.get(campaign.status, set()):
                from rest_framework.exceptions import ValidationError
                raise ValidationError({"status": "Unsupported campaign status transition."})
            before_snapshot = build_instance_snapshot(campaign)
            campaign.status = target_status
            campaign.save(update_fields=["status", "updated_at"])
            after_snapshot = build_instance_snapshot(campaign)
        log_audit_event(
            request=request,
            action_code="campaign.status.transition",
            target_entity="Campaign",
            target_id=campaign.id,
            changes_json=build_changes(before_snapshot, after_snapshot),
        )
        return Response(CampaignSerializer(campaign, context={"request": request}).data, status=status.HTTP_200_OK)
