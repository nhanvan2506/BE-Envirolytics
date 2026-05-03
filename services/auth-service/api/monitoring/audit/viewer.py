from __future__ import annotations

import json
import logging
import time
from datetime import timedelta, timezone as datetime_timezone
from uuid import UUID
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from django.conf import settings
from django.db import connection
from django.db.models import Count, Max
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework import status
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from ...audit import build_changes, log_audit_event, redact_audit_payload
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
from ..analytics.constants import ADMIN_LOGS_SUMMARY_STALE_AFTER, SERVICE_DOMAIN, SERVICE_NAME
from ..system.control import _aggregate_availability_states
from ..views import AdminProtectedAPIView
from .aggregator import _build_audit_overview, _build_placeholder_audit_overview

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



DEFAULT_ADMIN_AUDIT_PAGE_SIZE = 100
MAX_ADMIN_AUDIT_PAGE_SIZE = 100


def _parse_positive_int(value, default):
    try:
        parsed_value = int(value)
    except (TypeError, ValueError):
        return default, False
    if parsed_value < 1:
        return default, False
    return parsed_value, True


def _get_canonical_date_range_values(request):
    if request is None:
        return None, None

    params = getattr(request, "query_params", request.GET)
    start_date = params.get("start_date") or params.get("created_from")
    end_date = params.get("end_date") or params.get("created_to")
    if isinstance(start_date, str):
        start_date = start_date.replace(" ", "+")
    if isinstance(end_date, str):
        end_date = end_date.replace(" ", "+")
    return start_date, end_date


def _parse_required_date_range(request):
    if request is None:
        return None, None, []

    start_date, end_date = _get_canonical_date_range_values(request)
    errors = {}

    if not start_date:
        errors["start_date"] = ["This query parameter is required."]
    if not end_date:
        errors["end_date"] = ["This query parameter is required."]

    parsed_start = parse_datetime(start_date) if start_date else None
    parsed_end = parse_datetime(end_date) if end_date else None
    if start_date and parsed_start is None:
        errors["start_date"] = ["Enter a valid ISO 8601 datetime."]
    if end_date and parsed_end is None:
        errors["end_date"] = ["Enter a valid ISO 8601 datetime."]
    if parsed_start and parsed_end and parsed_start > parsed_end:
        errors["end_date"] = ["end_date must be greater than or equal to start_date."]

    if errors:
        raise ValidationError(errors)
    return parsed_start, parsed_end, []


def _get_pagination(request, warnings):
    params = getattr(request, "query_params", request.GET) if request is not None else {}
    page, valid_page = _parse_positive_int(params.get("page"), 1)
    page_size, valid_page_size = _parse_positive_int(
        params.get("page_size"),
        DEFAULT_ADMIN_AUDIT_PAGE_SIZE,
    )
    if page_size > MAX_ADMIN_AUDIT_PAGE_SIZE:
        page_size = MAX_ADMIN_AUDIT_PAGE_SIZE
        valid_page_size = False
    if not valid_page or not valid_page_size:
        warnings.append(
            {
                "code": "invalid_pagination_defaults_applied",
                "message": "Invalid pagination parameters were replaced with safe defaults.",
            }
        )
    return page, page_size


def _filter_audit_log_queryset(queryset, request=None):
    if request is None:
        return queryset

    params = getattr(request, "query_params", request.GET)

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

    created_from, created_to = _get_canonical_date_range_values(request)
    if created_from:
        parsed_created_from = parse_datetime(created_from)
        if parsed_created_from is not None:
            queryset = queryset.filter(created_at__gte=parsed_created_from)

    if created_to:
        parsed_created_to = parse_datetime(created_to)
        if parsed_created_to is not None:
            queryset = queryset.filter(created_at__lte=parsed_created_to)

    return queryset



def _parse_user_uuid(value):
    if value is None:
        return None
    try:
        return UUID(str(value))
    except (TypeError, ValueError):
        return None


def _build_audit_identity_email_map(audit_logs):
    user_ids = set()

    for audit_log in audit_logs:
        actor_uuid = _parse_user_uuid(audit_log.actor_id)
        if actor_uuid:
            user_ids.add(actor_uuid)
        if audit_log.target_entity == "User":
            target_uuid = _parse_user_uuid(audit_log.target_id)
            if target_uuid:
                user_ids.add(target_uuid)

    return {
        str(user["id"]): user["email"]
        for user in User.objects.filter(id__in=user_ids).values("id", "email")
    }


def _serialize_audit_log_record(audit_log, identity_email_map=None):
    identity_email_map = identity_email_map or {}
    actor_id = str(audit_log.actor_id) if audit_log.actor_id else None
    target_id = audit_log.target_id
    target_entity = audit_log.target_entity

    return {
        "id": str(audit_log.id),
        "service_name": audit_log.service_name,
        "actor_id": actor_id,
        "actor_email": identity_email_map.get(actor_id),
        "action_code": audit_log.action_code,
        "target_entity": target_entity,
        "target_id": target_id,
        "target_email": (
            identity_email_map.get(str(target_id))
            if target_entity == "User" and target_id
            else None
        ),
        "changes_json": redact_audit_payload(audit_log.changes_json or {}),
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
        actor_id = (
            str(record.get("actor_id"))
            if record.get("actor_id") is not None
            else None
        )
        target_entity = record.get("target_entity")
        target_email = record.get("target_email") if target_entity == "User" else None
        normalized_records.append(
            {
                "id": str(record.get("id")) if record.get("id") is not None else None,
                "service_name": record.get("service_name") or fallback_service_name,
                "actor_id": actor_id,
                "actor_email": record.get("actor_email"),
                "action_code": record.get("action_code"),
                "target_entity": target_entity,
                "target_id": record.get("target_id"),
                "target_email": target_email,
                "changes_json": redact_audit_payload(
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
    max_records = getattr(settings, "ADMIN_AUDIT_AGGREGATION_MAX_RECORDS", None)
    if max_records:
        queryset = queryset[: int(max_records)]
    audit_logs = list(queryset)
    identity_email_map = _build_audit_identity_email_map(audit_logs)
    records = [
        _serialize_audit_log_record(audit_log, identity_email_map=identity_email_map)
        for audit_log in audit_logs
    ]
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



def _fetch_remote_audit_logs(service_config, request=None):
    service_name = service_config["service_name"]
    service_domain = service_config["service_domain"]
    audit_logs_url = service_config.get("audit_logs_url") or service_config.get("url")
    try:
        _validate_internal_url(
            audit_logs_url,
            allowlist_setting="ADMIN_MONITORING_ALLOWED_URLS",
            default_allowlist=DEFAULT_ALLOWED_REMOTE_ENDPOINTS,
        )
    except ValueError:
        return _build_remote_failure_entry(
            service_name,
            service_domain,
            {
                "code": "remote_endpoint_not_allowed",
                "message": "Remote monitoring endpoint is not allowlisted.",
            },
        )
    return _build_remote_failure_entry(
        service_name,
        service_domain,
        {
            "code": "remote_audit_logs_not_configured",
            "message": "Remote audit log fetch is not configured.",
        },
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

def build_admin_centralized_logs_payload(request=None, include_records=True):
    generated_at = timezone.now()
    errors = []
    warnings = []
    if include_records:
        start_date, end_date, _ = _parse_required_date_range(request)
    page, page_size = _get_pagination(request, warnings)
    source_entries = [
        _build_local_audit_log_source_entry(
            request=request,
            service_name=SERVICE_NAME,
            service_domain=SERVICE_DOMAIN,
        )
    ]
    for service_config in _get_remote_service_configs():
        service_name = service_config["service_name"]
        if not AuditLog.objects.filter(service_name=service_name).exists():
            continue
        source_entries.append(
            _build_local_audit_log_source_entry(
                request=request,
                service_name=service_name,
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
    total_records = len(deduplicated_records)
    start_index = (page - 1) * page_size
    end_index = start_index + page_size
    paginated_records = deduplicated_records[start_index:end_index]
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
            "total_logs": total_records,
            "returned_logs": len(paginated_records) if include_records else 0,
            "source_count": len(source_entries),
            "available_source_count": available_source_count,
            "unavailable_source_count": len(source_entries) - available_source_count,
            "latest_log_at": _get_latest_audit_log_at(deduplicated_records),
            "duplicate_logs_removed": duplicate_count,
        },
        "records": paginated_records if include_records else [],
        "pagination": {
            "page": page,
            "page_size": page_size,
            "total_records": total_records,
            "has_next": end_index < total_records,
            "has_previous": page > 1 and total_records > 0,
        },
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
                "message": "Aggregation failed while building monitoring data.",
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

class AdminLogsSummaryView(AdminProtectedAPIView):
    def get(self, request):
        return Response(build_admin_logs_summary(request=request))



class AdminCentralizedLogsView(AdminProtectedAPIView):
    def get(self, request):
        try:
            return Response(build_admin_centralized_logs_payload(request=request))
        except ValidationError as exc:
            return Response({"errors": exc.detail}, status=status.HTTP_400_BAD_REQUEST)
