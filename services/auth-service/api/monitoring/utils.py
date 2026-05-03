from __future__ import annotations

import ipaddress
import json
import socket
from datetime import timezone as datetime_timezone
from urllib.parse import urlparse

from django.conf import settings
from django.utils import timezone
from django.utils.dateparse import parse_datetime

REMOTE_UNAVAILABLE_STATUS = "unavailable"
DEFAULT_REMOTE_TIMEOUT_SECONDS = 1.5
DEFAULT_ALLOWED_REMOTE_ENDPOINTS = {
    ("http", "campaign-service", 8001),
    ("http", "feedback-service", 8003),
    ("http", "forecast-service", 8002),
    ("http", "weather-service", 8004),
    ("http", "solutions-service", 8006),
}
DEFAULT_ALLOWED_PROMETHEUS_ENDPOINTS = {("http", "prometheus", 9090)}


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


def _safe_url_label(url):
    try:
        parsed = urlparse(str(url or "").strip())
    except ValueError:
        return "invalid-url"
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return "invalid-url"
    return f"{parsed.scheme}://{parsed.netloc}{parsed.path}"


def _endpoint_tuple(url):
    parsed = urlparse(str(url or "").strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("Remote endpoint must use http or https and include a host.")
    default_port = 443 if parsed.scheme == "https" else 80
    return parsed, (parsed.scheme, parsed.hostname.lower(), parsed.port or default_port)


def _configured_endpoint_allowlist(setting_name, defaults):
    allowed = set(defaults)
    for raw_url in getattr(settings, setting_name, []):
        try:
            _, endpoint = _endpoint_tuple(raw_url)
        except ValueError:
            continue
        allowed.add(endpoint)
    return allowed


def _is_private_address(hostname):
    try:
        ip_address = ipaddress.ip_address(hostname)
    except ValueError:
        try:
            resolved_addresses = socket.getaddrinfo(hostname, None, proto=socket.IPPROTO_TCP)
        except socket.gaierror:
            return False
        addresses = {address_info[4][0] for address_info in resolved_addresses}
    else:
        addresses = {str(ip_address)}

    for address in addresses:
        try:
            parsed_address = ipaddress.ip_address(address)
        except ValueError:
            return True
        if (
            parsed_address.is_loopback
            or parsed_address.is_link_local
            or parsed_address.is_unspecified
            or parsed_address.is_multicast
            or parsed_address.is_reserved
        ):
            return True
    return False


def _validate_internal_url(url, *, allowlist_setting, default_allowlist):
    parsed, endpoint = _endpoint_tuple(url)
    allowed_endpoints = _configured_endpoint_allowlist(allowlist_setting, default_allowlist)
    if endpoint not in allowed_endpoints:
        raise ValueError("Remote endpoint is not allowlisted.")
    if _is_private_address(parsed.hostname) and endpoint not in allowed_endpoints:
        raise ValueError("Remote endpoint resolves to a blocked address.")
    return parsed.geturl()


def _deduplicate_telemetry_warnings(raw_issues):
    deduplicated_issues = []
    issues_by_identity = {}
    for raw_issue in raw_issues or []:
        issue = dict(raw_issue) if isinstance(raw_issue, dict) else {"message": str(raw_issue)}
        issue_code = str(issue.get("code") or issue.get("issue_code") or "").strip().lower()
        issue_message = str(issue.get("message") or "").strip()
        issue_key = (issue_code, issue_message) if issue_code or issue_message else json.dumps(issue, sort_keys=True, separators=(",", ":"), default=str)
        canonical_issue = issues_by_identity.get(issue_key)
        if canonical_issue is None:
            canonical_issue = dict(issue)
            issues_by_identity[issue_key] = canonical_issue
            deduplicated_issues.append(canonical_issue)
        affected_services = set()
        for candidate in (issue, canonical_issue):
            for field_name in ("service_name", "service"):
                field_value = candidate.get(field_name)
                if isinstance(field_value, str) and field_value.strip():
                    affected_services.add(field_value.strip())
            for service_name in candidate.get("affected_services", []) if isinstance(candidate.get("affected_services"), list) else []:
                if isinstance(service_name, str) and service_name.strip():
                    affected_services.add(service_name.strip())
        if affected_services:
            canonical_issue["affected_services"] = sorted(affected_services)
            canonical_issue.pop("service_name", None)
            canonical_issue.pop("service", None)
    return deduplicated_issues


def _prune_admin_aggregate_value(value):
    if isinstance(value, dict):
        pruned_mapping = {}
        for key, nested_value in value.items():
            pruned_value = _prune_admin_aggregate_value(nested_value)
            if pruned_value is not None:
                pruned_mapping[key] = pruned_value
        return pruned_mapping or None
    if isinstance(value, list):
        pruned_items = []
        for nested_value in value:
            pruned_value = _prune_admin_aggregate_value(nested_value)
            if pruned_value is not None:
                pruned_items.append(pruned_value)
        return pruned_items or None
    if value is None:
        return None
    if isinstance(value, str):
        if not value.strip() or value == "Unavailable":
            return None
        return value
    return value


def _build_admin_response_envelope(payload, *, status, generated_at, stale_after_delta, partial_data, unavailable_dependencies):
    normalized_generated_at = _coerce_aware_datetime(generated_at) or timezone.now()
    payload_with_metadata = dict(payload)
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
    response_payload = dict(pruned_payload)
    response_payload.update({
        "status": status,
        "generated_at": payload_with_metadata["generated_at"],
        "stale_after": _build_response_stale_after(normalized_generated_at, stale_after_delta),
        "partial_data": bool(partial_data),
        "unavailable_dependencies": list(dict.fromkeys(dependency for dependency in unavailable_dependencies if dependency)),
        "data": pruned_payload,
    })
    return response_payload
