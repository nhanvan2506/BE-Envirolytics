"""Consume centralized audit log messages from Kafka into auth-service storage."""

from __future__ import annotations

import json
import logging
from typing import Any

from django.core.management.base import BaseCommand, CommandError
from django.utils.dateparse import parse_datetime

from shared.kafka_config import (
    build_kafka_consumer_config,
    get_kafka_audit_allowed_services,
    get_kafka_audit_topic,
    get_kafka_consumer_batch_size,
    get_kafka_consumer_poll_timeout_seconds,
    get_kafka_enabled,
    log_kafka_audit_hmac_compatibility_warning,
    validate_kafka_audit_hmac_configuration,
    verify_kafka_audit_payload_signature,
)

from api.audit import bound_audit_payload
from api.models import AuditLog

logger = logging.getLogger(__name__)

try:
    from confluent_kafka import Consumer, KafkaError
except ImportError:  # pragma: no cover - handled at runtime
    Consumer = None
    KafkaError = None


REQUIRED_AUDIT_FIELDS = {
    "id",
    "service_name",
    "action_code",
    "target_entity",
    "changes_json",
}


class Command(BaseCommand):
    """Run the audit log Kafka consumer loop."""

    help = "Consume audit log events from Kafka and persist them into auth-service AuditLog storage."

    def handle(self, *args, **options):
        if not get_kafka_enabled():
            raise CommandError("Kafka consumer is disabled because KAFKA_ENABLED is false.")

        log_kafka_audit_hmac_compatibility_warning(logger, "consumer startup")

        if not validate_kafka_audit_hmac_configuration():
            raise CommandError(
                "KAFKA_AUDIT_HMAC_SECRET must be configured when Kafka audit is enabled and HMAC is required."
            )

        if Consumer is None:
            raise CommandError(
                "confluent-kafka is not installed. Add it to requirements before running the consumer."
            )

        consumer = Consumer(build_kafka_consumer_config("auth-service-consumer"))
        topic = get_kafka_audit_topic()
        batch_size = get_kafka_consumer_batch_size()
        poll_timeout = get_kafka_consumer_poll_timeout_seconds()

        self.stdout.write(self.style.SUCCESS(f"Subscribed to Kafka topic '{topic}'."))
        consumer.subscribe([topic])

        try:
            while True:
                processed_messages = 0
                for _ in range(batch_size):
                    message = consumer.poll(poll_timeout)
                    if message is None:
                        break

                    if message.error():
                        if KafkaError is not None and message.error().code() == KafkaError._PARTITION_EOF:
                            continue
                        logger.warning("Kafka consumer error: %s", message.error())
                        continue

                    self._persist_audit_log_message(message.value())
                    processed_messages += 1

                if processed_messages > 0:
                    consumer.commit(asynchronous=False)
        except KeyboardInterrupt:
            self.stdout.write(self.style.WARNING("Stopping audit log Kafka consumer."))
        finally:
            consumer.close()

    def _persist_audit_log_message(self, raw_value: bytes | None) -> None:
        """Deserialize and persist a single audit log payload."""
        if raw_value is None:
            return

        try:
            payload = json.loads(raw_value.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            logger.warning("Skipping invalid Kafka audit payload: %s", exc)
            return

        if not isinstance(payload, dict):
            logger.warning("Skipping non-object Kafka audit payload: %r", payload)
            return

        if not self._is_trusted_payload(payload):
            return

        normalized_payload = self._normalize_payload(payload)
        created_at = normalized_payload.pop("created_at", None)

        audit_log, created = AuditLog.objects.get_or_create(
            id=normalized_payload["id"],
            defaults=normalized_payload,
        )
        if created and created_at is not None:
            AuditLog.objects.filter(pk=audit_log.pk).update(created_at=created_at)

    def _is_trusted_payload(self, payload: dict[str, Any]) -> bool:
        if not REQUIRED_AUDIT_FIELDS.issubset(payload):
            logger.warning("Skipping audit payload with missing required fields.")
            return False

        audit_log_id = payload.get("id")
        if not audit_log_id:
            logger.warning("Skipping audit payload without id.")
            return False

        service_name = str(payload.get("service_name") or "")
        if service_name not in get_kafka_audit_allowed_services():
            logger.warning("Skipping audit payload from untrusted service %s.", service_name)
            return False

        changes_json = payload.get("changes_json")
        if not isinstance(changes_json, dict):
            logger.warning("Skipping audit payload with invalid changes_json schema.")
            return False

        if not verify_kafka_audit_payload_signature(payload):
            logger.warning("Skipping audit payload with invalid signature for service %s.", service_name)
            return False

        return True

    def _normalize_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Normalize message payload into Django model fields."""
        created_at = payload.get("created_at")
        parsed_created_at = None
        if isinstance(created_at, str):
            parsed_created_at = parse_datetime(created_at)

        changes_json = payload.get("changes_json")
        if not isinstance(changes_json, dict):
            changes_json = {}

        changes_json = bound_audit_payload(changes_json)

        return {
            "id": str(payload.get("id")),
            "service_name": str(payload.get("service_name") or "auth-service"),
            "actor_id": payload.get("actor_id") or None,
            "action_code": str(payload.get("action_code") or "unknown"),
            "target_entity": str(payload.get("target_entity") or "Unknown"),
            "target_id": payload.get("target_id") or None,
            "changes_json": changes_json,
            "ip_address": payload.get("ip_address") or None,
            "created_at": parsed_created_at,
        }
