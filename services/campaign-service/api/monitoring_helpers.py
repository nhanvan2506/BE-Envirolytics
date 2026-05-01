from datetime import timezone as datetime_timezone

from django.utils import timezone


def format_timestamp(value):
    if value is None:
        return None
    if timezone.is_naive(value):
        value = timezone.make_aware(value, datetime_timezone.utc)
    return value.astimezone(datetime_timezone.utc).isoformat().replace("+00:00", "Z")


def normalize_timestamp(value):
    if value is None:
        return None
    if timezone.is_naive(value):
        return timezone.make_aware(value, datetime_timezone.utc)
    return value.astimezone(datetime_timezone.utc)


def age_seconds(reference, value):
    normalized_reference = normalize_timestamp(reference)
    normalized_value = normalize_timestamp(value)
    if normalized_reference is None or normalized_value is None:
        return None
    return max(int((normalized_reference - normalized_value).total_seconds()), 0)
