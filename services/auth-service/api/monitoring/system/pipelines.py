from __future__ import annotations

import json
import logging
import time
from datetime import timedelta, timezone as datetime_timezone
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from django.conf import settings
from django.db import connection
from django.db.models import Count, Max
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from ...audit import build_changes, log_audit_event
from ...models import AuditLog, AuthAnalyticsSnapshot, ServiceAdminControl, User
from ...permissions import IsAdmin
from ...security import enforce_csrf, should_enforce_csrf
from ...service_control import sync_service_admin_control_to_redis
from ..clients.service_client import (
    DEFAULT_ALLOWED_PROMETHEUS_ENDPOINTS,
    DEFAULT_ALLOWED_REMOTE_ENDPOINTS,
    _build_forwarded_auth_headers,
    _build_remote_failure_entry,
    _fetch_remote_service_summary,
    _get_remote_service_config,
    _get_remote_service_configs,
    _get_remote_timeout_seconds,
    _validate_internal_url,
)
from ..utils import (
    DEFAULT_REMOTE_TIMEOUT_SECONDS,
    REMOTE_UNAVAILABLE_STATUS,
    _build_admin_response_envelope,
    _build_reachability,
    _format_timestamp,
    _get_nested_value,
    _normalize_health_state,
    _round_ratio,
)

logger = logging.getLogger(__name__)

SERVICE_NAME = "auth-service"
SERVICE_DOMAIN = "auth"
SERVICE_START_TIME = timezone.now()
ANALYTICS_SNAPSHOT_KEY = "admin_dashboard_summary"
ANALYTICS_SNAPSHOT_WINDOW = "default"
ONLINE_ACTIVITY_WINDOW = timedelta(minutes=15)
SNAPSHOT_STALE_AFTER = timedelta(minutes=30)
ADMIN_SUMMARY_STALE_AFTER = timedelta(minutes=5)
ADMIN_LOGS_SUMMARY_STALE_AFTER = timedelta(minutes=1)
SECURITY_ALERT_WINDOW = timedelta(minutes=15)
SECURITY_FAILURE_BURST_THRESHOLD = 5
USAGE_WINDOWS = {"24h": timedelta(hours=24), "7d": timedelta(days=7)}
LOGIN_WINDOWS = {"1h": timedelta(hours=1), "24h": timedelta(days=1)}
USER_RECENTLY_CREATED_WINDOW = timedelta(days=7)
FEEDBACK_UPSTREAM_UNAVAILABLE_METRICS = (
    {"field": "oldest_pending_feedback_age_seconds", "reason": "Feedback-service monitoring summary does not expose pending queue age."},
    {"field": "moderation_sla_breaches", "reason": "Feedback-service moderation SLA telemetry is not configured."},
)
AUTH_USAGE_ACTION_FIELDS = {
    "login_success_count": "auth.login.success",
    "login_failure_count": "auth.login.failure",
    "logout_count": "auth.logout",
    "user_create_count": "auth.user.create",
    "user_update_count": "auth.user.update",
    "profile_update_count": "auth.user.profile.update",
    "user_delete_count": "auth.user.delete",
    "avatar_update_count": "auth.user.avatar.update",
}
TELEMETRY_WARNINGS = []
PIPELINE_TELEMETRY_UNAVAILABLE_REASON = "Pipeline telemetry is not configured in the current admin control plane."
SERVICE_CONTROL_UNAVAILABLE_REASON = "Service control actions are persisted in auth-service; runtime enforcement must be handled by gateway/service middleware."
SERVICE_CONTROL_ACTION_NAMES = ("enable", "disable", "rate_limit", "maintenance")
PIPELINE_STANDARD_BLOCK_REQUIREMENTS = {
    "data_freshness": (
        "status",
        "last_sync_at",
    ),
    "ingestion_summary": (
        "status",
        "total_records_ingested",
    ),
    "quality_summary": (
        "status",
        "flagged_count",
    ),
}
PIPELINE_PLACEHOLDER_TELEMETRY_FIELDS = (
    {
        "key": "throughput",
        "label": "Throughput",
        "kind": "rate",
    },
    {
        "key": "error_count",
        "label": "Errors",
        "kind": "count",
    },
    {
        "key": "queue_depth",
        "label": "Queue Depth",
        "kind": "count",
    },
    {
        "key": "processing_latency_ms",
        "label": "Processing Latency",
        "kind": "duration",
    },
)
PIPELINE_DEFINITIONS = (
    {
        "pipeline_key": "campaign-operations",
        "pipeline_name": "Campaign Operations Pipeline",
        "pipeline_domain": "campaign",
        "service_name": "campaign-service",
        "service_domain": "campaign",
        "description": "Read-only campaign operations aggregate derived from campaign-service monitoring summary.",
        "observed_metric_definitions": (
            {
                "key": "campaigns_total",
                "kind": "count",
                "path": "usage_counters.campaigns",
            },
            {
                "key": "activities_total",
                "kind": "count",
                "path": "usage_counters.activities",
            },
            {
                "key": "participants_total",
                "kind": "count",
                "path": "usage_counters.participants",
            },
        ),
    },
    {
        "pipeline_key": "feedback-moderation",
        "pipeline_name": "Feedback Moderation Pipeline",
        "pipeline_domain": "feedback",
        "service_name": "feedback-service",
        "service_domain": "feedback",
        "description": "Read-only moderation aggregate derived from feedback-service monitoring summary.",
        "observed_metric_definitions": (
            {
                "key": "feedback_items_total",
                "kind": "count",
                "path": "usage_counters.feedback_items",
            },
            {
                "key": "pending_feedback_total",
                "kind": "count",
                "path": "domain_counts.moderation_state.pending",
            },
            {
                "key": "moderated_feedback_total",
                "kind": "count",
                "path": "domain_counts.moderation_state.moderated",
            },
        ),
    },
    {
        "pipeline_key": "weather-provider-ingestion",
        "pipeline_name": "Weather Provider Ingestion Pipeline",
        "pipeline_domain": "weather",
        "service_name": "weather-service",
        "service_domain": "weather",
        "description": "Read-only ingestion aggregate derived from weather-service monitoring summary.",
        "observed_metric_definitions": (
            {
                "key": "providers_total",
                "kind": "count",
                "path": "usage_counters.providers",
            },
            {
                "key": "active_providers_total",
                "kind": "count",
                "path": "usage_counters.active_providers",
            },
            {
                "key": "synced_providers_total",
                "kind": "count",
                "path": "domain_counts.provider_sync_state.synced",
            },
        ),
    },
    {
        "pipeline_key": "forecast-prediction",
        "pipeline_name": "Forecast Prediction Pipeline",
        "pipeline_domain": "forecast",
        "service_name": "forecast-service",
        "service_domain": "forecast",
        "description": "Read-only forecast prediction aggregate derived from forecast-service monitoring summary.",
        "observed_metric_definitions": (
            {
                "key": "latest_model_available",
                "kind": "count",
                "path": "usage_counters.latest_model_available",
            },
            {
                "key": "available_models",
                "kind": "count",
                "path": "domain_counts.model_inventory.available_models",
            },
            {
                "key": "supported_province_count",
                "kind": "count",
                "path": "domain_counts.model_inventory.supported_province_count",
            },
        ),
    },
    {
        "pipeline_key": "solutions-recommendation",
        "pipeline_name": "Solutions Recommendation Pipeline",
        "pipeline_domain": "solutions",
        "service_name": "solutions-service",
        "service_domain": "solutions",
        "description": "Read-only recommendation aggregate derived from solutions-service monitoring summary.",
        "observed_metric_definitions": (
            {
                "key": "recommendation_requests",
                "kind": "count",
                "path": "usage_counters.recommendation_requests",
            },
            {
                "key": "completed_requests",
                "kind": "count",
                "path": "usage_counters.completed_requests",
            },
            {
                "key": "stored_recommendation_cards",
                "kind": "count",
                "path": "usage_counters.stored_recommendation_cards",
            },
        ),
    },
)
from ..analytics.constants import ADMIN_SUMMARY_STALE_AFTER
from ..utils import (
    REMOTE_UNAVAILABLE_STATUS,
    _build_admin_response_envelope,
    _build_reachability,
    _format_timestamp,
    _get_nested_value,
)
from ..views import AdminProtectedAPIView
from .control import (
    _aggregate_health_states,
    _build_admin_service_entries,
    _build_summary_issues,
    _build_upstream_reference,
    _extend_service_issue_collection,
    _normalize_admin_availability,
    _scope_issue_to_service,
)

def _get_pipeline_contract_missing_blocks(summary):
    if not isinstance(summary, dict):
        return [
            {
                "block": block_name,
                "missing_keys": list(required_keys),
            }
            for block_name, required_keys in PIPELINE_STANDARD_BLOCK_REQUIREMENTS.items()
        ]

    missing_blocks = []
    for block_name, required_keys in PIPELINE_STANDARD_BLOCK_REQUIREMENTS.items():
        block_payload = summary.get(block_name)
        if not isinstance(block_payload, dict):
            missing_blocks.append(
                {
                    "block": block_name,
                    "missing_keys": list(required_keys),
                }
            )
            continue

        missing_keys = [
            required_key
            for required_key in required_keys
            if required_key not in block_payload
        ]
        if missing_keys:
            missing_blocks.append(
                {
                    "block": block_name,
                    "missing_keys": missing_keys,
                }
            )

    return missing_blocks



def _get_pipeline_standard_block(summary, block_name):
    if block_name not in PIPELINE_STANDARD_BLOCK_REQUIREMENTS:
        return None

    if not isinstance(summary, dict):
        return None

    block_payload = summary.get(block_name)
    if not isinstance(block_payload, dict):
        return None

    required_keys = PIPELINE_STANDARD_BLOCK_REQUIREMENTS[block_name]
    if any(required_key not in block_payload for required_key in required_keys):
        return None

    return block_payload



def _build_pipeline_telemetry(summary, observed_metrics, service_available=True):
    available_metric_count = sum(
        1
        for observed_metric in observed_metrics
        if observed_metric.get("availability") == "available"
    )
    unavailable_metric_count = len(observed_metrics) - available_metric_count

    if not service_available:
        telemetry_status = REMOTE_UNAVAILABLE_STATUS
    elif unavailable_metric_count:
        telemetry_status = "degraded"
    else:
        telemetry_status = "healthy"

    return {
        "status": telemetry_status,
        "source": "upstream_monitoring_summary",
        "metric_count": len(observed_metrics),
        "available_metric_count": available_metric_count,
        "unavailable_metric_count": unavailable_metric_count,
        "last_updated_at": summary.get("last_updated_at"),
        "reported_generated_at": summary.get("generated_at"),
    }


def _build_service_error_rate(summary, service_available=True):
    error_metrics = summary.get("error_metrics") if isinstance(summary, dict) else {}

    if isinstance(error_metrics, dict) and error_metrics:
        return {
            "status": error_metrics.get("status", "unknown"),
            "window": error_metrics.get("window", "24h"),
            "total_errors": error_metrics.get("total_errors"),
            "error_rate": error_metrics.get("error_rate"),
            "source": error_metrics.get("source", "upstream_monitoring_summary"),
        }

    return {
        "status": REMOTE_UNAVAILABLE_STATUS if not service_available else "placeholder",
        "window": "24h",
        "total_errors": None,
        "error_rate": None,
        "source": "upstream_monitoring_summary"
        if not service_available
        else "telemetry_not_configured",
    }



def _build_pipeline_data_freshness(summary, service_available=True):
    data_freshness = _get_pipeline_standard_block(summary, "data_freshness")

    if isinstance(data_freshness, dict):
        return {
            "status": data_freshness.get("status", "unknown"),
            "last_sync_at": data_freshness.get("last_sync_at"),
            "age_seconds": data_freshness.get("age_seconds"),
            "is_stale": data_freshness.get("is_stale"),
            "stale_threshold_seconds": data_freshness.get("stale_threshold_seconds"),
            "source": data_freshness.get("source", "upstream_monitoring_summary"),
        }

    return {
        "status": REMOTE_UNAVAILABLE_STATUS if not service_available else "degraded",
        "last_sync_at": None,
        "age_seconds": None,
        "is_stale": None,
        "stale_threshold_seconds": None,
        "source": "upstream_monitoring_summary"
        if not service_available
        else "contract_outdated",
    }



def _build_pipeline_ingestion_summary(summary, observed_metrics, service_available=True):
    ingestion_summary = _get_pipeline_standard_block(summary, "ingestion_summary")

    if isinstance(ingestion_summary, dict):
        return {
            "status": ingestion_summary.get("status", "unknown"),
            "total_records_ingested": ingestion_summary.get("total_records_ingested"),
            "recent_ingestion_count": ingestion_summary.get("recent_ingestion_count"),
            "recent_received_count": ingestion_summary.get("recent_received_count"),
            "recent_failed_record_count": ingestion_summary.get("recent_failed_record_count"),
            "recent_job_count": ingestion_summary.get("recent_job_count"),
            "activity_window_hours": ingestion_summary.get("activity_window_hours"),
            "window_started_at": ingestion_summary.get("window_started_at"),
            "window_ended_at": ingestion_summary.get("window_ended_at"),
            "latest_job_at": ingestion_summary.get("latest_job_at"),
            "source": ingestion_summary.get("source", "upstream_monitoring_summary"),
        }

    return {
        "status": REMOTE_UNAVAILABLE_STATUS if not service_available else "degraded",
        "total_records_ingested": None,
        "recent_ingestion_count": None,
        "recent_received_count": None,
        "recent_failed_record_count": None,
        "recent_job_count": None,
        "activity_window_hours": None,
        "window_started_at": None,
        "window_ended_at": None,
        "latest_job_at": None,
        "source": "upstream_monitoring_summary"
        if not service_available
        else "contract_outdated",
    }



def _build_pipeline_quality_summary(summary, service_available=True):
    quality_summary = _get_pipeline_standard_block(summary, "quality_summary")

    if isinstance(quality_summary, dict):
        return {
            "status": quality_summary.get("status", "unknown"),
            "total_flagged_records": quality_summary.get("flagged_count"),
            "flagged_records_by_type": quality_summary.get(
                "flagged_records_by_type",
                {},
            ),
            "quality_flags_by_value": quality_summary.get("quality_flags_by_value", {}),
            "records_missing_quality_flag": quality_summary.get(
                "records_missing_quality_flag"
            ),
            "source": quality_summary.get("source", "upstream_monitoring_summary"),
        }

    return {
        "status": REMOTE_UNAVAILABLE_STATUS if not service_available else "degraded",
        "total_flagged_records": None,
        "flagged_records_by_type": {},
        "quality_flags_by_value": {},
        "records_missing_quality_flag": None,
        "source": "upstream_monitoring_summary"
        if not service_available
        else "contract_outdated",
    }



def _build_pipeline_stages(
    pipeline_definition,
    data_freshness,
    ingestion_summary,
    quality_summary,
    service_available=True,
):
    stage_definitions = {
        "campaign-operations": (
            {
                "stage_key": "campaign-domain",
                "stage_type": "source",
            },
            {
                "stage_key": "operations-aggregate",
                "stage_type": "processor",
            },
            {
                "stage_key": "campaign-database",
                "stage_type": "sink",
            },
        ),
        "feedback-moderation": (
            {
                "stage_key": "feedback-intake",
                "stage_type": "source",
            },
            {
                "stage_key": "moderation-queue",
                "stage_type": "processor",
            },
            {
                "stage_key": "feedback-database",
                "stage_type": "sink",
            },
        ),
        "weather-provider-ingestion": (
            {
                "stage_key": "external-provider",
                "stage_type": "source",
            },
            {
                "stage_key": "ingestion-job",
                "stage_type": "processor",
            },
            {
                "stage_key": "weather-database",
                "stage_type": "sink",
            },
        ),
    }
    definitions = stage_definitions.get(pipeline_definition["pipeline_key"], ())
    source_status = (
        REMOTE_UNAVAILABLE_STATUS
        if not service_available
        else data_freshness.get("status") or "unknown"
    )
    processor_status = (
        REMOTE_UNAVAILABLE_STATUS
        if not service_available
        else ingestion_summary.get("status") or "unknown"
    )
    sink_status = (
        REMOTE_UNAVAILABLE_STATUS
        if not service_available
        else quality_summary.get("status") or "unknown"
    )
    stage_statuses = (source_status, processor_status, sink_status)

    return [
        {
            **stage_definition,
            "status": stage_statuses[index] if index < len(stage_statuses) else "unknown",
        }
        for index, stage_definition in enumerate(definitions)
    ]



def _build_pipeline_observed_metrics(summary, metric_definitions, service_available=True):
    observed_metrics = []
    warnings = []

    for metric_definition in metric_definitions:
        metric_value = _get_nested_value(summary, metric_definition["path"])
        metric_availability = (
            REMOTE_UNAVAILABLE_STATUS
            if not service_available
            else "available" if metric_value is not None else "unknown"
        )
        observed_metrics.append(
            {
                "key": metric_definition["key"],
                "kind": metric_definition["kind"],
                "value": metric_value,
                "availability": metric_availability,
                "source": metric_definition["path"],
            }
        )

        if service_available and metric_value is None:
            warnings.append(
                {
                    "code": "pipeline_metric_unavailable",
                    "message": f'Upstream monitoring summary did not provide observed metric "{metric_definition["key"]}".',
                    "field": metric_definition["path"],
                }
            )

    return observed_metrics, warnings



def _build_pipeline_summary_entry(pipeline_definition, service_entry):
    summary = service_entry.get("summary") or {}
    reachability = service_entry.get("reachability", _build_reachability(service_entry.get("available", False)))
    health_state = service_entry.get(
        "health_state",
        _normalize_health_state(
            service_entry.get("status"),
            reachable=reachability == "reachable",
        ),
    )
    service_available = reachability == "reachable"
    availability = _normalize_admin_availability(
        reachability,
        health_state,
    )
    issues = _build_summary_issues(summary)
    contract_missing_blocks = (
        _get_pipeline_contract_missing_blocks(summary)
        if service_available
        else []
    )
    observed_metrics, observed_metric_warnings = _build_pipeline_observed_metrics(
        summary,
        pipeline_definition["observed_metric_definitions"],
        service_available=service_available,
    )
    telemetry = _build_pipeline_telemetry(
        summary,
        observed_metrics,
        service_available=service_available,
    )
    data_freshness = _build_pipeline_data_freshness(
        summary,
        service_available=service_available,
    )
    ingestion_summary = _build_pipeline_ingestion_summary(
        summary,
        observed_metrics,
        service_available=service_available,
    )
    quality_summary = _build_pipeline_quality_summary(
        summary,
        service_available=service_available,
    )

    if contract_missing_blocks:
        health_state = "degraded"
        availability = _normalize_admin_availability(
            reachability,
            health_state,
        )
        issues["errors"].append(
            {
                "code": "contract_outdated",
                "message": f'Upstream monitoring summary from {pipeline_definition["service_name"]} is missing required standardized pipeline blocks.',
                "details": {
                    "missing_blocks": contract_missing_blocks,
                },
            }
        )

    pipeline_stages = _build_pipeline_stages(
        pipeline_definition,
        data_freshness,
        ingestion_summary,
        quality_summary,
        service_available=service_available,
    )

    if not service_available:
        issues["errors"].append(
            {
                "code": "pipeline_upstream_unavailable",
                "message": f'Failed to fetch pipeline summary from {pipeline_definition["service_name"]}.',
                "details": service_entry.get("error"),
            }
        )

    issues["warnings"].extend(observed_metric_warnings)

    freshness_availability = (
        REMOTE_UNAVAILABLE_STATUS
        if not service_available
        else "degraded" if contract_missing_blocks else "available"
    )

    return {
        "pipeline_key": pipeline_definition["pipeline_key"],
        "pipeline_name": pipeline_definition["pipeline_name"],
        "pipeline_domain": pipeline_definition["pipeline_domain"],
        "description": pipeline_definition["description"],
        "service_name": service_entry.get("service_name", pipeline_definition["service_name"]),
        "service_domain": service_entry.get(
            "service_domain",
            pipeline_definition["service_domain"],
        ),
        "availability": availability,
        "reachability": reachability,
        "health_state": health_state,
        "status": health_state,
        "freshness": {
            "availability": freshness_availability,
            "last_updated_at": summary.get("last_updated_at"),
            "reported_generated_at": summary.get("generated_at"),
        },
        "data_freshness": data_freshness,
        "ingestion_summary": ingestion_summary,
        "quality_summary": quality_summary,
        "pipeline_stages": pipeline_stages,
        "observed_metrics": observed_metrics,
        "telemetry": telemetry,
        "control_plane": {
            "remediation_actions_available": False,
            "status": "read_only",
            "supported_actions": [],
            "source": "auth_service_pipeline_monitoring",
        },
        "issues": issues,
        "upstream": _build_upstream_reference(
            service_entry,
            pipeline_definition["service_name"],
            pipeline_definition["service_domain"],
        ),
    }



def build_pipeline_monitoring_summary(request=None):
    generated_at = timezone.now()
    _, services = _build_admin_service_entries(request=request)
    pipeline_entries = []
    warnings = []
    errors = []
    reachability_counts = {
        "reachable": 0,
        "unreachable": 0,
    }
    health_counts = {
        "healthy": 0,
        "degraded": 0,
        "critical": 0,
        "unknown": 0,
    }

    for pipeline_definition in PIPELINE_DEFINITIONS:
        service_entry = services.get(pipeline_definition["service_name"])
        if service_entry is None:
            service_entry = _build_remote_failure_entry(
                pipeline_definition["service_name"],
                pipeline_definition["service_domain"],
                {
                    "code": "service_entry_missing",
                    "message": "No upstream service entry was produced for this pipeline.",
                },
            )

        pipeline_entry = _build_pipeline_summary_entry(pipeline_definition, service_entry)
        pipeline_entries.append(pipeline_entry)
        reachability_counts[pipeline_entry["reachability"]] += 1
        health_counts[pipeline_entry["health_state"]] += 1
        _extend_service_issue_collection(
            warnings,
            pipeline_entry["issues"]["warnings"],
            pipeline_entry["service_name"],
        )
        for pipeline_issue in pipeline_entry["issues"]["errors"]:
            if (
                isinstance(pipeline_issue, dict)
                and pipeline_issue.get("code") == "contract_outdated"
            ):
                scoped_issue = _scope_issue_to_service(
                    pipeline_issue,
                    pipeline_entry["service_name"],
                )
                scoped_issue["pipeline_key"] = pipeline_entry["pipeline_key"]
                errors.append(scoped_issue)

        if pipeline_entry["reachability"] == "unreachable":
            errors.append(
                {
                    "code": "pipeline_summary_unavailable",
                    "message": f'Pipeline summary is unavailable for {pipeline_entry["pipeline_key"]}.',
                    "pipeline_key": pipeline_entry["pipeline_key"],
                    "service_name": pipeline_entry["service_name"],
                    "details": pipeline_entry["upstream"].get("error"),
                }
            )

    status = _aggregate_health_states(
        [pipeline_entry["health_state"] for pipeline_entry in pipeline_entries]
    )
    unavailable_dependencies = [
        pipeline_entry["service_name"]
        for pipeline_entry in pipeline_entries
        if pipeline_entry["reachability"] == "unreachable"
    ]
    payload = {
        "status": status,
        "overview": {
            "status": status,
            "pipeline_count": len(pipeline_entries),
            "reachable_pipeline_count": reachability_counts["reachable"],
            "unreachable_pipeline_count": reachability_counts["unreachable"],
            "available_pipeline_count": reachability_counts["reachable"],
            "unavailable_pipeline_count": reachability_counts["unreachable"],
            "healthy_pipeline_count": health_counts["healthy"],
            "degraded_pipeline_count": health_counts["degraded"],
            "critical_pipeline_count": health_counts["critical"],
            "unknown_pipeline_count": health_counts["unknown"],
        },
        "pipelines": pipeline_entries,
        "issues": {
            "errors": errors,
            "warnings": warnings,
        },
        "generated_at": _format_timestamp(generated_at),
    }
    return _build_admin_response_envelope(
        payload,
        status=status,
        generated_at=generated_at,
        stale_after_delta=ADMIN_SUMMARY_STALE_AFTER,
        partial_data=bool(
            unavailable_dependencies
            or errors
            or warnings
        ),
        unavailable_dependencies=unavailable_dependencies,
    )
class PipelineMonitoringSummaryView(AdminProtectedAPIView):
    def get(self, request):
        return Response(build_pipeline_monitoring_summary(request=request))

