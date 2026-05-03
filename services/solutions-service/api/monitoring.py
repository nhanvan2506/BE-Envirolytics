import logging
import time
from datetime import timedelta, timezone as datetime_timezone

from django.db import connection
from django.db.models import Count, Max, Model
from django.utils import timezone
from rest_framework.response import Response
from rest_framework.views import APIView

from .authentication import MicroserviceJWTAuthentication, MonitoringServiceTokenAuthentication
from .models import GenerationStatus, RecommendationCard, RecommendationRequest
from .permissions import IsAdmin

logger = logging.getLogger(__name__)

SERVICE_NAME = "solutions-service"
SERVICE_DOMAIN = "solutions"
CONTRACT_VERSION = "solutions-admin-monitoring.v1"
SERVICE_START_TIME = timezone.now()
TELEMETRY_WARNINGS = []
DATA_FRESHNESS_STALE_THRESHOLD_SECONDS = 24 * 60 * 60
INGESTION_ACTIVITY_WINDOW = timedelta(hours=24)
SUMMARY_STALE_AFTER = timedelta(minutes=5)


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
    except Exception:
        logger.exception("Solutions monitoring database health check failed.")
        return {
            "status": "unhealthy",
            "latency_ms": None,
            "error": "Database health check failed.",
        }

    latency_ms = round((time.perf_counter() - started_at) * 1000, 2)
    return {
        "status": "healthy",
        "latency_ms": latency_ms,
    }


def _get_existing_table_names():
    return set(connection.introspection.table_names())



def _model_table_exists(existing_table_names, model: type[Model]):
    return model._meta.db_table in existing_table_names



def _count_queryset(existing_table_names, model: type[Model], queryset=None):
    if not _model_table_exists(existing_table_names, model):
        return 0
    if queryset is None:
        queryset = model.objects
    return queryset.count()



def _build_usage_counters(existing_table_names=None):
    if existing_table_names is None:
        existing_table_names = _get_existing_table_names()
    return {
        "recommendation_requests": _count_queryset(
            existing_table_names,
            RecommendationRequest,
        ),
        "completed_requests": _count_queryset(
            existing_table_names,
            RecommendationRequest,
            RecommendationRequest.objects.filter(status=GenerationStatus.COMPLETED),
        ),
        "failed_requests": _count_queryset(
            existing_table_names,
            RecommendationRequest,
            RecommendationRequest.objects.filter(status=GenerationStatus.FAILED),
        ),
        "stored_recommendation_cards": _count_queryset(
            existing_table_names,
            RecommendationCard,
        ),
    }



def _build_domain_counts(existing_table_names=None):
    if existing_table_names is None:
        existing_table_names = _get_existing_table_names()
    if _model_table_exists(existing_table_names, RecommendationRequest):
        status_counts = {
            row["status"]: row["total"]
            for row in RecommendationRequest.objects.values("status")
            .annotate(total=Count("id"))
            .order_by("status")
        }
        scenario_counts = {
            row["scenario_type"]: row["total"]
            for row in RecommendationRequest.objects.values("scenario_type")
            .annotate(total=Count("id"))
            .order_by("scenario_type")
        }
        tracked_regions = RecommendationRequest.objects.values("region_id").distinct().count()
    else:
        status_counts = {}
        scenario_counts = {}
        tracked_regions = 0

    return {
        "request_status": status_counts,
        "scenario_types": scenario_counts,
        "catalog": {
            "active_cards": _count_queryset(
                existing_table_names,
                RecommendationCard,
            ),
            "tracked_regions": tracked_regions,
        },
    }

def _normalize_timestamp(value):
    if value is None:
        return None

    if timezone.is_naive(value):
        return timezone.make_aware(value, datetime_timezone.utc)

    return value.astimezone(datetime_timezone.utc)



def _age_seconds(reference, value):
    normalized_reference = _normalize_timestamp(reference)
    normalized_value = _normalize_timestamp(value)
    if normalized_reference is None or normalized_value is None:
        return None
    return max(int((normalized_reference - normalized_value).total_seconds()), 0)



def _build_data_freshness(generated_at, existing_table_names=None):
    if existing_table_names is None:
        existing_table_names = _get_existing_table_names()
    latest_update = None
    if _model_table_exists(existing_table_names, RecommendationRequest):
        latest_update = RecommendationRequest.objects.aggregate(value=Max("updated_at"))["value"]
    age_seconds = _age_seconds(generated_at, latest_update)
    is_stale = (
        age_seconds is not None
        and age_seconds > DATA_FRESHNESS_STALE_THRESHOLD_SECONDS
    )

    if latest_update is None:
        status = "unknown"
    elif is_stale:
        status = "degraded"
    else:
        status = "healthy"

    return {
        "status": status,
        "last_sync_at": _format_timestamp(latest_update),
        "age_seconds": age_seconds,
        "is_stale": is_stale if latest_update is not None else None,
        "stale_threshold_seconds": DATA_FRESHNESS_STALE_THRESHOLD_SECONDS,
        "source": "recommendation_request.updated_at",
    }



def _build_ingestion_summary(usage_counters):
    recommendation_requests = (
        usage_counters.get("recommendation_requests")
        if isinstance(usage_counters, dict)
        else None
    )
    stored_recommendation_cards = (
        usage_counters.get("stored_recommendation_cards")
        if isinstance(usage_counters, dict)
        else None
    )
    completed_requests = (
        usage_counters.get("completed_requests") if isinstance(usage_counters, dict) else None
    )
    failed_requests = (
        usage_counters.get("failed_requests") if isinstance(usage_counters, dict) else None
    )

    if recommendation_requests is None and stored_recommendation_cards is None:
        status = "unknown"
        total_records_ingested = None
    else:
        status = "degraded" if failed_requests else "healthy"
        total_records_ingested = sum(
            value
            for value in [recommendation_requests, stored_recommendation_cards]
            if isinstance(value, int)
        )

    return {
        "status": status,
        "total_records_ingested": total_records_ingested,
        "recent_ingestion_count": completed_requests,
        "recent_received_count": recommendation_requests,
        "recent_failed_record_count": failed_requests,
        "recent_job_count": recommendation_requests,
        "activity_window_hours": int(
            INGESTION_ACTIVITY_WINDOW.total_seconds() // 3600
        ),
        "window_started_at": None,
        "window_ended_at": None,
        "latest_job_at": None,
        "request_volume": recommendation_requests,
        "card_volume": stored_recommendation_cards,
        "completed_requests": completed_requests,
        "source": "recommendation_requests_and_cards",
    }



def _build_quality_summary(usage_counters, domain_counts):
    recommendation_requests = (
        usage_counters.get("recommendation_requests")
        if isinstance(usage_counters, dict)
        else None
    )
    failed_requests = (
        usage_counters.get("failed_requests") if isinstance(usage_counters, dict) else None
    )
    quality_warnings = []

    if recommendation_requests is None:
        status = "unknown"
        flagged_count = None
    elif failed_requests:
        status = "degraded"
        flagged_count = failed_requests
    else:
        status = "healthy"
        flagged_count = 0

    return {
        "status": status,
        "flagged_count": flagged_count,
        "total_flagged_records": flagged_count,
        "flagged_records_by_type": (
            {"failed_requests": failed_requests}
            if failed_requests is not None
            else {}
        ),
        "quality_flags_by_value": (
            domain_counts.get("request_status", {}) if isinstance(domain_counts, dict) else {}
        ),
        "records_missing_quality_flag": None,
        "warnings": quality_warnings,
        "warning_count": len(quality_warnings),
        "telemetry": {
            "status": "healthy",
            "source": "recommendation_request.status",
            "provider_metrics_available": True,
            "warnings": quality_warnings,
        },
        "source": "recommendation_request.status",
    }



class MonitoringSummaryView(APIView):
    authentication_classes = [MonitoringServiceTokenAuthentication, MicroserviceJWTAuthentication]
    permission_classes = [IsAdmin]

    def get(self, request):
        generated_at = timezone.now()
        database_dependency = _get_database_dependency()
        usage_counters = {
            "recommendation_requests": None,
            "completed_requests": None,
            "failed_requests": None,
            "stored_recommendation_cards": None,
        }
        domain_counts = {
            "request_status": {},
            "scenario_types": {},
            "catalog": {
                "active_cards": None,
                "tracked_regions": None,
            },
        }
        data_freshness = {
            "status": "unknown",
            "last_sync_at": None,
            "age_seconds": None,
            "is_stale": None,
            "stale_threshold_seconds": DATA_FRESHNESS_STALE_THRESHOLD_SECONDS,
            "source": "recommendation_request.updated_at",
        }
        ingestion_summary = {
            "status": "unknown",
            "total_records_ingested": None,
            "recent_ingestion_count": None,
            "recent_received_count": None,
            "recent_failed_record_count": None,
            "recent_job_count": None,
            "activity_window_hours": int(
                INGESTION_ACTIVITY_WINDOW.total_seconds() // 3600
            ),
            "window_started_at": None,
            "window_ended_at": None,
            "latest_job_at": None,
            "request_volume": None,
            "card_volume": None,
            "completed_requests": None,
            "source": "recommendation_requests_and_cards",
        }
        quality_summary = {
            "status": "unknown",
            "flagged_count": None,
            "total_flagged_records": None,
            "flagged_records_by_type": {},
            "quality_flags_by_value": {},
            "records_missing_quality_flag": None,
            "source": "recommendation_request.status",
        }
        errors = []
        warnings = []
        summary_status = "healthy"

        if database_dependency["status"] != "healthy":
            summary_status = "unhealthy"
            errors.append(
                {
                    "code": "database_unavailable",
                    "message": "Database health check failed for solutions monitoring summary.",
                }
            )
        else:
            try:
                existing_table_names = _get_existing_table_names()
                usage_counters = _build_usage_counters(existing_table_names)
                domain_counts = _build_domain_counts(existing_table_names)
                data_freshness = _build_data_freshness(generated_at, existing_table_names)
                ingestion_summary = _build_ingestion_summary(usage_counters)
                quality_summary = _build_quality_summary(usage_counters, domain_counts)

                if ingestion_summary["status"] == "degraded" or data_freshness["status"] == "degraded":
                    summary_status = "degraded"
            except Exception:
                logger.exception("Solutions monitoring summary aggregation failed.")
                summary_status = "degraded"
                errors.append(
                    {
                        "code": "summary_aggregation_failed",
                        "message": "Aggregation failed while building solutions monitoring data.",
                    }
                )

        payload = {
            "service_name": SERVICE_NAME,
            "service_domain": SERVICE_DOMAIN,
            "service_identity": {
                "service_name": SERVICE_NAME,
                "service_domain": SERVICE_DOMAIN,
                "service_version": None,
            },
            "contract_version": CONTRACT_VERSION,
            "status": summary_status,
            "service_status": summary_status,
            "generated_at": _format_timestamp(generated_at),
            "stale_after": _format_timestamp(generated_at + SUMMARY_STALE_AFTER),
            "partial_data": bool(errors or warnings),
            "last_updated_at": data_freshness["last_sync_at"],
            "uptime_seconds": max(int((generated_at - SERVICE_START_TIME).total_seconds()), 0),
            "health": {
                "status": summary_status,
                "dependencies": {
                    "database": database_dependency,
                },
            },
            "dependencies": {
                "database": database_dependency,
            },
            "usage_counters": usage_counters,
            "domain_counts": domain_counts,
            "data_freshness": data_freshness,
            "ingestion_summary": ingestion_summary,
            "quality_summary": quality_summary,
            "issues": {
                "errors": errors,
                "warnings": warnings,
            },
            "telemetry_warnings": TELEMETRY_WARNINGS,
        }
        return Response(payload)
