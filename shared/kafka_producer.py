"""Shared Kafka producer utilities for audit log publishing."""

from __future__ import annotations

import json
import logging
from typing import Any

from .kafka_config import (
    build_kafka_producer_config,
    get_kafka_audit_hmac_required,
    get_kafka_audit_hmac_secret,
    get_kafka_audit_topic,
    get_kafka_enabled,
    log_kafka_audit_hmac_compatibility_warning,
    sign_kafka_audit_payload,
)

logger = logging.getLogger(__name__)

try:
    from confluent_kafka import Producer
except ImportError:  # pragma: no cover - handled gracefully when dependency is absent
    Producer = None


_producer_cache: dict[str, Any] = {}


def _build_delivery_callback(service_name: str, audit_log_id: str):
    """Build a delivery callback for audit log events."""

    def _delivery_callback(err, msg):
        if err is not None:
            logger.warning(
                "Failed to deliver audit log message for %s with id=%s: %s",
                service_name,
                audit_log_id,
                err,
            )

    return _delivery_callback


def get_audit_log_producer(service_name: str):
    """Return a cached Kafka producer instance for the given service."""
    if not get_kafka_enabled():
        return None

    if Producer is None:
        logger.warning(
            "Kafka is enabled but confluent-kafka is not installed for service %s.",
            service_name,
        )
        return None

    producer = _producer_cache.get(service_name)
    if producer is not None:
        return producer

    producer = Producer(build_kafka_producer_config(service_name))
    _producer_cache[service_name] = producer
    return producer


def publish_audit_log_event(service_name: str, payload: dict[str, Any]) -> bool:
    """Publish an audit log payload to Kafka without interrupting request flow."""
    if not get_kafka_enabled():
        return False

    audit_log_id = str(payload.get("id") or "unknown")
    log_kafka_audit_hmac_compatibility_warning(logger, f"producer:{service_name}")
    signing_secret = get_kafka_audit_hmac_secret()
    if get_kafka_audit_hmac_required() and not signing_secret:
        logger.error(
            "Kafka audit HMAC secret is required; refusing to publish unsigned audit log for %s with id=%s.",
            service_name,
            audit_log_id,
        )
        return False

    producer = get_audit_log_producer(service_name)
    if producer is None:
        return False

    topic = get_kafka_audit_topic()
    outbound_payload = dict(payload)
    if signing_secret:
        outbound_payload["audit_signature"] = sign_kafka_audit_payload(outbound_payload, signing_secret)

    try:
        producer.produce(
            topic=topic,
            key=service_name,
            value=json.dumps(outbound_payload).encode("utf-8"),
            on_delivery=_build_delivery_callback(service_name, audit_log_id),
        )
        producer.poll(0)
        return True
    except BufferError as exc:
        logger.warning(
            "Kafka producer queue is full while publishing audit log for %s with id=%s: %s",
            service_name,
            audit_log_id,
            exc,
        )
    except Exception as exc:  # pragma: no cover - defensive runtime guard
        logger.warning(
            "Failed to publish audit log to Kafka for %s with id=%s: %s",
            service_name,
            audit_log_id,
            exc,
        )

    return False


def flush_audit_log_producers(timeout_seconds: float = 5.0) -> None:
    """Flush all cached producers."""
    for producer in _producer_cache.values():
        try:
            producer.flush(timeout_seconds)
        except Exception:  # pragma: no cover - defensive cleanup guard
            continue
