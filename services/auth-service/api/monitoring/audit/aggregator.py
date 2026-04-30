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
