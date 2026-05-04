"""Consume normalized weather ingestion messages from Kafka."""

from __future__ import annotations

import json
import logging
import re
import signal
from typing import Any, Callable

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from shared.kafka_config import (
    build_kafka_consumer_config,
    get_kafka_consumer_poll_timeout_seconds,
    get_kafka_enabled,
)

from api import ingestion_service

logger = logging.getLogger(__name__)

try:
    from confluent_kafka import Consumer, KafkaError
except ImportError:  # pragma: no cover - handled at runtime
    Consumer = None
    KafkaError = None


DEFAULT_TOPIC = "weather.ingest.normalized"
DEFAULT_GROUP_ID = "weather-ingestion-consumer"
SERVICE_NAME = "weather-service-ingestion-consumer"
MAX_LOGGED_ERRORS = 5
MAX_LOGGED_ERROR_MESSAGE_CHARS = 200
SENSITIVE_ERROR_PATTERN = re.compile(
    r"\b(password|token|secret|authorization|api[_-]?key|x-api-key)\b\s*[:=]\s*[^,;]+",
    re.IGNORECASE,
)


class BadWeatherIngestionMessage(ValueError):
    """Raised when a Kafka message cannot be mapped to an ingestion payload."""


IngestFunc = Callable[[Any, dict[str, Any] | None], dict[str, Any]]


def _safe_event_id(message: Any) -> str:
    if isinstance(message, dict) and message.get("event_id"):
        return str(message.get("event_id"))[:80]
    return "unknown"


def _provider_info_from_message(message: dict[str, Any]) -> dict[str, Any] | None:
    provider_id = message.get("provider_id")
    if provider_id:
        return {"id": provider_id}

    provider = message.get("provider") or message.get("provider_info")
    if isinstance(provider, dict):
        return provider
    if isinstance(provider, str) and provider.strip():
        return {"name": provider.strip()}
    return None


def _record_with_envelope_defaults(
    record: Any,
    data_type: Any,
    occurred_at: Any,
) -> Any:
    if not isinstance(record, dict):
        return record

    normalized_record = dict(record)
    if data_type and not any(key in normalized_record for key in ("type", "data_type", "dtype")):
        normalized_record["type"] = data_type
    if occurred_at and not any(
        key in normalized_record for key in ("observed_at", "observed_at_unix", "timestamp", "time")
    ):
        normalized_record["observed_at"] = occurred_at
    return normalized_record


def decode_weather_ingestion_message(raw_value: bytes | str | None) -> tuple[Any, dict[str, Any] | None, str]:
    """Decode a Kafka message into the payload and provider_info expected by ingest_payload."""
    if raw_value is None:
        raise BadWeatherIngestionMessage("message value is empty")

    try:
        if isinstance(raw_value, bytes):
            message = json.loads(raw_value.decode("utf-8"))
        elif isinstance(raw_value, str):
            message = json.loads(raw_value)
        else:
            raise BadWeatherIngestionMessage("message value must be bytes or string")
    except UnicodeDecodeError as exc:
        raise BadWeatherIngestionMessage(f"message is not valid UTF-8: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise BadWeatherIngestionMessage(f"message is not valid JSON: {exc}") from exc

    if isinstance(message, list):
        return message, None, "unknown"

    if not isinstance(message, dict):
        raise BadWeatherIngestionMessage("message JSON must be an object or list")

    event_id = _safe_event_id(message)
    provider_info = _provider_info_from_message(message)

    if "records" in message:
        records = message.get("records")
        if not isinstance(records, list):
            raise BadWeatherIngestionMessage("envelope records must be a list")
        payload = [
            _record_with_envelope_defaults(
                record,
                message.get("data_type"),
                message.get("occurred_at"),
            )
            for record in records
        ]
        return payload, provider_info, event_id

    if "payload" in message:
        return message.get("payload"), provider_info, event_id

    return message, provider_info, event_id


def _sanitize_error_message(message: Any) -> str:
    text = str(message).replace("\r", " ").replace("\n", " ")
    text = SENSITIVE_ERROR_PATTERN.sub(lambda match: f"{match.group(1)}=<redacted>", text)
    if len(text) > MAX_LOGGED_ERROR_MESSAGE_CHARS:
        return f"{text[: MAX_LOGGED_ERROR_MESSAGE_CHARS - 3]}..."
    return text


def _summarize_ingestion_errors(errors: Any) -> list[dict[str, Any]]:
    if not isinstance(errors, list):
        return []

    summarized_errors = []
    for error in errors[:MAX_LOGGED_ERRORS]:
        if isinstance(error, dict):
            summarized_error: dict[str, Any] = {}
            if "index" in error:
                summarized_error["index"] = error["index"]
            summarized_error["message"] = _sanitize_error_message(error.get("message", error))
        else:
            summarized_error = {"message": _sanitize_error_message(error)}
        summarized_errors.append(summarized_error)
    return summarized_errors


def handle_weather_ingestion_message(
    raw_value: bytes | str | None,
    ingest_func: IngestFunc | None = None,
) -> bool:
    """Process one Kafka message; return True when the offset may be committed."""
    ingest = ingest_func or ingestion_service.ingest_payload

    try:
        payload, provider_info, event_id = decode_weather_ingestion_message(raw_value)
    except BadWeatherIngestionMessage as exc:
        logger.warning("Skipping invalid weather ingestion message: %s", exc)
        return True

    try:
        result = ingest(payload, provider_info=provider_info)
    except ingestion_service.IngestionError as exc:
        if str(exc).startswith("Provider resolution failed"):
            logger.exception(
                "Weather ingestion infrastructure failure for event_id=%s; offset will not be committed.",
                event_id,
            )
            raise
        logger.warning(
            "Skipping rejected weather ingestion message event_id=%s: %s",
            event_id,
            exc,
        )
        return True

    errors = result.get("errors", []) or []
    error_count = result.get("error_count", len(errors))
    if errors or error_count > 0:
        logger.warning(
            "Weather ingestion message had record errors event_id=%s created=%s total_received=%s "
            "error_count=%s errors=%s",
            event_id,
            result.get("created"),
            result.get("total_received"),
            error_count,
            _summarize_ingestion_errors(errors),
        )

    logger.info(
        "Processed weather ingestion message event_id=%s created=%s total_received=%s error_count=%s",
        event_id,
        result.get("created"),
        result.get("total_received"),
        error_count,
    )
    return True


class Command(BaseCommand):
    """Run the weather ingestion Kafka consumer loop."""

    help = "Consume normalized weather ingestion events from Kafka and ingest them into weather-service storage."

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._stopping = False

    def add_arguments(self, parser):
        parser.add_argument(
            "--topic",
            default=getattr(settings, "WEATHER_INGEST_KAFKA_TOPIC", DEFAULT_TOPIC),
            help="Kafka topic to consume.",
        )
        parser.add_argument(
            "--group-id",
            default=getattr(settings, "WEATHER_INGEST_KAFKA_GROUP_ID", DEFAULT_GROUP_ID),
            help="Kafka consumer group id.",
        )
        parser.add_argument(
            "--bootstrap-servers",
            default=getattr(settings, "KAFKA_BOOTSTRAP_SERVERS", "kafka:9092"),
            help="Kafka bootstrap server list.",
        )
        parser.add_argument(
            "--max-messages",
            type=int,
            default=None,
            help="Stop after processing this many messages. Use 0 for a dry startup check.",
        )
        parser.add_argument(
            "--poll-timeout",
            type=float,
            default=get_kafka_consumer_poll_timeout_seconds(),
            help="Kafka poll timeout in seconds.",
        )

    def handle(self, *args, **options):
        max_messages = options.get("max_messages")
        if max_messages is not None and max_messages < 0:
            raise CommandError("--max-messages must be greater than or equal to 0.")
        if max_messages == 0:
            self.stdout.write(self.style.SUCCESS("Weather ingestion consumer startup check passed."))
            return

        if not get_kafka_enabled():
            raise CommandError("Kafka consumer is disabled because KAFKA_ENABLED is false.")
        if Consumer is None:
            raise CommandError(
                "confluent-kafka is not installed. Add it to requirements before running the consumer."
            )

        topic = str(options["topic"])
        consumer = Consumer(self._build_consumer_config(options))
        self._install_signal_handlers()

        self.stdout.write(self.style.SUCCESS(f"Subscribed to Kafka topic '{topic}'."))
        consumer.subscribe([topic])

        processed_messages = 0
        try:
            while not self._stopping:
                if max_messages is not None and processed_messages >= max_messages:
                    break

                message = consumer.poll(float(options["poll_timeout"]))
                if message is None:
                    continue

                if message.error():
                    if KafkaError is not None and message.error().code() == KafkaError._PARTITION_EOF:
                        continue
                    logger.warning("Kafka weather ingestion consumer error: %s", message.error())
                    continue

                if handle_weather_ingestion_message(message.value()):
                    consumer.commit(message=message, asynchronous=False)
                    processed_messages += 1
        except KeyboardInterrupt:
            self.stdout.write(self.style.WARNING("Stopping weather ingestion Kafka consumer."))
        finally:
            consumer.close()

    def _build_consumer_config(self, options: dict[str, Any]) -> dict[str, Any]:
        config = build_kafka_consumer_config(SERVICE_NAME)
        config["bootstrap.servers"] = str(options["bootstrap_servers"])
        config["group.id"] = str(options["group_id"])
        config["enable.auto.commit"] = False
        return config

    def _install_signal_handlers(self) -> None:
        def stop_consumer(signum, frame):
            self._stopping = True

        signal.signal(signal.SIGTERM, stop_consumer)
        signal.signal(signal.SIGINT, stop_consumer)
