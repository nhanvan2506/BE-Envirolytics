import json
import os
from datetime import timedelta
from io import BytesIO
from uuid import uuid4
from unittest.mock import Mock, patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.core.management.base import SystemCheckError
from django.db import ProgrammingError
from django.test import Client, TestCase, override_settings
from django.test.utils import isolate_apps
from django.urls import resolve, reverse
from django.utils import timezone
from PIL import Image
from rest_framework.exceptions import ValidationError
from rest_framework.test import APIRequestFactory, force_authenticate
from rest_framework_simplejwt.tokens import AccessToken

from api.models import (
    Agency,
    AuditLog,
    AuthAnalyticsSnapshot,
    User,
    UserSession,
    VerifyToken,
)
from api.security import should_enforce_csrf
from api.token_utils import create_email_verify_token, create_password_reset_token
from shared.kafka_config import (
    get_kafka_audit_hmac_secret,
    get_kafka_bootstrap_servers,
    sign_kafka_audit_payload,
    validate_kafka_audit_hmac_configuration,
)
from api.views import (
    AgencyListCreateView,
    AgencyLogoUploadView,
    AgencyRetrieveUpdateView,
    AgencyVerifyView,
    AuditLogListView,
    UserAvatarUploadView,
    UserListCreateView,
    UserProfileUpdateView,
    get_user_name,
    UserRetrieveUpdateDestroyView,
)
from api.monitoring import (
    ANALYTICS_SNAPSHOT_KEY,
    ANALYTICS_SNAPSHOT_WINDOW,
    AdminCentralizedLogsView,
    AdminDashboardSummaryView,
    AdminLogsSummaryView,
    AdminSecuritySummaryView,
    FeedbackModerationSummaryView,
    PipelineMonitoringSummaryView,
    ServiceManagementSummaryView,
    ServiceRateLimitView,
    ServiceStatusView,
    UserAdministrationSummaryView,
    _build_admin_response_envelope,
    _build_forwarded_auth_headers,
    build_admin_centralized_logs_payload,
    build_admin_dashboard_summary,
    build_admin_logs_summary,
    build_admin_security_summary,
    build_auth_dashboard_analytics_summary,
    build_feedback_moderation_summary,
    build_pipeline_monitoring_summary,
    build_system_service_management_summary,
    build_user_administration_summary,
    refresh_auth_analytics_snapshot,
)
from api.audit import hash_audit_identifier
from api.monitoring.utils import _validate_internal_url


def build_png_bytes(width=1, height=1):
    buffer = BytesIO()
    Image.new("RGB", (width, height), color=(255, 255, 255)).save(buffer, format="PNG")
    return buffer.getvalue()


def build_valid_tiny_png_bytes():
    return build_png_bytes()

class SecurityHelperTests(TestCase):
    @override_settings(
        MONITORING_SERVICE_TOKEN="monitor-token",
        CSRF_TRUSTED_BEARER_TOKENS=[],
    )
    def test_user_bearer_token_does_not_bypass_csrf(self):
        request = APIRequestFactory().post(
            "/api/auth/users/",
            {},
            format="json",
            HTTP_AUTHORIZATION="Bearer user-jwt-token",
        )

        self.assertTrue(should_enforce_csrf(request))

    @override_settings(
        MONITORING_SERVICE_TOKEN="",
        CSRF_TRUSTED_BEARER_TOKENS=[],
    )
    def test_unconfigured_service_bearer_token_does_not_bypass_csrf(self):
        request = APIRequestFactory().post(
            "/api/auth/admin/dashboard/",
            {},
            format="json",
            HTTP_AUTHORIZATION="Bearer svc_internal-token",
        )

        self.assertTrue(should_enforce_csrf(request))

    @override_settings(
        MONITORING_SERVICE_TOKEN="monitor-token",
        CSRF_TRUSTED_BEARER_TOKENS=["exact-service-token"],
    )
    def test_exact_service_bearer_token_bypasses_csrf(self):
        request = APIRequestFactory().post(
            "/api/auth/admin/dashboard/",
            {},
            format="json",
            HTTP_AUTHORIZATION="Bearer exact-service-token",
        )

        self.assertFalse(should_enforce_csrf(request))

    @override_settings(
        MONITORING_SERVICE_TOKEN="monitor-token",
        CSRF_TRUSTED_BEARER_TOKENS=[],
    )
    def test_monitoring_token_bypasses_csrf(self):
        request = APIRequestFactory().post(
            "/api/auth/admin/dashboard/",
            {},
            format="json",
            HTTP_AUTHORIZATION="Bearer monitor-token",
        )

        self.assertFalse(should_enforce_csrf(request))

class SettingsValidationTests(TestCase):
    def _generate_private_and_public_key_pair(self):
        private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        private_pem = private_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ).decode("utf-8")
        public_pem = private_key.public_key().public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        ).decode("utf-8")
        return private_pem, public_pem

    @override_settings(DEBUG=False, MONITORING_SERVICE_TOKEN_REQUIRED=True, MONITORING_SERVICE_TOKEN="")
    def test_missing_required_monitoring_token_is_detectable(self):
        from django.conf import settings

        self.assertTrue(settings.MONITORING_SERVICE_TOKEN_REQUIRED)
        self.assertFalse(settings.MONITORING_SERVICE_TOKEN)

    def test_auth_jwt_configuration_accepts_matching_asymmetric_key_pair(self):
        from apps.settings import validate_auth_jwt_configuration

        private_pem, public_pem = self._generate_private_and_public_key_pair()

        validate_auth_jwt_configuration("RS256", private_pem, public_pem)

    def test_auth_jwt_configuration_rejects_mismatched_key_pair(self):
        from apps.settings import validate_auth_jwt_configuration

        private_pem, _ = self._generate_private_and_public_key_pair()
        _, mismatched_public_pem = self._generate_private_and_public_key_pair()

        with self.assertRaises(ImproperlyConfigured) as raised:
            validate_auth_jwt_configuration("RS256", private_pem, mismatched_public_pem)

        self.assertIn("JWT_PUBLIC_KEY must match JWT_PRIVATE_KEY", str(raised.exception))

    def test_auth_jwt_configuration_rejects_missing_asymmetric_keys(self):
        from apps.settings import validate_auth_jwt_configuration

        with self.assertRaises(ImproperlyConfigured):
            validate_auth_jwt_configuration("RS256", "", "")


class KafkaAuditSignatureTests(TestCase):
    def _build_payload(self):
        return {
            "id": str(uuid4()),
            "service_name": "campaign-service",
            "actor_id": None,
            "action_code": "campaign.audit.test",
            "target_entity": "AuditLog",
            "target_id": "campaign-test",
            "changes_json": {"safe": "value"},
            "ip_address": None,
            "created_at": timezone.now().isoformat(),
        }

    @patch.dict(os.environ, {"KAFKA_AUDIT_HMAC_SECRET": "test-secret"}, clear=False)
    def test_consumer_rejects_unsigned_payload_when_hmac_secret_configured(self):
        from api.management.commands.consume_audit_logs import Command

        command = Command()
        payload = self._build_payload()

        self.assertFalse(command._is_trusted_payload(payload))

    @patch.dict(os.environ, {"KAFKA_AUDIT_HMAC_SECRET": "test-secret"}, clear=False)
    def test_consumer_rejects_invalid_hmac_signature(self):
        from api.management.commands.consume_audit_logs import Command

        command = Command()
        payload = self._build_payload()
        payload["audit_signature"] = "invalid"

        self.assertFalse(command._is_trusted_payload(payload))

    @patch.dict(os.environ, {"KAFKA_AUDIT_HMAC_SECRET": "test-secret"}, clear=False)
    def test_consumer_accepts_valid_hmac_signature(self):
        from api.management.commands.consume_audit_logs import Command

        command = Command()
        payload = self._build_payload()
        payload["audit_signature"] = sign_kafka_audit_payload(payload, "test-secret")

        self.assertTrue(command._is_trusted_payload(payload))

    @override_settings(DEBUG=False)
    @patch.dict(
        os.environ,
        {
            "DEBUG": "False",
            "KAFKA_ENABLED": "true",
            "KAFKA_AUDIT_HMAC_SECRET": "",
            "KAFKA_AUDIT_HMAC_COMPATIBILITY_MODE": "false",
        },
        clear=False,
    )
    def test_consumer_rejects_unsigned_payload_when_hmac_required_without_secret(self):
        from api.management.commands.consume_audit_logs import Command

        command = Command()
        payload = self._build_payload()

        self.assertFalse(command._is_trusted_payload(payload))
        self.assertFalse(validate_kafka_audit_hmac_configuration())

    @override_settings(DEBUG=True)
    @patch.dict(
        os.environ,
        {
            "DEBUG": "True",
            "KAFKA_AUDIT_HMAC_SECRET": "",
            "KAFKA_AUDIT_HMAC_COMPATIBILITY_MODE": "false",
            "KAFKA_AUDIT_HMAC_REQUIRED": "false",
        },
        clear=False,
    )
    def test_consumer_accepts_unsigned_payload_in_debug_compatibility_mode(self):
        from api.management.commands.consume_audit_logs import Command

        command = Command()
        payload = self._build_payload()

        self.assertTrue(command._is_trusted_payload(payload))

    @override_settings(DEBUG=False)
    @patch.dict(
        os.environ,
        {
            "DEBUG": "False",
            "KAFKA_ENABLED": "true",
            "KAFKA_AUDIT_HMAC_SECRET": "",
            "KAFKA_AUDIT_HMAC_COMPATIBILITY_MODE": "false",
        },
        clear=False,
    )
    def test_producer_refuses_unsigned_audit_when_hmac_required_without_secret(self):
        from shared.kafka_producer import publish_audit_log_event

        with patch("shared.kafka_producer.get_audit_log_producer") as mocked_get_producer:
            published = publish_audit_log_event("auth-service", self._build_payload())

        self.assertFalse(published)
        mocked_get_producer.assert_not_called()

    @override_settings(DEBUG=False)
    @patch.dict(
        os.environ,
        {
            "DEBUG": "False",
            "KAFKA_ENABLED": "true",
            "KAFKA_AUDIT_HMAC_SECRET": "producer-secret",
            "KAFKA_AUDIT_HMAC_COMPATIBILITY_MODE": "false",
        },
        clear=False,
    )
    def test_producer_signs_audit_payload_when_hmac_secret_configured(self):
        from shared.kafka_producer import publish_audit_log_event

        producer = Mock()
        payload = self._build_payload()

        with patch("shared.kafka_producer.get_audit_log_producer", return_value=producer):
            published = publish_audit_log_event("auth-service", payload)

        self.assertTrue(published)
        producer.produce.assert_called_once()
        produced_value = json.loads(producer.produce.call_args.kwargs["value"].decode("utf-8"))
        self.assertIn("audit_signature", produced_value)
        self.assertTrue(produced_value["audit_signature"])

    @override_settings(DEBUG=False)
    @patch.dict(
        os.environ,
        {
            "DEBUG": "False",
            "KAFKA_ENABLED": "true",
            "KAFKA_AUDIT_HMAC_SECRET": "",
            "KAFKA_AUDIT_HMAC_COMPATIBILITY_MODE": "true",
        },
        clear=False,
    )
    def test_explicit_compatibility_mode_allows_unsigned_payload_temporarily(self):
        from api.management.commands.consume_audit_logs import Command

        command = Command()
        payload = self._build_payload()

        self.assertTrue(command._is_trusted_payload(payload))
        self.assertTrue(validate_kafka_audit_hmac_configuration())

    @override_settings(DEBUG=False)
    @patch.dict(
        os.environ,
        {
            "DEBUG": "False",
            "KAFKA_ENABLED": "true",
            "KAFKA_AUDIT_HMAC_SECRET": "",
            "KAFKA_AUDIT_HMAC_COMPATIBILITY_MODE": "false",
        },
        clear=False,
    )
    def test_system_check_flags_missing_hmac_secret_in_production(self):
        with self.assertRaises(SystemCheckError) as raised:
            call_command("check")

        self.assertIn("api.E001", str(raised.exception))

    @override_settings(
        DEBUG=False,
        KAFKA_ENABLED=True,
        KAFKA_AUDIT_HMAC_COMPATIBILITY_MODE=True,
        KAFKA_AUDIT_HMAC_SECRET="",
    )
    def test_system_check_warns_for_hmac_compatibility_mode_in_production(self):
        from api.checks import kafka_audit_hmac_configuration_check

        messages = kafka_audit_hmac_configuration_check(None)

        self.assertIn("api.W002", [message.id for message in messages])
        self.assertNotIn("api.E001", [message.id for message in messages])

    @override_settings(
        KAFKA_BOOTSTRAP_SERVERS="settings-kafka:9092",
        KAFKA_AUDIT_HMAC_SECRET="settings-secret",
    )
    @patch.dict(
        os.environ,
        {
            "KAFKA_BOOTSTRAP_SERVERS": "env-kafka:9092",
            "KAFKA_AUDIT_HMAC_SECRET": "env-secret",
        },
        clear=False,
    )
    def test_kafka_config_prefers_django_settings_over_environment(self):
        self.assertEqual(get_kafka_bootstrap_servers(), "settings-kafka:9092")
        self.assertEqual(get_kafka_audit_hmac_secret(), "settings-secret")
