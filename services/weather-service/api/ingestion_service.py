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

import ipaddress
import json
import logging
import socket
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import urlparse

import requests
from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from .constants import WEATHER_TO_GSO
from .models import Air, DataProvider, DataType, QualityFlag, Rainfall, Weather

logger = logging.getLogger(__name__)

MAX_INGEST_RECORDS = 1000
MAX_ERRORS_RETURNED = 50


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


def _first_present(data: Dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in data and data[key] is not None:
            return data[key]
    return None


def _to_decimal(value: Any, field_name: str) -> Decimal:
    if value is None:
        raise ValueError(f"{field_name} is required")
    if isinstance(value, Decimal):
        return value
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError) as e:
        raise ValueError(f"Invalid decimal for {field_name}: {value!r}. Error: {e}")


def _validate_common_values(values: Dict[str, Any]) -> None:
    region_id = values.get("region_id")
    if region_id is None:
        raise ValueError("region_id is required")
    if int(region_id) < 0:
        raise ValueError("region_id must be a non-negative integer")

    observed_at = values.get("observed_at")
    if observed_at and observed_at > timezone.now() + timezone.timedelta(minutes=5):
        raise ValueError("observed_at cannot be more than 5 minutes in the future")

    lat = values.get("location_lat")
    if lat is not None and not (Decimal("-90") <= lat <= Decimal("90")):
        raise ValueError("location_lat must be between -90 and 90")

    lon = values.get("location_lon")
    if lon is not None and not (Decimal("-180") <= lon <= Decimal("180")):
        raise ValueError("location_lon must be between -180 and 180")


def _validate_non_negative(value: Any, field_name: str) -> None:
    if value is not None and value < 0:
        raise ValueError(f"{field_name} must be non-negative")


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
        record_type = _normalize_type(_first_present(data, "type", "data_type", "dtype"))
        observed_at = _parse_datetime(
            _first_present(data, "observed_at", "observed_at_unix", "timestamp", "time")
        )
        region_id = data.get("region_id")
        if region_id is None:
            external_id = data.get("id")
            if external_id is not None:
                region_id = WEATHER_TO_GSO.get(int(external_id))
            if region_id is None:
                raise ValueError("region_id is required")

        common_kwargs = {
            "type": record_type,
            "observed_at": observed_at,
            "region_id": int(region_id),
            "provider": provider,
            "quality": _first_present(data, "quality") or QualityFlag.QC_PASSED,
        }
        lat = _first_present(data, "location_lat", "lat")
        lon = _first_present(data, "location_lon", "lon", "lng")
        if lat is not None:
            common_kwargs["location_lat"] = _to_decimal(lat, "location_lat")
        if lon is not None:
            common_kwargs["location_lon"] = _to_decimal(lon, "location_lon")
        _validate_common_values(common_kwargs)

        if record_type == DataType.WEATHER:
            temp_value = _first_present(data, "temp_c", "temperature_c", "temperature")
            temp_c = _to_decimal(temp_value, "temp_c") if temp_value is not None else None
            if temp_c is not None and (temp_c < -100 or temp_c > 100):
                raise ValueError("temp_c must be between -100 and 100")

            humidity_value = _first_present(data, "humidity_pct", "humidity")
            humidity_pct = (
                _to_decimal(humidity_value, "humidity_pct") if humidity_value is not None else None
            )
            if humidity_pct is not None and (humidity_pct < 0 or humidity_pct > 100):
                raise ValueError("humidity_pct must be between 0 and 100")

            wind_speed_value = _first_present(data, "wind_speed_mps", "wind_speed")
            wind_speed_mps = (
                _to_decimal(wind_speed_value, "wind_speed_mps")
                if wind_speed_value is not None
                else None
            )
            _validate_non_negative(wind_speed_mps, "wind_speed_mps")

            wind_gust_val = _first_present(
                data,
                "wind_gust_mps",
                "wind_gust",
                "wind_gusts",
                "gust",
            )
            wind_gust_mps = (
                _to_decimal(wind_gust_val, "wind_gust_mps")
                if wind_gust_val is not None
                else None
            )

            _validate_non_negative(wind_gust_mps, "wind_gust_mps")

            uv_val = _first_present(data, "uv", "uv_index", "uvi")
            uv_parsed = _to_decimal(uv_val, "uv") if uv_val is not None else None
            _validate_non_negative(uv_parsed, "uv")

            wind_dir_deg = (
                Decimal(str(data["wind_dir_deg"]))
                if data.get("wind_dir_deg") is not None
                else None
            )
            if wind_dir_deg is not None and (wind_dir_deg < 0 or wind_dir_deg >= 360):
                raise ValueError("wind_dir_deg must be in [0, 360)")

            instance = Weather(
                temp_c=temp_c,
                humidity_pct=humidity_pct,
                wind_speed_mps=wind_speed_mps,
                wind_gust_mps=wind_gust_mps,
                wind_dir_deg=wind_dir_deg,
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
            if aqi < 0:
                raise ValueError("aqi must be non-negative")
            pm2_5 = _to_decimal(_first_present(data, "pm2_5", "pm25"), "pm2_5")
            pm10 = _to_decimal(data.get("pm10"), "pm10")
            _validate_non_negative(pm2_5, "pm2_5")
            _validate_non_negative(pm10, "pm10")
            instance = Air(aqi=aqi, pm2_5=pm2_5, pm10=pm10, **common_kwargs)
            return instance, None

        if record_type == DataType.RAINFALL:
            rainfall_mm = _to_decimal(
                _first_present(data, "rainfall_mm", "rain"), "rainfall_mm"
            )
            _validate_non_negative(rainfall_mm, "rainfall_mm")
            intensity_mmph = None
            if data.get("intensity_mmph") is not None:
                intensity_mmph = _to_decimal(
                    data.get("intensity_mmph"), "intensity_mmph"
                )
                _validate_non_negative(intensity_mmph, "intensity_mmph")
            acc_24h_mm = None
            if data.get("acc_24h_mm") is not None:
                acc_24h_mm = _to_decimal(data.get("acc_24h_mm"), "acc_24h_mm")
                _validate_non_negative(acc_24h_mm, "acc_24h_mm")
            instance = Rainfall(
                rainfall_mm=rainfall_mm,
                intensity_mmph=intensity_mmph,
                acc_24h_mm=acc_24h_mm,
                **common_kwargs,
            )
            return instance, None

        raise ValueError(f"Unsupported record type after normalization: {record_type}")

    except Exception as e:
        logger.debug("parse_and_prepare_instance failed: %s", e)
        return None, str(e)


def _short_error(message: Any) -> str:
    text = str(message)
    return text if len(text) <= 200 else f"{text[:197]}..."


def _record_error(errors: List[Dict[str, Any]], index: int | None, message: Any) -> None:
    if len(errors) < MAX_ERRORS_RETURNED:
        error: Dict[str, Any] = {"message": _short_error(message)}
        if index is not None:
            error["index"] = index
        errors.append(error)


def _instance_unique_key(instance: Any) -> tuple[int | None, Any, int]:
    return (instance.provider_id, instance.observed_at, instance.region_id)


def _existing_unique_keys(model, objects: List[Any]) -> set[tuple[int | None, Any, int]]:
    if not objects:
        return set()

    provider_ids = {obj.provider_id for obj in objects if obj.provider_id is not None}
    observed_values = {obj.observed_at for obj in objects}
    region_ids = {obj.region_id for obj in objects}
    queryset = model.objects.filter(
        observed_at__in=observed_values,
        region_id__in=region_ids,
    )
    if provider_ids:
        queryset = queryset.filter(provider_id__in=provider_ids) | model.objects.filter(
            provider__isnull=True,
            observed_at__in=observed_values,
            region_id__in=region_ids,
        )
    else:
        queryset = queryset.filter(provider__isnull=True)
    return set(queryset.values_list("provider_id", "observed_at", "region_id"))


def _non_empty_model_fields(instance: Any) -> Dict[str, Any]:
    values = {}
    excluded_fields = {"id", "provider", "provider_id", "observed_at", "region_id", "ingested_at"}
    for field in instance._meta.concrete_fields:
        if field.name in excluded_fields:
            continue
        value = getattr(instance, field.name)
        if value is not None:
            values[field.name] = value
    return values


def _bulk_create_count_new(model, objects: List[Any], batch_size: int) -> int:
    existing_keys = _existing_unique_keys(model, objects)
    unique_objects_by_key = {}
    for obj in objects:
        key = _instance_unique_key(obj)
        if key not in unique_objects_by_key:
            unique_objects_by_key[key] = obj

    new_keys = set(unique_objects_by_key) - existing_keys
    objects_to_create = [obj for key, obj in unique_objects_by_key.items() if key in new_keys]
    if objects_to_create:
        model.objects.bulk_create(
            objects_to_create,
            batch_size=batch_size,
            ignore_conflicts=True,
        )
    return len(new_keys)


def _upsert_weather_objects(objects: List[Weather], batch_size: int) -> int:
    unique_objects_by_key = {}
    for obj in objects:
        unique_objects_by_key[_instance_unique_key(obj)] = obj

    created_count = 0
    for obj in unique_objects_by_key.values():
        lookup = {
            "provider": obj.provider,
            "observed_at": obj.observed_at,
            "region_id": obj.region_id,
        }
        defaults = _non_empty_model_fields(obj)
        _, created = Weather.objects.update_or_create(defaults=defaults, **lookup)
        if created:
            created_count += 1
    return created_count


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
        "errors": [{"index": <record_index>, "message": <short_msg>}, ...],
        "total_received": <int>
    }

    Provider_info will be resolved via get_or_create_provider and attached to records.
    """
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

    if len(records) > MAX_INGEST_RECORDS:
        raise IngestionError(f"Payload exceeds maximum record limit of {MAX_INGEST_RECORDS}.")

    provider = get_or_create_provider(provider_info)

    created_count = 0
    errors: List[Dict[str, Any]] = []
    error_count = 0
    # prepare containers for bulk_create
    weather_objs: List[Weather] = []
    air_objs: List[Air] = []
    rain_objs: List[Rainfall] = []

    for idx, rec in enumerate(records):
        if not isinstance(rec, dict):
            error_count += 1
            _record_error(errors, idx, "record must be an object/dict")
            continue
        inst, err = parse_and_prepare_instance(rec, provider)
        if err:
            error_count += 1
            _record_error(errors, idx, err)
            continue
        # collect per model
        if isinstance(inst, Weather):
            weather_objs.append(inst)
        elif isinstance(inst, Air):
            air_objs.append(inst)
        elif isinstance(inst, Rainfall):
            rain_objs.append(inst)
        else:
            error_count += 1
            _record_error(errors, idx, "unknown instance type")
            continue

    # Bulk save each model type
    try:
        if weather_objs:
            created_count += _upsert_weather_objects(weather_objs, batch_size)
        if air_objs:
            created_count += _bulk_create_count_new(Air, air_objs, batch_size)
        if rain_objs:
            created_count += _bulk_create_count_new(Rainfall, rain_objs, batch_size)
    except Exception as e:
        logger.exception("Bulk create failed: %s", e)
        # On failure, try to save one-by-one to get detailed errors (best-effort)
        for idx, inst in enumerate(weather_objs + air_objs + rain_objs):
            try:
                inst.save()
                created_count += 1
            except Exception as e2:
                error_count += 1
                _record_error(errors, idx, str(e2))

    # Update provider's last_sync_at on successful ingestion
    if provider and created_count > 0:
        provider.last_sync_at = timezone.now()
        provider.save(update_fields=["last_sync_at"])

    result = {"created": created_count, "errors": errors, "total_received": len(records)}
    if error_count > len(errors):
        result["error_count"] = error_count
        result["errors_truncated"] = True
    return result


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


def _host_resolves_to_public_ip(hostname: str) -> bool:
    try:
        address_infos = socket.getaddrinfo(hostname, None)
    except socket.gaierror:
        return False

    for address_info in address_infos:
        ip_address = ipaddress.ip_address(address_info[4][0])
        if (
            ip_address.is_private
            or ip_address.is_loopback
            or ip_address.is_link_local
            or ip_address.is_reserved
            or ip_address.is_multicast
            or ip_address.is_unspecified
        ):
            return False
    return bool(address_infos)


def _validate_source_url(url: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme != "https":
        raise IngestionError("source_url must use HTTPS")
    if not parsed.hostname:
        raise IngestionError("source_url must include a hostname")

    allowed_hosts = set(getattr(settings, "WEATHER_INGEST_SOURCE_URL_ALLOWED_HOSTS", []))
    hostname = parsed.hostname.casefold()
    if not allowed_hosts or hostname not in {host.casefold() for host in allowed_hosts}:
        raise IngestionError("source_url host is not allowed")
    if not _host_resolves_to_public_ip(hostname):
        raise IngestionError("source_url host does not resolve to a public IP")
    return url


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
    _validate_source_url(url)
    opts = dict(request_opts or {})
    opts.pop("allow_redirects", None)
    timeout = min(timeout, getattr(settings, "WEATHER_INGEST_SOURCE_URL_TIMEOUT_SECONDS", 10))
    max_bytes = getattr(settings, "WEATHER_INGEST_SOURCE_URL_MAX_BYTES", 1024 * 1024)
    try:
        resp = requests.get(url, timeout=timeout, allow_redirects=False, stream=True, **opts)
    except Exception:
        logger.exception("Failed to fetch configured source URL")
        raise IngestionError("Failed to fetch source_url")

    if resp.is_redirect or resp.is_permanent_redirect:
        raise IngestionError("source_url redirects are not allowed")
    if resp.status_code != 200:
        raise IngestionError("source_url request failed")

    content_type = resp.headers.get("Content-Type", "")
    if "application/json" not in content_type.casefold():
        raise IngestionError("source_url response must be application/json")

    content = bytearray()
    for chunk in resp.iter_content(chunk_size=65536):
        if not chunk:
            continue
        content.extend(chunk)
        if len(content) > max_bytes:
            raise IngestionError("source_url response exceeds size limit")

    try:
        payload = resp.json() if not content else json.loads(content.decode("utf-8"))
    except ValueError:
        raise IngestionError("source_url response is not valid JSON")

    # If payload is dict with nested list, try to extract list
    data_list = _find_list_in_json(payload)
    if data_list is not None:
        return ingest_payload(data_list, provider_info=provider_info)
    # else treat entire payload as a single record or dict
    return ingest_payload(payload, provider_info=provider_info)
