from __future__ import annotations

from django.utils.dateparse import parse_date, parse_datetime
from rest_framework.exceptions import ValidationError

from .models import MasterDataItem


def get_int_filter(query_params, name: str) -> int | None:
    value = query_params.get(name)
    if value in (None, ""):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ValidationError({name: "Invalid integer value."})


def get_date_filter(query_params, name: str):
    value = query_params.get(name)
    if value in (None, ""):
        return None
    parsed = parse_date(value)
    if parsed is None:
        raise ValidationError({name: "Invalid date value. Use YYYY-MM-DD."})
    return parsed


def get_datetime_filter(query_params, name: str):
    value = query_params.get(name)
    if value in (None, ""):
        return None
    parsed = parse_datetime(value)
    if parsed is None:
        raise ValidationError({name: "Invalid datetime value."})
    return parsed


def get_choice_filter(query_params, name: str, allowed_values, *, allow_all: bool = False) -> str | None:
    value = query_params.get(name)
    if value in (None, ""):
        return None
    normalized = str(value).strip()
    if allow_all and normalized.casefold() == "all":
        return None
    if normalized not in set(allowed_values):
        raise ValidationError({name: "Invalid value."})
    return normalized


def get_master_data_code_list(query_params, name: str, item_type: str) -> list[str]:
    raw_value = query_params.get(name)
    if raw_value in (None, ""):
        return []
    values = [item.strip() for item in str(raw_value).split(",") if item.strip()]
    if not values:
        raise ValidationError({name: "At least one value is required."})

    existing_codes = set(
        MasterDataItem.objects.filter(
            type=item_type,
            code__in=values,
            is_active=True,
        ).values_list("code", flat=True)
    )
    invalid_codes = sorted(set(values) - existing_codes)
    if invalid_codes:
        raise ValidationError({name: "Invalid or inactive value."})
    return values
