from __future__ import annotations

import json
import re
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Iterable
from uuid import UUID

import logging

from django.db import models, transaction

from shared.kafka_producer import publish_audit_log_event

from .models import AuditEventOutbox, AuditLog
from .security import get_client_ip as get_trusted_client_ip


logger = logging.getLogger(__name__)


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
    r"(password|token|jwt|otp|authorization|cookie|secret|credential|file_key|file_name|uploader_name|hash|text|content|reason|key)",
    re.IGNORECASE,
)

DEFAULT_ENTITY_AUDIT_FIELDS = {
    "Feedback": {
        "id",
        "author_id",
        "author_role",
        "subject_type",
        "campaign_id",
        "location_code",
        "status",
        "moderation_reason",
        "moderation_by",
        "is_deleted",
        "deleted_at",
        "deleted_by_id",
        "deletion_reason",
        "created_at",
        "updated_at",
        "moderated_at",
    },
    "FeedbackComment": {"id", "feedback_id", "author_id", "is_deleted", "deleted_at", "deleted_by_id", "created_at", "updated_at"},
    "FeedbackLike": {"id", "feedback_id", "user_id", "is_deleted", "deleted_at", "deleted_by_id", "created_at"},
    "Attachment": {
        "id",
        "feedback_id",
        "file_name",
        "file_size",
        "mime_type",
        "uploader_id",
        "uploader_name_snapshot",
        "is_deleted",
        "deleted_at",
        "deleted_by_id",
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
            redacted[key] = (
                REDACTED_VALUE
                if SENSITIVE_KEY_RE.search(key)
                else redact_audit_payload(raw_item, depth=depth + 1, key_count=key_count)
            )
        return redacted
    if isinstance(value, (list, tuple, set)):
        items = list(value)[:AUDIT_MAX_LIST_ITEMS]
        redacted_items = [
            redact_audit_payload(item, depth=depth + 1, key_count=key_count)
            for item in items
        ]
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


def get_client_ip(request) -> str | None:
    """Extract the client IP address using trusted proxy settings."""
    if request is None:
        return None

    return get_trusted_client_ip(request)


def _build_audit_payload(audit_log: AuditLog) -> dict[str, Any]:
    return {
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


def _publish_or_keep_outbox(outbox_id: Any) -> None:
    try:
        outbox = AuditEventOutbox.objects.select_related("audit_log").get(id=outbox_id)
    except AuditEventOutbox.DoesNotExist:
        logger.warning("Audit outbox event disappeared before publish: id=%s", outbox_id)
        return

    try:
        published = publish_audit_log_event(outbox.service_name, outbox.payload_json)
    except Exception as exc:  # pragma: no cover - defensive guard for producer regressions
        logger.exception("Audit event publish raised unexpectedly for outbox id=%s", outbox_id)
        outbox.mark_failed(exc)
        return

    if published:
        outbox.mark_published()
        return

    outbox.status = AuditEventOutbox.STATUS_PENDING
    outbox.attempts += 1
    outbox.last_error = "Kafka publish returned false; event remains pending for retry."
    outbox.save(update_fields=["status", "attempts", "last_error", "updated_at"])



def log_audit_event(
    *,
    request,
    action_code: str,
    target_entity: str,
    target_id: Any = None,
    changes_json: dict[str, Any] | None = None,
    actor_id: Any = None,
) -> AuditLog:
    """Persist an immutable audit log and durable Kafka publish intent."""
    request_user = getattr(request, "user", None) if request is not None else None
    resolved_actor_id = actor_id or getattr(request_user, "id", None)
    normalized_target_id = normalize_audit_value(target_id)
    normalized_changes = bound_audit_payload(normalize_audit_value(changes_json or {}))

    with transaction.atomic():
        audit_log = AuditLog.objects.create(
            actor_id=resolved_actor_id,
            action_code=action_code,
            target_entity=target_entity,
            target_id=normalized_target_id,
            changes_json=normalized_changes,
            ip_address=get_client_ip(request),
        )
        outbox = AuditEventOutbox.objects.create(
            audit_log=audit_log,
            service_name=audit_log.service_name,
            payload_json=_build_audit_payload(audit_log),
        )
        transaction.on_commit(lambda: _publish_or_keep_outbox(outbox.id))

    return audit_log
