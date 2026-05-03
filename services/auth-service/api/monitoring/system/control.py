from __future__ import annotations

import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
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
from ..analytics.constants import ADMIN_SUMMARY_STALE_AFTER, SERVICE_DOMAIN, SERVICE_NAME
from ..views import AdminProtectedAPIView
def _build_local_service_entry(local_summary):
    health_state = _normalize_health_state(
        local_summary.get("status"),
        reachable=True,
    )
    return {
        "service_name": SERVICE_NAME,
        "service_domain": SERVICE_DOMAIN,
        "available": True,
        "reachability": "reachable",
        "health_state": health_state,
        "status": health_state,
        "summary": local_summary,
        "error": None,
        "latency_ms": None,
        "fetched_at": local_summary.get("generated_at"),
        "source": "local_monitoring_summary",
    }

def _build_admin_service_entries(request=None):
    from ..analytics.auth_stats import (
        _get_public_fetch_remote_service_summary,
        build_auth_monitoring_summary,
    )

    logger.info("Building admin service entries for System Management summary")
    local_summary = build_auth_monitoring_summary()
    services = {
        SERVICE_NAME: _build_local_service_entry(local_summary),
    }
    service_configs = list(_get_remote_service_configs())
    fetch_remote_service_summary = _get_public_fetch_remote_service_summary()
    with ThreadPoolExecutor(max_workers=max(len(service_configs), 1)) as executor:
        future_to_config = {
            executor.submit(fetch_remote_service_summary, service_config, request=request): service_config
            for service_config in service_configs
        }
        for future in as_completed(future_to_config):
            service_config = future_to_config[future]
            service_name = service_config["service_name"]
            try:
                services[service_name] = future.result()
            except Exception as exc:
                services[service_name] = _build_remote_failure_entry(
                    service_name,
                    service_config["service_domain"],
                    {
                        "code": "remote_summary_fetch_failed",
                        "message": "Remote monitoring summary fetch failed.",
                        "details": str(exc),
                    },
                )

    logger.info(
        "Built admin service entries: total=%s reachable=%s unreachable=%s",
        len(services),
        sum(1 for entry in services.values() if entry.get("reachability") == "reachable"),
        sum(1 for entry in services.values() if entry.get("reachability") == "unreachable"),
    )
    return local_summary, services



def _normalize_admin_availability(reachability, health_state):
    if reachability == "unreachable":
        return REMOTE_UNAVAILABLE_STATUS

    if health_state == "healthy":
        return "available"

    if health_state in {"degraded", "critical"}:
        return "degraded"

    if health_state == "unknown":
        return "unknown"

    return "unknown"



def _aggregate_availability_states(values):
    if not values:
        return "unknown"

    normalized_values = [value or "unknown" for value in values]

    if all(value == REMOTE_UNAVAILABLE_STATUS for value in normalized_values):
        return REMOTE_UNAVAILABLE_STATUS

    if all(value == "available" for value in normalized_values):
        return "available"

    if all(value == "unknown" for value in normalized_values):
        return "unknown"

    if any(value in {"degraded", REMOTE_UNAVAILABLE_STATUS} for value in normalized_values):
        return "degraded"

    if any(value == "unknown" for value in normalized_values):
        return "degraded"

    return "unknown"



def _aggregate_health_states(values):
    if not values:
        return "unknown"

    normalized_values = [value or "unknown" for value in values]

    if any(value == "critical" for value in normalized_values):
        return "critical"

    if any(value == "degraded" for value in normalized_values):
        return "degraded"

    if all(value == "healthy" for value in normalized_values):
        return "healthy"

    if any(value == "unknown" for value in normalized_values):
        return "degraded" if any(value != "unknown" for value in normalized_values) else "unknown"

    return "unknown"



def _build_summary_issues(summary):
    summary_issues = summary.get("issues") or {}
    return {
        "errors": list(summary_issues.get("errors") or []),
        "warnings": list(summary_issues.get("warnings") or []),
    }



def _scope_issue_to_service(issue, service_name):
    scoped_issue = dict(issue) if isinstance(issue, dict) else {"message": str(issue)}
    if service_name:
        scoped_issue["service_name"] = service_name
    return scoped_issue



def _extend_service_issue_collection(target_issues, issues, service_name):
    for issue in issues or []:
        target_issues.append(_scope_issue_to_service(issue, service_name))



def _build_upstream_reference(service_entry, fallback_service_name, fallback_service_domain):
    summary = service_entry.get("summary") or {}
    return {
        "service_name": service_entry.get("service_name", fallback_service_name),
        "service_domain": service_entry.get("service_domain", fallback_service_domain),
        "available": service_entry.get("available", False),
        "reachability": service_entry.get("reachability", "unreachable"),
        "health_state": service_entry.get("health_state", "critical"),
        "status": service_entry.get("status", "critical"),
        "latency_ms": service_entry.get("latency_ms"),
        "fetched_at": service_entry.get("fetched_at"),
        "reported_generated_at": summary.get("generated_at"),
        "reported_last_updated_at": summary.get("last_updated_at"),
        "source": service_entry.get("source", "remote_monitoring_summary"),
        "error": service_entry.get("error"),
    }



def _build_health_dependencies(summary, service_available=True):
    dependencies = ((summary.get("health") or {}).get("dependencies") or {})
    dependency_entries = []
    dependency_statuses = []

    for dependency_name, dependency_payload in dependencies.items():
        dependency_payload = dependency_payload if isinstance(dependency_payload, dict) else {}
        dependency_status = dependency_payload.get("status", "unknown")
        dependency_entries.append(
            {
                "name": dependency_name,
                "status": dependency_status,
                "latency_ms": dependency_payload.get("latency_ms"),
                "error": dependency_payload.get("error"),
            }
        )
        dependency_statuses.append(dependency_status)

    if not dependency_entries:
        dependency_state = REMOTE_UNAVAILABLE_STATUS if not service_available else "unknown"
    elif any(status in {"unhealthy", "degraded"} for status in dependency_statuses):
        dependency_state = "degraded"
    elif all(status == "healthy" for status in dependency_statuses):
        dependency_state = "healthy"
    else:
        dependency_state = "unknown"

    return dependency_entries, dependency_state



def _get_service_admin_control(service_name):
    control, _ = ServiceAdminControl.objects.get_or_create(
        service_name=service_name,
        defaults={"is_enabled": True},
    )
    return control


def _get_service_admin_control_map(service_names):
    unique_service_names = list(dict.fromkeys(service_names))
    controls = ServiceAdminControl.objects.in_bulk(unique_service_names, field_name="service_name")
    missing_controls = [
        ServiceAdminControl(service_name=service_name, is_enabled=True)
        for service_name in unique_service_names
        if service_name not in controls
    ]
    if missing_controls:
        ServiceAdminControl.objects.bulk_create(missing_controls, ignore_conflicts=True)
        controls = ServiceAdminControl.objects.in_bulk(unique_service_names, field_name="service_name")
    return controls


def _serialize_service_admin_control(control):
    return {
        "is_enabled": control.is_enabled,
        "rate_limit_per_minute": control.rate_limit_per_minute,
        "updated_at": _format_timestamp(control.updated_at),
        "updated_by": str(control.updated_by_id) if control.updated_by_id else None,
    }


def _build_service_control_actions(service_name, service_entry=None, dependency_entries=None):
    dependency_entries = dependency_entries or []
    service_available = (
        bool(service_entry.get("available", False))
        if isinstance(service_entry, dict)
        else False
    )
    return {
        "supported": True,
        "source": "auth_service_control_plane_capabilities",
        "service_available": service_available,
        "dependency_count": len(dependency_entries),
        "healthy_dependency_count": sum(
            1
            for dependency_entry in dependency_entries
            if dependency_entry.get("status") == "healthy"
        ),
        "enable": {
            "available": True,
            "status": "ready",
            "reason": None,
        },
        "disable": {
            "available": service_name != "auth-service",
            "status": "ready" if service_name != "auth-service" else "blocked",
            "reason": None if service_name != "auth-service" else "Auth service cannot disable itself.",
        },
        "rate_limit": {
            "available": True,
            "status": "ready",
            "reason": None,
        },
        "maintenance": {
            "available": True,
            "status": "ready",
            "reason": SERVICE_CONTROL_UNAVAILABLE_REASON,
        },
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

def _build_service_management_entry(service_entry, fallback_service_name, fallback_service_domain, control=None):
    summary = service_entry.get("summary") or {}
    logger.info(
        "Building service management entry: service=%s available=%s source=%s",
        fallback_service_name,
        service_entry.get("available"),
        service_entry.get("source"),
    )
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
    dependency_entries, dependency_state = _build_health_dependencies(
        summary,
        service_available=service_available,
    )

    if not service_available:
        issues["errors"].append(
            {
                "code": "service_summary_unavailable",
                "message": f'Failed to fetch monitoring summary from {fallback_service_name}.',
                "details": service_entry.get("error"),
            }
        )

    control = control or _get_service_admin_control(fallback_service_name)

    return {
        "service_name": service_entry.get("service_name", fallback_service_name),
        "service_domain": service_entry.get("service_domain", fallback_service_domain),
        "availability": availability,
        "reachability": reachability,
        "health_state": health_state,
        "status": health_state,
        "latency_ms": service_entry.get("latency_ms"),
        "last_updated_at": summary.get("last_updated_at"),
        "generated_at": summary.get("generated_at"),
        "uptime": summary.get("uptime") or {
            "uptime_seconds": None,
            "started_at": None,
            "source": "upstream_monitoring_summary",
        },
        "error_rate": _build_service_error_rate(
            summary,
            service_available=service_available,
        ),
        "health_dependency_state": dependency_state,
        "health_dependencies": dependency_entries,
        "admin_control": _serialize_service_admin_control(control),
        "control_actions": _build_service_control_actions(
            fallback_service_name,
            service_entry=service_entry,
            dependency_entries=dependency_entries,
        ),
        "issues": issues,
        "upstream": _build_upstream_reference(
            service_entry,
            fallback_service_name,
            fallback_service_domain,
        ),
    }



def build_system_service_management_summary(request=None):
    generated_at = timezone.now()
    logger.info("Building System Management summary at %s", _format_timestamp(generated_at))
    _, services = _build_admin_service_entries(request=request)
    service_entries = []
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
    ordered_service_names = [SERVICE_NAME]
    ordered_service_names.extend(
        service_config["service_name"] for service_config in _get_remote_service_configs()
    )

    admin_controls = _get_service_admin_control_map(ordered_service_names)

    for service_name in ordered_service_names:
        if service_name == SERVICE_NAME:
            fallback_service_domain = SERVICE_DOMAIN
        else:
            fallback_service_domain = _get_remote_service_config(service_name)["service_domain"]

        service_entry = services.get(service_name)
        if service_entry is None:
            service_entry = _build_remote_failure_entry(
                service_name,
                fallback_service_domain,
                {
                    "code": "service_entry_missing",
                    "message": "No upstream service entry was produced for this service.",
                },
            )

        management_entry = _build_service_management_entry(
            service_entry,
            service_name,
            fallback_service_domain,
            control=admin_controls.get(service_name),
        )
        service_entries.append(management_entry)
        reachability_counts[management_entry["reachability"]] += 1
        health_counts[management_entry["health_state"]] += 1
        _extend_service_issue_collection(
            warnings,
            management_entry["issues"]["warnings"],
            management_entry["service_name"],
        )

        if management_entry["reachability"] == "unreachable":
            errors.append(
                {
                    "code": "service_management_summary_unavailable",
                    "message": f'Service summary is unavailable for {management_entry["service_name"]}.',
                    "service_name": management_entry["service_name"],
                    "details": management_entry["upstream"].get("error"),
                }
            )

    status = _aggregate_health_states(
        [service_entry["health_state"] for service_entry in service_entries]
    )
    unavailable_dependencies = [
        service_entry["service_name"]
        for service_entry in service_entries
        if service_entry["reachability"] == "unreachable"
    ]
    logger.info(
        "System Management summary counts: services=%s reachable=%s unreachable=%s health=%s",
        len(service_entries),
        reachability_counts["reachable"],
        reachability_counts["unreachable"],
        health_counts,
    )
    payload = {
        "status": status,
        "overview": {
            "status": status,
            "service_count": len(service_entries),
            "reachable_service_count": reachability_counts["reachable"],
            "unreachable_service_count": reachability_counts["unreachable"],
            "available_service_count": reachability_counts["reachable"],
            "unavailable_service_count": reachability_counts["unreachable"],
            "healthy_service_count": health_counts["healthy"],
            "degraded_service_count": health_counts["degraded"],
            "critical_service_count": health_counts["critical"],
            "unknown_service_count": health_counts["unknown"],
            "control_actions_supported": True,
        },
        "services": service_entries,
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
            or health_counts["unknown"]
            or errors
            or warnings
        ),
        unavailable_dependencies=unavailable_dependencies,
    )

class ServiceManagementSummaryView(AdminProtectedAPIView):
    def get(self, request):
        return Response(build_system_service_management_summary(request=request))


class ServiceRateLimitView(AdminProtectedAPIView):
    def put(self, request, service_name):
        rate_limit = request.data.get("rate_limit_per_minute")
        if rate_limit in (None, ""):
            normalized_rate_limit = None
        else:
            try:
                normalized_rate_limit = int(rate_limit)
            except (TypeError, ValueError):
                return Response(
                    {"detail": "rate_limit_per_minute must be a positive integer or null."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if normalized_rate_limit <= 0:
                return Response(
                    {"detail": "rate_limit_per_minute must be greater than zero."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

        control = _get_service_admin_control(service_name)
        before_snapshot = _serialize_service_admin_control(control)
        control.rate_limit_per_minute = normalized_rate_limit
        control.updated_by = request.user if request.user.is_authenticated else None
        control.save(update_fields=["rate_limit_per_minute", "updated_by", "updated_at"])
        sync_service_admin_control_to_redis(control)
        log_audit_event(
            request=request,
            action_code="auth.service_control.rate_limit.update",
            target_entity="ServiceAdminControl",
            target_id=service_name,
            changes_json=build_changes(before_snapshot, _serialize_service_admin_control(control)),
        )
        return Response(
            {
                "service_name": service_name,
                "admin_control": _serialize_service_admin_control(control),
            }
        )


class ServiceStatusView(AdminProtectedAPIView):
    def put(self, request, service_name):
        is_enabled = request.data.get("is_enabled")
        if not isinstance(is_enabled, bool):
            return Response(
                {"detail": "is_enabled must be a boolean."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if service_name == SERVICE_NAME and not is_enabled:
            return Response(
                {"detail": "auth-service cannot be disabled from the admin control plane."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        control = _get_service_admin_control(service_name)
        before_snapshot = _serialize_service_admin_control(control)
        control.is_enabled = is_enabled
        control.updated_by = request.user if request.user.is_authenticated else None
        control.save(update_fields=["is_enabled", "updated_by", "updated_at"])
        sync_service_admin_control_to_redis(control)
        log_audit_event(
            request=request,
            action_code="auth.service_control.status.update",
            target_entity="ServiceAdminControl",
            target_id=service_name,
            changes_json=build_changes(before_snapshot, _serialize_service_admin_control(control)),
        )
        return Response(
            {
                "service_name": service_name,
                "admin_control": _serialize_service_admin_control(control),
            }
        )
