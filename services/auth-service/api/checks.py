from django.conf import settings
from django.core.checks import Error, Warning, register

from shared.kafka_config import (
    get_kafka_audit_hmac_required,
    get_kafka_audit_hmac_secret,
    get_kafka_enabled,
    kafka_audit_hmac_compatibility_enabled_in_production,
)


@register()
def kafka_audit_hmac_configuration_check(app_configs, **kwargs):
    if not get_kafka_enabled():
        return []
    messages = []
    if get_kafka_audit_hmac_required() and not get_kafka_audit_hmac_secret():
        messages.append(
            Error(
                "KAFKA_AUDIT_HMAC_SECRET must be configured when Kafka audit is enabled in production.",
                hint=(
                    "Set KAFKA_AUDIT_HMAC_SECRET to a strong shared secret, or enable "
                    "KAFKA_AUDIT_HMAC_COMPATIBILITY_MODE only for a planned temporary migration."
                ),
                id="api.E001",
            )
        )
    if kafka_audit_hmac_compatibility_enabled_in_production():
        messages.append(
            Warning(
                "KAFKA_AUDIT_HMAC_COMPATIBILITY_MODE is enabled while DEBUG is false.",
                hint=(
                    "Keep compatibility mode enabled only for a planned short migration window; "
                    "configure KAFKA_AUDIT_HMAC_SECRET and disable compatibility mode afterwards."
                ),
                id="api.W002",
            )
        )
    return messages


@register()
def service_control_break_glass_check(app_configs, **kwargs):
    if not getattr(settings, "SERVICE_CONTROL_BREAK_GLASS_FAIL_OPEN", False):
        return []
    return [
        Warning(
            "SERVICE_CONTROL_BREAK_GLASS_FAIL_OPEN is enabled.",
            hint=(
                "This emergency setting makes service-control Redis failures fail open. "
                "Disable it immediately after recovery."
            ),
            id="api.W001",
        )
    ]
