import time
from datetime import datetime, timedelta, timezone as datetime_timezone

from django.conf import settings
from django.db import connection
from django.db.models import Count, Max, Q
from django.utils import timezone
from rest_framework.response import Response
from rest_framework.views import APIView

from .authentication import MicroserviceJWTAuthentication, MonitoringServiceTokenAuthentication
from .models import Air, AuditLog, DataProvider, QualityFlag, Rainfall, Weather
from .permissions import IsAdmin

SERVICE_NAME = "weather-service"
SERVICE_DOMAIN = "weather"
CONTRACT_VERSION = "weather-admin-monitoring.v1"
SERVICE_START_TIME = timezone.now()
PROVIDER_STALE_THRESHOLD_SECONDS = 6 * 60 * 60
DATASET_STALE_THRESHOLD_SECONDS = 6 * 60 * 60
PROVIDER_VISIBILITY_LIMIT = 5
TELEMETRY_WARNINGS = []
INGESTION_ACTIVITY_WINDOW = timedelta(hours=24)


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



def _duration_seconds(start, end):
    normalized_start = _normalize_timestamp(start)
    normalized_end = _normalize_timestamp(end)
    if normalized_start is None or normalized_end is None:
        return None
    return max(int((normalized_end - normalized_start).total_seconds()), 0)



def _max_timestamp(values):
    available_values = [value for value in values if value is not None]
    return max(available_values) if available_values else None



def _has_auth_config(value):
    return value not in (None, {}, [])



def _count_by_field(model_class, field_name):
    return {
        row[field_name]: row["total"]
        for row in model_class.objects.values(field_name)
        .annotate(total=Count("id"))
        .order_by(field_name)
        if row[field_name] is not None
    }



def _build_quality_flag_totals():
    totals = {flag: 0 for flag in QualityFlag.values}
    for model_class in (Weather, Air, Rainfall):
        for row in model_class.objects.values("quality").annotate(total=Count("id")):
            quality_flag = row["quality"]
            if quality_flag is not None:
                totals[quality_flag] = totals.get(quality_flag, 0) + row["total"]
    return totals



def _build_quality_flagged_counts():
    return {
        "weather": Weather.objects.exclude(quality__isnull=True)
        .exclude(quality=QualityFlag.QC_PASSED)
        .count(),
        "air": Air.objects.exclude(quality__isnull=True)
        .exclude(quality=QualityFlag.QC_PASSED)
        .count(),
        "rainfall": Rainfall.objects.exclude(quality__isnull=True)
        .exclude(quality=QualityFlag.QC_PASSED)
        .count(),
    }



def _build_count_with_total(weather_count, air_count, rainfall_count):
    return {
        "weather": weather_count,
        "air": air_count,
        "rainfall": rainfall_count,
        "total": weather_count + air_count + rainfall_count,
    }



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



def _get_object_storage_dependency():
    bucket_name = getattr(settings, "MINIO_BUCKET_WEATHER", None)
    internal_endpoint = getattr(settings, "MINIO_ENDPOINT_INTERNAL", None)
    access_key = getattr(settings, "MINIO_ROOT_USER", None)
    secret_key = getattr(settings, "MINIO_ROOT_PASSWORD", None)
    is_configured = all([bucket_name, internal_endpoint, access_key, secret_key])

    if not is_configured:
        return {
            "status": "unknown",
            "configured": False,
            "bucket_configured": bool(bucket_name),
            "endpoint_configured": bool(internal_endpoint),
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
            "bucket_configured": bool(bucket_name),
            "endpoint_configured": bool(internal_endpoint),
            "latency_ms": latency_ms,
            "error": "object_storage_probe_failed",
            "telemetry_source": "head_bucket_probe",
        }

    latency_ms = round((time.perf_counter() - started_at) * 1000, 2)
    return {
        "status": "healthy",
        "configured": True,
        "bucket_configured": bool(bucket_name),
        "endpoint_configured": bool(internal_endpoint),
        "latency_ms": latency_ms,
        "telemetry_source": "head_bucket_probe",
    }



def _get_latest_domain_update():
    timestamps = [
        Weather.objects.aggregate(value=Max("ingested_at"))["value"],
        Air.objects.aggregate(value=Max("ingested_at"))["value"],
        Rainfall.objects.aggregate(value=Max("ingested_at"))["value"],
        DataProvider.objects.aggregate(value=Max("last_sync_at"))["value"],
        AuditLog.objects.aggregate(value=Max("created_at"))["value"],
    ]
    return _max_timestamp(timestamps)



def _build_usage_counters():
    weather_records = Weather.objects.count()
    air_records = Air.objects.count()
    rainfall_records = Rainfall.objects.count()

    return {
        "total_records": weather_records + air_records + rainfall_records,
        "weather_records": weather_records,
        "air_records": air_records,
        "rainfall_records": rainfall_records,
        "providers": DataProvider.objects.count(),
        "active_providers": DataProvider.objects.filter(is_active=True).count(),
        "providers_with_sync_marker": DataProvider.objects.exclude(
            last_sync_at__isnull=True
        ).count(),
        "audit_logs": AuditLog.objects.count(),
    }



def _build_domain_counts():
    providers = list(DataProvider.objects.all())
    active_providers = [provider for provider in providers if provider.is_active]
    configured_auth_providers = [
        provider for provider in providers if _has_auth_config(provider.auth_config)
    ]
    providers_with_endpoint = [provider for provider in providers if provider.api_endpoint]
    quality_flagged_records = _build_quality_flagged_counts()

    return {
        "records_by_type": {
            "weather": Weather.objects.count(),
            "air": Air.objects.count(),
            "rainfall": Rainfall.objects.count(),
        },
        "providers_by_status": {
            "active": len(active_providers),
            "inactive": len(providers) - len(active_providers),
        },
        "provider_sync_state": {
            "synced": len([provider for provider in providers if provider.last_sync_at]),
            "not_synced": len(
                [provider for provider in providers if provider.last_sync_at is None]
            ),
        },
        "provider_endpoint_state": {
            "with_api_endpoint": len(providers_with_endpoint),
            "missing_api_endpoint": len(providers) - len(providers_with_endpoint),
        },
        "provider_auth_config_state": {
            "configured": len(configured_auth_providers),
            "missing": len(providers) - len(configured_auth_providers),
        },
        "quality_flagged_records": quality_flagged_records,
        "quality_flags_by_value": _build_quality_flag_totals(),
    }



def _build_dataset_freshness_entry(model_class, generated_at):
    latest_observed_at = model_class.objects.aggregate(value=Max("observed_at"))["value"]
    latest_ingested_at = model_class.objects.aggregate(value=Max("ingested_at"))["value"]
    record_count = model_class.objects.count()
    observed_staleness_seconds = _age_seconds(generated_at, latest_observed_at)
    ingested_staleness_seconds = _age_seconds(generated_at, latest_ingested_at)

    if record_count == 0:
        status = "healthy"
    elif (
        observed_staleness_seconds is not None
        and observed_staleness_seconds > DATASET_STALE_THRESHOLD_SECONDS
    ) or (
        ingested_staleness_seconds is not None
        and ingested_staleness_seconds > DATASET_STALE_THRESHOLD_SECONDS
    ):
        status = "degraded"
    else:
        status = "healthy"

    return {
        "status": status,
        "record_count": record_count,
        "latest_observed_at": _format_timestamp(latest_observed_at),
        "latest_ingested_at": _format_timestamp(latest_ingested_at),
        "observed_staleness_seconds": observed_staleness_seconds,
        "ingested_staleness_seconds": ingested_staleness_seconds,
        "latest_ingestion_delay_seconds": _duration_seconds(
            latest_observed_at,
            latest_ingested_at,
        ),
    }



def _extract_ingestion_provider_id(audit_log):
    if audit_log.target_id:
        return str(audit_log.target_id)

    changes_json = audit_log.changes_json if isinstance(audit_log.changes_json, dict) else {}
    raw_provider = changes_json.get("provider")
    provider = raw_provider if isinstance(raw_provider, dict) else {}
    provider_id = provider.get("id")
    if provider_id:
        return str(provider_id)

    return None



def _build_provider_success_rates(generated_at):
    window_started_at = generated_at - INGESTION_ACTIVITY_WINDOW
    audit_logs = AuditLog.objects.filter(
        created_at__gte=window_started_at,
        action_code__startswith="weather.ingest.",
    ).only("target_id", "changes_json", "created_at")

    provider_stats = {}
    for audit_log in audit_logs:
        provider_id = _extract_ingestion_provider_id(audit_log)
        if not provider_id:
            continue

        changes_json = audit_log.changes_json if isinstance(audit_log.changes_json, dict) else {}
        raw_result = changes_json.get("result")
        result = raw_result if isinstance(raw_result, dict) else {}
        raw_errors = result.get("errors")
        errors = raw_errors if isinstance(raw_errors, list) else []
        created_count_value = result.get("created")
        created_count = created_count_value if isinstance(created_count_value, int) else 0
        total_received_value = result.get("total_received")
        total_received = (
            total_received_value if isinstance(total_received_value, int) else 0
        )

        stats = provider_stats.setdefault(
            provider_id,
            {
                "jobs_in_window": 0,
                "successful_records": 0,
                "failed_records": 0,
                "received_records": 0,
            },
        )
        stats["jobs_in_window"] += 1
        stats["successful_records"] += created_count
        stats["failed_records"] += len(errors)
        stats["received_records"] += total_received

    for stats in provider_stats.values():
        received_records = stats["received_records"]
        stats["success_rate"] = (
            round(stats["successful_records"] / received_records, 4)
            if received_records > 0
            else None
        )

    return provider_stats



def _build_provider_section(generated_at):
    providers = list(DataProvider.objects.all())
    active_providers = [provider for provider in providers if provider.is_active]
    synced_providers = [provider for provider in providers if provider.last_sync_at is not None]
    provider_success_rates = _build_provider_success_rates(generated_at)
    never_synced_active = [
        provider
        for provider in active_providers
        if provider.last_sync_at is None
    ]
    stale_active = []
    for provider in active_providers:
        if provider.last_sync_at is None:
            continue
        sync_lag_seconds = _age_seconds(generated_at, provider.last_sync_at)
        if (
            sync_lag_seconds is not None
            and sync_lag_seconds > PROVIDER_STALE_THRESHOLD_SECONDS
        ):
            stale_active.append(provider)

    if not active_providers:
        provider_status = "unknown"
    elif never_synced_active or stale_active:
        provider_status = "degraded"
    else:
        provider_status = "healthy"

    def _provider_sort_key(provider):
        return (
            provider.last_sync_at is not None,
            _normalize_timestamp(provider.last_sync_at)
            or datetime(1970, 1, 1, tzinfo=datetime_timezone.utc),
            provider.id,
        )

    recent_syncs = []
    for provider in sorted(synced_providers, key=_provider_sort_key, reverse=True)[
        :PROVIDER_VISIBILITY_LIMIT
    ]:
        sync_lag_seconds = _age_seconds(generated_at, provider.last_sync_at)
        sync_state = (
            "stale"
            if sync_lag_seconds is not None
            and sync_lag_seconds > PROVIDER_STALE_THRESHOLD_SECONDS
            else "fresh"
        )
        ingestion_stats = provider_success_rates.get(str(provider.id))
        recent_syncs.append(
            {
                "provider_id": provider.id,
                "provider_name": provider.name,
                "is_active": provider.is_active,
                "last_sync_at": _format_timestamp(provider.last_sync_at),
                "sync_lag_seconds": sync_lag_seconds,
                "sync_state": sync_state,
                "api_endpoint_configured": bool(provider.api_endpoint),
                "auth_configured": _has_auth_config(provider.auth_config),
                "success_rate": (
                    ingestion_stats["success_rate"] if ingestion_stats else None
                ),
                "ingestion_stats": ingestion_stats,
            }
        )

    latest_provider_sync_at = _max_timestamp(
        [provider.last_sync_at for provider in synced_providers]
    )

    return {
        "status": provider_status,
        "summary": {
            "total": len(providers),
            "active": len(active_providers),
            "inactive": len(providers) - len(active_providers),
            "with_sync_marker": len(synced_providers),
            "never_synced": len(providers) - len(synced_providers),
            "never_synced_active": len(never_synced_active),
            "stale_active_over_threshold": len(stale_active),
            "latest_provider_sync_at": _format_timestamp(latest_provider_sync_at),
        },
        "recent_syncs": recent_syncs,
        "success_rates": provider_success_rates,
        "telemetry": {
            "source": "database_last_sync_markers_with_ingestion_audit",
            "stale_threshold_seconds": PROVIDER_STALE_THRESHOLD_SECONDS,
            "visibility_limit": PROVIDER_VISIBILITY_LIMIT,
            "marker_semantics": "last_sync_at is updated by successful ingestion or explicit mark_sync and is not a full end-to-end pipeline completion signal.",
            "success_rate_window_seconds": int(INGESTION_ACTIVITY_WINDOW.total_seconds()),
            "unavailable_metrics": [],
        },
    }



def _build_ingestion_activity_metrics(audit_logs):
    jobs_by_action = {}
    failed_job_total = 0
    failed_record_total = 0
    successful_record_total = 0
    received_record_total = 0

    for audit_log in audit_logs:
        action_code = audit_log.action_code or "unknown"
        jobs_by_action[action_code] = jobs_by_action.get(action_code, 0) + 1

        changes_json = audit_log.changes_json if isinstance(audit_log.changes_json, dict) else {}
        raw_result = changes_json.get("result")
        result = raw_result if isinstance(raw_result, dict) else {}
        raw_errors = result.get("errors")
        errors = raw_errors if isinstance(raw_errors, list) else []
        created_count_value = result.get("created")
        created_count = created_count_value if isinstance(created_count_value, int) else 0
        total_received_value = result.get("total_received")
        total_received = (
            total_received_value if isinstance(total_received_value, int) else 0
        )

        successful_record_total += created_count
        received_record_total += total_received
        failed_record_total += len(errors)

        normalized_action_code = action_code.lower()
        if errors or "fail" in normalized_action_code or "error" in normalized_action_code:
            failed_job_total += 1

    latest_job_at = audit_logs[0].created_at if audit_logs else None
    overall_success_rate = (
        round(successful_record_total / received_record_total, 4)
        if received_record_total > 0
        else None
    )

    return {
        "job_total": len(audit_logs),
        "jobs_by_action": jobs_by_action,
        "failed_jobs": failed_job_total,
        "failed_records": failed_record_total,
        "successful_records": successful_record_total,
        "received_records": received_record_total,
        "overall_success_rate": overall_success_rate,
        "latest_job_at": latest_job_at,
    }



def _build_ingestion_section(generated_at, providers):
    dataset_freshness = {
        "weather": _build_dataset_freshness_entry(Weather, generated_at),
        "air": _build_dataset_freshness_entry(Air, generated_at),
        "rainfall": _build_dataset_freshness_entry(Rainfall, generated_at),
    }

    latest_record_ingested_at = _max_timestamp(
        [
            Weather.objects.aggregate(value=Max("ingested_at"))["value"],
            Air.objects.aggregate(value=Max("ingested_at"))["value"],
            Rainfall.objects.aggregate(value=Max("ingested_at"))["value"],
        ]
    )
    latest_record_observed_at = _max_timestamp(
        [
            Weather.objects.aggregate(value=Max("observed_at"))["value"],
            Air.objects.aggregate(value=Max("observed_at"))["value"],
            Rainfall.objects.aggregate(value=Max("observed_at"))["value"],
        ]
    )

    window_started_at = generated_at - INGESTION_ACTIVITY_WINDOW
    recent_ingestion_logs = list(
        AuditLog.objects.filter(
            created_at__gte=window_started_at,
            action_code__startswith="weather.ingest.",
        )
        .only("action_code", "changes_json", "created_at")
        .order_by("-created_at")
    )
    ingestion_activity = _build_ingestion_activity_metrics(recent_ingestion_logs)

    stale_dataset_count = len(
        [item for item in dataset_freshness.values() if item["status"] == "degraded"]
    )
    empty_dataset_count = len(
        [item for item in dataset_freshness.values() if item["status"] == "unknown"]
    )
    active_provider_count = providers["summary"]["active"]
    stale_active_providers = providers["summary"]["stale_active_over_threshold"]
    never_synced_active = providers["summary"]["never_synced_active"]
    queued_jobs = stale_active_providers + never_synced_active
    pending_records = ingestion_activity["failed_records"]
    failed_jobs = ingestion_activity["failed_jobs"]

    if active_provider_count == 0 and empty_dataset_count == len(dataset_freshness):
        ingestion_status = "unknown"
    elif (
        stale_active_providers > 0
        or never_synced_active > 0
        or stale_dataset_count > 0
        or pending_records > 0
        or failed_jobs > 0
    ):
        ingestion_status = "degraded"
    else:
        ingestion_status = "healthy"

    if (
        active_provider_count == 0
        and empty_dataset_count == len(dataset_freshness)
        and ingestion_activity["job_total"] == 0
    ):
        backlog_status = "unknown"
    elif queued_jobs > 0 or pending_records > 0 or failed_jobs > 0:
        backlog_status = "degraded"
    else:
        backlog_status = "healthy"

    return {
        "status": ingestion_status,
        "latest_activity": {
            "latest_provider_sync_at": providers["summary"]["latest_provider_sync_at"],
            "latest_record_ingested_at": _format_timestamp(latest_record_ingested_at),
            "latest_record_observed_at": _format_timestamp(latest_record_observed_at),
            "latest_ingestion_job_at": _format_timestamp(
                ingestion_activity["latest_job_at"]
            ),
        },
        "recent_syncs": providers["recent_syncs"],
        "dataset_freshness": dataset_freshness,
        "backlog": {
            "status": backlog_status,
            "queued_jobs": queued_jobs,
            "pending_records": pending_records,
            "failed_jobs": failed_jobs,
            "stale_active_providers": stale_active_providers,
            "never_synced_active_providers": never_synced_active,
            "telemetry": {
                "configured": True,
                "source": "audit_logs_and_provider_state",
                "activity_window_hours": int(
                    INGESTION_ACTIVITY_WINDOW.total_seconds() // 3600
                ),
                "window_started_at": _format_timestamp(window_started_at),
                "window_ended_at": _format_timestamp(generated_at),
                "recent_job_total": ingestion_activity["job_total"],
                "received_records": ingestion_activity["received_records"],
                "successful_records": ingestion_activity["successful_records"],
                "failed_records": ingestion_activity["failed_records"],
                "overall_success_rate": ingestion_activity["overall_success_rate"],
                "recent_jobs_by_action": ingestion_activity["jobs_by_action"],
                "job_semantics": {
                    "queued_jobs": "Active providers currently waiting for a fresh sync marker.",
                    "pending_records": "Rejected records captured in recent ingestion audit results.",
                    "failed_jobs": "Recent ingestion audit events that contain one or more record errors.",
                },
            },
        },
        "telemetry": {
            "source": "database_aggregations_and_audit_logs",
            "dataset_stale_threshold_seconds": DATASET_STALE_THRESHOLD_SECONDS,
            "activity_window_hours": int(
                INGESTION_ACTIVITY_WINDOW.total_seconds() // 3600
            ),
            "overall_success_rate": ingestion_activity["overall_success_rate"],
            "unavailable_metrics": [],
        },
    }



def _build_data_quality(generated_at):
    quality_flagged_records = _build_quality_flagged_counts()
    records_missing_provider = _build_count_with_total(
        Weather.objects.filter(provider__isnull=True).count(),
        Air.objects.filter(provider__isnull=True).count(),
        Rainfall.objects.filter(provider__isnull=True).count(),
    )
    records_missing_quality_flag = _build_count_with_total(
        Weather.objects.filter(quality__isnull=True).count(),
        Air.objects.filter(quality__isnull=True).count(),
        Rainfall.objects.filter(quality__isnull=True).count(),
    )
    future_observed_records = _build_count_with_total(
        Weather.objects.filter(observed_at__gt=generated_at).count(),
        Air.objects.filter(observed_at__gt=generated_at).count(),
        Rainfall.objects.filter(observed_at__gt=generated_at).count(),
    )
    providers = list(DataProvider.objects.all())
    providers_with_endpoint = [provider for provider in providers if provider.api_endpoint]
    configured_auth_providers = [
        provider for provider in providers if _has_auth_config(provider.auth_config)
    ]
    provider_configuration_gaps = {
        "missing_api_endpoint": len(providers) - len(providers_with_endpoint),
        "active_missing_api_endpoint": len(
            [provider for provider in providers if provider.is_active and not provider.api_endpoint]
        ),
        "missing_auth_config": len(providers) - len(configured_auth_providers),
        "active_missing_auth_config": len(
            [
                provider
                for provider in providers
                if provider.is_active and not _has_auth_config(provider.auth_config)
            ]
        ),
    }

    blocking_indicator_total = (
        records_missing_provider["total"]
        + records_missing_quality_flag["total"]
        + future_observed_records["total"]
    )
    data_quality_status = "healthy" if blocking_indicator_total == 0 else "degraded"

    return {
        "status": data_quality_status,
        "indicators": {
            "records_missing_provider": records_missing_provider,
            "records_missing_quality_flag": records_missing_quality_flag,
            "future_observed_records": future_observed_records,
            "quality_flagged_records": {
                **quality_flagged_records,
                "total": sum(quality_flagged_records.values()),
            },
            "provider_configuration_gaps": provider_configuration_gaps,
        },
        "telemetry": {
            "source": "database_aggregations",
            "unavailable_metrics": [
                {
                    "code": "cross_source_duplicate_detection_unavailable",
                    "message": "Cross-source duplicate detection telemetry is not configured in this service.",
                },
                {
                    "code": "external_provider_validation_unavailable",
                    "message": "External provider validation telemetry is not configured in this service.",
                },
            ],
        },
    }



def _build_error_indicators(generated_at, providers, data_quality):
    window_started_at = generated_at - INGESTION_ACTIVITY_WINDOW
    recent_audit_logs = list(
        AuditLog.objects.filter(created_at__gte=window_started_at)
        .only("action_code", "changes_json", "created_at")
        .order_by("-created_at")
    )
    recent_ingestion_logs = [
        audit_log
        for audit_log in recent_audit_logs
        if (audit_log.action_code or "").startswith("weather.ingest.")
    ]
    ingestion_activity = _build_ingestion_activity_metrics(recent_ingestion_logs)

    failure_action_total = 0
    for audit_log in recent_audit_logs:
        normalized_action_code = (audit_log.action_code or "").lower()
        if "fail" in normalized_action_code or "error" in normalized_action_code:
            failure_action_total += 1

    provider_configuration_gaps = data_quality["indicators"]["provider_configuration_gaps"]
    dependency_error_total = (
        providers["summary"]["stale_active_over_threshold"]
        + providers["summary"]["never_synced_active"]
        + provider_configuration_gaps["active_missing_api_endpoint"]
        + provider_configuration_gaps["active_missing_auth_config"]
    )
    application_error_total = (
        failure_action_total + ingestion_activity["failed_records"]
    )
    ingestion_failure_total = ingestion_activity["failed_records"]

    error_status = (
        "degraded"
        if application_error_total > 0
        or dependency_error_total > 0
        or ingestion_failure_total > 0
        else "healthy"
    )
    latest_error_at = _max_timestamp(
        [audit_log.created_at for audit_log in recent_audit_logs]
    )

    return {
        "status": error_status,
        "recent_application_errors": application_error_total,
        "recent_dependency_errors": dependency_error_total,
        "recent_ingestion_failures": ingestion_failure_total,
        "telemetry": {
            "configured": True,
            "source": "audit_logs_and_provider_state",
            "activity_window_hours": int(
                INGESTION_ACTIVITY_WINDOW.total_seconds() // 3600
            ),
            "window_started_at": _format_timestamp(window_started_at),
            "window_ended_at": _format_timestamp(generated_at),
            "recent_audit_events": len(recent_audit_logs),
            "latest_error_observation_at": _format_timestamp(latest_error_at),
            "notes": [
                "Error indicators are derived from audit log payload errors and provider-state exceptions, not live application exception tracing."
            ],
        },
    }



def _build_placeholder_error_indicators():
    return {
        "status": "unknown",
        "recent_application_errors": None,
        "recent_dependency_errors": None,
        "recent_ingestion_failures": None,
        "telemetry": {
            "configured": False,
            "source": "placeholder",
            "unavailable_metrics": [
                {
                    "code": "error_aggregation_unavailable",
                    "message": "Error indicators are unavailable until database aggregation succeeds.",
                }
            ],
        },
    }



def _build_placeholder_usage_counters():
    return {
        "total_records": None,
        "weather_records": None,
        "air_records": None,
        "rainfall_records": None,
        "providers": None,
        "active_providers": None,
        "providers_with_sync_marker": None,
        "audit_logs": None,
    }



def _build_placeholder_domain_counts():
    return {
        "records_by_type": {
            "weather": None,
            "air": None,
            "rainfall": None,
        },
        "providers_by_status": {
            "active": None,
            "inactive": None,
        },
        "provider_sync_state": {
            "synced": None,
            "not_synced": None,
        },
        "provider_endpoint_state": {
            "with_api_endpoint": None,
            "missing_api_endpoint": None,
        },
        "provider_auth_config_state": {
            "configured": None,
            "missing": None,
        },
        "quality_flagged_records": {
            "weather": None,
            "air": None,
            "rainfall": None,
        },
        "quality_flags_by_value": {flag: None for flag in QualityFlag.values},
    }



def _build_placeholder_providers():
    return {
        "status": "unknown",
        "summary": {
            "total": None,
            "active": None,
            "inactive": None,
            "with_sync_marker": None,
            "never_synced": None,
            "never_synced_active": None,
            "stale_active_over_threshold": None,
            "latest_provider_sync_at": None,
        },
        "recent_syncs": [],
        "telemetry": {
            "source": "placeholder",
            "stale_threshold_seconds": PROVIDER_STALE_THRESHOLD_SECONDS,
            "visibility_limit": PROVIDER_VISIBILITY_LIMIT,
            "marker_semantics": "Provider sync visibility is unavailable until database aggregation succeeds.",
            "unavailable_metrics": [
                {
                    "code": "provider_visibility_aggregation_unavailable",
                    "message": "Provider visibility is unavailable until database aggregation succeeds.",
                }
            ],
        },
    }



def _build_placeholder_dataset_freshness_entry():
    return {
        "status": "unknown",
        "record_count": None,
        "latest_observed_at": None,
        "latest_ingested_at": None,
        "observed_staleness_seconds": None,
        "ingested_staleness_seconds": None,
        "latest_ingestion_delay_seconds": None,
    }



def _build_placeholder_ingestion():
    return {
        "status": "unknown",
        "latest_activity": {
            "latest_provider_sync_at": None,
            "latest_record_ingested_at": None,
            "latest_record_observed_at": None,
        },
        "recent_syncs": [],
        "dataset_freshness": {
            "weather": _build_placeholder_dataset_freshness_entry(),
            "air": _build_placeholder_dataset_freshness_entry(),
            "rainfall": _build_placeholder_dataset_freshness_entry(),
        },
        "backlog": {
            "status": "unknown",
            "queued_jobs": None,
            "pending_records": None,
            "failed_jobs": None,
            "stale_active_providers": None,
            "never_synced_active_providers": None,
            "telemetry": {
                "configured": False,
                "source": "placeholder",
                "unavailable_metrics": [
                    {
                        "code": "ingestion_aggregation_unavailable",
                        "message": "Ingestion visibility is unavailable until database aggregation succeeds.",
                    }
                ],
            },
        },
        "telemetry": {
            "source": "placeholder",
            "dataset_stale_threshold_seconds": DATASET_STALE_THRESHOLD_SECONDS,
            "unavailable_metrics": [
                {
                    "code": "ingestion_aggregation_unavailable",
                    "message": "Ingestion visibility is unavailable until database aggregation succeeds.",
                }
            ],
        },
    }



def _build_placeholder_data_quality():
    return {
        "status": "unknown",
        "indicators": {
            "records_missing_provider": {
                "weather": None,
                "air": None,
                "rainfall": None,
                "total": None,
            },
            "records_missing_quality_flag": {
                "weather": None,
                "air": None,
                "rainfall": None,
                "total": None,
            },
            "future_observed_records": {
                "weather": None,
                "air": None,
                "rainfall": None,
                "total": None,
            },
            "quality_flagged_records": {
                "weather": None,
                "air": None,
                "rainfall": None,
                "total": None,
            },
            "provider_configuration_gaps": {
                "missing_api_endpoint": None,
                "active_missing_api_endpoint": None,
                "missing_auth_config": None,
                "active_missing_auth_config": None,
            },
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



def _build_placeholder_data_freshness_summary():
    return {
        "status": "unknown",
        "last_sync_at": None,
        "last_provider_sync_at": None,
        "latest_record_ingested_at": None,
        "latest_record_observed_at": None,
        "age_seconds": None,
        "is_stale": None,
        "stale_threshold_seconds": DATASET_STALE_THRESHOLD_SECONDS,
        "source": "placeholder",
    }



def _build_placeholder_ingestion_summary():
    return {
        "status": "unknown",
        "total_records_ingested": None,
        "recent_ingestion_count": None,
        "recent_received_count": None,
        "recent_failed_record_count": None,
        "recent_job_count": None,
        "activity_window_hours": int(INGESTION_ACTIVITY_WINDOW.total_seconds() // 3600),
        "window_started_at": None,
        "window_ended_at": None,
        "latest_job_at": None,
        "source": "placeholder",
    }



def _parse_formatted_timestamp(value):
    if not isinstance(value, str) or not value:
        return None

    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None



def _build_data_freshness_summary(generated_at, ingestion):
    latest_activity = ingestion.get("latest_activity") if isinstance(ingestion, dict) else {}
    latest_provider_sync_at = (
        latest_activity.get("latest_provider_sync_at")
        if isinstance(latest_activity, dict)
        else None
    )
    latest_record_ingested_at = (
        latest_activity.get("latest_record_ingested_at")
        if isinstance(latest_activity, dict)
        else None
    )
    latest_record_observed_at = (
        latest_activity.get("latest_record_observed_at")
        if isinstance(latest_activity, dict)
        else None
    )
    latest_provider_sync_marker = _parse_formatted_timestamp(latest_provider_sync_at)
    latest_record_ingested_marker = _parse_formatted_timestamp(latest_record_ingested_at)
    latest_sync_at = latest_provider_sync_marker or latest_record_ingested_marker

    if latest_provider_sync_marker is not None:
        freshness_source = "provider_sync_markers"
    elif latest_record_ingested_marker is not None:
        freshness_source = "record_ingested_at_fallback"
    else:
        freshness_source = "provider_sync_markers"

    age_seconds = _age_seconds(generated_at, latest_sync_at)
    is_stale = (
        age_seconds is not None
        and age_seconds > DATASET_STALE_THRESHOLD_SECONDS
    )

    if latest_sync_at is None:
        freshness_status = "healthy"
    elif is_stale:
        freshness_status = "degraded"
    else:
        freshness_status = "healthy"

    return {
        "status": freshness_status,
        "last_sync_at": _format_timestamp(latest_sync_at),
        "last_provider_sync_at": latest_provider_sync_at,
        "latest_record_ingested_at": latest_record_ingested_at,
        "latest_record_observed_at": latest_record_observed_at,
        "age_seconds": age_seconds,
        "is_stale": is_stale if latest_sync_at is not None else None,
        "stale_threshold_seconds": DATASET_STALE_THRESHOLD_SECONDS,
        "source": freshness_source,
    }



def _build_ingestion_summary(generated_at, usage_counters, ingestion):
    latest_activity = ingestion.get("latest_activity") if isinstance(ingestion, dict) else {}
    backlog = ingestion.get("backlog") if isinstance(ingestion, dict) else {}
    telemetry = backlog.get("telemetry") if isinstance(backlog, dict) else {}
    window_started_at = generated_at - INGESTION_ACTIVITY_WINDOW
    recent_ingestion_count = (
        Weather.objects.filter(ingested_at__gte=window_started_at).count()
        + Air.objects.filter(ingested_at__gte=window_started_at).count()
        + Rainfall.objects.filter(ingested_at__gte=window_started_at).count()
    )
    recent_received_count = (
        telemetry.get("received_records")
        if isinstance(telemetry, dict) and telemetry.get("received_records") is not None
        else recent_ingestion_count
    )
    recent_failed_record_count = (
        telemetry.get("failed_records")
        if isinstance(telemetry, dict) and telemetry.get("failed_records") is not None
        else 0
    )
    recent_job_count = (
        telemetry.get("recent_job_total")
        if isinstance(telemetry, dict) and telemetry.get("recent_job_total") is not None
        else 0
    )
    latest_job_at = (
        latest_activity.get("latest_ingestion_job_at")
        if isinstance(latest_activity, dict)
        else None
    )
    if latest_job_at is None and isinstance(latest_activity, dict):
        latest_job_at = latest_activity.get("latest_record_ingested_at")

    summary_status = ingestion.get("status", "unknown") if isinstance(ingestion, dict) else "unknown"
    if summary_status == "unknown" and isinstance(usage_counters, dict):
        summary_status = "healthy"

    return {
        "status": summary_status,
        "total_records_ingested": (
            usage_counters.get("total_records")
            if isinstance(usage_counters, dict)
            else None
        ),
        "recent_ingestion_count": recent_ingestion_count,
        "recent_received_count": recent_received_count,
        "recent_failed_record_count": recent_failed_record_count,
        "recent_job_count": recent_job_count,
        "activity_window_hours": int(INGESTION_ACTIVITY_WINDOW.total_seconds() // 3600),
        "window_started_at": (
            telemetry.get("window_started_at")
            if isinstance(telemetry, dict) and telemetry.get("window_started_at") is not None
            else _format_timestamp(window_started_at)
        ),
        "window_ended_at": (
            telemetry.get("window_ended_at")
            if isinstance(telemetry, dict) and telemetry.get("window_ended_at") is not None
            else _format_timestamp(generated_at)
        ),
        "latest_job_at": latest_job_at,
        "source": "weather_domain_tables_and_audit_logs",
    }



def _build_quality_summary(domain_counts, data_quality):
    indicators = data_quality.get("indicators") if isinstance(data_quality, dict) else {}
    telemetry = data_quality.get("telemetry") if isinstance(data_quality, dict) else {}
    quality_flagged_records = (
        indicators.get("quality_flagged_records")
        if isinstance(indicators, dict)
        else {}
    )

    total_flagged_records = (
        quality_flagged_records.get("total")
        if isinstance(quality_flagged_records, dict)
        else None
    )

    return {
        "status": data_quality.get("status", "unknown") if isinstance(data_quality, dict) else "unknown",
        "flagged_count": total_flagged_records,
        "total_flagged_records": total_flagged_records,
        "flagged_records_by_type": {
            "weather": (
                quality_flagged_records.get("weather")
                if isinstance(quality_flagged_records, dict)
                else None
            ),
            "air": (
                quality_flagged_records.get("air")
                if isinstance(quality_flagged_records, dict)
                else None
            ),
            "rainfall": (
                quality_flagged_records.get("rainfall")
                if isinstance(quality_flagged_records, dict)
                else None
            ),
        },
        "quality_flags_by_value": (
            domain_counts.get("quality_flags_by_value", {})
            if isinstance(domain_counts, dict)
            else {}
        ),
        "records_missing_quality_flag": (
            indicators.get("records_missing_quality_flag")
            if isinstance(indicators, dict)
            else None
        ),
        "source": telemetry.get("source", "unavailable") if isinstance(telemetry, dict) else "unavailable",
    }



def _build_provider_ingestion_dependency(ingestion):
    return {
        "status": ingestion["status"],
        "last_provider_sync_at": ingestion["latest_activity"]["latest_provider_sync_at"],
        "latest_record_ingested_at": ingestion["latest_activity"]["latest_record_ingested_at"],
        "stale_active_providers": ingestion["backlog"]["stale_active_providers"],
        "never_synced_active_providers": ingestion["backlog"][
            "never_synced_active_providers"
        ],
        "stale_threshold_seconds": PROVIDER_STALE_THRESHOLD_SECONDS,
        "telemetry_source": ingestion["telemetry"]["source"],
        "telemetry_scope": "partial_database_visibility",
    }



def _build_monitoring_sections(generated_at):
    providers = _build_provider_section(generated_at)
    ingestion = _build_ingestion_section(generated_at, providers)
    data_quality = _build_data_quality(generated_at)
    return {
        "usage_counters": _build_usage_counters(),
        "domain_counts": _build_domain_counts(),
        "providers": providers,
        "ingestion": ingestion,
        "data_quality": data_quality,
        "error_indicators": _build_error_indicators(
            generated_at,
            providers,
            data_quality,
        ),
        "last_updated_at": _get_latest_domain_update(),
    }



class MonitoringSummaryView(APIView):
    authentication_classes = [MonitoringServiceTokenAuthentication, MicroserviceJWTAuthentication]
    permission_classes = [IsAdmin]

    def get(self, request):
        generated_at = timezone.now()
        database_dependency = _get_database_dependency()
        object_storage_dependency = _get_object_storage_dependency()
        provider_ingestion_dependency = _build_provider_ingestion_dependency(
            _build_placeholder_ingestion()
        )
        errors = []
        warnings = list(TELEMETRY_WARNINGS)
        usage_counters = _build_placeholder_usage_counters()
        domain_counts = _build_placeholder_domain_counts()
        providers = _build_placeholder_providers()
        ingestion = _build_placeholder_ingestion()
        data_quality = _build_placeholder_data_quality()
        error_indicators = _build_placeholder_error_indicators()
        data_freshness_summary = _build_placeholder_data_freshness_summary()
        ingestion_summary = _build_placeholder_ingestion_summary()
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
                providers = monitoring_sections["providers"]
                ingestion = monitoring_sections["ingestion"]
                data_quality = monitoring_sections["data_quality"]
                error_indicators = monitoring_sections["error_indicators"]
                data_freshness_summary = _build_data_freshness_summary(
                    generated_at,
                    ingestion,
                )
                ingestion_summary = _build_ingestion_summary(
                    generated_at,
                    usage_counters,
                    ingestion,
                )
                last_updated_at = monitoring_sections["last_updated_at"]
                provider_ingestion_dependency = _build_provider_ingestion_dependency(
                    ingestion
                )
                if (
                    providers["status"] == "degraded"
                    or ingestion["status"] == "degraded"
                    or data_quality["status"] == "degraded"
                ):
                    summary_status = "degraded"
            except Exception:
                summary_status = "degraded"
                errors.append(
                    {
                        "code": "summary_aggregation_failed",
                        "message": "Monitoring summary aggregation failed.",
                    }
                )

            if object_storage_dependency["status"] == "unhealthy":
                summary_status = "degraded"
                errors.append(
                    {
                        "code": "object_storage_unhealthy",
                        "message": "Object storage dependency probe failed for weather monitoring.",
                    }
                )
            elif (
                object_storage_dependency["status"] == "unknown"
                and not object_storage_dependency.get("configured", True)
            ):
                warnings.append(
                    {
                        "code": "object_storage_not_configured",
                        "message": "Object storage dependency is not fully configured for weather monitoring.",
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
                    "provider_ingestion": provider_ingestion_dependency,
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
            "providers": providers,
            "ingestion": ingestion,
            "data_freshness": data_freshness_summary,
            "ingestion_summary": ingestion_summary,
            "data_quality": data_quality,
            "quality_summary": _build_quality_summary(
                domain_counts,
                data_quality,
            ),
            "error_indicators": error_indicators,
            "issues": {
                "errors": errors,
                "warnings": warnings,
            },
            "last_updated_at": _format_timestamp(last_updated_at),
            "generated_at": _format_timestamp(generated_at),
        }
        return Response(response_data)
