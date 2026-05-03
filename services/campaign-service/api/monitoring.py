import time
from datetime import timedelta

from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.db import connection
from django.db.models import Count, F, Max, Q
from django.core.cache import cache
from django.utils import timezone
from rest_framework.response import Response
from rest_framework.views import APIView

from .capacity import COUNTED_PARTICIPANT_STATUSES, counted_participants_filter
from .models import Activity, Attachment, AuditLog, Campaign, Participant
from .monitoring_helpers import age_seconds as _age_seconds
from .monitoring_helpers import format_timestamp as _format_timestamp
from .monitoring_helpers import normalize_timestamp as _normalize_timestamp
from .authentication import MicroserviceJWTAuthentication, MonitoringServiceTokenAuthentication
from .permissions import IsAdmin

SERVICE_NAME = "campaign-service"
SERVICE_DOMAIN = "campaign"
SERVICE_START_TIME = timezone.now()
TELEMETRY_WARNINGS = []
PIPELINE_JOB_PLACEHOLDERS = {
    "queued": None,
    "running": None,
    "failed": None,
    "succeeded": None,
}
PIPELINE_ACTIVITY_WINDOW = timedelta(hours=24)
DATA_FRESHNESS_STALE_THRESHOLD_SECONDS = int(
    PIPELINE_ACTIVITY_WINDOW.total_seconds()
)
ACTIVE_CAMPAIGN_STATUSES = ["published", "in_progress"]
ACTIVE_ACTIVITY_STATUSES = ["open", "in_progress"]
MONITORING_SUMMARY_CACHE_KEY = "campaign-service:monitoring-summary"
MONITORING_SUMMARY_CACHE_TTL_SECONDS = 15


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
            "error": "Database health check failed.",
        }

    latency_ms = round((time.perf_counter() - started_at) * 1000, 2)
    return {
        "status": "healthy",
        "latency_ms": latency_ms,
    }



def _get_object_storage_dependency():
    bucket_name = getattr(settings, "MINIO_BUCKET_CAMPAIGN", None)
    internal_endpoint = getattr(settings, "MINIO_ENDPOINT_INTERNAL", None)

    if not bucket_name or not internal_endpoint:
        return {
            "status": "unknown",
            "configured": False,
            "bucket_name": bucket_name,
            "telemetry_source": "configuration_only",
        }

    started_at = time.perf_counter()
    try:
        from .utils import get_s3_client

        s3_client = get_s3_client()
        s3_client.head_bucket(Bucket=bucket_name)
    except Exception as exc:
        latency_ms = round((time.perf_counter() - started_at) * 1000, 2)
        return {
            "status": "unhealthy",
            "configured": True,
            "bucket_name": bucket_name,
            "latency_ms": latency_ms,
            "error": "Database health check failed.",
            "telemetry_source": "head_bucket_probe",
        }

    latency_ms = round((time.perf_counter() - started_at) * 1000, 2)
    return {
        "status": "healthy",
        "configured": True,
        "bucket_name": bucket_name,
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



def _count_by_owner_type():
    return {
        row["owner_type__model"]: row["total"]
        for row in Attachment.objects.values("owner_type__model")
        .annotate(total=Count("id"))
        .order_by("owner_type__model")
        if row["owner_type__model"] is not None
    }



def _get_latest_domain_update():
    timestamps = [
        Campaign.objects.aggregate(value=Max("updated_at"))["value"],
        Activity.objects.aggregate(value=Max("updated_at"))["value"],
        Participant.objects.aggregate(value=Max("joined_at"))["value"],
        Participant.objects.aggregate(value=Max("left_at"))["value"],
        Attachment.objects.aggregate(value=Max("updated_at"))["value"],
        AuditLog.objects.aggregate(value=Max("created_at"))["value"],
    ]
    available_timestamps = [value for value in timestamps if value is not None]
    return max(available_timestamps) if available_timestamps else None



def _build_usage_counters():
    return {
        "campaigns": Campaign.objects.count(),
        "activities": Activity.objects.count(),
        "participants": Participant.objects.count(),
        "attachments": Attachment.objects.count(),
        "audit_logs": AuditLog.objects.count(),
        "active_campaigns": Campaign.objects.filter(
            status__in=ACTIVE_CAMPAIGN_STATUSES
        ).count(),
        "open_activities": Activity.objects.filter(status="open").count(),
        "approved_participants": Participant.objects.filter(status__in=COUNTED_PARTICIPANT_STATUSES).count(),
        "soft_deleted_attachments": Attachment.objects.filter(is_deleted=True).count(),
    }



def _build_domain_counts():
    today = timezone.localdate()

    return {
        "campaigns_by_status": _count_by_field(Campaign, "status"),
        "campaigns_by_category": _count_by_field(Campaign, "categories"),
        "activities_by_status": _count_by_field(Activity, "status"),
        "participants_by_status": _count_by_field(Participant, "status"),
        "campaign_schedule_state": {
            "upcoming": Campaign.objects.filter(start_at__gt=today).count(),
            "active": Campaign.objects.filter(start_at__lte=today, end_at__gte=today).count(),
            "ended": Campaign.objects.filter(end_at__lt=today).count(),
        },
        "activity_schedule_state": {
            "upcoming": Activity.objects.filter(start_at__gt=today).count(),
            "active": Activity.objects.filter(start_at__lte=today, end_at__gte=today).count(),
            "ended": Activity.objects.filter(end_at__lt=today).count(),
        },
        "participant_membership_state": {
            "active": Participant.objects.filter(left_at__isnull=True).count(),
            "left": Participant.objects.filter(left_at__isnull=False).count(),
        },
        "attachments_by_owner_type": _count_by_owner_type(),
    }



def _build_recent_pipeline_action_counts(audit_logs):
    action_counts = {}
    failure_action_total = 0

    for audit_log in audit_logs:
        action_code = audit_log.action_code or "unknown"
        action_counts[action_code] = action_counts.get(action_code, 0) + 1

        normalized_action_code = action_code.lower()
        if "fail" in normalized_action_code or "error" in normalized_action_code:
            failure_action_total += 1

    return action_counts, failure_action_total



def _build_pipeline_visibility():
    generated_at = timezone.now()
    window_started_at = generated_at - PIPELINE_ACTIVITY_WINDOW
    recent_audit_logs = list(
        AuditLog.objects.filter(created_at__gte=window_started_at)
        .only("action_code", "created_at")
        .order_by("-created_at")
    )
    recent_action_counts, failure_action_total = _build_recent_pipeline_action_counts(
        recent_audit_logs
    )

    pending_participant_approvals = Participant.objects.filter(status="pending").count()
    active_campaign_total = Campaign.objects.filter(
        status__in=ACTIVE_CAMPAIGN_STATUSES
    ).count()
    active_activity_total = Activity.objects.filter(
        status__in=ACTIVE_ACTIVITY_STATUSES
    ).count()
    running_workload_total = active_campaign_total + active_activity_total
    successful_action_total = max(len(recent_audit_logs) - failure_action_total, 0)
    latest_activity_at = recent_audit_logs[0].created_at if recent_audit_logs else None

    pipeline_status = (
        "active"
        if recent_audit_logs or pending_participant_approvals or running_workload_total
        else "idle"
    )

    return {
        "status": pipeline_status,
        "jobs": {
            "queued": pending_participant_approvals,
            "running": running_workload_total,
            "failed": failure_action_total,
            "succeeded": successful_action_total,
        },
        "telemetry": {
            "configured": True,
            "source": "audit_logs_and_domain_tables",
            "activity_window_hours": int(
                PIPELINE_ACTIVITY_WINDOW.total_seconds() // 3600
            ),
            "job_semantics": {
                "queued": "Pending participant approvals awaiting operational handling.",
                "running": "Currently active campaigns and activities.",
                "failed": "Recent audit events with failure-like action codes.",
                "succeeded": "Recent audit events captured as completed operational actions.",
            },
        },
        "operational_activity": {
            "window_started_at": _format_timestamp(window_started_at),
            "window_ended_at": _format_timestamp(generated_at),
            "recent_events": len(recent_audit_logs),
            "recent_events_by_action": recent_action_counts,
            "active_campaigns": active_campaign_total,
            "active_activities": active_activity_total,
            "pending_participant_approvals": pending_participant_approvals,
        },
        "last_job_at": _format_timestamp(latest_activity_at),
    }



def _build_placeholder_pipeline_visibility():
    return {
        "status": "unknown",
        "jobs": dict(PIPELINE_JOB_PLACEHOLDERS),
        "telemetry": {
            "configured": False,
            "source": "placeholder",
        },
        "last_job_at": None,
    }



def _build_orphan_attachment_indicators():
    campaign_owner_type = ContentType.objects.get_for_model(Campaign)
    activity_owner_type = ContentType.objects.get_for_model(Activity)

    campaign_orphans = Attachment.objects.filter(owner_type=campaign_owner_type).exclude(
        owner_id__in=Campaign.objects.values_list("id", flat=True)
    )
    activity_orphans = Attachment.objects.filter(owner_type=activity_owner_type).exclude(
        owner_id__in=Activity.objects.values_list("id", flat=True)
    )
    unknown_owner_type_count = Attachment.objects.exclude(
        owner_type_id__in=[campaign_owner_type.id, activity_owner_type.id]
    ).count()

    return {
        "campaign_owner_missing": campaign_orphans.count(),
        "activity_owner_missing": activity_orphans.count(),
        "unknown_owner_type": unknown_owner_type_count,
        "total": campaign_orphans.count()
        + activity_orphans.count()
        + unknown_owner_type_count,
    }



def _build_data_quality():
    orphan_attachments = _build_orphan_attachment_indicators()
    invalid_campaign_date_ranges = Campaign.objects.filter(start_at__gt=F("end_at")).count()
    invalid_activity_date_ranges = Activity.objects.filter(start_at__gt=F("end_at")).count()
    over_capacity_activities = Activity.objects.annotate(
        approved_participants=Count(
            "participants",
            filter=counted_participants_filter(),
            distinct=True,
        )
    ).filter(approved_participants__gt=F("max_participants")).count()
    attachments_missing_hash = Attachment.objects.filter(
        Q(file_hash__isnull=True) | Q(file_hash="")
    ).count()

    blocking_indicator_total = (
        invalid_campaign_date_ranges
        + invalid_activity_date_ranges
        + over_capacity_activities
        + orphan_attachments["total"]
    )
    data_quality_status = "healthy" if blocking_indicator_total == 0 else "degraded"

    return {
        "status": data_quality_status,
        "indicators": {
            "invalid_campaign_date_ranges": invalid_campaign_date_ranges,
            "invalid_activity_date_ranges": invalid_activity_date_ranges,
            "over_capacity_activities": over_capacity_activities,
            "orphan_attachments": orphan_attachments,
            "attachments_missing_hash": attachments_missing_hash,
        },
        "telemetry": {
            "source": "database_aggregations",
            "unavailable_metrics": [
                {
                    "code": "storage_integrity_telemetry_unavailable",
                    "message": "Live attachment integrity telemetry is not configured in this service.",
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
        "source": "campaign_domain_tables_and_audit_logs",
    }



def _build_ingestion_summary(usage_counters, pipelines):
    jobs = pipelines.get("jobs") if isinstance(pipelines, dict) else {}
    telemetry = pipelines.get("telemetry") if isinstance(pipelines, dict) else {}
    operational_activity = (
        pipelines.get("operational_activity") if isinstance(pipelines, dict) else {}
    )

    total_records_ingested = None
    if isinstance(usage_counters, dict):
        record_totals = [
            value
            for value in [
                usage_counters.get("campaigns"),
                usage_counters.get("activities"),
                usage_counters.get("participants"),
                usage_counters.get("attachments"),
            ]
            if isinstance(value, int)
        ]
        total_records_ingested = sum(record_totals) if record_totals else None

    if pipelines.get("status") == "unknown":
        status = "unknown"
    elif isinstance(jobs, dict) and jobs.get("failed"):
        status = "degraded"
    else:
        status = "healthy"

    return {
        "status": status,
        "total_records_ingested": total_records_ingested,
        "queued_jobs": jobs.get("queued") if isinstance(jobs, dict) else None,
        "running_jobs": jobs.get("running") if isinstance(jobs, dict) else None,
        "recent_failed_record_count": jobs.get("failed") if isinstance(jobs, dict) else None,
        "recent_ingestion_count": (
            operational_activity.get("recent_events")
            if isinstance(operational_activity, dict)
            else None
        ),
        "recent_job_count": (
            operational_activity.get("recent_events")
            if isinstance(operational_activity, dict)
            else None
        ),
        "activity_window_hours": (
            telemetry.get("activity_window_hours") if isinstance(telemetry, dict) else None
        ),
        "window_started_at": (
            operational_activity.get("window_started_at")
            if isinstance(operational_activity, dict)
            else None
        ),
        "window_ended_at": (
            operational_activity.get("window_ended_at")
            if isinstance(operational_activity, dict)
            else None
        ),
        "latest_job_at": pipelines.get("last_job_at") if isinstance(pipelines, dict) else None,
        "source": telemetry.get("source", "unavailable") if isinstance(telemetry, dict) else "unavailable",
    }



def _build_quality_summary(data_quality):
    indicators = data_quality.get("indicators") if isinstance(data_quality, dict) else {}
    orphan_attachments = (
        indicators.get("orphan_attachments") if isinstance(indicators, dict) else {}
    )
    telemetry = data_quality.get("telemetry") if isinstance(data_quality, dict) else {}

    flagged_count = None
    if isinstance(indicators, dict) and isinstance(orphan_attachments, dict):
        indicator_values = [
            indicators.get("invalid_campaign_date_ranges"),
            indicators.get("invalid_activity_date_ranges"),
            indicators.get("over_capacity_activities"),
            orphan_attachments.get("total"),
            indicators.get("attachments_missing_hash"),
        ]
        numeric_indicator_values = [
            value for value in indicator_values if isinstance(value, int)
        ]
        if len(numeric_indicator_values) == len(indicator_values):
            flagged_count = sum(numeric_indicator_values)

    return {
        "status": data_quality.get("status", "unknown") if isinstance(data_quality, dict) else "unknown",
        "flagged_count": flagged_count,
        "total_flagged_records": flagged_count,
        "flagged_records_by_type": {
            "invalid_campaign_date_ranges": (
                indicators.get("invalid_campaign_date_ranges")
                if isinstance(indicators, dict)
                else None
            ),
            "invalid_activity_date_ranges": (
                indicators.get("invalid_activity_date_ranges")
                if isinstance(indicators, dict)
                else None
            ),
            "over_capacity_activities": (
                indicators.get("over_capacity_activities")
                if isinstance(indicators, dict)
                else None
            ),
            "orphan_attachments": (
                orphan_attachments.get("total")
                if isinstance(orphan_attachments, dict)
                else None
            ),
            "attachments_missing_hash": (
                indicators.get("attachments_missing_hash")
                if isinstance(indicators, dict)
                else None
            ),
        },
        "source": telemetry.get("source", "unavailable") if isinstance(telemetry, dict) else "unavailable",
    }



def _build_placeholder_usage_counters():
    return {
        "campaigns": None,
        "activities": None,
        "participants": None,
        "attachments": None,
        "audit_logs": None,
        "active_campaigns": None,
        "open_activities": None,
        "approved_participants": None,
        "soft_deleted_attachments": None,
    }



def _build_placeholder_domain_counts():
    return {
        "campaigns_by_status": {},
        "campaigns_by_category": {},
        "activities_by_status": {},
        "participants_by_status": {},
        "campaign_schedule_state": {
            "upcoming": None,
            "active": None,
            "ended": None,
        },
        "activity_schedule_state": {
            "upcoming": None,
            "active": None,
            "ended": None,
        },
        "participant_membership_state": {
            "active": None,
            "left": None,
        },
        "attachments_by_owner_type": {},
    }



def _build_placeholder_data_quality():
    return {
        "status": "unknown",
        "indicators": {
            "invalid_campaign_date_ranges": None,
            "invalid_activity_date_ranges": None,
            "over_capacity_activities": None,
            "orphan_attachments": {
                "campaign_owner_missing": None,
                "activity_owner_missing": None,
                "unknown_owner_type": None,
                "total": None,
            },
            "attachments_missing_hash": None,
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



def _build_monitoring_sections():
    return {
        "usage_counters": _build_usage_counters(),
        "domain_counts": _build_domain_counts(),
        "pipelines": _build_pipeline_visibility(),
        "data_quality": _build_data_quality(),
        "last_updated_at": _get_latest_domain_update(),
    }



class MonitoringSummaryView(APIView):
    authentication_classes = [MonitoringServiceTokenAuthentication, MicroserviceJWTAuthentication]
    permission_classes = [IsAdmin]
    throttle_scope = "campaign_monitoring"

    def get(self, request):
        cached_response_data = cache.get(MONITORING_SUMMARY_CACHE_KEY)
        if cached_response_data is not None:
            return Response(cached_response_data)

        generated_at = timezone.now()
        database_dependency = _get_database_dependency()
        object_storage_dependency = _get_object_storage_dependency()
        errors = []
        warnings = list(TELEMETRY_WARNINGS)
        usage_counters = _build_placeholder_usage_counters()
        domain_counts = _build_placeholder_domain_counts()
        pipelines = _build_placeholder_pipeline_visibility()
        data_quality = _build_placeholder_data_quality()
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
                monitoring_sections = _build_monitoring_sections()
                usage_counters = monitoring_sections["usage_counters"]
                domain_counts = monitoring_sections["domain_counts"]
                pipelines = monitoring_sections["pipelines"]
                data_quality = monitoring_sections["data_quality"]
                last_updated_at = monitoring_sections["last_updated_at"]
                if data_quality["status"] == "degraded":
                    summary_status = "degraded"
            except Exception as exc:
                summary_status = "degraded"
                errors.append(
                    {
                        "code": "summary_aggregation_failed",
                        "message": "Monitoring summary aggregation failed.",
                    }
                )

        data_freshness = _build_data_freshness(generated_at, last_updated_at)
        ingestion_summary = _build_ingestion_summary(usage_counters, pipelines)
        quality_summary = _build_quality_summary(data_quality)

        uptime_seconds = max(int((generated_at - SERVICE_START_TIME).total_seconds()), 0)
        response_data = {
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
            "pipelines": pipelines,
            "data_freshness": data_freshness,
            "ingestion_summary": ingestion_summary,
            "data_quality": data_quality,
            "quality_summary": quality_summary,
            "issues": {
                "errors": errors,
                "warnings": warnings,
            },
            "last_updated_at": _format_timestamp(last_updated_at),
            "generated_at": _format_timestamp(generated_at),
        }
        cache.set(
            MONITORING_SUMMARY_CACHE_KEY,
            response_data,
            MONITORING_SUMMARY_CACHE_TTL_SECONDS,
        )
        return Response(response_data)
