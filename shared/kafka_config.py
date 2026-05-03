"""Shared Kafka configuration helpers for Envirolytics services."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
from typing import Any

DEFAULT_KAFKA_BOOTSTRAP_SERVERS = "kafka:9092"
DEFAULT_KAFKA_AUDIT_TOPIC = "audit-logs"
DEFAULT_KAFKA_CLIENT_ID = "envirolytics"
DEFAULT_KAFKA_CONSUMER_GROUP_ID = "audit-log-aggregator"
DEFAULT_KAFKA_CONSUMER_BATCH_SIZE = 100
DEFAULT_KAFKA_CONSUMER_POLL_TIMEOUT_SECONDS = 1.0
DEFAULT_KAFKA_CONSUMER_AUTO_OFFSET_RESET = "earliest"
DEFAULT_KAFKA_PRODUCER_ACKS = "1"
DEFAULT_KAFKA_PRODUCER_RETRIES = 3
DEFAULT_KAFKA_PRODUCER_LINGER_MS = 50
DEFAULT_KAFKA_PRODUCER_DELIVERY_TIMEOUT_MS = 30000
DEFAULT_KAFKA_AUDIT_ALLOWED_SERVICES = (
    "auth-service",
    "campaign-service",
    "feedback-service",
    "forecast-service",
    "weather-service",
    "solutions-service",
)
KAFKA_AUDIT_SIGNATURE_FIELD = "audit_signature"


def _read_setting(name: str) -> tuple[bool, Any]:
    try:
        from django.conf import settings

        if settings.configured and hasattr(settings, name):
            return True, getattr(settings, name)
    except Exception:
        pass
    return False, None


def _read_value(name: str, default: Any) -> Any:
    found, value = _read_setting(name)
    if found:
        return value
    return os.getenv(name, default)


def _read_bool(name: str, default: bool) -> bool:
    raw_value = _read_value(name, default)
    if isinstance(raw_value, bool):
        return raw_value
    if raw_value is None:
        return default
    return str(raw_value).strip().lower() in {"1", "true", "yes", "on"}


def _read_int(name: str, default: int) -> int:
    raw_value = _read_value(name, default)
    if raw_value is None:
        return default
    try:
        return int(raw_value)
    except (TypeError, ValueError):
        return default


def _read_float(name: str, default: float) -> float:
    raw_value = _read_value(name, default)
    if raw_value is None:
        return default
    try:
        return float(raw_value)
    except (TypeError, ValueError):
        return default


def _read_string(name: str, default: str) -> str:
    raw_value = _read_value(name, default)
    if raw_value is None:
        return default
    return str(raw_value)


def get_kafka_enabled() -> bool:
    """Return whether Kafka integrations are enabled for the current service."""
    return _read_bool("KAFKA_ENABLED", default=False)


def get_kafka_bootstrap_servers() -> str:
    """Return the Kafka bootstrap server list."""
    return _read_string("KAFKA_BOOTSTRAP_SERVERS", DEFAULT_KAFKA_BOOTSTRAP_SERVERS)


def get_kafka_audit_topic() -> str:
    """Return the audit log topic name."""
    return _read_string("KAFKA_AUDIT_TOPIC", DEFAULT_KAFKA_AUDIT_TOPIC)


def get_kafka_client_id(service_name: str | None = None) -> str:
    """Build a stable Kafka client id for the given service."""
    configured_client_id = _read_string("KAFKA_CLIENT_ID", "")
    if configured_client_id:
        return configured_client_id
    if service_name:
        return f"{service_name}-audit"
    return DEFAULT_KAFKA_CLIENT_ID


def get_kafka_consumer_group_id() -> str:
    """Return the consumer group id used by the audit aggregator."""
    return _read_string(
        "KAFKA_CONSUMER_GROUP_ID",
        DEFAULT_KAFKA_CONSUMER_GROUP_ID,
    )


def get_kafka_consumer_batch_size() -> int:
    """Return the maximum number of messages processed per batch."""
    return max(1, _read_int("KAFKA_CONSUMER_BATCH_SIZE", DEFAULT_KAFKA_CONSUMER_BATCH_SIZE))


def get_kafka_consumer_poll_timeout_seconds() -> float:
    """Return the Kafka consumer poll timeout in seconds."""
    return max(
        0.1,
        _read_float(
            "KAFKA_CONSUMER_POLL_TIMEOUT",
            DEFAULT_KAFKA_CONSUMER_POLL_TIMEOUT_SECONDS,
        ),
    )


def get_kafka_consumer_auto_offset_reset() -> str:
    """Return the Kafka auto offset reset policy for the consumer."""
    configured_policy = _read_string(
        "KAFKA_CONSUMER_AUTO_OFFSET_RESET",
        DEFAULT_KAFKA_CONSUMER_AUTO_OFFSET_RESET,
    )
    normalized_policy = configured_policy.strip().lower()
    if normalized_policy not in {"earliest", "latest"}:
        return DEFAULT_KAFKA_CONSUMER_AUTO_OFFSET_RESET
    return normalized_policy


def _read_list(name: str, default: tuple[str, ...]) -> list[str]:
    raw_value = _read_value(name, None)
    if raw_value is None:
        return list(default)
    if isinstance(raw_value, (list, tuple, set)):
        return [str(item).strip() for item in raw_value if str(item).strip()]
    return [item.strip() for item in str(raw_value).split(",") if item.strip()]


def get_kafka_audit_allowed_services() -> set[str]:
    """Return service names allowed to publish centralized audit records."""
    return set(_read_list("KAFKA_AUDIT_ALLOWED_SERVICES", DEFAULT_KAFKA_AUDIT_ALLOWED_SERVICES))


def get_kafka_audit_hmac_secret() -> str:
    """Return optional HMAC secret used to sign audit log messages."""
    return _read_string("KAFKA_AUDIT_HMAC_SECRET", "").strip()


def get_debug_enabled() -> bool:
    """Return whether the current process is running in debug mode."""
    try:
        from django.conf import settings

        if settings.configured:
            return bool(settings.DEBUG)
    except Exception:
        pass
    return _read_bool("DEBUG", default=False)


def get_kafka_audit_hmac_compatibility_mode() -> bool:
    """Return whether unsigned Kafka audit messages are temporarily allowed."""
    return _read_bool("KAFKA_AUDIT_HMAC_COMPATIBILITY_MODE", default=False)


def get_kafka_audit_hmac_required() -> bool:
    """Return whether Kafka audit messages must be signed."""
    if get_kafka_audit_hmac_compatibility_mode():
        return False
    if not get_debug_enabled():
        return True
    return _read_bool("KAFKA_AUDIT_HMAC_REQUIRED", default=False)


def kafka_audit_hmac_compatibility_enabled_in_production() -> bool:
    """Return whether Kafka audit HMAC compatibility mode is enabled outside debug."""
    return (
        get_kafka_enabled()
        and not get_debug_enabled()
        and get_kafka_audit_hmac_compatibility_mode()
    )


def log_kafka_audit_hmac_compatibility_warning(logger, context: str) -> None:
    """Log a warning when production accepts unsigned Kafka audit payloads temporarily."""
    if not kafka_audit_hmac_compatibility_enabled_in_production():
        return
    logger.warning(
        "KAFKA_AUDIT_HMAC_COMPATIBILITY_MODE is enabled in production for %s; "
        "unsigned Kafka audit messages may be accepted during migration.",
        context,
    )


def validate_kafka_audit_hmac_configuration() -> bool:
    """Return whether Kafka audit HMAC settings are safe for the current mode."""
    if not get_kafka_enabled():
        return True
    if not get_kafka_audit_hmac_required():
        return True
    return bool(get_kafka_audit_hmac_secret())


def canonicalize_kafka_audit_payload(payload: dict[str, Any]) -> bytes:
    """Serialize audit payload deterministically for HMAC signing."""
    unsigned_payload = {
        key: value
        for key, value in payload.items()
        if key != KAFKA_AUDIT_SIGNATURE_FIELD
    }
    return json.dumps(
        unsigned_payload,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")


def sign_kafka_audit_payload(payload: dict[str, Any], secret: str | None = None) -> str:
    """Build the audit payload HMAC signature."""
    signing_secret = secret if secret is not None else get_kafka_audit_hmac_secret()
    return hmac.new(
        signing_secret.encode("utf-8"),
        canonicalize_kafka_audit_payload(payload),
        hashlib.sha256,
    ).hexdigest()


def verify_kafka_audit_payload_signature(payload: dict[str, Any], secret: str | None = None) -> bool:
    """Verify an audit payload signature when a shared secret is configured or required."""
    signing_secret = secret if secret is not None else get_kafka_audit_hmac_secret()
    if not signing_secret:
        return not get_kafka_audit_hmac_required()
    provided_signature = payload.get(KAFKA_AUDIT_SIGNATURE_FIELD)
    if not isinstance(provided_signature, str) or not provided_signature:
        return False
    expected_signature = sign_kafka_audit_payload(payload, signing_secret)
    return hmac.compare_digest(provided_signature, expected_signature)


def build_kafka_producer_config(service_name: str) -> dict[str, Any]:
    """Build producer configuration for confluent-kafka."""
    return {
        "bootstrap.servers": get_kafka_bootstrap_servers(),
        "client.id": get_kafka_client_id(service_name),
        "acks": _read_string("KAFKA_PRODUCER_ACKS", DEFAULT_KAFKA_PRODUCER_ACKS),
        "retries": _read_int("KAFKA_PRODUCER_RETRIES", DEFAULT_KAFKA_PRODUCER_RETRIES),
        "linger.ms": _read_int("KAFKA_PRODUCER_LINGER_MS", DEFAULT_KAFKA_PRODUCER_LINGER_MS),
        "delivery.timeout.ms": _read_int(
            "KAFKA_PRODUCER_DELIVERY_TIMEOUT_MS",
            DEFAULT_KAFKA_PRODUCER_DELIVERY_TIMEOUT_MS,
        ),
    }


def build_kafka_consumer_config(service_name: str) -> dict[str, Any]:
    """Build consumer configuration for confluent-kafka."""
    return {
        "bootstrap.servers": get_kafka_bootstrap_servers(),
        "group.id": get_kafka_consumer_group_id(),
        "client.id": get_kafka_client_id(service_name),
        "auto.offset.reset": get_kafka_consumer_auto_offset_reset(),
        "enable.auto.commit": False,
    }
