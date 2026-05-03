from __future__ import annotations

from django.utils.dateparse import parse_date, parse_datetime
from rest_framework.exceptions import ValidationError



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
