"""
Ingestion service for weather-service.

Provides functions to ingest EnvironmentData (Weather, Air, Rainfall) either from a JSON payload
(passed directly) or by fetching a JSON endpoint (URL). Designed to be used by an API view
or by an upstream NiFi flow later.

Key functions:
- ingest_payload(payload, provider_info=None): accepts a dict or list of dicts and persists records.
- ingest_from_url(url, provider_info=None, request_opts=None): fetches JSON from `url` then calls ingest_payload.
- parse_and_prepare_instance(data, provider): validate, normalize and return model instance (unsaved).
- get_or_create_provider(provider_info): resolve provider by id or name, or create if necessary.

Notes:
- Uses Django ORM models defined in api.models
- Uses bulk_create for batching by model type when ingesting many records.
- Expects payload records to include at least: `type` (WEATHER|AIR|RAINFALL), `observed_at`, `region_id`.
- For network fetching it expects JSON array or object. If returned JSON is an object, it will try to find a top-level key with a list (e.g., "data").
"""

import logging
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, Iterable, List, Optional, Tuple

import requests
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from .models import Air, DataProvider, DataType, QualityFlag, Rainfall, Weather

logger = logging.getLogger(__name__)


class IngestionError(Exception):
    """Generic ingestion error"""

    pass


def _parse_datetime(value: Any) -> timezone.datetime:
    """
    Parse an incoming datetime-like value to a timezone-aware datetime.
    Accepts ISO strings or datetime objects.
    Raises ValueError if parsing fails.
    """
    if value is None:
        raise ValueError("observed_at is required")

    if isinstance(value, timezone.datetime):
        dt = value
    elif isinstance(value, str):
        dt = parse_datetime(value)
        if dt is None:
            # Try python's fromisoformat for slightly different inputs
            try:
                import datetime as _dt

                dt = _dt.datetime.fromisoformat(value)
            except Exception:
                raise ValueError(f"Could not parse datetime from string: {value!r}")
    else:
        # Attempt to coerce other types (e.g., timestamp)
        try:
            import datetime as _dt

            if isinstance(value, (int, float)):
                dt = _dt.datetime.fromtimestamp(value)
            else:
                raise ValueError(f"Unsupported observed_at type: {type(value)}")
        except Exception as e:
            raise ValueError(f"Could not parse observed_at: {e}")

    # Make timezone-aware if naive (assume settings.TIME_ZONE or UTC)
    if timezone.is_naive(dt):
        dt = timezone.make_aware(dt, timezone.get_default_timezone())
    return dt


def _to_decimal(value: Any, field_name: str) -> Decimal:
    if value is None:
        raise ValueError(f"{field_name} is required")
    if isinstance(value, Decimal):
        return value
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError) as e:
        raise ValueError(f"Invalid decimal for {field_name}: {value!r}. Error: {e}")


def get_or_create_provider(
    provider_info: Optional[Dict[str, Any]],
) -> Optional[DataProvider]:
    """
    Resolve a DataProvider from provider_info, which may contain:
    - {'id': <int>}
    - {'name': <str>}
    - {'name': <str>, 'api_endpoint': <str>, ...} to create if not exists

    If provider_info is None, returns None.
    """
    if not provider_info:
        return None

    if isinstance(provider_info, DataProvider):
        return provider_info

    provider = None
    try:
        if "id" in provider_info and provider_info["id"]:
            provider = DataProvider.objects.filter(id=provider_info["id"]).first()
        if provider is None and "name" in provider_info and provider_info["name"]:
            provider = DataProvider.objects.filter(name=provider_info["name"]).first()
        if provider is None:
            # create a lightweight provider if name provided
            name = (
                provider_info.get("name")
                or provider_info.get("display_name")
                or "unknown"
            )
            provider, _ = DataProvider.objects.get_or_create(
                name=name,
                defaults={
                    "api_endpoint": provider_info.get("api_endpoint", ""),
                    "auth_config": provider_info.get("auth_config", {}),
                },
            )
    except Exception as e:
        logger.exception("Failed to get_or_create provider: %s", e)
        raise IngestionError(f"Provider resolution failed: {e}")
    return provider


def _normalize_type(value: Any) -> str:
    if value is None:
        raise ValueError("type is required")
    if isinstance(value, str):
        v = value.strip().upper()
        # Accept synonyms
        if v in ("AIR", DataType.AIR):
            return DataType.AIR
        if v in ("WEATHER", DataType.WEATHER):
            return DataType.WEATHER
        if v in ("RAINFALL", "RAIN", DataType.RAINFALL):
            return DataType.RAINFALL
        # Also accept the display values in case
        if v == "AIR QUALITY":
            return DataType.AIR
    raise ValueError(f"Unsupported data type: {value!r}")


def parse_and_prepare_instance(
    data: Dict[str, Any], provider: Optional[DataProvider] = None
) -> Tuple[Any, Optional[str]]:
    """
    Validate `data` dict and return an unsaved model instance (Weather/Air/Rainfall)
    plus optional error message.

    Expected common fields:
    - observed_at: str/datetime
    - region_id: int
    - location_lat (optional)
    - location_lon (optional)
    - quality (optional)

    Record-specific fields:
    - WEATHER: temp_c, humidity_pct, wind_speed_mps, wind_dir_deg?, weather_code?
    - AIR: aqi, pm2_5, pm10
    - RAINFALL: rainfall_mm, intensity_mmph?, acc_24h_mm?

    Returns:
    - (instance, None) on success
    - (None, error_message) on failure
    """
    try:
        record_type = _normalize_type(
            data.get("type") or data.get("data_type") or data.get("dtype")
        )
        observed_at = _parse_datetime(
            data.get("observed_at")
            or data.get("observed_at_unix")
            or data.get("timestamp")
            or data.get("time")
        )
        region_id = data.get("region_id")
        if region_id is None:
            external_id = data.get("id")
            if external_id:
                region_id = WEATHER_ID_TO_GSO.get(int(external_id))
            else:
                raise ValueError("region_id is required")

        common_kwargs = {
            "type": record_type,
            "observed_at": observed_at,
            "region_id": int(region_id),
            "provider": provider,
            "quality": data.get("quality") or QualityFlag.QC_PASSED,
        }
        # optional coordinates
        lat = data.get("location_lat") or data.get("lat")
        lon = data.get("location_lon") or data.get("lon") or data.get("lng")
        if lat is not None:
            common_kwargs["location_lat"] = _to_decimal(lat, "location_lat")
        if lon is not None:
            common_kwargs["location_lon"] = _to_decimal(lon, "location_lon")

        if record_type == DataType.WEATHER:
            temp_c = _to_decimal(
                data.get("temp_c")
                or data.get("temperature_c")
                or data.get("temperature"),
                "temp_c",
            )
            humidity_pct = _to_decimal(
                data.get("humidity_pct") or data.get("humidity"), "humidity_pct"
            )
            wind_speed_mps = _to_decimal(
                data.get("wind_speed_mps") or data.get("wind_speed"), "wind_speed_mps"
            )

            # Optional wind gust value (accept multiple possible keys)
            wind_gust_val = (
                data.get("wind_gust_mps")
                or data.get("wind_gust")
                or data.get("wind_gusts")
                or data.get("gust")
            )
            wind_gust_mps = (
                _to_decimal(wind_gust_val, "wind_gust_mps")
                if wind_gust_val is not None
                else None
            )

            # Optional UV / UV index value (accept uvi, uv_index, uv)
            uv_val = data.get("uv") or data.get("uv_index") or data.get("uvi")
            uv_parsed = _to_decimal(uv_val, "uv") if uv_val is not None else None

            instance = Weather(
                temp_c=temp_c,
                humidity_pct=humidity_pct,
                wind_speed_mps=wind_speed_mps,
                wind_gust_mps=wind_gust_mps,
                wind_dir_deg=(
                    Decimal(str(data["wind_dir_deg"]))
                    if data.get("wind_dir_deg") is not None
                    else None
                ),
                uv=uv_parsed,
                weather_code=data.get("weather_code") or data.get("wx_code"),
                **common_kwargs,
            )
            return instance, None

        if record_type == DataType.AIR:
            aqi_val = data.get("aqi")
            if aqi_val is None:
                raise ValueError("aqi is required for AIR records")
            aqi = int(aqi_val)
            pm2_5 = _to_decimal(data.get("pm2_5") or data.get("pm25"), "pm2_5")
            pm10 = _to_decimal(data.get("pm10"), "pm10")
            instance = Air(aqi=aqi, pm2_5=pm2_5, pm10=pm10, **common_kwargs)
            return instance, None

        if record_type == DataType.RAINFALL:
            rainfall_mm = _to_decimal(
                data.get("rainfall_mm") or data.get("rain"), "rainfall_mm"
            )
            intensity_mmph = None
            if data.get("intensity_mmph") is not None:
                intensity_mmph = _to_decimal(
                    data.get("intensity_mmph"), "intensity_mmph"
                )
            acc_24h_mm = None
            if data.get("acc_24h_mm") is not None:
                acc_24h_mm = _to_decimal(data.get("acc_24h_mm"), "acc_24h_mm")
            instance = Rainfall(
                rainfall_mm=rainfall_mm,
                intensity_mmph=intensity_mmph,
                acc_24h_mm=acc_24h_mm,
                **common_kwargs,
            )
            return instance, None

        raise ValueError(f"Unsupported record type after normalization: {record_type}")

    except Exception as e:
        logger.debug("parse_and_prepare_instance failed for data=%s : %s", data, e)
        return None, str(e)


@transaction.atomic
def ingest_payload(
    payload: Any,
    provider_info: Optional[Dict[str, Any]] = None,
    batch_size: int = 500,
) -> Dict[str, Any]:
    """
    Ingest a payload (dict or list). Returns a summary dict:
    {
        "created": <int>,
        "errors": [ {"record": <original>, "error": <msg>}, ... ],
        "skipped": <int>
    }

    Provider_info will be resolved via get_or_create_provider and attached to records.
    """
    provider = get_or_create_provider(provider_info)

    records = []
    if isinstance(payload, dict):
        # If it's a dict, maybe it contains a 'data' list or single record
        if "data" in payload and isinstance(payload["data"], list):
            records = payload["data"]
        elif "results" in payload and isinstance(payload["results"], list):
            records = payload["results"]
        else:
            # treat as single record
            records = [payload]
    elif isinstance(payload, list):
        records = payload
    else:
        raise IngestionError("Unsupported payload type; expected list or dict")

    created_count = 0
    errors: List[Dict[str, Any]] = []
    # prepare containers for bulk_create
    weather_objs: List[Weather] = []
    air_objs: List[Air] = []
    rain_objs: List[Rainfall] = []

    for idx, rec in enumerate(records):
        if not isinstance(rec, dict):
            errors.append(
                {"index": idx, "record": rec, "error": "record must be an object/dict"}
            )
            continue
        inst, err = parse_and_prepare_instance(rec, provider)
        if err:
            errors.append({"index": idx, "record": rec, "error": err})
            continue
        # collect per model
        if isinstance(inst, Weather):
            weather_objs.append(inst)
        elif isinstance(inst, Air):
            air_objs.append(inst)
        elif isinstance(inst, Rainfall):
            rain_objs.append(inst)
        else:
            errors.append(
                {"index": idx, "record": rec, "error": "unknown instance type"}
            )
            continue

    # Bulk save each model type
    try:
        if weather_objs:
            Weather.objects.bulk_create(
                weather_objs, batch_size=batch_size, ignore_conflicts=True
            )
            created_count += len(weather_objs)
        if air_objs:
            Air.objects.bulk_create(
                air_objs, batch_size=batch_size, ignore_conflicts=True
            )
            created_count += len(air_objs)
        if rain_objs:
            Rainfall.objects.bulk_create(
                rain_objs, batch_size=batch_size, ignore_conflicts=True
            )
            created_count += len(rain_objs)
    except Exception as e:
        logger.exception("Bulk create failed: %s", e)
        # On failure, try to save one-by-one to get detailed errors (best-effort)
        for inst in weather_objs + air_objs + rain_objs:
            try:
                inst.save()
                created_count += 1
            except Exception as e2:
                errors.append({"record": repr(inst.__dict__), "error": str(e2)})

    # Update provider's last_sync_at on successful ingestion
    if provider and created_count > 0:
        provider.last_sync_at = timezone.now()
        provider.save(update_fields=["last_sync_at"])

    return {"created": created_count, "errors": errors, "total_received": len(records)}


def _find_list_in_json(obj: Any) -> Optional[List[Any]]:
    """
    Helper to find a top-level list in a JSON object. Returns first list found or None.
    """
    if isinstance(obj, list):
        return obj
    if isinstance(obj, dict):
        for v in obj.values():
            if isinstance(v, list):
                return v
    return None


def ingest_from_url(
    url: str,
    provider_info: Optional[Dict[str, Any]] = None,
    request_opts: Optional[Dict[str, Any]] = None,
    timeout: int = 10,
) -> Dict[str, Any]:
    """
    Fetch JSON from `url` and ingest. `request_opts` are passed to `requests.get`
    (e.g., headers, params). Returns the same structure as `ingest_payload`.

    Errors from HTTP/fetch are raised as IngestionError.
    """
    opts = dict(request_opts or {})
    try:
        resp = requests.get(url, timeout=timeout, **opts)
    except Exception as e:
        logger.exception("Failed to fetch URL %s: %s", url, e)
        raise IngestionError(f"Failed to fetch URL: {e}")

    if resp.status_code != 200:
        raise IngestionError(
            f"Request to {url} failed with status {resp.status_code}: {resp.text[:200]}"
        )

    # Try to interpret response as JSON
    try:
        payload = resp.json()
    except ValueError as e:
        raise IngestionError(f"Response from {url} is not valid JSON: {e}")

    # If payload is dict with nested list, try to extract list
    data_list = _find_list_in_json(payload)
    if data_list is not None:
        return ingest_payload(data_list, provider_info=provider_info)
    # else treat entire payload as a single record or dict
    return ingest_payload(payload, provider_info=provider_info)
