from __future__ import annotations

import json
import re
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Iterable
from uuid import UUID

from django.db import models
from django.utils import timezone
from rest_framework.request import Request

from shared.kafka_producer import publish_audit_log_event

from .models import AuditLog, AuditOutbox
from .security import get_client_ip as get_trusted_client_ip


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


REDACTED_VALUE = "[REDACTED]"
AUDIT_MAX_DEPTH = 6
AUDIT_MAX_KEYS = 80
AUDIT_MAX_LIST_ITEMS = 40
AUDIT_MAX_STRING_LENGTH = 512
AUDIT_MAX_BYTES = 8192
SENSITIVE_KEY_RE = re.compile(
    r"(password|token|jwt|otp|authorization|cookie|secret|credential|file_key|description|key)",
    re.IGNORECASE,
)


DEFAULT_ENTITY_AUDIT_FIELDS = {
    "Participant": {"id", "activity_id", "status", "joined_at", "left_at"},
    "Attachment": {
        "id",
        "owner_type",
        "owner_id",
        "file_name",
        "file_size",
        "mime_type",
        "uploader_name_snapshot",
        "is_deleted",
        "deleted_at",
        "created_at",
        "updated_at",
    },
}


def redact_audit_payload(value: Any, *, depth: int = 0, key_count: list[int] | None = None) -> Any:
    """Redact and bound audit payloads before storage or publication."""
    if key_count is None:
        key_count = [0]
    if depth > AUDIT_MAX_DEPTH:
        return "[TRUNCATED_DEPTH]"
    if isinstance(value, dict):
        redacted: dict[str, Any] = {}
        for raw_key, raw_item in value.items():
            key_count[0] += 1
            if key_count[0] > AUDIT_MAX_KEYS:
                redacted["_truncated"] = "key_limit_exceeded"
                break
            key = str(raw_key)[:128]
            redacted[key] = REDACTED_VALUE if SENSITIVE_KEY_RE.search(key) else redact_audit_payload(raw_item, depth=depth + 1, key_count=key_count)
        return redacted
    if isinstance(value, (list, tuple, set)):
        items = list(value)[:AUDIT_MAX_LIST_ITEMS]
        redacted_items = [redact_audit_payload(item, depth=depth + 1, key_count=key_count) for item in items]
        if len(value) > AUDIT_MAX_LIST_ITEMS:
            redacted_items.append("[TRUNCATED_LIST]")
        return redacted_items
    if isinstance(value, str) and len(value) > AUDIT_MAX_STRING_LENGTH:
        return f"{value[:AUDIT_MAX_STRING_LENGTH]}[TRUNCATED]"
    return value


def bound_audit_payload(value: Any) -> Any:
    redacted = redact_audit_payload(value)
    encoded = json.dumps(redacted, default=str, separators=(",", ":")).encode("utf-8")
    if len(encoded) <= AUDIT_MAX_BYTES:
        return redacted
    return {"_truncated": "payload_size_limit_exceeded", "original_size_bytes": len(encoded)}


def build_instance_snapshot(
    instance: models.Model,
    *,
    include_fields: Iterable[str] | None = None,
    exclude_fields: Iterable[str] | None = None,
) -> dict[str, Any]:
    """Build a normalized field snapshot for audit diffing."""
    if include_fields is None:
        include_fields = DEFAULT_ENTITY_AUDIT_FIELDS.get(instance.__class__.__name__)
    allowed_fields = set(include_fields or [])
    excluded_fields = set(exclude_fields or [])
    use_include_filter = include_fields is not None

    snapshot: dict[str, Any] = {}
    for field in instance._meta.fields:
        field_name = field.attname
        if field_name in excluded_fields:
            continue
        if use_include_filter and field_name not in allowed_fields:
            continue
        snapshot[field_name] = normalize_audit_value(getattr(instance, field_name))
    return snapshot


def build_changes(before: dict[str, Any] | None, after: dict[str, Any] | None) -> dict[str, Any]:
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

    return get_trusted_client_ip(request)


def _build_audit_payload(audit_log: AuditLog) -> dict[str, Any]:
    return {
        "event_id": str(audit_log.outbox_entries.first().event_id) if audit_log.outbox_entries.exists() else str(audit_log.id),
        "id": str(audit_log.id),
        "service_name": audit_log.service_name,
        "actor_id": str(audit_log.actor_id) if audit_log.actor_id else None,
        "action_code": audit_log.action_code,
        "target_entity": audit_log.target_entity,
        "target_id": audit_log.target_id,
        "changes_json": audit_log.changes_json or {},
        "ip_address": audit_log.ip_address,
        "created_at": audit_log.created_at.isoformat(),
    }


def publish_audit_outbox_entry(outbox_entry: AuditOutbox) -> bool:
    """Try to publish one outbox entry and update retry metadata."""
    now = timezone.now()
    outbox_entry.attempts += 1
    outbox_entry.last_attempt_at = now
    try:
        published = publish_audit_log_event(outbox_entry.service_name, outbox_entry.payload)
    except Exception as exc:
        published = False
        outbox_entry.last_error = str(exc)[:2000]
    else:
        outbox_entry.last_error = "" if published else "Kafka publish returned false."

    if published:
        outbox_entry.status = AuditOutbox.STATUS_SENT
        outbox_entry.sent_at = now
    else:
        outbox_entry.status = AuditOutbox.STATUS_FAILED
    outbox_entry.save(update_fields=["attempts", "last_attempt_at", "last_error", "status", "sent_at", "updated_at"])
    return published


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
    normalized_changes = bound_audit_payload(normalize_audit_value(changes_json or {}))

    audit_log = AuditLog.objects.create(
        actor_id=resolved_actor_id,
        action_code=action_code,
        target_entity=target_entity,
        target_id=normalized_target_id,
        changes_json=normalized_changes,
        ip_address=get_client_ip(request),
    )
    outbox_entry = AuditOutbox.objects.create(
        audit_log=audit_log,
        service_name=audit_log.service_name,
        payload={},
    )
    outbox_entry.payload = _build_audit_payload(audit_log)
    outbox_entry.save(update_fields=["payload", "updated_at"])
    return audit_log
