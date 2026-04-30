from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

from django.db import connection
from django.db.models import Count, Max, Q
from django.utils import timezone
from rest_framework.response import Response

from ...models import AuditLog, AuthAnalyticsSnapshot, User
from ..views import AdminProtectedAPIView
from ..clients.service_client import (
    _build_remote_failure_entry,
    _fetch_remote_service_summary,
    _get_remote_service_config,
    _get_remote_service_configs,
)
from ..utils import (
    _build_admin_response_envelope,
    _build_reachability,
    _format_timestamp,
    _normalize_health_state,
    _round_ratio,
)

logger = logging.getLogger(__name__)

from .constants import (
    ADMIN_SUMMARY_STALE_AFTER,
    ANALYTICS_SNAPSHOT_KEY,
    ANALYTICS_SNAPSHOT_WINDOW,
    AUTH_USAGE_ACTION_FIELDS,
    FEEDBACK_UPSTREAM_UNAVAILABLE_METRICS,
    LOGIN_WINDOWS,
    ONLINE_ACTIVITY_WINDOW,
    SECURITY_ALERT_WINDOW,
    SECURITY_FAILURE_BURST_THRESHOLD,
    SERVICE_DOMAIN,
    SERVICE_NAME,
    SERVICE_START_TIME,
    SNAPSHOT_STALE_AFTER,
    TELEMETRY_WARNINGS,
    USER_RECENTLY_CREATED_WINDOW,
    USAGE_WINDOWS,
)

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
            "error": "Database health check failed.",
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
    counts = users.aggregate(
        total_users=Count("id"),
        active_users=Count("id", filter=Q(status=User.Status.ACTIVE)),
        admin_users=Count("id", filter=Q(role=User.Role.ADMIN)),
        local_government_users=Count("id", filter=Q(role=User.Role.LOCAL_GOV)),
        civilian_users=Count("id", filter=Q(role=User.Role.CIVILIAN)),
    )

    return {
        "users": counts["total_users"],
        "active_users": counts["active_users"],
        "admins": counts["admin_users"],
        "local_government_users": counts["local_government_users"],
        "civilians": counts["civilian_users"],
        "audit_logs": AuditLog.objects.count(),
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
    counts = _visible_users().aggregate(
        admin_users=Count("id", filter=Q(role=User.Role.ADMIN)),
        local_government_users=Count("id", filter=Q(role=User.Role.LOCAL_GOV)),
        civilian_users=Count("id", filter=Q(role=User.Role.CIVILIAN)),
        active_users=Count("id", filter=Q(status=User.Status.ACTIVE)),
        inactive_users=Count("id", filter=Q(status=User.Status.INACTIVE)),
        suspended_users=Count("id", filter=Q(status=User.Status.SUSPENDED)),
    )
    return {
        "users_by_role": {
            "admin": counts["admin_users"],
            "local_government": counts["local_government_users"],
            "civilian": counts["civilian_users"],
        },
        "users_by_status": {
            "active": counts["active_users"],
            "inactive": counts["inactive_users"],
            "suspended": counts["suspended_users"],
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
                    "total_users": sum(role_counts.values()),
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
                "message": "Aggregation failed while building monitoring data.",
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



def _get_public_fetch_remote_service_summary():
    try:
        from api import monitoring as public_monitoring
        return getattr(public_monitoring, "_fetch_remote_service_summary")
    except (AttributeError, ImportError):
        return _fetch_remote_service_summary



def build_feedback_moderation_summary(generated_at=None, request=None):
    generated_at = generated_at or timezone.now()
    summary = _build_placeholder_feedback_moderation_summary(generated_at)
    remote_entry = _get_public_fetch_remote_service_summary()(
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
    login_actions = [
        "auth.login.success",
        "auth.login.failure",
        "auth.logout",
    ]
    counts = AuditLog.objects.aggregate(
        total_logs=Count("id"),
        login_success_logs=Count("id", filter=Q(action_code="auth.login.success")),
        login_failure_logs=Count("id", filter=Q(action_code="auth.login.failure")),
        logout_logs=Count("id", filter=Q(action_code="auth.logout")),
        latest_log_at=Max("created_at"),
        latest_login_activity_at=Max("created_at", filter=Q(action_code__in=login_actions)),
    )

    return {
        "total_logs": counts["total_logs"],
        "login_success_logs": counts["login_success_logs"],
        "login_failure_logs": counts["login_failure_logs"],
        "logout_logs": counts["logout_logs"],
        "latest_log_at": _format_timestamp(counts["latest_log_at"]),
        "latest_login_activity_at": _format_timestamp(counts["latest_login_activity_at"]),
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



from .prometheus_metrics import (
    _build_error_metrics,
    _build_error_metrics_placeholder,
    _build_request_metrics,
    _build_request_metrics_placeholder,
)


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

    user_counts = _build_auth_domain_counts()
    return {
        "status": "healthy",
        "service_domain": SERVICE_DOMAIN,
        "source": "audit_log_aggregation_and_user_table",
        "windows": windows,
        "totals": {
            "total_users": user_counts["users"],
            "active_users": user_counts["active_users"],
            "admin_users": user_counts["admins"],
            "local_government_users": user_counts["local_government_users"],
            "civilian_users": user_counts["civilians"],
            "audit_logs": user_counts["audit_logs"],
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
                    "message": "Aggregation failed while building monitoring data.",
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
def _build_local_admin_dashboard_service_entry(local_summary):
    health_state = _normalize_health_state(local_summary.get("status"), reachable=True)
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


def _aggregate_admin_dashboard_health_states(values):
    normalized_values = [value or "unknown" for value in values]
    if any(value == "critical" for value in normalized_values):
        return "critical"
    if any(value == "degraded" for value in normalized_values):
        return "degraded"
    if normalized_values and all(value == "healthy" for value in normalized_values):
        return "healthy"
    return "degraded" if normalized_values else "unknown"


def _fetch_remote_admin_dashboard_entries(request=None):
    service_configs = list(_get_remote_service_configs())
    if not service_configs:
        return {}

    fetch_remote_service_summary = _get_public_fetch_remote_service_summary()
    entries = {}
    with ThreadPoolExecutor(max_workers=len(service_configs)) as executor:
        future_to_config = {
            executor.submit(fetch_remote_service_summary, service_config, request=request): service_config
            for service_config in service_configs
        }
        for future in as_completed(future_to_config):
            service_config = future_to_config[future]
            service_name = service_config["service_name"]
            try:
                entries[service_name] = future.result()
            except Exception as exc:
                entries[service_name] = _build_remote_failure_entry(
                    service_name,
                    service_config["service_domain"],
                    {
                        "code": "remote_summary_fetch_failed",
                        "message": "Remote monitoring summary fetch failed.",
                        "details": str(exc),
                    },
                )
    return entries


def build_admin_dashboard_summary(generated_at=None, request=None):
    generated_at = generated_at or timezone.now()
    local_summary = build_auth_monitoring_summary()
    services = {SERVICE_NAME: _build_local_admin_dashboard_service_entry(local_summary)}
    services.update(_fetch_remote_admin_dashboard_entries(request=request))

    ordered_service_names = [SERVICE_NAME] + [
        service_config["service_name"] for service_config in _get_remote_service_configs()
    ]
    ordered_services = {}
    reachability_counts = {"reachable": 0, "unreachable": 0}
    health_counts = {"healthy": 0, "degraded": 0, "critical": 0, "unknown": 0}
    errors = []
    warnings = []

    for service_name in ordered_service_names:
        service_config = (
            {"service_domain": SERVICE_DOMAIN}
            if service_name == SERVICE_NAME
            else _get_remote_service_config(service_name)
        )
        service_entry = services.get(service_name) or _build_remote_failure_entry(
            service_name,
            service_config["service_domain"],
            {
                "code": "service_entry_missing",
                "message": "No upstream service entry was produced for this service.",
            },
        )
        ordered_services[service_name] = service_entry
        reachability = service_entry.get("reachability", _build_reachability(service_entry.get("available", False)))
        health_state = service_entry.get(
            "health_state",
            _normalize_health_state(service_entry.get("status"), reachable=reachability == "reachable"),
        )
        reachability_counts[reachability] = reachability_counts.get(reachability, 0) + 1
        health_counts[health_state] = health_counts.get(health_state, 0) + 1
        summary_issues = (service_entry.get("summary") or {}).get("issues") or {}
        warnings.extend(summary_issues.get("warnings") or [])
        if reachability == "unreachable":
            errors.append(
                {
                    "code": "service_summary_unavailable",
                    "message": f"Service summary is unavailable for {service_name}.",
                    "service_name": service_name,
                    "details": service_entry.get("error"),
                }
            )

    status_value = _aggregate_admin_dashboard_health_states(
        [entry.get("health_state") for entry in ordered_services.values()]
    )
    unavailable_dependencies = [
        service_name
        for service_name, entry in ordered_services.items()
        if entry.get("reachability") == "unreachable"
    ]
    analytics = build_auth_dashboard_analytics_summary(generated_at)
    warnings.extend(analytics.get("warnings") or [])
    payload = {
        "status": status_value,
        "overview": {
            "status": status_value,
            "service_count": len(ordered_services),
            "reachable_service_count": reachability_counts.get("reachable", 0),
            "unreachable_service_count": reachability_counts.get("unreachable", 0),
            "healthy_service_count": health_counts.get("healthy", 0),
            "degraded_service_count": health_counts.get("degraded", 0),
            "critical_service_count": health_counts.get("critical", 0),
            "unknown_service_count": health_counts.get("unknown", 0),
        },
        "services": ordered_services,
        "analytics": analytics,
        "issues": {"errors": errors, "warnings": warnings},
        "generated_at": _format_timestamp(generated_at),
    }
    return _build_admin_response_envelope(
        payload,
        status=status_value,
        generated_at=generated_at,
        stale_after_delta=ADMIN_SUMMARY_STALE_AFTER,
        partial_data=bool(unavailable_dependencies or errors or warnings),
        unavailable_dependencies=unavailable_dependencies,
    )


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



class AdminSecuritySummaryView(AdminProtectedAPIView):
    def get(self, request):
        return Response(build_admin_security_summary())
