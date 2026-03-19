"""
DRF viewsets and ingestion API for the weather-service.

Provides:
- ModelViewSets for DataProvider, Weather, Air, Rainfall (CRUD + simple filtering)
- An ingestion endpoint (APIView) that accepts either:
  - a JSON payload (single record or list) in the request body, or
  - a `source_url` (string) in the body which will be fetched and ingested.

The ingestion endpoint delegates to services.weather-service.api.ingestion_service functions:
- ingest_payload(payload, provider_info=None)
- ingest_from_url(url, provider_info=None)
"""

from typing import Any, Dict, Optional

from django.shortcuts import get_object_or_404
from rest_framework import permissions, status, viewsets
from rest_framework.permissions import AllowAny
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from . import ingestion_service
from .models import Air, DataProvider, Rainfall, Weather
from .serializers import (
    AirSerializer,
    DataProviderSerializer,
    RainfallSerializer,
    WeatherSerializer,
)


class HealthCheckView(APIView):
    """
    GET: Health check endpoint for the weather-service.
    This endpoint is intentionally permissive (AllowAny) so monitoring and load-balancers
    can probe service health without authentication.
    """

    permission_classes = [AllowAny]

    def get(self, request):
        return Response({"status": "ok"}, status=status.HTTP_200_OK)


class DataProviderViewSet(viewsets.ModelViewSet):
    """
    ViewSet for DataProvider CRUD.
    """

    queryset = DataProvider.objects.all().order_by("id")
    serializer_class = DataProviderSerializer
    permission_classes = [permissions.IsAuthenticatedOrReadOnly]


class BaseEnvironmentViewSet(viewsets.ModelViewSet):
    """
    Base viewset that provides common filtering utilities for environment data models.
    Subclasses should set `queryset` and `serializer_class`.
    """

    permission_classes = [permissions.IsAuthenticatedOrReadOnly]

    def get_queryset(self):
        """
        Adds simple filtering by:
        - region_id (int)
        - observed_after (ISO datetime) -> observed_at >= observed_after
        - observed_before (ISO datetime) -> observed_at <= observed_before

        If no filters, returns the default queryset.
        """
        qs = super().get_queryset()
        params = self.request.query_params

        region_id = params.get("region_id")
        observed_after = params.get("observed_after")
        observed_before = params.get("observed_before")

        if region_id is not None:
            try:
                rid = int(region_id)
                qs = qs.filter(region_id=rid)
            except ValueError:
                # ignore invalid region id filter
                pass

        if observed_after:
            try:
                from django.utils.dateparse import parse_datetime

                dt = parse_datetime(observed_after)
                if dt is not None:
                    qs = qs.filter(observed_at__gte=dt)
            except Exception:
                pass

        if observed_before:
            try:
                from django.utils.dateparse import parse_datetime

                dt = parse_datetime(observed_before)
                if dt is not None:
                    qs = qs.filter(observed_at__lte=dt)
            except Exception:
                pass

        return qs


class WeatherViewSet(BaseEnvironmentViewSet):
    queryset = Weather.objects.all().order_by("-observed_at")
    serializer_class = WeatherSerializer


class AirViewSet(BaseEnvironmentViewSet):
    queryset = Air.objects.all().order_by("-observed_at")
    serializer_class = AirSerializer


class RainfallViewSet(BaseEnvironmentViewSet):
    queryset = Rainfall.objects.all().order_by("-observed_at")
    serializer_class = RainfallSerializer


class IngestAPIView(APIView):
    """
    Ingestion endpoint.

    Accepts POST requests with JSON body. Two primary modes:

    1) Inline payload ingestion:
       POST body:
         {
           "payload": {...}  # a single record OR a list of records
           "provider": {"id": 1}   # optional provider object or provider_id
         }
       If "payload" is omitted, the entire request body is treated as the payload
       (useful for single-record POSTs).

    2) URL fetch ingestion:
       POST body:
         {
           "source_url": "https://example.com/data.json",
           "provider": {...}  # optional
         }
       The endpoint will fetch the URL and forward the JSON to the ingestion service.

    Response:
      200: {"created": n, "errors": [...], "total_received": m}
      400: {"detail": "error message"}
    """

    permission_classes = [AllowAny]

    def _resolve_provider_info(
        self, request_data: Dict[str, Any]
    ) -> Optional[Dict[str, Any]]:
        """
        Normalize provider information from the request data. Supports:
        - "provider" : dict
        - "provider_id" : int
        Returns a dict or None.
        """
        if not isinstance(request_data, dict):
            return None
        if "provider" in request_data and request_data["provider"]:
            return request_data["provider"]
        if "provider_id" in request_data and request_data["provider_id"]:
            return {"id": request_data["provider_id"]}
        return None

    def post(self, request: Request, *args, **kwargs) -> Response:
        data = request.data if isinstance(request.data, dict) else {}
        provider_info = self._resolve_provider_info(data)

        source_url = data.get("source_url")
        # If explicit payload provided as "payload" key, use it. Otherwise treat full body as payload.
        payload = data.get("payload", None)

        try:
            if source_url:
                # fetch and ingest from URL
                result = ingestion_service.ingest_from_url(
                    source_url, provider_info=provider_info
                )
                return Response(result, status=status.HTTP_200_OK)
            else:
                # If no explicit payload key, fall back to using the entire body as payload
                if payload is None:
                    # make a shallow copy excluding provider/provider_id to avoid passing provider metadata into payload
                    payload = dict(data)
                    payload.pop("provider", None)
                    payload.pop("provider_id", None)
                    # If the body only contained provider or other control keys, it may be empty -> error
                    if not payload:
                        return Response(
                            {"detail": "No payload provided."},
                            status=status.HTTP_400_BAD_REQUEST,
                        )

                result = ingestion_service.ingest_payload(
                    payload, provider_info=provider_info
                )
                return Response(result, status=status.HTTP_200_OK)
        except ingestion_service.IngestionError as ie:
            return Response({"detail": str(ie)}, status=status.HTTP_400_BAD_REQUEST)
        except Exception as exc:
            # Unexpected errors -> return 500 with message
            return Response(
                {"detail": str(exc)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )
