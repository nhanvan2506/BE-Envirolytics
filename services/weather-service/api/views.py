"""
DRF viewsets and ingestion API for the weather-service.

Provides:
- ModelViewSets for DataProvider, Weather, Air, Rainfall (CRUD + simple filtering)
- A generic ingestion endpoint (APIView) that accepts either:
  - a JSON payload (single record or list) in the request body, or
  - a `source_url` (string) in the body which will be fetched and ingested.
- Type-specific ingestion endpoints (IngestWeatherView, IngestAirView, IngestRainfallView)
  that auto-set the data type before ingesting.
- A MarkSyncView to update a provider's last_sync_at timestamp.

The ingestion endpoints accept both JWT auth and API-key auth (X-API-Key header).
"""

import logging
from typing import Any, Dict, Optional

from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import permissions, status, viewsets
from rest_framework.permissions import AllowAny
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from . import ingestion_service
from .authentication import APIKeyAuthentication, MicroserviceJWTAuthentication
from .models import Air, DataProvider, DataType, Rainfall, Weather
from .permissions import IsAPIKeyOrAuthenticated
from .serializers import (
    AirSerializer,
    DataProviderSerializer,
    RainfallSerializer,
    WeatherSerializer,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Health check
# ---------------------------------------------------------------------------


class HealthCheckView(APIView):
    """
    GET: Health check endpoint for the weather-service.
    """

    permission_classes = [AllowAny]

    def get(self, request):
        return Response({"status": "ok"}, status=status.HTTP_200_OK)


# ---------------------------------------------------------------------------
# CRUD ViewSets
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# Generic ingestion endpoint
# ---------------------------------------------------------------------------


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
       If "payload" is omitted, the entire request body is treated as the payload.

    2) URL fetch ingestion:
       POST body:
         {
           "source_url": "https://example.com/data.json",
           "provider": {...}  # optional
         }

    Response:
      200: {"created": n, "errors": [...], "total_received": m}
      400: {"detail": "error message"}
    """

    authentication_classes = [APIKeyAuthentication, MicroserviceJWTAuthentication]
    permission_classes = [IsAPIKeyOrAuthenticated]

    def _resolve_provider_info(
        self, request_data: Dict[str, Any]
    ) -> Optional[Dict[str, Any]]:
        """
        Normalize provider information from the request data.
        """
        if not isinstance(request_data, dict):
            return None
        if "provider" in request_data and request_data["provider"]:
            return request_data["provider"]
        if "provider_id" in request_data and request_data["provider_id"]:
            return {"id": request_data["provider_id"]}
        return None

    def post(self, request: Request, *args, **kwargs) -> Response:
        raw = request.data

        # Handle direct list payloads (e.g. [{...}, {...}])
        if isinstance(raw, list):
            try:
                result = ingestion_service.ingest_payload(raw, provider_info=None)
                return Response(result, status=status.HTTP_200_OK)
            except ingestion_service.IngestionError as ie:
                return Response({"detail": str(ie)}, status=status.HTTP_400_BAD_REQUEST)
            except Exception as exc:
                return Response(
                    {"detail": str(exc)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR
                )

        data = raw if isinstance(raw, dict) else {}
        provider_info = self._resolve_provider_info(data)

        source_url = data.get("source_url")
        payload = data.get("payload", None)

        try:
            if source_url:
                result = ingestion_service.ingest_from_url(
                    source_url, provider_info=provider_info
                )
                return Response(result, status=status.HTTP_200_OK)
            else:
                if payload is None:
                    payload = dict(data)
                    payload.pop("provider", None)
                    payload.pop("provider_id", None)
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
            return Response(
                {"detail": str(exc)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )


# ---------------------------------------------------------------------------
# Type-specific ingestion endpoints
# ---------------------------------------------------------------------------


class _TypedIngestBase(APIView):
    """
    Base class for type-specific ingestion endpoints.
    Subclasses set `data_type` to auto-inject the type field.
    """

    authentication_classes = [APIKeyAuthentication, MicroserviceJWTAuthentication]
    permission_classes = [IsAPIKeyOrAuthenticated]
    data_type: str = ""

    def _resolve_provider_info(
        self, request_data: Dict[str, Any]
    ) -> Optional[Dict[str, Any]]:
        if not isinstance(request_data, dict):
            return None
        if "provider" in request_data and request_data["provider"]:
            return request_data["provider"]
        if "provider_id" in request_data and request_data["provider_id"]:
            return {"id": request_data["provider_id"]}
        return None

    def post(self, request: Request, *args, **kwargs) -> Response:
        raw = request.data
        provider_info = self._resolve_provider_info(
            raw if isinstance(raw, dict) else {}
        )

        # Normalize to list of records
        if isinstance(raw, dict):
            payload_data = raw.get("payload") or raw.get("data")
            if payload_data is None:
                # Treat full body as single record (strip control keys)
                payload_data = dict(raw)
                payload_data.pop("provider", None)
                payload_data.pop("provider_id", None)
        elif isinstance(raw, list):
            payload_data = raw
        else:
            return Response(
                {"detail": "Expected JSON object or array."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Inject type into each record
        if isinstance(payload_data, list):
            for rec in payload_data:
                if isinstance(rec, dict):
                    rec.setdefault("type", self.data_type)
        elif isinstance(payload_data, dict):
            payload_data.setdefault("type", self.data_type)

        try:
            result = ingestion_service.ingest_payload(
                payload_data, provider_info=provider_info
            )
            return Response(result, status=status.HTTP_200_OK)
        except ingestion_service.IngestionError as ie:
            return Response({"detail": str(ie)}, status=status.HTTP_400_BAD_REQUEST)
        except Exception as exc:
            logger.exception("Typed ingest error: %s", exc)
            return Response(
                {"detail": str(exc)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )


class IngestWeatherView(_TypedIngestBase):
    """POST /api/weather/ingest/weather/ — auto-sets type=WEATHER."""

    data_type = DataType.WEATHER


class IngestAirView(_TypedIngestBase):
    """POST /api/weather/ingest/air/ — auto-sets type=AIR."""

    data_type = DataType.AIR


class IngestRainfallView(_TypedIngestBase):
    """POST /api/weather/ingest/rainfall/ — auto-sets type=RAINFALL."""

    data_type = DataType.RAINFALL


# ---------------------------------------------------------------------------
# Mark sync endpoint
# ---------------------------------------------------------------------------


class MarkSyncView(APIView):
    """
    PUT /api/weather/providers/<id>/mark_sync/

    Updates the provider's last_sync_at to now. Intended to be called by NiFi
    after a successful data push, or can be updated automatically during ingestion.
    """

    authentication_classes = [APIKeyAuthentication, MicroserviceJWTAuthentication]
    permission_classes = [IsAPIKeyOrAuthenticated]

    def put(self, request: Request, id: int, *args, **kwargs) -> Response:
        provider = get_object_or_404(DataProvider, pk=id)
        provider.last_sync_at = timezone.now()
        provider.save(update_fields=["last_sync_at"])
        return Response(
            {
                "id": provider.id,
                "name": provider.name,
                "last_sync_at": provider.last_sync_at.isoformat(),
            },
            status=status.HTTP_200_OK,
        )
