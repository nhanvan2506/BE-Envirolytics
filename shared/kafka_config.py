"""Shared Kafka configuration helpers for Envirolytics services."""

from __future__ import annotations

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


def _read_bool(name: str, default: bool) -> bool:
    raw_value = os.getenv(name)
    if raw_value is None:
        return default
    return raw_value.strip().lower() in {"1", "true", "yes", "on"}


def _read_int(name: str, default: int) -> int:
    raw_value = os.getenv(name)
    if raw_value is None:
        return default
    try:
        return int(raw_value)
    except (TypeError, ValueError):
        return default


def _read_float(name: str, default: float) -> float:
    raw_value = os.getenv(name)
    if raw_value is None:
        return default
    try:
        return float(raw_value)
    except (TypeError, ValueError):
        return default


def get_kafka_enabled() -> bool:
    """Return whether Kafka integrations are enabled for the current service."""
    return _read_bool("KAFKA_ENABLED", default=False)


def get_kafka_bootstrap_servers() -> str:
    """Return the Kafka bootstrap server list."""
    return os.getenv("KAFKA_BOOTSTRAP_SERVERS", DEFAULT_KAFKA_BOOTSTRAP_SERVERS)


def get_kafka_audit_topic() -> str:
    """Return the audit log topic name."""
    return os.getenv("KAFKA_AUDIT_TOPIC", DEFAULT_KAFKA_AUDIT_TOPIC)


def get_kafka_client_id(service_name: str | None = None) -> str:
    """Build a stable Kafka client id for the given service."""
    configured_client_id = os.getenv("KAFKA_CLIENT_ID")
    if configured_client_id:
        return configured_client_id
    if service_name:
        return f"{service_name}-audit"
    return DEFAULT_KAFKA_CLIENT_ID


def get_kafka_consumer_group_id() -> str:
    """Return the consumer group id used by the audit aggregator."""
    return os.getenv(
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
    configured_policy = os.getenv(
        "KAFKA_CONSUMER_AUTO_OFFSET_RESET",
        DEFAULT_KAFKA_CONSUMER_AUTO_OFFSET_RESET,
    )
    normalized_policy = configured_policy.strip().lower()
    if normalized_policy not in {"earliest", "latest"}:
        return DEFAULT_KAFKA_CONSUMER_AUTO_OFFSET_RESET
    return normalized_policy


def build_kafka_producer_config(service_name: str) -> dict[str, Any]:
    """Build producer configuration for confluent-kafka."""
    return {
        "bootstrap.servers": get_kafka_bootstrap_servers(),
        "client.id": get_kafka_client_id(service_name),
        "acks": os.getenv("KAFKA_PRODUCER_ACKS", DEFAULT_KAFKA_PRODUCER_ACKS),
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
