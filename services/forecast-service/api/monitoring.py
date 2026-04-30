from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone as datetime_timezone
from pathlib import Path

from django.db import connection
from django.db.models import Max
from django.utils import timezone
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import Prediction

logger = logging.getLogger(__name__)

SERVICE_NAME = "forecast-service"
SERVICE_DOMAIN = "forecast"
CONTRACT_VERSION = "forecast-admin-monitoring.v1"
SERVICE_START_TIME = timezone.now()
PREDICTION_STALE_THRESHOLD_SECONDS = 24 * 60 * 60
SUMMARY_STALE_AFTER = timedelta(minutes=5)
MODEL_DIRECTORIES = (
    Path(__file__).resolve().parents[1]
    / "incremental_learning"
    / "weather_incremental"
    / "models",
    Path(__file__).resolve().parents[1] / "deep_learning" / "models",
)
MODEL_PATTERNS = (
    "new_incremental_gcn_st_lstm_rolling_*.pt",
    "model_*.pt",
    "*.pt",
    "*.pth",
)


def _format_timestamp(value):
    if value is None:
        return None

    if timezone.is_naive(value):
        value = timezone.make_aware(value, datetime_timezone.utc)

    return value.astimezone(datetime_timezone.utc).isoformat().replace("+00:00", "Z")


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


def _get_database_dependency():
    started_at = time.perf_counter()

    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
    except Exception:
        logger.exception("Forecast monitoring database health check failed.")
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


def _iter_model_artifact_paths():
    candidates = []

    for model_directory in MODEL_DIRECTORIES:
        if not model_directory.exists():
            continue

        latest_alias = model_directory / "latest.pt"
        if latest_alias.exists():
            candidates.append(latest_alias)

        for pattern in MODEL_PATTERNS:
            candidates.extend(
                sorted(
                    model_directory.glob(pattern),
                    key=lambda path: path.stat().st_mtime,
                    reverse=True,
                )
            )

    deduplicated_candidates = []
    seen_paths = set()
    for candidate in candidates:
        candidate_key = str(candidate.resolve())
        if candidate_key in seen_paths:
            continue
        seen_paths.add(candidate_key)
        deduplicated_candidates.append(candidate)

    return deduplicated_candidates


def _build_model_inventory():
    artifact_paths = _iter_model_artifact_paths()
    latest_model_path = artifact_paths[0] if artifact_paths else None
    latest_model_modified_at = None

    if latest_model_path is not None:
        latest_model_modified_at = datetime.fromtimestamp(
            latest_model_path.stat().st_mtime,
            tz=datetime_timezone.utc,
        )

    available_models = len(artifact_paths)
    latest_model_available = 1 if latest_model_path is not None else 0

    return {
        "dependency_status": "healthy" if latest_model_available else "unhealthy",
        "available_models": available_models,
        "latest_model_available": latest_model_available,
        "latest_model_path": str(latest_model_path) if latest_model_path else None,
        "latest_model_filename": latest_model_path.name if latest_model_path else None,
        "latest_model_modified_at": _format_timestamp(latest_model_modified_at),
    }


def _build_usage_counters(model_inventory):
    prediction_records = Prediction.objects.count()
    supported_province_count = (
        Prediction.objects.order_by()
        .values_list("province", flat=True)
        .distinct()
        .count()
    )

    return {
        "prediction_records": prediction_records,
        "supported_province_count": supported_province_count,
        "latest_model_available": model_inventory["latest_model_available"],
        "available_models": model_inventory["available_models"],
    }


def _build_domain_counts(model_inventory):
    return {
        "model_inventory": {
            "available_models": model_inventory["available_models"],
            "supported_province_count": (
                Prediction.objects.order_by()
                .values_list("province", flat=True)
                .distinct()
                .count()
            ),
            "latest_model_filename": model_inventory["latest_model_filename"],
            "latest_model_modified_at": model_inventory["latest_model_modified_at"],
        },
        "prediction_inventory": {
            "stored_predictions": Prediction.objects.count(),
        },
    }


def _build_data_freshness(generated_at):
    latest_prediction_created_at = Prediction.objects.aggregate(value=Max("created_at"))["value"]
    age_seconds = _age_seconds(generated_at, latest_prediction_created_at)

    if latest_prediction_created_at is None:
        status = "unknown"
    elif age_seconds is not None and age_seconds > PREDICTION_STALE_THRESHOLD_SECONDS:
        status = "degraded"
    else:
        status = "healthy"

    return {
        "status": status,
        "last_sync_at": _format_timestamp(latest_prediction_created_at),
        "age_seconds": age_seconds,
        "is_stale": age_seconds is not None and age_seconds > PREDICTION_STALE_THRESHOLD_SECONDS,
        "stale_threshold_seconds": PREDICTION_STALE_THRESHOLD_SECONDS,
        "source": "prediction_records",
    }


def _build_ingestion_summary(generated_at):
    activity_window = timedelta(hours=24)
    latest_prediction_created_at = Prediction.objects.aggregate(value=Max("created_at"))["value"]
    recent_prediction_count = Prediction.objects.filter(
        created_at__gte=generated_at - activity_window
    ).count()

    if latest_prediction_created_at is None:
        status = "unknown"
    elif recent_prediction_count > 0:
        status = "healthy"
    else:
        status = "degraded"

    return {
        "status": status,
        "total_records_ingested": Prediction.objects.count(),
        "recent_ingestion_count": recent_prediction_count,
        "recent_received_count": recent_prediction_count,
        "recent_failed_record_count": 0,
        "recent_job_count": None,
        "activity_window_hours": 24,
        "window_started_at": _format_timestamp(generated_at - activity_window),
        "window_ended_at": _format_timestamp(generated_at),
        "latest_job_at": _format_timestamp(latest_prediction_created_at),
        "source": "prediction_records",
    }


def _build_quality_summary(model_inventory):
    dependency_status = (
        model_inventory.get("dependency_status")
        if isinstance(model_inventory, dict)
        else "unknown"
    )
    latest_model_available = (
        model_inventory.get("latest_model_available")
        if isinstance(model_inventory, dict)
        else None
    )
    available_models = (
        model_inventory.get("available_models") if isinstance(model_inventory, dict) else None
    )
    latest_model_filename = (
        model_inventory.get("latest_model_filename")
        if isinstance(model_inventory, dict)
        else None
    )
    latest_model_modified_at = (
        model_inventory.get("latest_model_modified_at")
        if isinstance(model_inventory, dict)
        else None
    )

    if dependency_status == "healthy":
        status = "healthy"
        flagged_count = 0
        message = None
    elif dependency_status == "unhealthy":
        status = "degraded"
        flagged_count = 1
        message = "No model artifact"
    else:
        status = "unknown"
        flagged_count = None
        message = None

    return {
        "status": status,
        "message": message,
        "flagged_count": flagged_count,
        "total_flagged_records": flagged_count,
        "flagged_records_by_type": (
            {"model_artifacts_unavailable": flagged_count}
            if flagged_count is not None
            else {}
        ),
        "quality_flags_by_value": {},
        "records_missing_quality_flag": None,
        "latest_model_available": latest_model_available,
        "available_models": available_models,
        "latest_model_filename": latest_model_filename,
        "latest_model_modified_at": latest_model_modified_at,
        "source": "model_artifacts",
    }


def _build_error_indicators():
    return {
        "status": "unknown",
        "recent_application_errors": None,
        "recent_dependency_errors": None,
        "telemetry": {
            "configured": False,
            "source": "telemetry_not_configured",
        },
    }


class MonitoringSummaryView(APIView):
    authentication_classes = []
    permission_classes = []

    def get(self, request):
        generated_at = timezone.now()
        database_dependency = _get_database_dependency()
        model_inventory = {
            "dependency_status": "unknown",
            "available_models": 0,
            "latest_model_available": 0,
            "latest_model_path": None,
            "latest_model_filename": None,
            "latest_model_modified_at": None,
        }
        usage_counters = {
            "prediction_records": None,
            "supported_province_count": None,
            "latest_model_available": None,
            "available_models": None,
        }
        domain_counts = {
            "model_inventory": {
                "available_models": None,
                "supported_province_count": None,
                "latest_model_filename": None,
                "latest_model_modified_at": None,
            },
            "prediction_inventory": {
                "stored_predictions": None,
            },
        }
        data_freshness = {
            "status": "unknown",
            "last_sync_at": None,
            "age_seconds": None,
            "is_stale": None,
            "stale_threshold_seconds": PREDICTION_STALE_THRESHOLD_SECONDS,
            "source": "prediction_records",
        }
        ingestion_summary = {
            "status": "unknown",
            "total_records_ingested": None,
            "recent_ingestion_count": None,
            "recent_received_count": None,
            "recent_failed_record_count": None,
            "recent_job_count": None,
            "activity_window_hours": 24,
            "window_started_at": None,
            "window_ended_at": _format_timestamp(generated_at),
            "latest_job_at": None,
            "source": "prediction_records",
        }
        quality_summary = _build_quality_summary(model_inventory)
        error_indicators = _build_error_indicators()
        errors = []
        warnings = []
        summary_status = "healthy"
        last_updated_at = None

        if database_dependency["status"] != "healthy":
            summary_status = "unhealthy"
            errors.append(
                {
                    "code": "database_unavailable",
                    "message": "Database health check failed for forecast monitoring summary.",
                }
            )
        else:
            try:
                model_inventory = _build_model_inventory()
                usage_counters = _build_usage_counters(model_inventory)
                domain_counts = _build_domain_counts(model_inventory)
                data_freshness = _build_data_freshness(generated_at)
                ingestion_summary = _build_ingestion_summary(generated_at)
                quality_summary = _build_quality_summary(model_inventory)
                last_updated_at = Prediction.objects.aggregate(value=Max("created_at"))["value"]

                if model_inventory["dependency_status"] != "healthy":
                    summary_status = "degraded"
                    warnings.append(
                        {
                            "code": "model_artifacts_unavailable",
                            "message": "No forecast model artifact is available for admin monitoring.",
                        }
                    )

                if data_freshness["status"] == "degraded":
                    summary_status = "degraded"
            except Exception:
                logger.exception("Forecast monitoring summary aggregation failed.")
                summary_status = "degraded"
                errors.append(
                    {
                        "code": "summary_aggregation_failed",
                        "message": "Aggregation failed while building forecast monitoring data.",
                    }
                )

        uptime_seconds = max(int((generated_at - SERVICE_START_TIME).total_seconds()), 0)
        response_data = {
            "contract_version": CONTRACT_VERSION,
            "service_name": SERVICE_NAME,
            "service_identity": {
                "service_name": SERVICE_NAME,
                "service_domain": SERVICE_DOMAIN,
                "service_version": None,
            },
            "status": summary_status,
            "health": {
                "status": summary_status,
                "dependencies": {
                    "database": database_dependency,
                    "model_artifacts": {
                        "status": model_inventory["dependency_status"],
                        "available_models": model_inventory["available_models"],
                        "latest_model_filename": model_inventory["latest_model_filename"],
                        "latest_model_modified_at": model_inventory["latest_model_modified_at"],
                    },
                },
            },
            "uptime": {
                "uptime_seconds": uptime_seconds,
                "started_at": _format_timestamp(SERVICE_START_TIME),
                "source": "process_start_time_approximation",
            },
            "usage_counters": usage_counters,
            "domain_counts": domain_counts,
            "data_freshness": data_freshness,
            "ingestion_summary": ingestion_summary,
            "quality_summary": quality_summary,
            "error_indicators": error_indicators,
            "issues": {
                "errors": errors,
                "warnings": warnings,
            },
            "last_updated_at": _format_timestamp(last_updated_at),
            "generated_at": _format_timestamp(generated_at),
            "stale_after": _format_timestamp(generated_at + SUMMARY_STALE_AFTER),
            "partial_data": bool(errors or warnings),
        }
        return Response(response_data)
