"""
Validate what-if requests, forward them to the forecast service, and format the
response for the frontend.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from urllib import error as urllib_error
from urllib import request as urllib_request

from django.conf import settings
from django.http import JsonResponse
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.csrf import csrf_exempt

from api.models import WhatIfSimulationRun

FORECAST_SERVICE_URL: str = getattr(
    settings, "FORECAST_SERVICE_URL", "http://forecast-service:8002"
)

WHATIF_AQI_ENDPOINT = f"{FORECAST_SERVICE_URL}/internal/whatif/aqi/"
WHATIF_WEATHER_ENDPOINT = f"{FORECAST_SERVICE_URL}/internal/whatif/weather/"

REQUEST_TIMEOUT = 60
VALID_WEATHER_SCENARIOS = {"Rainfall", "Temperature"}


def _naive_now() -> datetime:
    return datetime.now().replace(tzinfo=None)


def _parse_naive_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is not None:
        parsed = parsed.replace(tzinfo=None)
    return parsed


def _isoformat_naive(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _aqi_category(value: float) -> str:
    if value <= 50:
        return "Good"
    if value <= 100:
        return "Moderate"
    if value <= 150:
        return "Unhealthy for Sensitive Groups"
    if value <= 200:
        return "Unhealthy"
    if value <= 300:
        return "Very Unhealthy"
    return "Hazardous"


def _coerce_int(value, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _coerce_float(value, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _time_range_to_hours(time_range: str, custom_days: int | None) -> int:
    if time_range == "24hours":
        return 24
    if time_range == "3days":
        return 72
    if time_range == "week":
        return 168
    if time_range == "custom":
        return max(1, custom_days or 1) * 24
    return 24


def _normalize_aqi_request(body: dict) -> tuple[dict, list[str]]:
    errors: list[str] = []
    province_code = body.get("province_code") or body.get("location")
    scenario = body.get("scenario", "Air Quality")
    time_range = body.get("time_range") or "24hours"
    custom_days = _coerce_int(body.get("custom_days"), 1)
    horizon_hours = _coerce_int(
        body.get("horizon_hours"),
        _time_range_to_hours(time_range, custom_days),
    )

    if not province_code:
        errors.append("'province_code' is required.")
    if scenario != "Air Quality":
        errors.append("'scenario' must be 'Air Quality' for the AQI endpoint.")
    if not (1 <= horizon_hours <= 720):
        errors.append("'horizon_hours' must be between 1 and 720.")

    pm25_pct = _coerce_float(body.get("pm25_adjustment_pct"), 0.0)
    pm10_pct = _coerce_float(body.get("pm10_adjustment_pct"), 0.0)
    perturbations = body.get("perturbations")
    if isinstance(perturbations, dict):
        pm25_factor = _coerce_float(perturbations.get("pm25_factor"), 1 + pm25_pct / 100)
        pm10_factor = _coerce_float(perturbations.get("pm10_factor"), 1 + pm10_pct / 100)
    else:
        pm25_factor = 1 + pm25_pct / 100
        pm10_factor = 1 + pm10_pct / 100

    if pm25_factor < 0:
        errors.append("'pm25_factor' cannot be negative.")
    if pm10_factor < 0:
        errors.append("'pm10_factor' cannot be negative.")

    normalized = {
        "province_code": str(province_code),
        "horizon_hours": horizon_hours,
        "perturbations": {
            "pm25_factor": pm25_factor,
            "pm10_factor": pm10_factor,
        },
        "metadata": {
            "scenario": scenario,
            "time_range": time_range,
            "custom_days": custom_days,
        },
    }
    return normalized, errors


def _normalize_weather_request(body: dict) -> tuple[dict, list[str]]:
    errors: list[str] = []
    province_code = body.get("province_code") or body.get("location")
    scenario = body.get("scenario", "")
    time_range = body.get("time_range") or "24hours"
    custom_days = _coerce_int(body.get("custom_days"), 1)
    horizon_hours = _coerce_int(
        body.get("horizon_hours"),
        _time_range_to_hours(time_range, custom_days),
    )

    if not province_code:
        errors.append("'province_code' is required.")
    if scenario not in VALID_WEATHER_SCENARIOS:
        errors.append("'scenario' must be one of: Rainfall, Temperature.")
    if not (1 <= horizon_hours <= 720):
        errors.append("'horizon_hours' must be between 1 and 720.")

    factor_key = {
        "Rainfall": "rain_factor",
        "Temperature": "temperature_factor",
    }.get(scenario, "temperature_factor")
    perturbations = body.get("perturbations") or {}
    adjustment_pct = _coerce_float(body.get("adjustment_pct"), 0.0)
    factor = _coerce_float(perturbations.get(factor_key), 1 + adjustment_pct / 100)
    if factor < 0:
        errors.append(f"'{factor_key}' cannot be negative.")

    normalized = {
        "province_code": str(province_code),
        "horizon_hours": horizon_hours,
        "scenario": scenario,
        "perturbations": {
            factor_key: factor,
        },
        "metadata": {
            "time_range": time_range,
            "custom_days": custom_days,
        },
    }
    return normalized, errors


def _format_aqi_response(raw: dict, pm25_increase: int, pm10_increase: int) -> dict:
    baseline_aqi = raw["baseline_aqi"]
    projected_aqi = raw["aqi"]
    predictions = raw["predictions"]
    created_at = _naive_now()
    latest_observation_timestamp = _parse_naive_datetime(
        raw.get("latest_observation_timestamp")
    )

    baseline_avg = round(sum(baseline_aqi) / len(baseline_aqi), 2)
    projected_avg = round(sum(projected_aqi) / len(projected_aqi), 2)
    projected_peak = round(max(projected_aqi), 2)
    baseline_peak = round(max(baseline_aqi), 2)

    return {
        "forecast_id": raw.get("forecast_id", str(uuid.uuid4())),
        "province": raw["province"],
        "created_at": created_at.isoformat(),
        "forecast_horizon_hours": raw["forecast_horizon_hours"],
        "forecast_horizon_days": raw["forecast_horizon_days"],
        "latest_observation_timestamp": _isoformat_naive(latest_observation_timestamp),
        "baseline_aqi": baseline_aqi,
        "aqi": projected_aqi,
        "predictions": predictions,
        "summary": {
            "baseline_avg_aqi": baseline_avg,
            "projected_avg_aqi": projected_avg,
            "baseline_peak_aqi": baseline_peak,
            "projected_peak_aqi": projected_peak,
            "baseline_category": _aqi_category(baseline_avg),
            "projected_category": _aqi_category(projected_peak),
            "risk_level": _aqi_category(projected_peak),
            "aqi_delta": round(projected_avg - baseline_avg, 2),
            "pm25_increase_pct": pm25_increase,
            "pm10_increase_pct": pm10_increase,
        },
    }


def _format_weather_response(raw: dict, scenario: str, perturbation_pct: float) -> dict:
    base_temp = raw.get("baseline_temperature", [])
    proj_temp = raw.get("temperature", [])
    base_rain = raw.get("baseline_rain_probability", [])
    proj_rain = raw.get("rain_probability", [])
    created_at = _naive_now()
    latest_observation_timestamp = _parse_naive_datetime(
        raw.get("latest_observation_timestamp")
    )

    def avg(values: list[float]) -> float:
        return round(sum(values) / len(values), 2) if values else 0

    return {
        **raw,
        "created_at": created_at.isoformat(),
        "latest_observation_timestamp": _isoformat_naive(latest_observation_timestamp),
        "summary": {
            "scenario": scenario,
            "perturbation_pct": perturbation_pct,
            "baseline_avg_temp": avg(base_temp),
            "projected_avg_temp": avg(proj_temp),
            "baseline_avg_rain": avg(base_rain),
            "projected_avg_rain": avg(proj_rain),
            "baseline_peak_temp": round(max(base_temp), 2) if base_temp else 0,
            "projected_peak_temp": round(max(proj_temp), 2) if proj_temp else 0,
            "baseline_peak_rain": round(max(base_rain), 4) if base_rain else 0,
            "projected_peak_rain": round(max(proj_rain), 4) if proj_rain else 0,
        },
    }


def _forward_request(endpoint: str, payload: dict) -> tuple[dict | None, JsonResponse | None]:
    try:
        encoded_payload = json.dumps(payload).encode("utf-8")
        forwarded_request = urllib_request.Request(
            endpoint,
            data=encoded_payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib_request.urlopen(forwarded_request, timeout=REQUEST_TIMEOUT) as response:
            return json.loads(response.read().decode("utf-8")), None
    except TimeoutError:
        return None, JsonResponse(
            {"error": "Forecast service timed out. Try a shorter forecast horizon."},
            status=504,
        )
    except urllib_error.HTTPError as exc:
        print(f"Forecast service HTTP error: {exc.code} {exc.reason}")
        import traceback
        traceback.print_exc() 
        return None, JsonResponse(
            {"error": f"Forecast service error: {exc.read().decode('utf-8', errors='replace')}"},
            status=502,
        )
    except urllib_error.URLError:
        return None, JsonResponse(
            {"error": "Cannot reach forecast service. Is it running?"},
            status=503,
        )
    except OSError as exc:
        return None, JsonResponse({"error": f"Unexpected forecast service error: {exc}"}, status=502)


def _save_simulation_run(result: dict, request_payload: dict, scenario: str) -> None:
    created_at = _parse_naive_datetime(result.get("created_at")) or _naive_now()
    latest_observation_timestamp = _parse_naive_datetime(
        result.get("latest_observation_timestamp")
    )

    WhatIfSimulationRun.objects.update_or_create(
        forecast_id=str(result["forecast_id"]),
        defaults={
            "scenario": scenario,
            "province": str(result.get("province", "")),
            "created_at": created_at,
            "latest_observation_timestamp": latest_observation_timestamp,
            "forecast_horizon_hours": int(result.get("forecast_horizon_hours", 0)),
            "forecast_horizon_days": float(result.get("forecast_horizon_days", 0)),
            "request_payload": request_payload,
            "summary": result.get("summary", {}),
            "predictions": result.get("predictions", []),
            "result_payload": result,
        },
    )


@method_decorator(csrf_exempt, name="dispatch")
class AQIWhatIfView(View):
    def post(self, request):
        try:
            body = json.loads(request.body)
        except json.JSONDecodeError:
            return JsonResponse({"error": "Invalid JSON."}, status=400)

        normalized_body, errors = _normalize_aqi_request(body)
        if errors:
            return JsonResponse({"errors": errors}, status=400)

        raw, error_response = _forward_request(WHATIF_AQI_ENDPOINT, normalized_body)
        if error_response:
            return error_response

        perturbations = normalized_body["perturbations"]
        pm25_pct = round((float(perturbations.get("pm25_factor", 1.0)) - 1) * 100)
        pm10_pct = round((float(perturbations.get("pm10_factor", 1.0)) - 1) * 100)

        result = _format_aqi_response(raw, pm25_pct, pm10_pct)
        _save_simulation_run(result, normalized_body, "Air Quality")
        return JsonResponse(result)


@method_decorator(csrf_exempt, name="dispatch")
class WeatherWhatIfView(View):
    def post(self, request):
        try:
            body = json.loads(request.body)
        except json.JSONDecodeError:
            return JsonResponse({"error": "Invalid JSON."}, status=400)

        normalized_body, errors = _normalize_weather_request(body)
        if errors:
            return JsonResponse({"errors": errors}, status=400)

        raw, error_response = _forward_request(WHATIF_WEATHER_ENDPOINT, normalized_body)
        if error_response:
            return error_response

        scenario = normalized_body.get("scenario", "Temperature")
        factor_key = {
            "Rainfall": "rain_factor",
            "Temperature": "temperature_factor",
        }.get(scenario, "temperature_factor")
        perturbation_pct = round(
            (float(normalized_body["perturbations"].get(factor_key, 1.0)) - 1) * 100
        )

        result = _format_weather_response(raw, scenario, perturbation_pct)
        _save_simulation_run(result, normalized_body, scenario)
        return JsonResponse(result)
