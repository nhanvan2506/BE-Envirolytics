from django.db import transaction
from django.db.models import Count
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework import generics, status
from rest_framework.exceptions import NotFound, PermissionDenied
from rest_framework.filters import OrderingFilter, SearchFilter
from rest_framework.pagination import PageNumberPagination
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from ..audit import build_changes, build_instance_snapshot, log_audit_event
from ..access import is_campaign_manager, visible_campaigns_for_user
from ..filter_validation import get_date_filter, get_choice_filter, get_master_data_code_list
from ..models import Activity, Campaign
from ..permissions import IsCampaignManagerOrAdmin, IsLocalGovernment
from ..serializers import ActivityListSerializer, ActivitySerializer


class ActivityPagination(PageNumberPagination):
    """
    Custom pagination for activities to support lazy loading
    """

    page_size = 10  # Default: 10 items per page
    page_size_query_param = "page_size"  # Allow client to override: ?page_size=20
    max_page_size = 100  # Prevent abuse: max 100 items per page
    page_query_param = "page"  # Use ?page=1


class CampaignActivityListView(generics.ListAPIView):
    """
    List activities for a specific campaign with comprehensive filtering and search support.

    Supports simultaneous filtering by:
    - Search: ?search=<query> (title OR description)
    - Location: ?region_id=<id>
    - Categories: ?categories=community,charity (comma-separated, any match)
    - Date Range: ?min_start_date=YYYY-MM-DD&max_end_date=YYYY-MM-DD
    - My Activities: ?my_activities=true (activities you participate in)
    - Sorting: ?ordering=-created_at (newest), -current_participants (hottest)
    - Pagination: ?page=1&page_size=20

    Examples:
    - GET /api/campaign/{campaign_id}/activity/?search=cleanup&region_id=1&ordering=-created_at
    - GET /api/campaign/{campaign_id}/activity/?my_activities=true&categories=community&ordering=-current_participants
    - GET /api/campaign/{campaign_id}/activity/?min_start_date=2024-01-01&max_end_date=2024-12-31&page=1&page_size=15
    """

    serializer_class = ActivityListSerializer
    permission_classes = [IsAuthenticated]
    pagination_class = ActivityPagination
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]

    # Search fields
    search_fields = ["title", "description"]

    # Ordering fields
    ordering_fields = [
        "created_at",
        "start_at",
        "end_at",
        "title",
        "participants_count",
    ]
    ordering = ["-created_at"]  # Default: newest first

    def get_queryset(self):
        campaign_id = self.kwargs.get("pk")

        visible_campaign_ids = visible_campaigns_for_user(self.request.user).values("id")
        queryset = Activity.objects.filter(
            campaign_id=campaign_id,
            campaign_id__in=visible_campaign_ids,
        ).annotate(participants_count=Count("participants", distinct=True))

        # 1) My activities
        my_activities = self.request.query_params.get("my_activities")
        if my_activities and my_activities.lower() == "true":
            user_id = getattr(self.request.user, "id", None)
            if user_id:
                queryset = queryset.filter(participants__user_id=user_id).distinct()
            else:
                return Activity.objects.none()

        # 2) status
        query_status = get_choice_filter(
            self.request.query_params,
            "status",
            set(Activity.Status.values),
            allow_all=True,
        )
        if query_status:
            queryset = queryset.filter(status=query_status)

        # 3) categories (accept both keys)
        category_param = "categories" if "categories" in self.request.query_params else "category"
        category_list = get_master_data_code_list(
            self.request.query_params,
            category_param,
            "activity_category",
        )
        if category_list:
            queryset = queryset.filter(category__in=category_list)

        # 4) date range
        min_start_date = get_date_filter(self.request.query_params, "min_start_date")
        if min_start_date:
            queryset = queryset.filter(start_at__gte=min_start_date)

        max_end_date = get_date_filter(self.request.query_params, "max_end_date")
        if max_end_date:
            queryset = queryset.filter(end_at__lte=max_end_date)

        # 5) ordering (map FE hottest)
        ordering = self.request.query_params.get("ordering")
        if ordering in ("-current_participants", "current_participants"):
            ordering = ordering.replace("current_participants", "participants_count")

        allowed = {"created_at", "start_at", "end_at", "title", "participants_count"}
        if ordering and ordering.lstrip("-") in allowed:
            queryset = queryset.order_by(ordering)
        else:
            queryset = queryset.order_by("-created_at")

        return queryset.prefetch_related("participants").distinct()


class ActivityCreateView(generics.CreateAPIView):
    """
    Create a new activity for a campaign.
    Only authenticated local government users can create activities.
    """

    queryset = Activity.objects.all()
    serializer_class = ActivitySerializer
    permission_classes = [IsLocalGovernment]

    def get_serializer_context(self):
        context = super().get_serializer_context()
        context["campaign_id"] = self.kwargs.get("pk")
        return context

    def perform_create(self, serializer):
        campaign = Campaign.objects.filter(id=self.kwargs.get("pk")).first()
        if campaign is None:
            raise NotFound("Campaign not found")
        if not is_campaign_manager(self.request.user, campaign):
            raise PermissionDenied("You do not have permission to create activities for this campaign.")
        activity = serializer.save()
        log_audit_event(
            request=self.request,
            action_code="campaign.activity.create",
            target_entity="Activity",
            target_id=activity.id,
            changes_json={
                "after": build_instance_snapshot(activity),
            },
        )


# class CampaignActivityRetrieveUpdateDestroyView(generics.RetrieveUpdateDestroyAPIView):
#     """
#     Retrieve, update, or delete an activity.
#     Only the activity creator (owner) can update/delete.
#     """
#     queryset = Activity.objects.all()
#     serializer_class = ActivitySerializer
#     permission_classes = [IsOwner]
#     lookup_url_kwarg = 'activity_pk'


# class CampaignActivityDetailView(generics.RetrieveAPIView):
#     """
#     Retrieve a single activity by ID (read-only).
#     Anyone can view activity details.
#     """
#     queryset = Activity.objects.all()
#     serializer_class = ActivitySerializer
#     permission_classes = [IsAuthenticated]
#     lookup_url_kwarg = 'activity_pk'


class CampaignActivityDetailView(generics.RetrieveAPIView):
    """
    Retrieve a single activity by ID (read-only).
    Anyone can view activity details.
    Scoped by campaign to prevent accessing activities from other campaigns.
    """

    serializer_class = ActivitySerializer
    permission_classes = [IsAuthenticated]
    lookup_url_kwarg = "activity_pk"

    def get_queryset(self):
        """
        Scope queryset to only activities from the requested campaign.
        Prevents unauthorized access to activities from other campaigns via UUID guessing.
        """
        campaign_id = self.kwargs.get("pk")
        visible_campaign_ids = visible_campaigns_for_user(self.request.user).values("id")
        return (
            Activity.objects.filter(
                campaign_id=campaign_id,
                campaign_id__in=visible_campaign_ids,
            )
            .select_related("campaign")
            .annotate(participants_count=Count("participants", distinct=True))
        )


class ActivityStatusTransitionView(APIView):
    permission_classes = [IsCampaignManagerOrAdmin]
    throttle_scope = "campaign_write"

    ALLOWED_TRANSITIONS = {
        Activity.Status.PLANNED: {Activity.Status.OPEN, Activity.Status.CANCELLED, Activity.Status.COMPLETED},
        Activity.Status.OPEN: {Activity.Status.CANCELLED, Activity.Status.COMPLETED},
    }

    def post(self, request, pk, activity_pk, target_status):
        with transaction.atomic():
            activity = Activity.objects.select_for_update().select_related("campaign").filter(id=activity_pk, campaign_id=pk).first()
            if activity is None:
                from rest_framework.exceptions import NotFound
                raise NotFound("Activity not found in this campaign")
            self.check_object_permissions(request, activity.campaign)
            if target_status not in self.ALLOWED_TRANSITIONS.get(activity.status, set()):
                from rest_framework.exceptions import ValidationError
                raise ValidationError({"status": "Unsupported activity status transition."})
            before_snapshot = build_instance_snapshot(activity)
            activity.status = target_status
            activity.save(update_fields=["status", "updated_at"])
            after_snapshot = build_instance_snapshot(activity)
        log_audit_event(
            request=request,
            action_code="campaign.activity.status.transition",
            target_entity="Activity",
            target_id=activity.id,
            changes_json=build_changes(before_snapshot, after_snapshot),
        )
        return Response(ActivitySerializer(activity, context={"request": request}).data, status=status.HTTP_200_OK)
