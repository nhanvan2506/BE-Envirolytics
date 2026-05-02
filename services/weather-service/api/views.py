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
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework import generics, status, viewsets
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import AllowAny, SAFE_METHODS
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from . import ingestion_service
from .audit import build_changes, build_instance_snapshot, log_audit_event
from .authentication import APIKeyAuthentication, MicroserviceJWTAuthentication
from .models import Air, AuditLog, DataProvider, DataType, Rainfall, Weather
from .permissions import (
    CANONICAL_LOCAL_GOVERNMENT_ROLE,
    IsAdmin,
    IsAuthenticatedReadAdminOrServiceWrite,
    IsWeatherIngestionActor,
    normalize_role_name,
)
from .serializers import (
    AirSerializer,
    AuditLogReadSerializer,
    DataProviderSerializer,
    RainfallSerializer,
    WeatherSerializer,
)

logger = logging.getLogger(__name__)


SENSITIVE_QUERY_KEY_PARTS = (
    "api_key",
    "apikey",
    "token",
    "secret",
    "key",
    "credential",
    "password",
    "auth",
)


def _count_payload_items(payload: Any) -> int:
    """Return the number of records included in an ingestion payload."""
    if isinstance(payload, list):
        return len(payload)
    if payload in (None, {}):
        return 0
    return 1


def _sanitize_source_url(source_url: str) -> str:
    """Redact sensitive query values and remove fragments before audit logging."""
    parts = urlsplit(source_url)
    sanitized_query = urlencode(
        [
            (
                key,
                "[REDACTED]"
                if any(sensitive in key.casefold() for sensitive in SENSITIVE_QUERY_KEY_PARTS)
                else value,
            )
            for key, value in parse_qsl(parts.query, keep_blank_values=True)
        ],
        doseq=True,
    )
    return urlunsplit((parts.scheme, parts.netloc, parts.path, sanitized_query, ""))


def _coerce_int_set(value: Any) -> set[int]:
    if value is None:
        return set()
    if isinstance(value, (str, int)):
        value = [value]
    try:
        return {int(item) for item in value if item is not None}
    except (TypeError, ValueError):
        return set()


def _extract_ingest_records(payload: Any) -> list[Dict[str, Any]]:
    if isinstance(payload, list):
        return [record for record in payload if isinstance(record, dict)]
    if isinstance(payload, dict):
        for key in ("payload", "data", "results"):
            nested = payload.get(key)
            if isinstance(nested, list):
                return [record for record in nested if isinstance(record, dict)]
            if isinstance(nested, dict):
                return [nested]
        return [payload]
    return []


def _resolve_provider_id(provider_info: Optional[Dict[str, Any]]) -> int | None:
    if not isinstance(provider_info, dict):
        return None
    provider_id = provider_info.get("id")
    if provider_id is not None:
        try:
            return int(provider_id)
        except (TypeError, ValueError):
            return None
    provider_name = provider_info.get("name") or provider_info.get("display_name")
    if provider_name:
        provider = DataProvider.objects.filter(name=provider_name).only("id").first()
        if provider:
            return provider.id
    return None


def _enforce_local_government_scope(
    *,
    user: Any,
    payload: Any = None,
    provider_info: Optional[Dict[str, Any]] = None,
    provider_id: int | None = None,
) -> None:
    if normalize_role_name(getattr(user, "role", None)) != CANONICAL_LOCAL_GOVERNMENT_ROLE:
        return

    allowed_region_ids = _coerce_int_set(getattr(user, "allowed_region_ids", []))
    requested_region_ids = _coerce_int_set(
        record.get("region_id") for record in _extract_ingest_records(payload)
    )
    if requested_region_ids and not requested_region_ids.issubset(allowed_region_ids):
        raise PermissionDenied("Requested region is outside allowed scope.")

    allowed_provider_claim = getattr(user, "allowed_provider_ids", None)
    if allowed_provider_claim is not None:
        allowed_provider_ids = _coerce_int_set(allowed_provider_claim)
        requested_provider_id = provider_id or _resolve_provider_id(provider_info)
        if requested_provider_id is not None and requested_provider_id not in allowed_provider_ids:
            raise PermissionDenied("Requested provider is outside allowed scope.")
        if provider_info and requested_provider_id is None:
            raise PermissionDenied("Requested provider is outside allowed scope.")


def _build_ingest_changes(
    *,
    result: Dict[str, Any],
    provider_info: Optional[Dict[str, Any]] = None,
    payload: Any = None,
    source_url: str | None = None,
    data_type: str | None = None,
) -> Dict[str, Any]:
    """Build audit metadata for ingestion requests."""
    changes: Dict[str, Any] = {
        "result": result,
        "payload_size": _count_payload_items(payload),
    }
    if provider_info is not None:
        changes["provider"] = provider_info
    if source_url:
        changes["source_url"] = _sanitize_source_url(source_url)
    if data_type:
        changes["data_type"] = data_type
    return changes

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
    authentication_classes = [MicroserviceJWTAuthentication]
    permission_classes = [IsAuthenticatedReadAdminOrServiceWrite]
    throttle_scope = "weather_write"
    lookup_url_kwarg = "id"
    audit_action_prefix = "weather.provider"
    audit_target_entity = "DataProvider"

    def get_throttles(self):
        if self.request.method in SAFE_METHODS:
            return []
        return super().get_throttles()

    def perform_create(self, serializer):
        provider = serializer.save()
        log_audit_event(
            request=self.request,
            action_code=f"{self.audit_action_prefix}.create",
            target_entity=self.audit_target_entity,
            target_id=provider.id,
            changes_json={"after": build_instance_snapshot(provider)},
        )

    def perform_update(self, serializer):
        provider = self.get_object()
        before_snapshot = build_instance_snapshot(provider)
        updated_provider = serializer.save()
        after_snapshot = build_instance_snapshot(updated_provider)
        log_audit_event(
            request=self.request,
            action_code=f"{self.audit_action_prefix}.update",
            target_entity=self.audit_target_entity,
            target_id=updated_provider.id,
            changes_json=build_changes(before_snapshot, after_snapshot),
        )

    def perform_destroy(self, instance):
        before_snapshot = build_instance_snapshot(instance)
        target_id = instance.id
        instance.delete()
        log_audit_event(
            request=self.request,
            action_code=f"{self.audit_action_prefix}.delete",
            target_entity=self.audit_target_entity,
            target_id=target_id,
            changes_json={"before": before_snapshot},
        )


class BaseEnvironmentViewSet(viewsets.ModelViewSet):
    """
    Base viewset that provides common filtering utilities for environment data models.
    Subclasses should set `queryset` and `serializer_class`.
    """

    authentication_classes = [MicroserviceJWTAuthentication]
    permission_classes = [IsAuthenticatedReadAdminOrServiceWrite]
    throttle_scope = "weather_write"
    lookup_url_kwarg = "id"
    audit_action_prefix = "weather.environment"
    audit_target_entity = "EnvironmentData"

    def get_throttles(self):
        if self.request.method in SAFE_METHODS:
            return []
        return super().get_throttles()

    def get_audit_action_prefix(self) -> str:
        return self.audit_action_prefix

    def get_audit_target_entity(self) -> str:
        return self.audit_target_entity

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
            except ValueError:
                raise ValidationError({"region_id": "region_id must be an integer."})
            qs = qs.filter(region_id=rid)

        if observed_after:
            dt = parse_datetime(observed_after)
            if dt is None:
                raise ValidationError({"observed_after": "Invalid ISO datetime."})
            qs = qs.filter(observed_at__gte=dt)

        if observed_before:
            dt = parse_datetime(observed_before)
            if dt is None:
                raise ValidationError({"observed_before": "Invalid ISO datetime."})
            qs = qs.filter(observed_at__lte=dt)

        return qs

    def perform_create(self, serializer):
        instance = serializer.save()
        log_audit_event(
            request=self.request,
            action_code=f"{self.get_audit_action_prefix()}.create",
            target_entity=self.get_audit_target_entity(),
            target_id=instance.id,
            changes_json={"after": build_instance_snapshot(instance)},
        )

    def perform_update(self, serializer):
        instance = self.get_object()
        before_snapshot = build_instance_snapshot(instance)
        updated_instance = serializer.save()
        after_snapshot = build_instance_snapshot(updated_instance)
        log_audit_event(
            request=self.request,
            action_code=f"{self.get_audit_action_prefix()}.update",
            target_entity=self.get_audit_target_entity(),
            target_id=updated_instance.id,
            changes_json=build_changes(before_snapshot, after_snapshot),
        )

    def perform_destroy(self, instance):
        before_snapshot = build_instance_snapshot(instance)
        target_id = instance.id
        instance.delete()
        log_audit_event(
            request=self.request,
            action_code=f"{self.get_audit_action_prefix()}.delete",
            target_entity=self.get_audit_target_entity(),
            target_id=target_id,
            changes_json={"before": before_snapshot},
        )


class WeatherViewSet(BaseEnvironmentViewSet):
    queryset = Weather.objects.all().order_by("-observed_at")
    serializer_class = WeatherSerializer
    audit_action_prefix = "weather.weather"
    audit_target_entity = "Weather"


class AirViewSet(BaseEnvironmentViewSet):
    queryset = Air.objects.all().order_by("-observed_at")
    serializer_class = AirSerializer
    audit_action_prefix = "weather.air"
    audit_target_entity = "Air"


class RainfallViewSet(BaseEnvironmentViewSet):
    queryset = Rainfall.objects.all().order_by("-observed_at")
    serializer_class = RainfallSerializer
    audit_action_prefix = "weather.rainfall"
    audit_target_entity = "Rainfall"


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
    permission_classes = [IsWeatherIngestionActor]
    throttle_scope = "weather_ingest"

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
                _enforce_local_government_scope(user=request.user, payload=raw)
                result = ingestion_service.ingest_payload(raw, provider_info=None)
                log_audit_event(
                    request=request,
                    action_code="weather.ingest.generic",
                    target_entity="IngestionBatch",
                    changes_json=_build_ingest_changes(result=result, payload=raw),
                )
                return Response(result, status=status.HTTP_200_OK)
            except ingestion_service.IngestionError as ie:
                logger.info("Weather ingestion rejected: %s", ie)
                return Response({"detail": str(ie)}, status=status.HTTP_400_BAD_REQUEST)
            except PermissionDenied:
                raise
            except Exception:
                logger.exception("Weather ingestion failed")
                return Response(
                    {"detail": "Ingestion failed."},
                    status=status.HTTP_500_INTERNAL_SERVER_ERROR,
                )

        data = raw if isinstance(raw, dict) else {}
        provider_info = self._resolve_provider_info(data)
        provider_id = provider_info.get("id") if isinstance(provider_info, dict) else None

        source_url = data.get("source_url")
        payload = data.get("payload", None)

        try:
            _enforce_local_government_scope(
                user=request.user,
                payload=payload if payload is not None else data,
                provider_info=provider_info,
                provider_id=provider_id,
            )
            if source_url:
                result = ingestion_service.ingest_from_url(
                    source_url, provider_info=provider_info
                )
                log_audit_event(
                    request=request,
                    action_code="weather.ingest.url",
                    target_entity="IngestionBatch",
                    target_id=provider_id,
                    changes_json=_build_ingest_changes(
                        result=result,
                        provider_info=provider_info,
                        source_url=source_url,
                    ),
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
                log_audit_event(
                    request=request,
                    action_code="weather.ingest.generic",
                    target_entity="IngestionBatch",
                    target_id=provider_id,
                    changes_json=_build_ingest_changes(
                        result=result,
                        provider_info=provider_info,
                        payload=payload,
                    ),
                )
                return Response(result, status=status.HTTP_200_OK)
        except ingestion_service.IngestionError as ie:
            logger.info("Weather ingestion rejected: %s", ie)
            return Response({"detail": str(ie)}, status=status.HTTP_400_BAD_REQUEST)
        except PermissionDenied:
            raise
        except Exception:
            logger.exception("Weather ingestion failed")
            return Response(
                {"detail": "Ingestion failed."},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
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
    permission_classes = [IsWeatherIngestionActor]
    throttle_scope = "weather_ingest"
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
        provider_id = provider_info.get("id") if isinstance(provider_info, dict) else None

        # Normalize to list of records
        if isinstance(raw, dict):
            if "payload" in raw:
                payload_data = raw.get("payload")
            elif "data" in raw:
                payload_data = raw.get("data")
            else:
                payload_data = raw.get("results")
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
                    rec["type"] = self.data_type
        elif isinstance(payload_data, dict):
            payload_data["type"] = self.data_type

        try:
            _enforce_local_government_scope(
                user=request.user,
                payload=payload_data,
                provider_info=provider_info,
                provider_id=provider_id,
            )
            result = ingestion_service.ingest_payload(
                payload_data, provider_info=provider_info
            )
            log_audit_event(
                request=request,
                action_code=f"weather.ingest.{str(self.data_type).lower()}",
                target_entity="IngestionBatch",
                target_id=provider_id,
                changes_json=_build_ingest_changes(
                    result=result,
                    provider_info=provider_info,
                    payload=payload_data,
                    data_type=str(self.data_type),
                ),
            )
            return Response(result, status=status.HTTP_200_OK)
        except ingestion_service.IngestionError as ie:
            logger.info("Typed weather ingestion rejected: %s", ie)
            return Response({"detail": str(ie)}, status=status.HTTP_400_BAD_REQUEST)
        except PermissionDenied:
            raise
        except Exception:
            logger.exception("Typed weather ingestion failed")
            return Response(
                {"detail": "Ingestion failed."},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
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
    permission_classes = [IsWeatherIngestionActor]
    throttle_scope = "weather_ingest"

    def put(self, request: Request, id: int, *args, **kwargs) -> Response:
        _enforce_local_government_scope(user=request.user, provider_id=id)
        provider = get_object_or_404(DataProvider, pk=id)
        before_snapshot = build_instance_snapshot(provider)
        provider.last_sync_at = timezone.now()
        provider.save(update_fields=["last_sync_at"])
        after_snapshot = build_instance_snapshot(provider)
        log_audit_event(
            request=request,
            action_code="weather.provider.mark_sync",
            target_entity="DataProvider",
            target_id=provider.id,
            changes_json=build_changes(before_snapshot, after_snapshot),
        )
        return Response(
            {
                "id": provider.id,
                "name": provider.name,
                "last_sync_at": provider.last_sync_at.isoformat(),
            },
            status=status.HTTP_200_OK,
        )


class AuditLogListView(generics.ListAPIView):
    """Allow admins to query and filter weather audit logs."""

    serializer_class = AuditLogReadSerializer
    permission_classes = [IsAdmin]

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

        created_from = params.get("created_from")
        if created_from:
            parsed_created_from = parse_datetime(created_from)
            if parsed_created_from is None:
                raise ValidationError({"created_from": "Invalid ISO datetime."})
            queryset = queryset.filter(created_at__gte=parsed_created_from)

        created_to = params.get("created_to")
        if created_to:
            parsed_created_to = parse_datetime(created_to)
            if parsed_created_to is None:
                raise ValidationError({"created_to": "Invalid ISO datetime."})
            queryset = queryset.filter(created_at__lte=parsed_created_to)

        return queryset
