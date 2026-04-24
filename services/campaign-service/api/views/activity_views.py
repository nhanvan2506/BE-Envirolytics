from django.db.models import Count
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework import generics
from rest_framework.filters import OrderingFilter, SearchFilter
from rest_framework.pagination import PageNumberPagination
from rest_framework.permissions import IsAuthenticated

from ..audit import build_instance_snapshot, log_audit_event
from ..models import Activity
from ..permissions import IsLocalGovernment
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

        queryset = Activity.objects.filter(campaign_id=campaign_id).annotate(
            participants_count=Count("participants", distinct=True)
        )

        # 1) My activities
        my_activities = self.request.query_params.get("my_activities")
        if my_activities and my_activities.lower() == "true":
            user_id = getattr(self.request.user, "id", None)
            if user_id:
                queryset = queryset.filter(participants__user_id=user_id).distinct()
            else:
                return Activity.objects.none()

        # 2) status
        query_status = self.request.query_params.get("status", None)
        if query_status and query_status.lower() != "all":
            queryset = queryset.filter(status=query_status)

        # 3) categories (accept both keys)
        categories = self.request.query_params.get(
            "categories"
        ) or self.request.query_params.get("category")
        if categories:
            category_list = [c.strip() for c in categories.split(",") if c.strip()]
            if category_list:
                queryset = queryset.filter(category__in=category_list)

        # 4) date range
        min_start_date = self.request.query_params.get("min_start_date")
        if min_start_date:
            queryset = queryset.filter(start_at__gte=min_start_date)

        max_end_date = self.request.query_params.get("max_end_date")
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
        return (
            Activity.objects.filter(campaign_id=campaign_id)
            .select_related("campaign")
            .annotate(participants_count=Count("participants", distinct=True))
        )
