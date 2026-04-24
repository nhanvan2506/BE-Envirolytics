import time
from datetime import timezone as datetime_timezone

from django.db import connection
from django.db.models import Count, Max
from django.utils import timezone
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import GenerationStatus, RecommendationCard, RecommendationRequest
from .permissions import IsAdmin

SERVICE_NAME = "solutions-service"
SERVICE_DOMAIN = "solutions"
CONTRACT_VERSION = "solutions-admin-monitoring.v1"
SERVICE_START_TIME = timezone.now()
TELEMETRY_WARNINGS = [
    {
        "code": "llm_provider_telemetry_unavailable",
        "message": "External provider telemetry is not yet instrumented in the current solutions-service control plane.",
    }
]


def _format_timestamp(value):
    if value is None:
        return None

    if timezone.is_naive(value):
        value = timezone.make_aware(value, datetime_timezone.utc)

    return value.astimezone(datetime_timezone.utc).isoformat().replace("+00:00", "Z")


def _get_database_dependency():
    started_at = time.perf_counter()
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
    except Exception as exc:
        return {
            "status": "unhealthy",
            "latency_ms": None,
            "error": str(exc),
        }

    latency_ms = round((time.perf_counter() - started_at) * 1000, 2)
    return {
        "status": "healthy",
        "latency_ms": latency_ms,
    }


def _build_usage_counters():
    return {
        "recommendation_requests": RecommendationRequest.objects.count(),
        "completed_requests": RecommendationRequest.objects.filter(
            status=GenerationStatus.COMPLETED
        ).count(),
        "failed_requests": RecommendationRequest.objects.filter(
            status=GenerationStatus.FAILED
        ).count(),
        "stored_recommendation_cards": RecommendationCard.objects.count(),
    }


def _build_domain_counts():
    status_counts = {
        row["status"]: row["total"]
        for row in RecommendationRequest.objects.values("status")
        .annotate(total=Count("id"))
        .order_by("status")
    }
    return {
        "request_status": status_counts,
        "scenario_types": {
            row["scenario_type"]: row["total"]
            for row in RecommendationRequest.objects.values("scenario_type")
            .annotate(total=Count("id"))
            .order_by("scenario_type")
        },
        "catalog": {
            "active_cards": RecommendationCard.objects.count(),
            "tracked_regions": RecommendationRequest.objects.values("region_id").distinct().count(),
        },
    }


def _build_data_freshness(generated_at):
    latest_update = RecommendationRequest.objects.aggregate(value=Max("updated_at"))["value"]
    if latest_update is None:
        return {
            "status": "unknown",
            "last_sync_at": None,
            "age_seconds": None,
            "is_stale": None,
            "stale_threshold_seconds": 86400,
            "source": "recommendation_request.updated_at",
        }

    age_seconds = max(int((generated_at - latest_update).total_seconds()), 0)
    stale_threshold_seconds = 24 * 60 * 60
    return {
        "status": "degraded" if age_seconds > stale_threshold_seconds else "healthy",
        "last_sync_at": _format_timestamp(latest_update),
        "age_seconds": age_seconds,
        "is_stale": age_seconds > stale_threshold_seconds,
        "stale_threshold_seconds": stale_threshold_seconds,
        "source": "recommendation_request.updated_at",
    }


class MonitoringSummaryView(APIView):
    permission_classes = [IsAdmin]

    def get(self, request):
        generated_at = timezone.now()
        usage_counters = _build_usage_counters()
        failed_requests = usage_counters["failed_requests"]
        payload = {
            "service_name": SERVICE_NAME,
            "service_domain": SERVICE_DOMAIN,
            "contract_version": CONTRACT_VERSION,
            "generated_at": _format_timestamp(generated_at),
            "service_status": "degraded" if failed_requests else "healthy",
            "uptime_seconds": max(int((generated_at - SERVICE_START_TIME).total_seconds()), 0),
            "dependencies": {
                "database": _get_database_dependency(),
            },
            "usage_counters": usage_counters,
            "domain_counts": _build_domain_counts(),
            "data_freshness": _build_data_freshness(generated_at),
            "telemetry_warnings": TELEMETRY_WARNINGS,
        }
        return Response(payload)
