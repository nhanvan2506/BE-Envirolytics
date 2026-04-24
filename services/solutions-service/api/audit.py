from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Iterable
from uuid import UUID

from django.db import models
from rest_framework.request import Request

from shared.kafka_producer import publish_audit_log_event

from .models import AuditLog


def normalize_audit_value(value: Any) -> Any:
    """Convert values into JSON-serializable audit payloads."""
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, (UUID, Decimal)):
        return str(value)
    if isinstance(value, models.Model):
        return str(value.pk)
    if isinstance(value, dict):
        return {str(key): normalize_audit_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [normalize_audit_value(item) for item in value]
    return value


def build_instance_snapshot(
    instance: models.Model,
    *,
    include_fields: Iterable[str] | None = None,
    exclude_fields: Iterable[str] | None = None,
) -> dict[str, Any]:
    """Build a normalized field snapshot for audit diffing."""
    allowed_fields = set(include_fields or [])
    excluded_fields = set(exclude_fields or [])
    use_include_filter = include_fields is not None

    snapshot: dict[str, Any] = {}
    for field in instance._meta.fields:
        field_name = field.name
        if field_name in excluded_fields:
            continue
        if use_include_filter and field_name not in allowed_fields:
            continue
        snapshot[field_name] = normalize_audit_value(getattr(instance, field_name))
    return snapshot


def build_changes(
    before: dict[str, Any] | None,
    after: dict[str, Any] | None,
) -> dict[str, Any]:
    """Build a field-level before/after diff for audit logs."""
    previous = before or {}
    current = after or {}

    changes: dict[str, Any] = {}
    for key in sorted(set(previous) | set(current)):
        before_value = previous.get(key)
        after_value = current.get(key)
        if before_value != after_value:
            changes[key] = {
                "before": before_value,
                "after": after_value,
            }
    return changes


def get_client_ip(request: Request | None) -> str | None:
    """Extract the client IP address from common proxy headers."""
    if request is None:
        return None

    forwarded_for = request.META.get("HTTP_X_FORWARDED_FOR")
    if forwarded_for:
        return forwarded_for.split(",")[0].strip() or None

    real_ip = request.META.get("HTTP_X_REAL_IP")
    if real_ip:
        return real_ip.strip() or None

    remote_addr = request.META.get("REMOTE_ADDR")
    if remote_addr:
        return remote_addr.strip() or None

    return None


def log_audit_event(
    *,
    request: Request | None,
    action_code: str,
    target_entity: str,
    target_id: Any = None,
    changes_json: dict[str, Any] | None = None,
    actor_id: Any = None,
) -> AuditLog:
    """Persist an audit log entry for a sensitive operation."""
    request_user = getattr(request, "user", None) if request is not None else None
    resolved_actor_id = actor_id or getattr(request_user, "id", None)
    normalized_target_id = normalize_audit_value(target_id)
    normalized_changes = normalize_audit_value(changes_json or {})

    audit_log = AuditLog.objects.create(
        actor_id=resolved_actor_id,
        action_code=action_code,
        target_entity=target_entity,
        target_id=normalized_target_id,
        changes_json=normalized_changes,
        ip_address=get_client_ip(request),
    )
    publish_audit_log_event(
        audit_log.service_name,
        {
            "id": str(audit_log.id),
            "service_name": audit_log.service_name,
            "actor_id": str(audit_log.actor_id) if audit_log.actor_id else None,
            "action_code": audit_log.action_code,
            "target_entity": audit_log.target_entity,
            "target_id": audit_log.target_id,
            "changes_json": audit_log.changes_json or {},
            "ip_address": audit_log.ip_address,
            "created_at": audit_log.created_at.isoformat(),
        },
    )
    return audit_log
