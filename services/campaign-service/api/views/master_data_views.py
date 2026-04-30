from rest_framework import generics
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from ..models import MasterDataItem
from ..permissions import IsAdmin
from ..serializers import MasterDataItemSerializer


class MasterDataListView(generics.ListAPIView):
    serializer_class = MasterDataItemSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        item_type = self.request.query_params.get("type")
        if not item_type:
            raise ValidationError({"type": "This query parameter is required."})

        include_inactive = self.request.query_params.get("include_inactive", "false").lower() == "true"
        queryset = MasterDataItem.objects.filter(type=item_type)
        if not include_inactive:
            queryset = queryset.filter(is_active=True)
        return queryset.order_by("sort_order", "name")

    def list(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_queryset())
        serializer = self.get_serializer(queryset, many=True)
        return Response({"type": request.query_params.get("type"), "items": serializer.data})


class AdminMasterDataListCreateView(generics.ListCreateAPIView):
    queryset = MasterDataItem.objects.all().order_by("type", "sort_order", "name")
    serializer_class = MasterDataItemSerializer
    permission_classes = [IsAdmin]


class AdminMasterDataDetailView(generics.RetrieveUpdateDestroyAPIView):
    queryset = MasterDataItem.objects.all()
    serializer_class = MasterDataItemSerializer
    permission_classes = [IsAdmin]
