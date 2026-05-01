from __future__ import annotations

from django.db.models import Q
from rest_framework import serializers

from .models import MasterDataItem

CATEGORY_SEPARATOR = ","


def split_category_codes(value) -> list[str]:
    if value in (None, ""):
        return []
    if isinstance(value, (list, tuple)):
        raw_values = value
    else:
        raw_values = str(value).split(CATEGORY_SEPARATOR)
    return [str(item).strip() for item in raw_values if str(item).strip()]


def normalize_category_codes(value, item_type: str, field_name: str) -> str:
    codes = split_category_codes(value)
    if not codes:
        raise serializers.ValidationError({field_name: "At least one category is required."})

    unique_codes = list(dict.fromkeys(codes))
    existing_codes = set(
        MasterDataItem.objects.filter(
            type=item_type,
            code__in=unique_codes,
            is_active=True,
        ).values_list("code", flat=True)
    )
    invalid_codes = sorted(set(unique_codes) - existing_codes)
    if invalid_codes:
        raise serializers.ValidationError({field_name: "Invalid or inactive category code."})
    return CATEGORY_SEPARATOR.join(unique_codes)


def build_categories_filter(field_name: str, category_codes: list[str]) -> Q:
    query = Q()
    for code in category_codes:
        query |= Q(**{field_name: code})
        query |= Q(**{f"{field_name}__startswith": f"{code}{CATEGORY_SEPARATOR}"})
        query |= Q(**{f"{field_name}__endswith": f"{CATEGORY_SEPARATOR}{code}"})
        query |= Q(**{f"{field_name}__contains": f"{CATEGORY_SEPARATOR}{code}{CATEGORY_SEPARATOR}"})
    return query


def count_category_codes(values) -> dict[str, int]:
    counts: dict[str, int] = {}
    for value in values:
        for code in split_category_codes(value):
            counts[code] = counts.get(code, 0) + 1
    return dict(sorted(counts.items()))
