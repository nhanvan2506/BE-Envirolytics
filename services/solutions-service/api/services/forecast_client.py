from __future__ import annotations

from typing import Any

import requests
from django.conf import settings


class ForecastClientError(Exception):
    """Raised when forecast context cannot be loaded from the forecast service."""


def _extract_numeric_forecast(result: Any) -> dict[str, Any]:
    if isinstance(result, dict):
        forecast_payload = result.get("forecast") if "forecast" in result else result
        if isinstance(forecast_payload, list) and forecast_payload:
            first_row = forecast_payload[0]
            if isinstance(first_row, dict):
                return first_row
        if isinstance(forecast_payload, dict):
            return forecast_payload
    raise ForecastClientError("Forecast response did not contain a usable JSON payload.")


def fetch_forecast_payload(reference: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    province_name = reference.get("province_name") or reference.get("region_name")
    endpoint = reference.get("endpoint") or f"{settings.FORECAST_SERVICE_BASE_URL.rstrip('/')}/api/forecast/deep-learning/"

    if not province_name:
        raise ForecastClientError("forecast reference is missing province_name or region_name.")

    try:
        response = requests.get(
            endpoint,
            params={"province_name": province_name},
            timeout=settings.SOLUTIONS_GENERATION_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        payload = response.json()
    except requests.RequestException as exc:
        raise ForecastClientError(f"Unable to fetch forecast context: {exc}") from exc

    forecast_payload = _extract_numeric_forecast(payload)
    trace = {
        "trace_type": "FORECAST_SOURCE",
        "provider_name": "forecast-service",
        "model_name": endpoint,
        "status": "COMPLETED",
        "latency_ms": round(response.elapsed.total_seconds() * 1000, 2),
        "input_payload": {"province_name": province_name},
        "output_payload": {
            "keys": sorted(forecast_payload.keys()),
            "source_status_code": response.status_code,
        },
        "error_message": "",
    }
    return forecast_payload, trace
