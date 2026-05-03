from __future__ import annotations

import ipaddress
import json
import logging
import socket
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from django.conf import settings
from django.utils import timezone

from ..utils import DEFAULT_REMOTE_TIMEOUT_SECONDS, _format_timestamp, _normalize_health_state, _safe_url_label

logger = logging.getLogger(__name__)

DEFAULT_ALLOWED_REMOTE_ENDPOINTS = {
    ("http", "campaign-service", 8001),
    ("http", "feedback-service", 8003),
    ("http", "forecast-service", 8002),
    ("http", "weather-service", 8004),
    ("http", "solutions-service", 8006),
}
DEFAULT_ALLOWED_PROMETHEUS_ENDPOINTS = {("http", "prometheus", 9090)}


def _get_remote_timeout_seconds():
    configured_timeout = getattr(settings, "ADMIN_MONITORING_REMOTE_TIMEOUT_SECONDS", DEFAULT_REMOTE_TIMEOUT_SECONDS)
    try:
        timeout_seconds = float(configured_timeout)
    except (TypeError, ValueError):
        return DEFAULT_REMOTE_TIMEOUT_SECONDS
    return max(timeout_seconds, 0.1)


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


def _get_remote_service_configs():
    return (
        {"service_name": "campaign-service", "service_domain": "campaign", "url": getattr(settings, "ADMIN_MONITORING_CAMPAIGN_SUMMARY_URL", "http://campaign-service:8001/api/campaign/admin/monitoring-summary/")},
        {"service_name": "feedback-service", "service_domain": "feedback", "url": getattr(settings, "ADMIN_MONITORING_FEEDBACK_SUMMARY_URL", "http://feedback-service:8003/api/feedback/admin/monitoring-summary/")},
        {"service_name": "weather-service", "service_domain": "weather", "url": getattr(settings, "ADMIN_MONITORING_WEATHER_SUMMARY_URL", "http://weather-service:8004/api/weather/admin/monitoring-summary/")},
        {"service_name": "forecast-service", "service_domain": "forecast", "url": getattr(settings, "ADMIN_MONITORING_FORECAST_SUMMARY_URL", "http://forecast-service:8002/api/forecast/admin/monitoring-summary/")},
        {"service_name": "solutions-service", "service_domain": "solutions", "url": getattr(settings, "ADMIN_MONITORING_SOLUTIONS_SUMMARY_URL", "http://solutions-service:8006/api/solutions/admin/monitoring-summary/")},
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
    service_token = getattr(settings, "MONITORING_SERVICE_TOKEN", "")
    headers = {"Accept": "application/json"}
    if service_token:
        headers["Authorization"] = f"Bearer {service_token}"
    return headers


def _fetch_remote_service_summary(service_config, request=None):
    service_name = service_config["service_name"]
    service_domain = service_config["service_domain"]
    started_at = time.perf_counter()
    try:
        summary_url = _validate_internal_url(
            service_config["url"],
            allowlist_setting="ADMIN_MONITORING_ALLOWED_URLS",
            default_allowlist=DEFAULT_ALLOWED_REMOTE_ENDPOINTS,
        )
    except ValueError:
        return _build_remote_failure_entry(
            service_name,
            service_domain,
            {"code": "remote_endpoint_not_allowed", "message": "Remote monitoring endpoint is not allowlisted."},
        )

    upstream_request = Request(summary_url, method="GET", headers=_build_forwarded_auth_headers(request))
    try:
        with urlopen(upstream_request, timeout=_get_remote_timeout_seconds()) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        latency_ms = round((time.perf_counter() - started_at) * 1000, 2)
        return _build_remote_failure_entry(service_name, service_domain, {"code": "remote_http_error", "message": f"Remote monitoring endpoint returned HTTP {exc.code}.", "http_status": exc.code}, latency_ms=latency_ms)
    except (socket.timeout, TimeoutError) as exc:
        latency_ms = round((time.perf_counter() - started_at) * 1000, 2)
        return _build_remote_failure_entry(service_name, service_domain, {"code": "remote_timeout", "message": str(exc) or "Remote monitoring request timed out."}, latency_ms=latency_ms)
    except URLError as exc:
        latency_ms = round((time.perf_counter() - started_at) * 1000, 2)
        reason = getattr(exc, "reason", exc)
        error_code = "remote_timeout" if isinstance(reason, socket.timeout) else "remote_unreachable"
        return _build_remote_failure_entry(service_name, service_domain, {"code": error_code, "message": str(reason)}, latency_ms=latency_ms)
    except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
        latency_ms = round((time.perf_counter() - started_at) * 1000, 2)
        return _build_remote_failure_entry(service_name, service_domain, {"code": "remote_invalid_payload", "message": "Aggregation failed while building monitoring data."}, latency_ms=latency_ms)
    except Exception:
        latency_ms = round((time.perf_counter() - started_at) * 1000, 2)
        logger.exception("Admin monitoring fetch failed for %s after %sms", service_name, latency_ms)
        return _build_remote_failure_entry(service_name, service_domain, {"code": "remote_fetch_failed", "message": "Aggregation failed while building monitoring data."}, latency_ms=latency_ms)

    latency_ms = round((time.perf_counter() - started_at) * 1000, 2)
    service_identity = payload.get("service_identity") or {}
    health_state = _normalize_health_state(payload.get("status"), reachable=True)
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
