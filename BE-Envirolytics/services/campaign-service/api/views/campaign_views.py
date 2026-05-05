from django.db.models import Count, Q
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework import generics
from rest_framework.filters import OrderingFilter, SearchFilter
from rest_framework.pagination import PageNumberPagination
from rest_framework.permissions import AllowAny

from ..models import Campaign
from ..permissions import IsAuthenticated, IsLocalGovernment, IsOwner
from ..serializers import CampaignListSerializer, CampaignSerializer


class CampaignPagination(PageNumberPagination):
    """
    Custom pagination for campaigns to support lazy loading
    """

    page_size = 10  # Default: 10 items per page
    page_size_query_param = "page_size"  # Allow client to override: ?page_size=20
    max_page_size = 100  # Prevent abuse: max 100 items per page
    page_query_param = "page"  # Use ?page=1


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
        queryset = Campaign.objects.all()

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
        region_id = self.request.query_params.get("region_id", None)
        if region_id:
            try:
                queryset = queryset.filter(region_id=int(region_id))
            except (ValueError, TypeError):
                pass  # Silently ignore invalid region_id

        # 4. Filter by categories (comma-separated, any match)
        # Example: ?categories=community,charity
        categories = self.request.query_params.get("categories", None)
        if categories:
            category_list = [
                cat.strip() for cat in categories.split(",") if cat.strip()
            ]
            if category_list:
                # Use OR logic: matches if campaign has ANY of the selected categories
                category_query = Q()
                for category in category_list:
                    category_query |= Q(categories=category)
                queryset = queryset.filter(category_query)

        # 5. Filter by date range
        # min_start_date: campaigns starting on or after this date
        min_start_date = self.request.query_params.get("min_start_date", None)
        if min_start_date:
            queryset = queryset.filter(start_at__gte=min_start_date)

        # max_end_date: campaigns ending on or before this date
        max_end_date = self.request.query_params.get("max_end_date", None)
        if max_end_date:
            queryset = queryset.filter(end_at__lte=max_end_date)

        # 6. Ordering/Sorting
        ordering = self.request.query_params.get("ordering", None)
        if ordering:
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


class CampaignRetrieveUpdateDestroyView(generics.RetrieveUpdateDestroyAPIView):
    """
    Retrieve, update, or delete a campaign.
    Only the campaign creator (owner) can update/delete.
    """

    queryset = Campaign.objects.all()
    serializer_class = CampaignSerializer
    permission_classes = [IsOwner]


class CampaignDetailView(generics.RetrieveAPIView):
    """
    Retrieve a single campaign by ID (read-only).
    Anyone can view campaign details.
    """

    queryset = Campaign.objects.all()
    serializer_class = CampaignSerializer
    permission_classes = [IsAuthenticated]
