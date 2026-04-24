from __future__ import annotations

import json
import socket
import time
from datetime import timedelta, timezone as datetime_timezone
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from django.conf import settings
from django.db import connection
from django.db.models import Count, Max
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import AuditLog, AuthAnalyticsSnapshot, User
from .permissions import IsAdmin

SERVICE_NAME = "auth-service"
SERVICE_DOMAIN = "auth"
SERVICE_START_TIME = timezone.now()
REMOTE_UNAVAILABLE_STATUS = "unavailable"
DEFAULT_REMOTE_TIMEOUT_SECONDS = 1.5
ANALYTICS_SNAPSHOT_KEY = "admin_dashboard_summary"
ANALYTICS_SNAPSHOT_WINDOW = "default"
ONLINE_ACTIVITY_WINDOW = timedelta(minutes=15)
SNAPSHOT_STALE_AFTER = timedelta(minutes=30)
ADMIN_SUMMARY_STALE_AFTER = timedelta(minutes=5)
ADMIN_LOGS_SUMMARY_STALE_AFTER = timedelta(minutes=1)
SECURITY_ALERT_WINDOW = timedelta(minutes=15)
SECURITY_FAILURE_BURST_THRESHOLD = 5
USAGE_WINDOWS = {
    "24h": timedelta(hours=24),
    "7d": timedelta(days=7),
}
LOGIN_WINDOWS = {
    "1h": timedelta(hours=1),
    "24h": timedelta(hours=24),
}
USER_RECENTLY_CREATED_WINDOW = timedelta(days=7)
FEEDBACK_UPSTREAM_UNAVAILABLE_METRICS = (
    {
        "field": "oldest_pending_feedback_age_seconds",
        "reason": "Feedback-service monitoring summary does not expose pending queue age.",
    },
    {
        "field": "moderation_sla_breaches",
        "reason": "Feedback-service moderation SLA telemetry is not configured.",
    },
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
PIPELINE_TELEMETRY_UNAVAILABLE_REASON = (
    "Pipeline telemetry is not configured in the current admin control plane."
)
PIPELINE_REMEDIATION_UNAVAILABLE_REASON = (
    "Pipeline remediation actions are not implemented in the auth-service control plane."
)
SERVICE_CONTROL_UNAVAILABLE_REASON = (
    "Service control actions are not implemented in the auth-service control plane."
)
SERVICE_CONTROL_ACTION_NAMES = (
    "enable",
    "disable",
    "rate_limit",
    "maintenance",
)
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
                "label": "Campaigns",
                "kind": "count",
                "path": "usage_counters.campaigns",
            },
            {
                "key": "activities_total",
                "label": "Activities",
                "kind": "count",
                "path": "usage_counters.activities",
            },
            {
                "key": "participants_total",
                "label": "Participants",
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
                "label": "Feedback Items",
                "kind": "count",
                "path": "usage_counters.feedback_items",
            },
            {
                "key": "pending_feedback_total",
                "label": "Pending Feedback",
                "kind": "count",
                "path": "domain_counts.moderation_state.pending",
            },
            {
                "key": "moderated_feedback_total",
                "label": "Moderated Feedback",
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
                "label": "Providers",
                "kind": "count",
                "path": "usage_counters.providers",
            },
            {
                "key": "active_providers_total",
                "label": "Active Providers",
                "kind": "count",
                "path": "usage_counters.active_providers",
            },
            {
                "key": "synced_providers_total",
                "label": "Synced Providers",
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
                "label": "Latest Model Available",
                "kind": "count",
                "path": "usage_counters.latest_model_available",
            },
            {
                "key": "available_models",
                "label": "Available Models",
                "kind": "count",
                "path": "domain_counts.model_inventory.available_models",
            },
            {
                "key": "supported_province_count",
                "label": "Supported Provinces",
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
                "label": "Recommendation Requests",
                "kind": "count",
                "path": "usage_counters.recommendation_requests",
            },
            {
                "key": "completed_requests",
                "label": "Completed Requests",
                "kind": "count",
                "path": "usage_counters.completed_requests",
            },
            {
                "key": "stored_recommendation_cards",
                "label": "Recommendation Cards",
                "kind": "count",
                "path": "usage_counters.stored_recommendation_cards",
            },
        ),
    },
)


def _format_timestamp(value):
    if value is None:
        return None

    if timezone.is_naive(value):
        value = timezone.make_aware(value, datetime_timezone.utc)

    return value.astimezone(datetime_timezone.utc).isoformat().replace("+00:00", "Z")


def _round_ratio(numerator, denominator):
    if not denominator:
        return None
    return round(numerator / denominator, 4)



def _get_nested_value(payload, path, default=None):
    current_value = payload
    for segment in path.split("."):
        if not isinstance(current_value, dict) or segment not in current_value:
            return default
        current_value = current_value[segment]
    return current_value



def _coerce_aware_datetime(value):
    if isinstance(value, str):
        value = parse_datetime(value)

    if value is None:
        return None

    if timezone.is_naive(value):
        value = timezone.make_aware(value, datetime_timezone.utc)

    return value.astimezone(datetime_timezone.utc)



def _build_response_stale_after(generated_at, stale_after_delta):
    normalized_generated_at = _coerce_aware_datetime(generated_at)
    if normalized_generated_at is None:
        return None

    return _format_timestamp(normalized_generated_at + stale_after_delta)



def _normalize_health_state(raw_status, *, reachable=True):
    if not reachable:
        return "critical"

    normalized_status = str(raw_status or "unknown").strip().lower()
    if normalized_status == "healthy":
        return "healthy"
    if normalized_status in {"degraded", "warning"}:
        return "degraded"
    if normalized_status in {"critical", "unhealthy", REMOTE_UNAVAILABLE_STATUS, "error"}:
        return "critical"
    return "unknown"



def _build_reachability(is_available):
    return "reachable" if is_available else "unreachable"



def _extract_issue_identity(issue):
    if isinstance(issue, dict):
        code = issue.get("code") or issue.get("issue_code")
        message = issue.get("message")
    else:
        code = None
        message = str(issue)

    normalized_code = str(code or "").strip().lower()
    normalized_message = str(message or "").strip()
    return normalized_code, normalized_message



def _extract_issue_services(issue):
    if not isinstance(issue, dict):
        return []

    affected_services = []
    for field_name in ("service_name", "service"):
        field_value = issue.get(field_name)
        if isinstance(field_value, str) and field_value.strip():
            affected_services.append(field_value.strip())

    existing_affected_services = issue.get("affected_services")
    if isinstance(existing_affected_services, list):
        for service_name in existing_affected_services:
            if isinstance(service_name, str) and service_name.strip():
                affected_services.append(service_name.strip())

    return affected_services



def _deduplicate_telemetry_warnings(raw_issues):
    deduplicated_issues: list[dict[str, Any]] = []
    issues_by_identity: dict[object, dict[str, Any]] = {}

    for raw_issue in raw_issues or []:
        issue: dict[str, Any] = (
            dict(raw_issue)
            if isinstance(raw_issue, dict)
            else {"message": str(raw_issue)}
        )
        issue_code, issue_message = _extract_issue_identity(issue)
        if not issue_code and not issue_message:
            issue_key: object = json.dumps(
                issue,
                sort_keys=True,
                separators=(",", ":"),
                default=str,
            )
        else:
            issue_key = (issue_code, issue_message)

        canonical_issue = issues_by_identity.get(issue_key)
        if canonical_issue is None:
            canonical_issue = dict(issue)
            raw_issue_code = issue.get("code") or issue.get("issue_code")
            if issue_code and not canonical_issue.get("code") and isinstance(raw_issue_code, str):
                canonical_issue["code"] = raw_issue_code
            if issue_message and not canonical_issue.get("message"):
                canonical_issue["message"] = issue_message
            issues_by_identity[issue_key] = canonical_issue
            deduplicated_issues.append(canonical_issue)

        affected_services = sorted(
            {
                *(_extract_issue_services(canonical_issue)),
                *(_extract_issue_services(issue)),
            }
        )
        if affected_services:
            canonical_issue["affected_services"] = [
                service_name for service_name in affected_services
            ]
            canonical_issue.pop("service_name", None)
            canonical_issue.pop("service", None)

    return deduplicated_issues



def _prune_admin_aggregate_value(value):
    if isinstance(value, dict):
        pruned_mapping: dict[str, Any] = {}
        for key, nested_value in value.items():
            pruned_value = _prune_admin_aggregate_value(nested_value)
            if pruned_value is None:
                continue
            pruned_mapping[key] = pruned_value
        return pruned_mapping or None

    if isinstance(value, list):
        pruned_items: list[Any] = []
        for nested_value in value:
            pruned_value = _prune_admin_aggregate_value(nested_value)
            if pruned_value is None:
                continue
            pruned_items.append(pruned_value)
        return pruned_items or None

    if value is None:
        return None

    if isinstance(value, str):
        if not value.strip() or value == "Unavailable":
            return None
        return value

    return value



def _build_admin_response_envelope(
    payload,
    *,
    status,
    generated_at,
    stale_after_delta,
    partial_data,
    unavailable_dependencies,
):
    normalized_generated_at = _coerce_aware_datetime(generated_at) or timezone.now()
    payload_with_metadata: dict[str, Any] = dict(payload)
    payload_with_metadata["generated_at"] = _format_timestamp(normalized_generated_at)

    payload_issues = payload_with_metadata.get("issues") or {}
    if isinstance(payload_issues, dict):
        payload_with_metadata["issues"] = {
            "errors": _deduplicate_telemetry_warnings(payload_issues.get("errors") or []),
            "warnings": _deduplicate_telemetry_warnings(payload_issues.get("warnings") or []),
        }

    pruned_payload = _prune_admin_aggregate_value(payload_with_metadata)
    if not isinstance(pruned_payload, dict):
        pruned_payload = {}
    pruned_payload["status"] = payload.get("status", status)
    pruned_payload["generated_at"] = payload_with_metadata["generated_at"]

    response_payload: dict[str, Any] = dict(pruned_payload)
    response_payload.update(
        {
            "status": status,
            "generated_at": payload_with_metadata["generated_at"],
            "stale_after": _build_response_stale_after(
                normalized_generated_at,
                stale_after_delta,
            ),
            "partial_data": bool(partial_data),
            "unavailable_dependencies": list(
                dict.fromkeys(
                    dependency
                    for dependency in unavailable_dependencies
                    if dependency
                )
            ),
            "data": pruned_payload,
        }
    )
    return response_payload



def _build_empty_role_counts(value=None):
    return {
        "admin": value,
        "local_government": value,
        "civilian": value,
    }



def _build_empty_action_metrics(value=None):
    return {
        field_name: value
        for field_name in AUTH_USAGE_ACTION_FIELDS
    }



def _build_empty_severity_counts(value=None):
    return {
        "critical": value,
        "high": value,
        "medium": value,
        "low": value,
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



def _visible_users():
    return User.objects.filter(deleted_at__isnull=True)



def _build_auth_domain_counts():
    users = _visible_users()
    total_users = users.count()
    active_users = users.filter(status=User.Status.ACTIVE).count()
    admin_users = users.filter(role=User.Role.ADMIN).count()
    local_government_users = users.filter(role=User.Role.LOCAL_GOV).count()
    civilian_users = users.filter(role=User.Role.CIVILIAN).count()
    audit_log_count = AuditLog.objects.count()

    return {
        "users": total_users,
        "active_users": active_users,
        "admins": admin_users,
        "local_government_users": local_government_users,
        "civilians": civilian_users,
        "audit_logs": audit_log_count,
    }



def _build_placeholder_auth_domain_counts():
    return {
        "users": None,
        "active_users": None,
        "admins": None,
        "local_government_users": None,
        "civilians": None,
        "audit_logs": None,
    }



def _build_auth_domain_breakdown():
    users = _visible_users()
    return {
        "users_by_role": {
            "admin": users.filter(role=User.Role.ADMIN).count(),
            "local_government": users.filter(role=User.Role.LOCAL_GOV).count(),
            "civilian": users.filter(role=User.Role.CIVILIAN).count(),
        },
        "users_by_status": {
            "active": users.filter(status=User.Status.ACTIVE).count(),
            "inactive": users.filter(status=User.Status.INACTIVE).count(),
            "suspended": users.filter(status=User.Status.SUSPENDED).count(),
        },
    }



def _build_placeholder_auth_domain_breakdown():
    return {
        "users_by_role": {
            "admin": None,
            "local_government": None,
            "civilian": None,
        },
        "users_by_status": {
            "active": None,
            "inactive": None,
            "suspended": None,
        },
    }



def _build_placeholder_user_administration_summary(generated_at=None):
    generated_at = generated_at or timezone.now()
    recent_window_start = generated_at - USER_RECENTLY_CREATED_WINDOW
    return {
        "status": "unknown",
        "source": "auth_user_model",
        "totals": {
            "total_users": None,
            "active_users": None,
            "inactive_users": None,
            "suspended_users": None,
            "locked_users": None,
        },
        "counts_by_role": _build_empty_role_counts(),
        "recently_created_users": {
            "window": "7d",
            "started_at": _format_timestamp(recent_window_start),
            "ended_at": _format_timestamp(generated_at),
            "count": None,
        },
        "issues": {
            "errors": [],
            "warnings": [],
        },
        "generated_at": _format_timestamp(generated_at),
    }



def build_user_administration_summary(generated_at=None):
    generated_at = generated_at or timezone.now()
    recent_window_start = generated_at - USER_RECENTLY_CREATED_WINDOW
    summary = _build_placeholder_user_administration_summary(generated_at)

    try:
        domain_breakdown = _build_auth_domain_breakdown()
        role_counts = domain_breakdown["users_by_role"]
        status_counts = domain_breakdown["users_by_status"]
        summary.update(
            {
                "status": "healthy",
                "totals": {
                    "total_users": _visible_users().count(),
                    "active_users": status_counts["active"],
                    "inactive_users": status_counts["inactive"],
                    "suspended_users": status_counts["suspended"],
                    "locked_users": _visible_users().filter(
                        locked_until__gt=generated_at
                    ).count(),
                },
                "counts_by_role": role_counts,
                "recently_created_users": {
                    "window": "7d",
                    "started_at": _format_timestamp(recent_window_start),
                    "ended_at": _format_timestamp(generated_at),
                    "count": _visible_users().filter(
                        created_at__gte=recent_window_start
                    ).count(),
                },
            }
        )
    except Exception as exc:
        summary["status"] = "degraded"
        summary["issues"]["errors"].append(
            {
                "code": "user_administration_summary_aggregation_failed",
                "message": str(exc),
            }
        )

    return summary



def _build_placeholder_feedback_moderation_summary(generated_at=None):
    generated_at = generated_at or timezone.now()
    return {
        "status": "critical",
        "source": "remote_feedback_monitoring_summary",
        "moderation_counts": {
            "pending": None,
            "approved": None,
            "rejected": None,
            "canceled": None,
            "hidden": None,
            "moderated": None,
        },
        "totals": {
            "feedback_items": None,
            "comments": None,
            "attachments": None,
            "likes": None,
        },
        "upstream": {
            "available": False,
            "reachability": "unreachable",
            "health_state": "critical",
            "status": "critical",
            "latency_ms": None,
            "fetched_at": None,
            "reported_generated_at": None,
            "reported_last_updated_at": None,
            "source": "remote_monitoring_summary",
            "error": None,
        },
        "unavailable_metrics": [
            dict(metric) for metric in FEEDBACK_UPSTREAM_UNAVAILABLE_METRICS
        ],
        "issues": {
            "errors": [],
            "warnings": [],
        },
        "generated_at": _format_timestamp(generated_at),
    }



def build_feedback_moderation_summary(generated_at=None, request=None):
    generated_at = generated_at or timezone.now()
    summary = _build_placeholder_feedback_moderation_summary(generated_at)
    remote_entry = _fetch_remote_service_summary(
        _get_remote_service_config("feedback-service"),
        request=request,
    )
    payload = remote_entry.get("summary") or {}
    payload_issues = payload.get("issues") or {}
    summary["upstream"].update(
        {
            "available": remote_entry.get("available", False),
            "reachability": remote_entry.get("reachability", "unreachable"),
            "health_state": remote_entry.get("health_state", "critical"),
            "status": remote_entry.get("status", "critical"),
            "latency_ms": remote_entry.get("latency_ms"),
            "fetched_at": remote_entry.get("fetched_at"),
            "reported_generated_at": payload.get("generated_at"),
            "reported_last_updated_at": payload.get("last_updated_at"),
            "source": remote_entry.get("source", "remote_monitoring_summary"),
            "error": remote_entry.get("error"),
        }
    )

    if not remote_entry.get("available"):
        summary["issues"]["errors"].append(
            {
                "code": "feedback_moderation_summary_unavailable",
                "message": "Failed to fetch feedback moderation summary from feedback-service.",
                "details": remote_entry.get("error"),
            }
        )
        return summary

    domain_counts = payload.get("domain_counts") or {}
    moderation_state = domain_counts.get("moderation_state") or {}
    usage_counters = payload.get("usage_counters") or {}
    summary["status"] = remote_entry.get(
        "health_state",
        _normalize_health_state(payload.get("status")),
    )
    summary["moderation_counts"] = {
        "pending": moderation_state.get("pending"),
        "approved": moderation_state.get("approved"),
        "rejected": moderation_state.get("rejected"),
        "canceled": moderation_state.get("canceled"),
        "hidden": moderation_state.get("hidden"),
        "moderated": moderation_state.get("moderated"),
    }
    summary["totals"] = {
        "feedback_items": usage_counters.get("feedback_items"),
        "comments": usage_counters.get("comments"),
        "attachments": usage_counters.get("attachments"),
        "likes": usage_counters.get("likes"),
    }
    summary["issues"] = {
        "errors": list(payload_issues.get("errors") or []),
        "warnings": list(payload_issues.get("warnings") or []),
    }

    for field_name, field_value in summary["moderation_counts"].items():
        if field_value is None:
            summary["unavailable_metrics"].append(
                {
                    "field": f"moderation_counts.{field_name}",
                    "reason": "Feedback-service monitoring summary did not provide this moderation count.",
                }
            )

    for field_name, field_value in summary["totals"].items():
        if field_value is None:
            summary["unavailable_metrics"].append(
                {
                    "field": f"totals.{field_name}",
                    "reason": "Feedback-service monitoring summary did not provide this usage total.",
                }
            )

    return summary



def _build_audit_overview():
    login_related_logs = AuditLog.objects.filter(
        action_code__in=[
            "auth.login.success",
            "auth.login.failure",
            "auth.logout",
        ]
    )

    return {
        "total_logs": AuditLog.objects.count(),
        "login_success_logs": AuditLog.objects.filter(
            action_code="auth.login.success"
        ).count(),
        "login_failure_logs": AuditLog.objects.filter(
            action_code="auth.login.failure"
        ).count(),
        "logout_logs": AuditLog.objects.filter(action_code="auth.logout").count(),
        "latest_log_at": _format_timestamp(
            AuditLog.objects.aggregate(value=Max("created_at"))["value"]
        ),
        "latest_login_activity_at": _format_timestamp(
            login_related_logs.aggregate(value=Max("created_at"))["value"]
        ),
    }



def _build_placeholder_audit_overview():
    return {
        "total_logs": None,
        "login_success_logs": None,
        "login_failure_logs": None,
        "logout_logs": None,
        "latest_log_at": None,
        "latest_login_activity_at": None,
    }



def _append_query_string(url, query_string):
    if not query_string:
        return url

    separator = "&" if "?" in url else "?"
    return f"{url}{separator}{query_string}"



def _filter_audit_log_queryset(queryset, request=None):
    if request is None:
        return queryset

    params = request.query_params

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
        if parsed_created_from is not None:
            queryset = queryset.filter(created_at__gte=parsed_created_from)

    created_to = params.get("created_to")
    if created_to:
        parsed_created_to = parse_datetime(created_to)
        if parsed_created_to is not None:
            queryset = queryset.filter(created_at__lte=parsed_created_to)

    return queryset



def _serialize_audit_log_record(audit_log):
    return {
        "id": str(audit_log.id),
        "service_name": audit_log.service_name,
        "actor_id": str(audit_log.actor_id) if audit_log.actor_id else None,
        "action_code": audit_log.action_code,
        "target_entity": audit_log.target_entity,
        "target_id": audit_log.target_id,
        "changes_json": audit_log.changes_json or {},
        "ip_address": audit_log.ip_address,
        "created_at": _format_timestamp(audit_log.created_at),
    }



def _normalize_remote_audit_log_records(records, fallback_service_name):
    normalized_records = []

    for record in records:
        if not isinstance(record, dict):
            continue

        raw_created_at = record.get("created_at")
        parsed_created_at = parse_datetime(raw_created_at) if isinstance(raw_created_at, str) else None
        normalized_records.append(
            {
                "id": str(record.get("id")) if record.get("id") is not None else None,
                "service_name": record.get("service_name") or fallback_service_name,
                "actor_id": (
                    str(record.get("actor_id"))
                    if record.get("actor_id") is not None
                    else None
                ),
                "action_code": record.get("action_code"),
                "target_entity": record.get("target_entity"),
                "target_id": record.get("target_id"),
                "changes_json": (
                    record.get("changes_json")
                    if isinstance(record.get("changes_json"), dict)
                    else {}
                ),
                "ip_address": record.get("ip_address"),
                "created_at": (
                    _format_timestamp(parsed_created_at)
                    if parsed_created_at is not None
                    else raw_created_at
                ),
            }
        )

    return normalized_records



def _get_latest_audit_log_at(records):
    latest_created_at = None

    for record in records:
        raw_created_at = record.get("created_at")
        if not isinstance(raw_created_at, str):
            continue

        parsed_created_at = parse_datetime(raw_created_at)
        if parsed_created_at is None:
            continue

        if timezone.is_naive(parsed_created_at):
            parsed_created_at = timezone.make_aware(
                parsed_created_at,
                datetime_timezone.utc,
            )
        else:
            parsed_created_at = parsed_created_at.astimezone(datetime_timezone.utc)

        if latest_created_at is None or parsed_created_at > latest_created_at:
            latest_created_at = parsed_created_at

    return _format_timestamp(latest_created_at)



def _build_local_audit_log_source_entry(request=None, service_name=SERVICE_NAME, service_domain=SERVICE_DOMAIN):
    queryset = _filter_audit_log_queryset(
        AuditLog.objects.filter(service_name=service_name).order_by("-created_at"),
        request=request,
    )
    records = [_serialize_audit_log_record(audit_log) for audit_log in queryset]
    fetched_at = timezone.now()

    return {
        "service_name": service_name,
        "service_domain": service_domain,
        "available": True,
        "status": "healthy",
        "records": records,
        "record_count": len(records),
        "latency_ms": None,
        "fetched_at": _format_timestamp(fetched_at),
        "source": "materialized_local_audit_logs",
        "error": None,
    }



def _build_remote_audit_failure_entry(service_name, service_domain, error, latency_ms=None):
    return {
        "service_name": service_name,
        "service_domain": service_domain,
        "available": False,
        "status": REMOTE_UNAVAILABLE_STATUS,
        "records": [],
        "record_count": 0,
        "latency_ms": latency_ms,
        "fetched_at": _format_timestamp(timezone.now()),
        "source": "remote_audit_logs",
        "error": error,
    }



def _build_audit_source_metadata(source_entry):
    return {
        "service_name": source_entry.get("service_name"),
        "service_domain": source_entry.get("service_domain"),
        "available": source_entry.get("available", False),
        "status": source_entry.get("status", "unknown"),
        "record_count": source_entry.get("record_count"),
        "latency_ms": source_entry.get("latency_ms"),
        "fetched_at": source_entry.get("fetched_at"),
        "source": source_entry.get("source", "unknown"),
        "error": source_entry.get("error"),
    }



def _build_audit_log_dedup_key(record):
    service_name = record.get("service_name")
    record_id = record.get("id")
    if service_name and record_id:
        return ("service_record", service_name, record_id)

    changes_json = record.get("changes_json")
    changes_signature = json.dumps(
        changes_json,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )

    return (
        "content_signature",
        service_name,
        record.get("created_at"),
        record.get("action_code"),
        record.get("actor_id"),
        record.get("target_entity"),
        record.get("target_id"),
        record.get("ip_address"),
        changes_signature,
    )



def _deduplicate_audit_log_records(records):
    deduplicated_records = []
    seen_keys = set()
    duplicate_count = 0

    for record in records:
        dedup_key = _build_audit_log_dedup_key(record)
        if dedup_key in seen_keys:
            duplicate_count += 1
            continue

        seen_keys.add(dedup_key)
        deduplicated_records.append(record)

    return deduplicated_records, duplicate_count



def _build_placeholder_online_user_analytics():
    return {
        "status": "unknown",
        "activity_window_minutes": int(ONLINE_ACTIVITY_WINDOW.total_seconds() // 60),
        "approximate_online_users": None,
        "users_by_role": _build_empty_role_counts(),
        "estimated_from": "user.last_login_with_recent_logout_suppression",
        "confidence": "low",
        "latest_activity_at": None,
    }



def _build_placeholder_usage_metrics():
    return {
        "status": "unknown",
        "service_domain": SERVICE_DOMAIN,
        "source": "unavailable",
        "windows": {
            window_label: {
                "started_at": None,
                "ended_at": None,
                "authentication": _build_empty_action_metrics(),
            }
            for window_label in USAGE_WINDOWS
        },
        "totals": {
            "total_users": None,
            "active_users": None,
            "admin_users": None,
            "local_government_users": None,
            "civilian_users": None,
            "audit_logs": None,
        },
    }



def _build_placeholder_login_summary():
    return {
        "status": "unknown",
        "source": "unavailable",
        "windows": {
            window_label: {
                "started_at": None,
                "ended_at": None,
                "success_count": None,
                "failure_count": None,
                "total_attempts": None,
                "success_rate": None,
                "failure_rate": None,
            }
            for window_label in LOGIN_WINDOWS
        },
        "latest_success_at": None,
        "latest_failure_at": None,
    }



def _build_placeholder_security_alerts():
    return {
        "status": "unknown",
        "source": "unavailable",
        "window_minutes": int(SECURITY_ALERT_WINDOW.total_seconds() // 60),
        "thresholds": {
            "login_failure_burst_count": SECURITY_FAILURE_BURST_THRESHOLD,
        },
        "total_open_alerts": None,
        "counts_by_severity": _build_empty_severity_counts(),
        "recent_alerts": [],
        "latest_security_event_at": None,
    }



def _build_request_metrics_placeholder():
    return {
        "status": "placeholder",
        "source": "telemetry_not_configured",
        "window": "24h",
        "total_requests": None,
        "request_rate_per_minute": None,
        "notes": [
            "Auth-service does not have live request telemetry configured yet.",
        ],
    }



def _build_error_metrics_placeholder():
    return {
        "status": "placeholder",
        "source": "telemetry_not_configured",
        "window": "24h",
        "total_errors": None,
        "error_rate": None,
        "top_error_codes": [],
        "notes": [
            "Auth-service does not have live error telemetry configured yet.",
        ],
    }



def _query_prometheus(query):
    prometheus_url = getattr(settings, "PROMETHEUS_URL", "http://prometheus:9090").rstrip("/")
    query_url = f"{prometheus_url}/api/v1/query?{urlencode({'query': query})}"
    upstream_request = Request(
        query_url,
        method="GET",
        headers={"Accept": "application/json"},
    )

    with urlopen(upstream_request, timeout=_get_remote_timeout_seconds()) as response:
        payload = json.loads(response.read().decode("utf-8"))

    if payload.get("status") != "success":
        raise ValueError(payload.get("error") or "Prometheus query failed.")

    data = payload.get("data") or {}
    result = data.get("result") or []
    if not isinstance(result, list):
        raise ValueError("Prometheus returned an invalid query result.")
    return result



def _extract_prometheus_scalar(result, default=0.0):
    if not result:
        return default

    value = result[0].get("value") if isinstance(result[0], dict) else None
    if not isinstance(value, list) or len(value) < 2:
        return default

    try:
        return float(value[1])
    except (TypeError, ValueError):
        return default



def _build_request_metrics():
    window = "24h"
    total_query = (
        'sum(increase(django_http_requests_total_by_method_total{job="auth-service"}[24h]))'
    )
    rate_query = (
        'sum(rate(django_http_requests_total_by_method_total{job="auth-service"}[5m])) * 60'
    )

    try:
        total_requests = _extract_prometheus_scalar(_query_prometheus(total_query))
        request_rate_per_minute = _extract_prometheus_scalar(_query_prometheus(rate_query))
    except Exception as exc:
        return {
            **_build_request_metrics_placeholder(),
            "status": "unavailable",
            "source": "prometheus_query",
            "notes": [
                f"Prometheus request telemetry query failed: {exc}",
            ],
        }

    return {
        "status": "healthy",
        "source": "prometheus",
        "window": window,
        "total_requests": int(round(total_requests)),
        "request_rate_per_minute": round(request_rate_per_minute, 4),
        "notes": [],
    }



def _build_error_metrics(total_requests=None):
    window = "24h"
    total_error_query = (
        'sum(increase(django_http_responses_total_by_status_total{job="auth-service",status=~"4..|5.."}[24h]))'
    )
    top_error_codes_query = (
        'topk(5, sum by (status) (increase(django_http_responses_total_by_status_total{job="auth-service",status=~"4..|5.."}[24h])))'
    )

    try:
        total_errors = _extract_prometheus_scalar(_query_prometheus(total_error_query))
        top_error_results = _query_prometheus(top_error_codes_query)
    except Exception as exc:
        return {
            **_build_error_metrics_placeholder(),
            "status": "unavailable",
            "source": "prometheus_query",
            "notes": [
                f"Prometheus error telemetry query failed: {exc}",
            ],
        }

    denominator = total_requests if total_requests is not None else 0
    error_rate = _round_ratio(total_errors, denominator) if denominator else 0.0
    top_error_codes = []
    for result in top_error_results:
        metric = result.get("metric") if isinstance(result, dict) else None
        status_code = metric.get("status") if isinstance(metric, dict) else None
        if status_code:
            top_error_codes.append(str(status_code))

    return {
        "status": "healthy",
        "source": "prometheus",
        "window": window,
        "total_errors": int(round(total_errors)),
        "error_rate": error_rate,
        "top_error_codes": top_error_codes,
        "notes": [],
    }



def _build_placeholder_snapshot_metadata():
    return {
        "available": False,
        "snapshot_key": ANALYTICS_SNAPSHOT_KEY,
        "window_label": ANALYTICS_SNAPSHOT_WINDOW,
        "generated_at": None,
        "coverage_started_at": None,
        "coverage_ended_at": None,
        "source": "unavailable",
        "is_stale": None,
    }



def _build_placeholder_auth_analytics():
    return {
        "status": "unknown",
        "snapshot": _build_placeholder_snapshot_metadata(),
        "online_users": _build_placeholder_online_user_analytics(),
        "usage_metrics": _build_placeholder_usage_metrics(),
        "login_summary": _build_placeholder_login_summary(),
        "security_alerts": _build_placeholder_security_alerts(),
        "request_metrics": _build_request_metrics_placeholder(),
        "error_metrics": _build_error_metrics_placeholder(),
        "warnings": [
            {
                "code": "analytics_unavailable",
                "message": "Analytics data is unavailable because aggregation could not be completed.",
            }
        ],
    }



def _get_latest_auth_domain_update():
    users = _visible_users()
    timestamps = [
        users.aggregate(value=Max("updated_at"))["value"],
        users.aggregate(value=Max("last_login"))["value"],
        AuditLog.objects.aggregate(value=Max("created_at"))["value"],
    ]
    available_timestamps = [value for value in timestamps if value is not None]
    return max(available_timestamps) if available_timestamps else None



def _build_action_count_metrics(started_at):
    action_code_to_field = {
        action_code: field_name
        for field_name, action_code in AUTH_USAGE_ACTION_FIELDS.items()
    }
    metrics = _build_empty_action_metrics(0)

    rows = (
        AuditLog.objects.filter(
            created_at__gte=started_at,
            action_code__in=action_code_to_field.keys(),
        )
        .values("action_code")
        .annotate(total=Count("id"))
    )

    for row in rows:
        field_name = action_code_to_field[row["action_code"]]
        metrics[field_name] = row["total"]

    return metrics



def _build_online_user_analytics(generated_at):
    window_start = generated_at - ONLINE_ACTIVITY_WINDOW
    recent_logout_map = {
        row["actor_id"]: row["latest_logout_at"]
        for row in (
            AuditLog.objects.filter(
                action_code="auth.logout",
                actor_id__isnull=False,
                created_at__gte=window_start,
            )
            .values("actor_id")
            .annotate(latest_logout_at=Max("created_at"))
        )
    }

    users_by_role = {
        "admin": 0,
        "local_government": 0,
        "civilian": 0,
    }
    approximate_online_users = 0

    recent_users = _visible_users().filter(last_login__gte=window_start).only("id", "role", "last_login")
    for user in recent_users:
        latest_logout_at = recent_logout_map.get(user.id)
        if latest_logout_at and latest_logout_at >= user.last_login:
            continue

        approximate_online_users += 1
        if user.role == User.Role.ADMIN:
            users_by_role["admin"] += 1
        elif user.role == User.Role.LOCAL_GOV:
            users_by_role["local_government"] += 1
        else:
            users_by_role["civilian"] += 1

    latest_login_at = _visible_users().filter(last_login__gte=window_start).aggregate(value=Max("last_login"))["value"]
    latest_logout_at = AuditLog.objects.filter(
        action_code="auth.logout",
        created_at__gte=window_start,
    ).aggregate(value=Max("created_at"))["value"]
    latest_activity_at = max(
        [value for value in [latest_login_at, latest_logout_at] if value is not None],
        default=None,
    )

    return {
        "status": "healthy",
        "activity_window_minutes": int(ONLINE_ACTIVITY_WINDOW.total_seconds() // 60),
        "approximate_online_users": approximate_online_users,
        "users_by_role": users_by_role,
        "estimated_from": "user.last_login_with_recent_logout_suppression",
        "confidence": "medium",
        "latest_activity_at": _format_timestamp(latest_activity_at),
    }



def _build_usage_metrics(generated_at):
    windows = {}
    for window_label, window_delta in USAGE_WINDOWS.items():
        started_at = generated_at - window_delta
        windows[window_label] = {
            "started_at": _format_timestamp(started_at),
            "ended_at": _format_timestamp(generated_at),
            "authentication": _build_action_count_metrics(started_at),
        }

    return {
        "status": "healthy",
        "service_domain": SERVICE_DOMAIN,
        "source": "audit_log_aggregation_and_user_table",
        "windows": windows,
        "totals": {
            "total_users": _visible_users().count(),
            "active_users": _visible_users().filter(status=User.Status.ACTIVE).count(),
            "admin_users": _visible_users().filter(role=User.Role.ADMIN).count(),
            "local_government_users": _visible_users().filter(role=User.Role.LOCAL_GOV).count(),
            "civilian_users": _visible_users().filter(role=User.Role.CIVILIAN).count(),
            "audit_logs": AuditLog.objects.count(),
        },
    }



def _build_login_summary(generated_at):
    windows = {}
    for window_label, window_delta in LOGIN_WINDOWS.items():
        started_at = generated_at - window_delta
        success_count = AuditLog.objects.filter(
            action_code="auth.login.success",
            created_at__gte=started_at,
        ).count()
        failure_count = AuditLog.objects.filter(
            action_code="auth.login.failure",
            created_at__gte=started_at,
        ).count()
        total_attempts = success_count + failure_count

        windows[window_label] = {
            "started_at": _format_timestamp(started_at),
            "ended_at": _format_timestamp(generated_at),
            "success_count": success_count,
            "failure_count": failure_count,
            "total_attempts": total_attempts,
            "success_rate": _round_ratio(success_count, total_attempts),
            "failure_rate": _round_ratio(failure_count, total_attempts),
        }

    return {
        "status": "healthy",
        "source": "audit_log_aggregation",
        "windows": windows,
        "latest_success_at": _format_timestamp(
            AuditLog.objects.filter(action_code="auth.login.success").aggregate(value=Max("created_at"))["value"]
        ),
        "latest_failure_at": _format_timestamp(
            AuditLog.objects.filter(action_code="auth.login.failure").aggregate(value=Max("created_at"))["value"]
        ),
    }



def _build_failure_burst_entries(queryset, field_name, entity_key):
    rows = (
        queryset.exclude(**{f"{field_name}__isnull": True})
        .exclude(**{field_name: ""})
        .values(field_name)
        .annotate(
            failure_count=Count("id"),
            latest_detected_at=Max("created_at"),
        )
        .filter(failure_count__gte=SECURITY_FAILURE_BURST_THRESHOLD)
        .order_by("-failure_count", f"-{field_name}")[:5]
    )

    return [
        {
            entity_key: row[field_name],
            "failure_count": row["failure_count"],
            "latest_detected_at": _format_timestamp(row["latest_detected_at"]),
        }
        for row in rows
    ]



def _build_security_alerts(generated_at):
    window_start = generated_at - SECURITY_ALERT_WINDOW
    recent_failures = AuditLog.objects.filter(
        action_code="auth.login.failure",
        created_at__gte=window_start,
    )

    alerts = []
    counts_by_severity = {
        "critical": 0,
        "high": 0,
        "medium": 0,
        "low": 0,
    }

    recent_failure_bursts_by_ip = _build_failure_burst_entries(
        recent_failures,
        "ip_address",
        "ip_address",
    )
    if recent_failure_bursts_by_ip:
        counts_by_severity["medium"] += 1
        alerts.append(
            {
                "code": "login_failure_burst_by_ip",
                "severity": "medium",
                "status": "open",
                "window_minutes": int(SECURITY_ALERT_WINDOW.total_seconds() // 60),
                "threshold": SECURITY_FAILURE_BURST_THRESHOLD,
                "affected_entities": recent_failure_bursts_by_ip,
                "detected_at": max(
                    entry["latest_detected_at"]
                    for entry in recent_failure_bursts_by_ip
                    if entry["latest_detected_at"] is not None
                ),
            }
        )

    recent_failure_bursts_by_identity = _build_failure_burst_entries(
        recent_failures,
        "target_id",
        "identity",
    )
    if recent_failure_bursts_by_identity:
        counts_by_severity["medium"] += 1
        alerts.append(
            {
                "code": "login_failure_burst_by_identity",
                "severity": "medium",
                "status": "open",
                "window_minutes": int(SECURITY_ALERT_WINDOW.total_seconds() // 60),
                "threshold": SECURITY_FAILURE_BURST_THRESHOLD,
                "affected_entities": recent_failure_bursts_by_identity,
                "detected_at": max(
                    entry["latest_detected_at"]
                    for entry in recent_failure_bursts_by_identity
                    if entry["latest_detected_at"] is not None
                ),
            }
        )

    locked_accounts_count = _visible_users().filter(locked_until__gt=generated_at).count()
    if locked_accounts_count:
        counts_by_severity["high"] += 1
        alerts.append(
            {
                "code": "locked_accounts_present",
                "severity": "high",
                "status": "open",
                "window_minutes": None,
                "threshold": 1,
                "affected_entities": [
                    {
                        "locked_account_count": locked_accounts_count,
                    }
                ],
                "detected_at": _format_timestamp(generated_at),
            }
        )

    latest_security_event_at = max(
        [
            value
            for value in [
                recent_failures.aggregate(value=Max("created_at"))["value"],
                _visible_users().filter(locked_until__gt=generated_at).aggregate(value=Max("locked_until"))["value"],
            ]
            if value is not None
        ],
        default=None,
    )

    return {
        "status": "healthy",
        "source": "audit_log_aggregation_and_user_security_fields",
        "window_minutes": int(SECURITY_ALERT_WINDOW.total_seconds() // 60),
        "thresholds": {
            "login_failure_burst_count": SECURITY_FAILURE_BURST_THRESHOLD,
        },
        "total_open_alerts": len(alerts),
        "counts_by_severity": counts_by_severity,
        "recent_alerts": alerts,
        "latest_security_event_at": _format_timestamp(latest_security_event_at),
    }



def _get_latest_snapshot():
    return (
        AuthAnalyticsSnapshot.objects.filter(
            snapshot_key=ANALYTICS_SNAPSHOT_KEY,
            window_label=ANALYTICS_SNAPSHOT_WINDOW,
        )
        .order_by("-generated_at")
        .first()
    )



def _build_snapshot_metadata(generated_at):
    snapshot = _get_latest_snapshot()
    if snapshot is None:
        return _build_placeholder_snapshot_metadata(), None

    is_stale = None
    if snapshot.generated_at is not None:
        is_stale = (generated_at - snapshot.generated_at) > SNAPSHOT_STALE_AFTER

    metadata = {
        "available": True,
        "snapshot_key": snapshot.snapshot_key,
        "window_label": snapshot.window_label,
        "generated_at": _format_timestamp(snapshot.generated_at),
        "coverage_started_at": _format_timestamp(snapshot.coverage_started_at),
        "coverage_ended_at": _format_timestamp(snapshot.coverage_ended_at),
        "source": snapshot.source,
        "is_stale": is_stale,
    }
    return metadata, snapshot



def _build_snapshot_warnings(snapshot_metadata):
    if not snapshot_metadata["available"]:
        return [
            {
                "code": "analytics_snapshot_unavailable",
                "message": "Persisted auth analytics snapshot is not available yet; live aggregation is used instead.",
            }
        ]

    if snapshot_metadata["is_stale"]:
        return [
            {
                "code": "analytics_snapshot_stale",
                "message": "Persisted auth analytics snapshot is older than the preferred freshness window.",
            }
        ]

    return []



def _build_live_auth_analytics_payload(generated_at):
    request_metrics = _build_request_metrics()
    return {
        "online_users": _build_online_user_analytics(generated_at),
        "usage_metrics": _build_usage_metrics(generated_at),
        "login_summary": _build_login_summary(generated_at),
        "security_alerts": _build_security_alerts(generated_at),
        "request_metrics": request_metrics,
        "error_metrics": _build_error_metrics(request_metrics.get("total_requests")),
    }



def build_auth_dashboard_analytics_summary(generated_at=None):
    generated_at = generated_at or timezone.now()
    live_analytics = _build_live_auth_analytics_payload(generated_at)
    snapshot_metadata, snapshot = _build_snapshot_metadata(generated_at)
    warnings = _build_snapshot_warnings(snapshot_metadata)

    analytics = live_analytics
    if snapshot is not None and isinstance(snapshot.payload_json, dict):
        analytics = {
            "online_users": snapshot.payload_json.get(
                "online_users",
                live_analytics["online_users"],
            ),
            "usage_metrics": snapshot.payload_json.get(
                "usage_metrics",
                live_analytics["usage_metrics"],
            ),
            "login_summary": snapshot.payload_json.get(
                "login_summary",
                live_analytics["login_summary"],
            ),
            "security_alerts": snapshot.payload_json.get(
                "security_alerts",
                live_analytics["security_alerts"],
            ),
            "request_metrics": live_analytics["request_metrics"],
            "error_metrics": live_analytics["error_metrics"],
        }

    return {
        "status": "healthy",
        "snapshot": snapshot_metadata,
        **analytics,
        "warnings": warnings,
    }



def refresh_auth_analytics_snapshot(*, snapshot_key=ANALYTICS_SNAPSHOT_KEY, window_label=ANALYTICS_SNAPSHOT_WINDOW):
    generated_at = timezone.now()
    payload = _build_live_auth_analytics_payload(generated_at)
    coverage_started_at = generated_at - max(USAGE_WINDOWS.values())

    snapshot, _ = AuthAnalyticsSnapshot.objects.update_or_create(
        snapshot_key=snapshot_key,
        window_label=window_label,
        defaults={
            "source": "audit_log_aggregation_and_user_activity",
            "payload_json": payload,
            "coverage_started_at": coverage_started_at,
            "coverage_ended_at": generated_at,
        },
    )
    return snapshot



def build_auth_monitoring_summary():
    generated_at = timezone.now()
    database_dependency = _get_database_dependency()
    errors = []
    warnings = list(TELEMETRY_WARNINGS)
    auth_domain_counts = _build_placeholder_auth_domain_counts()
    domain_counts = _build_placeholder_auth_domain_breakdown()
    audit_overview = _build_placeholder_audit_overview()
    analytics = _build_placeholder_auth_analytics()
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
            auth_domain_counts = _build_auth_domain_counts()
            domain_counts = _build_auth_domain_breakdown()
            audit_overview = _build_audit_overview()
            analytics = build_auth_dashboard_analytics_summary(generated_at)
            warnings.extend(analytics.get("warnings", []))
            last_updated_at = _get_latest_auth_domain_update()
        except Exception as exc:
            summary_status = "degraded"
            errors.append(
                {
                    "code": "summary_aggregation_failed",
                    "message": str(exc),
                }
            )

    uptime_seconds = max(int((generated_at - SERVICE_START_TIME).total_seconds()), 0)
    return {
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
            },
        },
        "uptime": {
            "uptime_seconds": uptime_seconds,
            "started_at": _format_timestamp(SERVICE_START_TIME),
            "source": "process_start_time_approximation",
        },
        "usage_counters": auth_domain_counts,
        "domain_counts": domain_counts,
        "auth_domain_counts": auth_domain_counts,
        "audit_overview": audit_overview,
        "analytics": analytics,
        "issues": {
            "errors": errors,
            "warnings": warnings,
        },
        "last_updated_at": _format_timestamp(last_updated_at),
        "generated_at": _format_timestamp(generated_at),
    }



def build_admin_security_summary(generated_at=None):
    generated_at = generated_at or timezone.now()
    analytics = build_auth_dashboard_analytics_summary(generated_at)
    security_alerts = analytics.get("security_alerts") or _build_placeholder_security_alerts()
    warnings = list(analytics.get("warnings") or [])
    status = security_alerts.get("status", "unknown")

    if status == "unknown" and warnings:
        status = "degraded"

    return {
        "status": status,
        "snapshot": analytics.get("snapshot", _build_placeholder_snapshot_metadata()),
        "security_alerts": security_alerts,
        "login_summary": analytics.get("login_summary", _build_placeholder_login_summary()),
        "request_metrics": analytics.get(
            "request_metrics",
            _build_request_metrics_placeholder(),
        ),
        "error_metrics": analytics.get(
            "error_metrics",
            _build_error_metrics_placeholder(),
        ),
        "issues": {
            "errors": [],
            "warnings": warnings,
        },
        "generated_at": _format_timestamp(generated_at),
    }



def _get_remote_timeout_seconds():
    configured_timeout = getattr(
        settings,
        "ADMIN_MONITORING_REMOTE_TIMEOUT_SECONDS",
        DEFAULT_REMOTE_TIMEOUT_SECONDS,
    )
    try:
        timeout_seconds = float(configured_timeout)
    except (TypeError, ValueError):
        return DEFAULT_REMOTE_TIMEOUT_SECONDS
    return max(timeout_seconds, 0.1)



def _get_remote_service_configs():
    return (
        {
            "service_name": "campaign-service",
            "service_domain": "campaign",
            "url": getattr(
                settings,
                "ADMIN_MONITORING_CAMPAIGN_SUMMARY_URL",
                "http://campaign-service:8001/api/campaign/admin/monitoring-summary/",
            ),
            "audit_logs_url": getattr(
                settings,
                "ADMIN_AUDIT_CAMPAIGN_LOGS_URL",
                "http://campaign-service:8001/api/campaign/audit-logs/",
            ),
        },
        {
            "service_name": "feedback-service",
            "service_domain": "feedback",
            "url": getattr(
                settings,
                "ADMIN_MONITORING_FEEDBACK_SUMMARY_URL",
                "http://feedback-service:8003/api/feedback/admin/monitoring-summary/",
            ),
            "audit_logs_url": getattr(
                settings,
                "ADMIN_AUDIT_FEEDBACK_LOGS_URL",
                "http://feedback-service:8003/api/feedback/audit-logs/",
            ),
        },
        {
            "service_name": "weather-service",
            "service_domain": "weather",
            "url": getattr(
                settings,
                "ADMIN_MONITORING_WEATHER_SUMMARY_URL",
                "http://weather-service:8004/api/weather/admin/monitoring-summary/",
            ),
            "audit_logs_url": getattr(
                settings,
                "ADMIN_AUDIT_WEATHER_LOGS_URL",
                "http://weather-service:8004/api/weather/audit-logs/",
            ),
        },
        {
            "service_name": "forecast-service",
            "service_domain": "forecast",
            "url": getattr(
                settings,
                "ADMIN_MONITORING_FORECAST_SUMMARY_URL",
                "http://forecast-service:8002/api/forecast/admin/monitoring-summary/",
            ),
            "audit_logs_url": getattr(
                settings,
                "ADMIN_AUDIT_FORECAST_LOGS_URL",
                None,
            ),
        },
        {
            "service_name": "solutions-service",
            "service_domain": "solutions",
            "url": getattr(
                settings,
                "ADMIN_MONITORING_SOLUTIONS_SUMMARY_URL",
                "http://solutions-service:8006/api/solutions/admin/monitoring-summary/",
            ),
            "audit_logs_url": getattr(
                settings,
                "ADMIN_AUDIT_SOLUTIONS_LOGS_URL",
                "http://solutions-service:8006/api/solutions/audit-logs/",
            ),
        },
    )



def _get_remote_service_config(service_name):
    for service_config in _get_remote_service_configs():
        if service_config["service_name"] == service_name:
            return service_config

    raise KeyError(f"Unknown remote service config: {service_name}")



def _build_remote_failure_entry(service_name, service_domain, error, latency_ms=None):
    return {
        "service_name": service_name,
        "service_domain": service_domain,
        "available": False,
        "reachability": "unreachable",
        "health_state": "critical",
        "status": "critical",
        "summary": None,
        "error": error,
        "latency_ms": latency_ms,
        "fetched_at": _format_timestamp(timezone.now()),
        "source": "remote_monitoring_summary",
    }



def _build_forwarded_auth_headers(request=None):
    headers = {"Accept": "application/json"}
    if request is None:
        return headers

    authorization = request.headers.get("Authorization")
    if authorization:
        headers["Authorization"] = authorization

    access_token = request.COOKIES.get("access_token")
    if access_token:
        headers["Cookie"] = f"access_token={access_token}"

    return headers



def _fetch_remote_service_summary(service_config, request=None):
    service_name = service_config["service_name"]
    service_domain = service_config["service_domain"]
    started_at = time.perf_counter()
    upstream_request = Request(
        service_config["url"],
        method="GET",
        headers=_build_forwarded_auth_headers(request),
    )

    try:
        with urlopen(upstream_request, timeout=_get_remote_timeout_seconds()) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        latency_ms = round((time.perf_counter() - started_at) * 1000, 2)
        return _build_remote_failure_entry(
            service_name,
            service_domain,
            {
                "code": "remote_http_error",
                "message": f"Remote monitoring endpoint returned HTTP {exc.code}.",
                "http_status": exc.code,
            },
            latency_ms=latency_ms,
        )
    except (socket.timeout, TimeoutError) as exc:
        latency_ms = round((time.perf_counter() - started_at) * 1000, 2)
        return _build_remote_failure_entry(
            service_name,
            service_domain,
            {
                "code": "remote_timeout",
                "message": str(exc) or "Remote monitoring request timed out.",
            },
            latency_ms=latency_ms,
        )
    except URLError as exc:
        latency_ms = round((time.perf_counter() - started_at) * 1000, 2)
        reason = getattr(exc, "reason", exc)
        error_code = "remote_timeout" if isinstance(reason, socket.timeout) else "remote_unreachable"
        return _build_remote_failure_entry(
            service_name,
            service_domain,
            {
                "code": error_code,
                "message": str(reason),
            },
            latency_ms=latency_ms,
        )
    except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as exc:
        latency_ms = round((time.perf_counter() - started_at) * 1000, 2)
        return _build_remote_failure_entry(
            service_name,
            service_domain,
            {
                "code": "remote_invalid_payload",
                "message": str(exc),
            },
            latency_ms=latency_ms,
        )
    except Exception as exc:
        latency_ms = round((time.perf_counter() - started_at) * 1000, 2)
        return _build_remote_failure_entry(
            service_name,
            service_domain,
            {
                "code": "remote_fetch_failed",
                "message": str(exc),
            },
            latency_ms=latency_ms,
        )

    latency_ms = round((time.perf_counter() - started_at) * 1000, 2)
    service_identity = payload.get("service_identity") or {}
    health_state = _normalize_health_state(
        payload.get("status"),
        reachable=True,
    )
    return {
        "service_name": payload.get("service_name", service_name),
        "service_domain": service_identity.get("service_domain", service_domain),
        "available": True,
        "reachability": "reachable",
        "health_state": health_state,
        "status": health_state,
        "summary": payload,
        "error": None,
        "latency_ms": latency_ms,
        "fetched_at": _format_timestamp(timezone.now()),
        "source": "remote_monitoring_summary",
    }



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



def _fetch_remote_audit_logs(service_config, request=None):
    service_name = service_config["service_name"]
    service_domain = service_config["service_domain"]
    audit_logs_url = service_config.get("audit_logs_url")

    if not audit_logs_url:
        return _build_remote_audit_failure_entry(
            service_name,
            service_domain,
            {
                "code": "audit_logs_endpoint_missing",
                "message": "Remote audit logs endpoint is not configured for this service.",
            },
        )

    started_at = time.perf_counter()
    upstream_request = Request(
        _append_query_string(
            audit_logs_url,
            request.META.get("QUERY_STRING", "") if request is not None else "",
        ),
        method="GET",
        headers=_build_forwarded_auth_headers(request),
    )

    try:
        with urlopen(upstream_request, timeout=_get_remote_timeout_seconds()) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        latency_ms = round((time.perf_counter() - started_at) * 1000, 2)
        return _build_remote_audit_failure_entry(
            service_name,
            service_domain,
            {
                "code": "remote_http_error",
                "message": f"Remote audit logs endpoint returned HTTP {exc.code}.",
                "http_status": exc.code,
            },
            latency_ms=latency_ms,
        )
    except (socket.timeout, TimeoutError) as exc:
        latency_ms = round((time.perf_counter() - started_at) * 1000, 2)
        return _build_remote_audit_failure_entry(
            service_name,
            service_domain,
            {
                "code": "remote_timeout",
                "message": str(exc) or "Remote audit logs request timed out.",
            },
            latency_ms=latency_ms,
        )
    except URLError as exc:
        latency_ms = round((time.perf_counter() - started_at) * 1000, 2)
        reason = getattr(exc, "reason", exc)
        error_code = "remote_timeout" if isinstance(reason, socket.timeout) else "remote_unreachable"
        return _build_remote_audit_failure_entry(
            service_name,
            service_domain,
            {
                "code": error_code,
                "message": str(reason),
            },
            latency_ms=latency_ms,
        )
    except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as exc:
        latency_ms = round((time.perf_counter() - started_at) * 1000, 2)
        return _build_remote_audit_failure_entry(
            service_name,
            service_domain,
            {
                "code": "remote_invalid_payload",
                "message": str(exc),
            },
            latency_ms=latency_ms,
        )
    except Exception as exc:
        latency_ms = round((time.perf_counter() - started_at) * 1000, 2)
        return _build_remote_audit_failure_entry(
            service_name,
            service_domain,
            {
                "code": "remote_fetch_failed",
                "message": str(exc),
            },
            latency_ms=latency_ms,
        )

    if not isinstance(payload, list):
        latency_ms = round((time.perf_counter() - started_at) * 1000, 2)
        return _build_remote_audit_failure_entry(
            service_name,
            service_domain,
            {
                "code": "remote_invalid_payload",
                "message": "Remote audit logs endpoint did not return a list payload.",
            },
            latency_ms=latency_ms,
        )

    latency_ms = round((time.perf_counter() - started_at) * 1000, 2)
    records = _normalize_remote_audit_log_records(payload, service_name)
    return {
        "service_name": service_name,
        "service_domain": service_domain,
        "available": True,
        "status": "healthy",
        "records": records,
        "record_count": len(records),
        "latency_ms": latency_ms,
        "fetched_at": _format_timestamp(timezone.now()),
        "source": "remote_audit_logs",
        "error": None,
    }



def build_admin_centralized_logs_payload(request=None, include_records=True):
    generated_at = timezone.now()
    errors = []
    warnings = []
    source_entries = [
        _build_local_audit_log_source_entry(
            request=request,
            service_name=SERVICE_NAME,
            service_domain=SERVICE_DOMAIN,
        )
    ]
    for service_config in _get_remote_service_configs():
        source_entries.append(
            _build_local_audit_log_source_entry(
                request=request,
                service_name=service_config["service_name"],
                service_domain=service_config["service_domain"],
            )
        )

    all_records = []
    for source_entry in source_entries:
        all_records.extend(source_entry.get("records") or [])

    deduplicated_records, duplicate_count = _deduplicate_audit_log_records(all_records)
    deduplicated_records.sort(
        key=lambda record: record.get("created_at") or "",
        reverse=True,
    )
    status = _aggregate_availability_states(
        ["available" if source_entry.get("available") else REMOTE_UNAVAILABLE_STATUS for source_entry in source_entries]
    )
    available_source_count = sum(
        1 for source_entry in source_entries if source_entry.get("available")
    )
    unavailable_services = [
        source_entry["service_name"]
        for source_entry in source_entries
        if not source_entry.get("available")
    ]

    payload = {
        "status": status,
        "overview": {
            "status": status,
            "total_logs": len(deduplicated_records),
            "returned_logs": len(deduplicated_records) if include_records else 0,
            "source_count": len(source_entries),
            "available_source_count": available_source_count,
            "unavailable_source_count": len(source_entries) - available_source_count,
            "latest_log_at": _get_latest_audit_log_at(deduplicated_records),
            "duplicate_logs_removed": duplicate_count,
        },
        "records": deduplicated_records if include_records else [],
        "sources": [
            _build_audit_source_metadata(source_entry) for source_entry in source_entries
        ],
        "unavailable_services": unavailable_services,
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
        stale_after_delta=ADMIN_LOGS_SUMMARY_STALE_AFTER,
        partial_data=bool(unavailable_services),
        unavailable_dependencies=unavailable_services,
    )



def build_admin_logs_summary(request=None):
    generated_at = timezone.now()
    audit_overview = _build_placeholder_audit_overview()
    errors = []
    warnings = []

    try:
        audit_overview = _build_audit_overview()
    except Exception as exc:
        errors.append(
            {
                "code": "audit_overview_aggregation_failed",
                "message": str(exc),
            }
        )

    centralized_logs = build_admin_centralized_logs_payload(
        request=request,
        include_records=False,
    )
    if not isinstance(centralized_logs, dict):
        centralized_logs = {}

    centralized_data = centralized_logs.get("data") or centralized_logs
    if not isinstance(centralized_data, dict):
        centralized_data = {}

    centralized_issues = centralized_data.get("issues") or centralized_logs.get("issues") or {}
    if not isinstance(centralized_issues, dict):
        centralized_issues = {}

    errors.extend(centralized_issues.get("errors") or [])
    warnings.extend(centralized_issues.get("warnings") or [])
    status = centralized_logs.get("status", centralized_data.get("status", "unknown"))
    unavailable_services = list(centralized_data.get("unavailable_services") or [])

    if errors and status == "healthy":
        status = "degraded"

    payload = {
        "status": status,
        "audit_overview": audit_overview,
        "centralized_overview": centralized_data.get("overview") or {},
        "sources": centralized_data.get("sources") or [],
        "unavailable_services": unavailable_services,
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
        stale_after_delta=ADMIN_LOGS_SUMMARY_STALE_AFTER,
        partial_data=bool(payload["unavailable_services"] or errors),
        unavailable_dependencies=payload["unavailable_services"],
    )



def _build_admin_service_entries(request=None):
    local_summary = build_auth_monitoring_summary()
    services = {
        SERVICE_NAME: _build_local_service_entry(local_summary),
    }

    for service_config in _get_remote_service_configs():
        services[service_config["service_name"]] = _fetch_remote_service_summary(
            service_config,
            request=request,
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



def _build_service_control_actions(service_entry=None, dependency_entries=None):
    dependency_entries = dependency_entries or []
    control_actions = {
        "supported": False,
        "source": "auth_service_control_plane_capabilities",
        "service_available": (
            bool(service_entry.get("available", False))
            if isinstance(service_entry, dict)
            else False
        ),
        "dependency_count": len(dependency_entries),
        "healthy_dependency_count": sum(
            1
            for dependency_entry in dependency_entries
            if dependency_entry.get("status") == "healthy"
        ),
    }

    for action_name in SERVICE_CONTROL_ACTION_NAMES:
        control_actions[action_name] = {
            "available": False,
            "status": "planned",
            "reason": SERVICE_CONTROL_UNAVAILABLE_REASON,
        }

    return control_actions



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
                "stage_label": "Campaign Domain",
                "stage_type": "source",
            },
            {
                "stage_key": "operations-aggregate",
                "stage_label": "Operations Aggregate",
                "stage_type": "processor",
            },
            {
                "stage_key": "campaign-database",
                "stage_label": "Campaign Database",
                "stage_type": "sink",
            },
        ),
        "feedback-moderation": (
            {
                "stage_key": "feedback-intake",
                "stage_label": "Feedback Intake",
                "stage_type": "source",
            },
            {
                "stage_key": "moderation-queue",
                "stage_label": "Moderation Queue",
                "stage_type": "processor",
            },
            {
                "stage_key": "feedback-database",
                "stage_label": "Feedback Database",
                "stage_type": "sink",
            },
        ),
        "weather-provider-ingestion": (
            {
                "stage_key": "external-provider",
                "stage_label": "External Provider",
                "stage_type": "source",
            },
            {
                "stage_key": "ingestion-job",
                "stage_label": "Ingestion Job",
                "stage_type": "processor",
            },
            {
                "stage_key": "weather-database",
                "stage_label": "Weather Database",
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
                "label": metric_definition["label"],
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
            "status": "unsupported",
            "reason": PIPELINE_REMEDIATION_UNAVAILABLE_REASON,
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
            or health_counts["unknown"]
            or errors
            or warnings
        ),
        unavailable_dependencies=unavailable_dependencies,
    )



def _build_service_management_entry(service_entry, fallback_service_name, fallback_service_domain):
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
        "control_actions": _build_service_control_actions(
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
            "control_actions_supported": False,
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



def build_admin_dashboard_summary(request=None):
    generated_at = timezone.now()
    local_summary, services = _build_admin_service_entries(request=request)
    reachability_counts = {
        "reachable": sum(
            1
            for service in services.values()
            if service.get("reachability") == "reachable"
        ),
        "unreachable": sum(
            1
            for service in services.values()
            if service.get("reachability") == "unreachable"
        ),
    }
    health_counts = {
        "healthy": 0,
        "degraded": 0,
        "critical": 0,
        "unknown": 0,
    }
    for service in services.values():
        health_state = service.get("health_state", "unknown")
        if health_state not in health_counts:
            health_state = "unknown"
        health_counts[health_state] += 1

    overview_status = _aggregate_health_states(
        [service.get("health_state", "unknown") for service in services.values()]
    )
    analytics = local_summary.get(
        "analytics",
        _build_placeholder_auth_analytics(),
    )
    local_issues = local_summary.get("issues") or {}
    errors = []
    warnings = []
    _extend_service_issue_collection(errors, local_issues.get("errors") or [], SERVICE_NAME)
    _extend_service_issue_collection(warnings, local_issues.get("warnings") or [], SERVICE_NAME)

    unavailable_dependencies = []
    database_dependency = _get_nested_value(
        local_summary,
        "health.dependencies.database",
        default={},
    )
    if isinstance(database_dependency, dict) and database_dependency.get("status") != "healthy":
        unavailable_dependencies.append("database")

    for service_name, service_entry in services.items():
        if service_name == SERVICE_NAME:
            continue

        if service_entry.get("reachability") == "unreachable":
            unavailable_dependencies.append(service_name)
            errors.append(
                {
                    "code": "admin_dashboard_dependency_unavailable",
                    "message": f"Failed to fetch monitoring summary from {service_name}.",
                    "service_name": service_name,
                    "details": service_entry.get("error"),
                }
            )

    payload = {
        "status": overview_status,
        "overview": {
            "status": overview_status,
            "service_count": len(services),
            "reachable_service_count": reachability_counts["reachable"],
            "unreachable_service_count": reachability_counts["unreachable"],
            "available_service_count": reachability_counts["reachable"],
            "unavailable_service_count": reachability_counts["unreachable"],
            "healthy_service_count": health_counts["healthy"],
            "degraded_service_count": health_counts["degraded"],
            "critical_service_count": health_counts["critical"],
            "unknown_service_count": health_counts["unknown"],
        },
        "services": services,
        "auth_domain_counts": local_summary.get(
            "auth_domain_counts",
            _build_placeholder_auth_domain_counts(),
        ),
        "audit_overview": local_summary.get(
            "audit_overview",
            _build_placeholder_audit_overview(),
        ),
        "analytics": analytics,
        "issues": {
            "errors": errors,
            "warnings": warnings,
        },
        "generated_at": _format_timestamp(generated_at),
    }
    telemetry_unavailable_statuses = {"placeholder", "unavailable"}
    return _build_admin_response_envelope(
        payload,
        status=overview_status,
        generated_at=generated_at,
        stale_after_delta=ADMIN_SUMMARY_STALE_AFTER,
        partial_data=bool(
            unavailable_dependencies
            or health_counts["unknown"]
            or errors
            or warnings
            or _get_nested_value(analytics, "request_metrics.status")
            in telemetry_unavailable_statuses
            or _get_nested_value(analytics, "error_metrics.status")
            in telemetry_unavailable_statuses
        ),
        unavailable_dependencies=unavailable_dependencies,
    )



class AdminProtectedAPIView(APIView):
    permission_classes = [IsAdmin]



class AuthMonitoringSummaryView(AdminProtectedAPIView):
    def get(self, request):
        return Response(build_auth_monitoring_summary())



class AdminDashboardSummaryView(AdminProtectedAPIView):
    def get(self, request):
        return Response(build_admin_dashboard_summary(request=request))



class UserAdministrationSummaryView(AdminProtectedAPIView):
    def get(self, request):
        return Response(build_user_administration_summary())



class FeedbackModerationSummaryView(AdminProtectedAPIView):
    def get(self, request):
        return Response(build_feedback_moderation_summary(request=request))



class PipelineMonitoringSummaryView(AdminProtectedAPIView):
    def get(self, request):
        return Response(build_pipeline_monitoring_summary(request=request))



class ServiceManagementSummaryView(AdminProtectedAPIView):
    def get(self, request):
        return Response(build_system_service_management_summary(request=request))



class AdminLogsSummaryView(AdminProtectedAPIView):
    def get(self, request):
        return Response(build_admin_logs_summary(request=request))



class AdminCentralizedLogsView(AdminProtectedAPIView):
    def get(self, request):
        return Response(build_admin_centralized_logs_payload(request=request))



class AdminSecuritySummaryView(AdminProtectedAPIView):
    def get(self, request):
        return Response(build_admin_security_summary())
