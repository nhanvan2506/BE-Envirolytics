import logging
import time
from datetime import timedelta, timezone as datetime_timezone

from django.conf import settings
from django.db import connection
from django.db.models import Count, Max, Min, Q
from django.utils import timezone
from rest_framework.response import Response
from rest_framework.views import APIView

from .authentication import MicroserviceJWTAuthentication, MonitoringServiceTokenAuthentication
from .models import AuditLog, Attachment, Feedback, FeedbackComment, FeedbackLike
from .permissions import IsAdmin

logger = logging.getLogger(__name__)

SERVICE_NAME = "feedback-service"
SERVICE_DOMAIN = "feedback"
CONTRACT_VERSION = "feedback-admin-monitoring.v1"
SERVICE_START_TIME = timezone.now()
TELEMETRY_WARNINGS = []
MODERATION_SLA_FIRST_MODERATION_SECONDS = 24 * 60 * 60
MODERATION_SLA_RESOLUTION_SECONDS = 72 * 60 * 60
INGESTION_ACTIVITY_WINDOW = timedelta(hours=24)
DATA_FRESHNESS_STALE_THRESHOLD_SECONDS = int(
    INGESTION_ACTIVITY_WINDOW.total_seconds()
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
        logger.exception("Database dependency health check failed.")
        return {
            "status": "unhealthy",
            "latency_ms": None,
            "error": "database_health_check_failed",
            "message": "Database dependency is unavailable.",
        }

    latency_ms = round((time.perf_counter() - started_at) * 1000, 2)
    return {
        "status": "healthy",
        "latency_ms": latency_ms,
    }



def _get_object_storage_dependency():
    bucket_name = getattr(settings, "MINIO_BUCKET_FEEDBACK", None)
    internal_endpoint = getattr(settings, "MINIO_ENDPOINT_INTERNAL", None)

    if not bucket_name or not internal_endpoint:
        return {
            "status": "unknown",
            "configured": False,
            "telemetry_source": "configuration_only",
        }

    started_at = time.perf_counter()
    try:
        from .utils import get_s3_client

        s3_client = get_s3_client()
        s3_client.head_bucket(Bucket=bucket_name)
    except Exception:
        logger.exception("Object storage dependency health check failed.")
        latency_ms = round((time.perf_counter() - started_at) * 1000, 2)
        return {
            "status": "unhealthy",
            "configured": True,
            "latency_ms": latency_ms,
            "error": "object_storage_health_check_failed",
            "message": "Object storage dependency is unavailable.",
            "telemetry_source": "head_bucket_probe",
        }

    latency_ms = round((time.perf_counter() - started_at) * 1000, 2)
    return {
        "status": "healthy",
        "configured": True,
        "latency_ms": latency_ms,
        "telemetry_source": "head_bucket_probe",
    }



def _count_by_field(model_class, field_name):
    return {
        row[field_name]: row["total"]
        for row in model_class.objects.values(field_name)
        .annotate(total=Count("id"))
        .order_by(field_name)
        if row[field_name] is not None
    }



def _get_latest_domain_update():
    timestamps = [
        Feedback.objects.aggregate(value=Max("updated_at"))["value"],
        FeedbackComment.objects.aggregate(value=Max("updated_at"))["value"],
        Attachment.objects.aggregate(value=Max("updated_at"))["value"],
        FeedbackLike.objects.aggregate(value=Max("created_at"))["value"],
        AuditLog.objects.aggregate(value=Max("created_at"))["value"],
    ]
    available_timestamps = [value for value in timestamps if value is not None]
    return max(available_timestamps) if available_timestamps else None



def _build_usage_counters():
    return {
        "feedback_items": Feedback.objects.count(),
        "active_feedback": Feedback.objects.filter(is_deleted=False).count(),
        "soft_deleted_feedback": Feedback.objects.filter(is_deleted=True).count(),
        "comments": FeedbackComment.objects.count(),
        "likes": FeedbackLike.objects.count(),
        "attachments": Attachment.objects.count(),
        "active_attachments": Attachment.objects.filter(is_deleted=False).count(),
        "soft_deleted_attachments": Attachment.objects.filter(is_deleted=True).count(),
        "audit_logs": AuditLog.objects.count(),
        "moderated_feedback": Feedback.objects.exclude(moderated_at__isnull=True).count(),
    }



def _build_domain_counts():
    active_feedback = Feedback.objects.filter(is_deleted=False)
    return {
        "feedback_by_status": _count_by_field(Feedback, "status"),
        "feedback_by_subject_type": _count_by_field(Feedback, "subject_type"),
        "feedback_by_author_role": _count_by_field(Feedback, "author_role"),
        "feedback_by_deletion_state": {
            "active": Feedback.objects.filter(is_deleted=False).count(),
            "soft_deleted": Feedback.objects.filter(is_deleted=True).count(),
        },
        "attachments_by_deletion_state": {
            "active": Attachment.objects.filter(is_deleted=False).count(),
            "soft_deleted": Attachment.objects.filter(is_deleted=True).count(),
        },
        "moderation_state": {
            "pending": active_feedback.filter(status="pending").count(),
            "approved": active_feedback.filter(status="approved").count(),
            "rejected": active_feedback.filter(status="rejected").count(),
            "canceled": active_feedback.filter(status="canceled").count(),
            "hidden": active_feedback.filter(status="hidden").count(),
            "soft_deleted": Feedback.objects.filter(is_deleted=True).count(),
            "moderated": active_feedback.exclude(moderated_at__isnull=True).count(),
            "escalated": None,
        },
    }



def _build_moderation_metrics(generated_at):
    active_feedback = Feedback.objects.filter(is_deleted=False)
    pending_queryset = active_feedback.filter(status="pending")
    oldest_pending_created_at = pending_queryset.aggregate(value=Min("created_at"))["value"]
    pending_over_24h = pending_queryset.filter(
        created_at__lt=generated_at - timedelta(hours=24)
    ).count()
    pending_over_72h = pending_queryset.filter(
        created_at__lt=generated_at - timedelta(hours=72)
    ).count()
    pending_with_attachments = (
        Attachment.objects.filter(
            feedback__status="pending",
            feedback__is_deleted=False,
            is_deleted=False,
        )
        .values("feedback_id")
        .distinct()
        .count()
    )
    oldest_pending_age_seconds = None
    if oldest_pending_created_at is not None:
        oldest_pending_age_seconds = max(
            int((generated_at - oldest_pending_created_at).total_seconds()),
            0,
        )

    resolution_durations_seconds = []
    resolved_within_24h = 0
    for created_at, moderated_at in active_feedback.exclude(
        moderated_at__isnull=True
    ).values_list("created_at", "moderated_at"):
        if created_at is None or moderated_at is None:
            continue
        resolution_seconds = max((moderated_at - created_at).total_seconds(), 0)
        resolution_durations_seconds.append(resolution_seconds)
        if resolution_seconds <= 24 * 60 * 60:
            resolved_within_24h += 1

    average_resolution_seconds = None
    if resolution_durations_seconds:
        average_resolution_seconds = round(
            sum(resolution_durations_seconds) / len(resolution_durations_seconds),
            2,
        )

    if not resolution_durations_seconds:
        sla_status = "unknown"
    elif pending_over_72h > 0:
        sla_status = "breached"
    elif (
        average_resolution_seconds is not None
        and average_resolution_seconds <= MODERATION_SLA_RESOLUTION_SECONDS
    ):
        sla_status = "healthy"
    else:
        sla_status = "at_risk"

    moderation_status = "healthy"
    escalation_gap = {
        "code": "moderation_escalation_state_unavailable",
        "message": "Escalation state telemetry is not configured in this service.",
    }

    return {
        "status": moderation_status,
        "visibility": {
            "pending": pending_queryset.count(),
            "approved": active_feedback.filter(status="approved").count(),
            "rejected": active_feedback.filter(status="rejected").count(),
            "canceled": active_feedback.filter(status="canceled").count(),
            "hidden": active_feedback.filter(status="hidden").count(),
            "soft_deleted": Feedback.objects.filter(is_deleted=True).count(),
            "moderated": active_feedback.exclude(moderated_at__isnull=True).count(),
            "escalated": None,
        },
        "backlog": {
            "pending_feedback": pending_queryset.count(),
            "pending_with_attachments": pending_with_attachments,
            "stale_pending_over_24h": pending_over_24h,
            "stale_pending_over_72h": pending_over_72h,
            "oldest_pending_created_at": _format_timestamp(oldest_pending_created_at),
            "oldest_pending_age_seconds": oldest_pending_age_seconds,
        },
        "sla": {
            "status": sla_status,
            "targets": {
                "time_to_first_moderation_seconds": MODERATION_SLA_FIRST_MODERATION_SECONDS,
                "time_to_resolution_seconds": MODERATION_SLA_RESOLUTION_SECONDS,
            },
            "indicators": {
                "resolved_feedback": len(resolution_durations_seconds),
                "resolved_within_24h": resolved_within_24h,
                "average_resolution_seconds": average_resolution_seconds,
                "pending_over_24h": pending_over_24h,
                "pending_over_72h": pending_over_72h,
            },
            "telemetry": {
                "configured": True,
                "source": "database_aggregations",
                "unavailable_metrics": [escalation_gap],
            },
        },
        "telemetry": {
            "source": "database_aggregations_with_escalation_placeholder",
            "unavailable_metrics": [escalation_gap],
        },
    }



def _build_data_quality():
    moderated_without_actor = Feedback.objects.exclude(moderated_at__isnull=True).filter(
        moderation_by__isnull=True
    ).count()
    closed_without_moderated_at = Feedback.objects.filter(
        status__in=["approved", "rejected", "canceled", "hidden"],
        moderated_at__isnull=True,
        is_deleted=False,
    ).count()
    pending_with_moderated_at = Feedback.objects.filter(
        status="pending",
        is_deleted=False,
    ).exclude(moderated_at__isnull=True).count()
    attachments_missing_hash = Attachment.objects.filter(
        Q(file_hash__isnull=True) | Q(file_hash="")
    ).count()
    soft_deleted_feedback_without_deleted_at = Feedback.objects.filter(
        is_deleted=True,
        deleted_at__isnull=True,
    ).count()
    soft_deleted_feedback_without_deleted_by = Feedback.objects.filter(
        is_deleted=True,
        deleted_by_id__isnull=True,
    ).count()
    soft_deleted_attachments_without_deleted_at = Attachment.objects.filter(
        is_deleted=True,
        deleted_at__isnull=True,
    ).count()
    soft_deleted_attachments_without_deleted_by = Attachment.objects.filter(
        is_deleted=True,
        deleted_by_id__isnull=True,
    ).count()

    blocking_indicator_total = (
        moderated_without_actor
        + closed_without_moderated_at
        + pending_with_moderated_at
        + attachments_missing_hash
        + soft_deleted_feedback_without_deleted_at
        + soft_deleted_feedback_without_deleted_by
        + soft_deleted_attachments_without_deleted_at
        + soft_deleted_attachments_without_deleted_by
    )
    data_quality_status = "healthy" if blocking_indicator_total == 0 else "degraded"

    return {
        "status": data_quality_status,
        "indicators": {
            "moderated_without_actor": moderated_without_actor,
            "closed_without_moderated_at": closed_without_moderated_at,
            "pending_with_moderated_at": pending_with_moderated_at,
            "attachments_missing_hash": attachments_missing_hash,
            "soft_deleted_feedback_without_deleted_at": soft_deleted_feedback_without_deleted_at,
            "soft_deleted_feedback_without_deleted_by": soft_deleted_feedback_without_deleted_by,
            "soft_deleted_attachments_without_deleted_at": soft_deleted_attachments_without_deleted_at,
            "soft_deleted_attachments_without_deleted_by": soft_deleted_attachments_without_deleted_by,
        },
        "telemetry": {
            "source": "database_aggregations",
            "unavailable_metrics": [
                {
                    "code": "cross_service_subject_validation_unavailable",
                    "message": "Cross-service subject validation telemetry is not configured in this service.",
                }
            ],
        },
    }



def _build_data_freshness(generated_at, last_updated_at):
    age_seconds = _age_seconds(generated_at, last_updated_at)
    is_stale = (
        age_seconds is not None
        and age_seconds > DATA_FRESHNESS_STALE_THRESHOLD_SECONDS
    )

    if last_updated_at is None:
        status = "unknown"
    elif is_stale:
        status = "degraded"
    else:
        status = "healthy"

    return {
        "status": status,
        "last_sync_at": _format_timestamp(last_updated_at),
        "age_seconds": age_seconds,
        "is_stale": is_stale if last_updated_at is not None else None,
        "stale_threshold_seconds": DATA_FRESHNESS_STALE_THRESHOLD_SECONDS,
        "source": "feedback_domain_tables_and_audit_logs",
    }



def _build_recent_feedback_activity(generated_at):
    window_started_at = generated_at - INGESTION_ACTIVITY_WINDOW
    return {
        "window_started_at": _format_timestamp(window_started_at),
        "window_ended_at": _format_timestamp(generated_at),
        "recent_feedback_count": Feedback.objects.filter(
            created_at__gte=window_started_at
        ).count(),
    }



def _build_ingestion_summary(usage_counters, recent_feedback_activity):
    total_records_ingested = None
    if isinstance(usage_counters, dict):
        total_records_ingested = usage_counters.get("feedback_items")

    recent_feedback_count = None
    window_started_at = None
    window_ended_at = None
    if isinstance(recent_feedback_activity, dict):
        recent_feedback_count = recent_feedback_activity.get("recent_feedback_count")
        window_started_at = recent_feedback_activity.get("window_started_at")
        window_ended_at = recent_feedback_activity.get("window_ended_at")

    status = "healthy" if isinstance(total_records_ingested, int) else "unknown"

    return {
        "status": status,
        "total_records_ingested": total_records_ingested,
        "recent_ingestion_count": recent_feedback_count,
        "recent_received_count": recent_feedback_count,
        "recent_failed_record_count": None,
        "recent_job_count": None,
        "activity_window_hours": int(
            INGESTION_ACTIVITY_WINDOW.total_seconds() // 3600
        )
        if isinstance(total_records_ingested, int)
        else None,
        "window_started_at": window_started_at,
        "window_ended_at": window_ended_at,
        "latest_job_at": None,
        "source": "feedback_domain_tables",
    }



def _build_quality_summary(data_quality):
    indicators = data_quality.get("indicators") if isinstance(data_quality, dict) else {}
    telemetry = data_quality.get("telemetry") if isinstance(data_quality, dict) else {}

    flagged_records_by_type = {
        "moderated_without_actor": (
            indicators.get("moderated_without_actor")
            if isinstance(indicators, dict)
            else None
        ),
        "closed_without_moderated_at": (
            indicators.get("closed_without_moderated_at")
            if isinstance(indicators, dict)
            else None
        ),
        "pending_with_moderated_at": (
            indicators.get("pending_with_moderated_at")
            if isinstance(indicators, dict)
            else None
        ),
        "attachments_missing_hash": (
            indicators.get("attachments_missing_hash")
            if isinstance(indicators, dict)
            else None
        ),
        "soft_deleted_feedback_without_deleted_at": (
            indicators.get("soft_deleted_feedback_without_deleted_at")
            if isinstance(indicators, dict)
            else None
        ),
        "soft_deleted_feedback_without_deleted_by": (
            indicators.get("soft_deleted_feedback_without_deleted_by")
            if isinstance(indicators, dict)
            else None
        ),
        "soft_deleted_attachments_without_deleted_at": (
            indicators.get("soft_deleted_attachments_without_deleted_at")
            if isinstance(indicators, dict)
            else None
        ),
        "soft_deleted_attachments_without_deleted_by": (
            indicators.get("soft_deleted_attachments_without_deleted_by")
            if isinstance(indicators, dict)
            else None
        ),
    }

    flagged_values = [
        value for value in flagged_records_by_type.values() if isinstance(value, int)
    ]
    flagged_count = None
    if len(flagged_values) == len(flagged_records_by_type):
        flagged_count = sum(flagged_values)

    return {
        "status": (
            data_quality.get("status", "unknown")
            if isinstance(data_quality, dict)
            else "unknown"
        ),
        "flagged_count": flagged_count,
        "total_flagged_records": flagged_count,
        "flagged_records_by_type": flagged_records_by_type,
        "source": (
            telemetry.get("source", "unavailable")
            if isinstance(telemetry, dict)
            else "unavailable"
        ),
    }



def _build_error_indicators():
    return {
        "status": "unknown",
        "recent_application_errors": None,
        "recent_dependency_errors": None,
        "telemetry": {
            "configured": False,
            "source": "placeholder",
            "unavailable_metrics": [
                {
                    "code": "application_error_indicator_unavailable",
                    "message": "Feedback application error indicators are not exposed by this monitoring summary yet.",
                }
            ],
        },
    }



def _build_placeholder_usage_counters():
    return {
        "feedback_items": None,
        "active_feedback": None,
        "soft_deleted_feedback": None,
        "comments": None,
        "likes": None,
        "attachments": None,
        "active_attachments": None,
        "soft_deleted_attachments": None,
        "audit_logs": None,
        "moderated_feedback": None,
    }



def _build_placeholder_domain_counts():
    return {
        "feedback_by_status": {},
        "feedback_by_subject_type": {},
        "feedback_by_author_role": {},
        "feedback_by_deletion_state": {
            "active": None,
            "soft_deleted": None,
        },
        "attachments_by_deletion_state": {
            "active": None,
            "soft_deleted": None,
        },
        "moderation_state": {
            "pending": None,
            "approved": None,
            "rejected": None,
            "canceled": None,
            "hidden": None,
            "soft_deleted": None,
            "moderated": None,
            "escalated": None,
        },
    }



def _build_placeholder_moderation_metrics():
    return {
        "status": "unknown",
        "visibility": {
            "pending": None,
            "approved": None,
            "rejected": None,
            "canceled": None,
            "hidden": None,
            "soft_deleted": None,
            "moderated": None,
            "escalated": None,
        },
        "backlog": {
            "pending_feedback": None,
            "pending_with_attachments": None,
            "stale_pending_over_24h": None,
            "stale_pending_over_72h": None,
            "oldest_pending_created_at": None,
            "oldest_pending_age_seconds": None,
        },
        "sla": {
            "status": "unknown",
            "targets": {
                "time_to_first_moderation_seconds": None,
                "time_to_resolution_seconds": None,
            },
            "indicators": {
                "resolved_feedback": None,
                "resolved_within_24h": None,
                "average_resolution_seconds": None,
                "pending_over_24h": None,
                "pending_over_72h": None,
            },
            "telemetry": {
                "configured": False,
                "source": "placeholder",
                "unavailable_metrics": [
                    {
                        "code": "moderation_metrics_unavailable",
                        "message": "Moderation metrics are unavailable until database aggregation succeeds.",
                    }
                ],
            },
        },
        "telemetry": {
            "source": "placeholder",
            "unavailable_metrics": [
                {
                    "code": "moderation_metrics_unavailable",
                    "message": "Moderation metrics are unavailable until database aggregation succeeds.",
                }
            ],
        },
    }



def _build_placeholder_data_quality():
    return {
        "status": "unknown",
        "indicators": {
            "moderated_without_actor": None,
            "closed_without_moderated_at": None,
            "pending_with_moderated_at": None,
            "attachments_missing_hash": None,
            "soft_deleted_feedback_without_deleted_at": None,
            "soft_deleted_feedback_without_deleted_by": None,
            "soft_deleted_attachments_without_deleted_at": None,
            "soft_deleted_attachments_without_deleted_by": None,
        },
        "telemetry": {
            "source": "placeholder",
            "unavailable_metrics": [
                {
                    "code": "data_quality_aggregation_unavailable",
                    "message": "Data quality indicators are unavailable until database aggregation succeeds.",
                }
            ],
        },
    }



def _build_monitoring_sections(generated_at):
    return {
        "usage_counters": _build_usage_counters(),
        "domain_counts": _build_domain_counts(),
        "moderation": _build_moderation_metrics(generated_at),
        "data_quality": _build_data_quality(),
        "error_indicators": _build_error_indicators(),
        "recent_feedback_activity": _build_recent_feedback_activity(generated_at),
        "last_updated_at": _get_latest_domain_update(),
    }



class MonitoringSummaryView(APIView):
    authentication_classes = [MonitoringServiceTokenAuthentication, MicroserviceJWTAuthentication]
    permission_classes = [IsAdmin]

    def get(self, request):
        generated_at = timezone.now()
        database_dependency = _get_database_dependency()
        object_storage_dependency = _get_object_storage_dependency()
        errors = []
        warnings = list(TELEMETRY_WARNINGS)
        usage_counters = _build_placeholder_usage_counters()
        domain_counts = _build_placeholder_domain_counts()
        moderation = _build_placeholder_moderation_metrics()
        data_quality = _build_placeholder_data_quality()
        error_indicators = _build_error_indicators()
        recent_feedback_activity = None
        last_updated_at = None
        summary_status = "healthy"

        if database_dependency["status"] != "healthy":
            summary_status = "unhealthy"
            errors.append(
                {
                    "code": "database_unavailable",
                    "message": "Database health check failed for the monitoring summary endpoint.",
                }
            )
        else:
            try:
                monitoring_sections = _build_monitoring_sections(generated_at)
                usage_counters = monitoring_sections["usage_counters"]
                domain_counts = monitoring_sections["domain_counts"]
                moderation = monitoring_sections["moderation"]
                data_quality = monitoring_sections["data_quality"]
                error_indicators = monitoring_sections["error_indicators"]
                recent_feedback_activity = monitoring_sections["recent_feedback_activity"]
                last_updated_at = monitoring_sections["last_updated_at"]
                if data_quality["status"] == "degraded":
                    summary_status = "degraded"
            except Exception:
                logger.exception("Monitoring summary aggregation failed.")
                summary_status = "degraded"
                errors.append(
                    {
                        "code": "summary_aggregation_failed",
                        "message": "Monitoring summary aggregation failed.",
                    }
                )

        data_freshness = _build_data_freshness(generated_at, last_updated_at)
        ingestion_summary = _build_ingestion_summary(
            usage_counters,
            recent_feedback_activity,
        )
        quality_summary = _build_quality_summary(data_quality)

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
                    "object_storage": object_storage_dependency,
                },
            },
            "uptime": {
                "uptime_seconds": uptime_seconds,
                "started_at": _format_timestamp(SERVICE_START_TIME),
                "source": "process_start_time_approximation",
            },
            "usage_counters": usage_counters,
            "domain_counts": domain_counts,
            "moderation": moderation,
            "data_freshness": data_freshness,
            "ingestion_summary": ingestion_summary,
            "data_quality": data_quality,
            "quality_summary": quality_summary,
            "error_indicators": error_indicators,
            "issues": {
                "errors": errors,
                "warnings": warnings,
            },
            "last_updated_at": _format_timestamp(last_updated_at),
            "generated_at": _format_timestamp(generated_at),
        }
        return Response(response_data)
