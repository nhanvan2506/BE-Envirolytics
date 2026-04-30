import json
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from django.conf import settings

from ..clients.service_client import (
    DEFAULT_ALLOWED_PROMETHEUS_ENDPOINTS,
    _get_remote_timeout_seconds,
    _validate_internal_url,
)
from ..utils import _round_ratio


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
    prometheus_url = _validate_internal_url(
        getattr(settings, "PROMETHEUS_URL", "http://prometheus:9090").rstrip("/"),
        allowlist_setting="PROMETHEUS_ALLOWED_URLS",
        default_allowlist=DEFAULT_ALLOWED_PROMETHEUS_ENDPOINTS,
    ).rstrip("/")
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



