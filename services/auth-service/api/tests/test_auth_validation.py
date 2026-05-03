import json
import os
from datetime import timedelta
from io import BytesIO
from uuid import uuid4
from unittest.mock import Mock, patch

from django.core.cache import cache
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
    UserPasswordChangeView,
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

class AuthValidationViewTests(TestCase):
    def setUp(self):
        self.factory = APIRequestFactory()
        self.client = Client(enforce_csrf_checks=False)
        self.user = User.objects.create_user(
            username="valid_user",
            email="valid@example.com",
            password="Strongpass123!",
            first_name="Valid",
            last_name="User",
            phone="0123456798",
            region_id=1,
            role=User.Role.CIVILIAN,
            status=User.Status.ACTIVE,
        )
        self.admin_user = User.objects.create_user(
            username="valid_admin",
            email="valid-admin@example.com",
            password="Strongpass123!",
            first_name="Valid",
            last_name="Admin",
            phone="0123456797",
            region_id=2,
            role=User.Role.ADMIN,
            status=User.Status.ACTIVE,
        )

    def _authenticate(self, request, user=None):
        force_authenticate(request, user=user or self.user)
        return request

    def test_register_rejects_invalid_user_input_with_clear_field_errors(self):
        payload = {
            "username": "1Bad User",
            "password": "weakpass",
            "email": "bad..email@example.com",
            "first_name": "A",
            "last_name": "Nguyen2",
            "phone": "+84 901234567",
            "region_id": 3.5,
        }
        request = self.factory.post("/api/auth/users/", payload, format="json")

        response = UserListCreateView.as_view()(request)

        self.assertEqual(response.status_code, 400)
        self.assertIn("Username must be 3-20 characters", str(response.data["username"][0]))
        self.assertIn("Password must be 8-128 characters", str(response.data["password"][0]))
        self.assertEqual(
            str(response.data["email"][0]),
            "Email must not contain consecutive dots.",
        )
        self.assertEqual(
            str(response.data["first_name"][0]),
            "First name must be at least 2 characters.",
        )
        self.assertEqual(
            str(response.data["last_name"][0]),
            "Last name must not contain digits.",
        )
        self.assertEqual(str(response.data["phone"][0]), "Phone must not contain spaces.")
        self.assertEqual(str(response.data["region_id"][0]), "Region must be an integer.")

    def test_register_accepts_valid_vietnamese_profile_input(self):
        payload = {
            "username": "new_user1",
            "password": "Strongpass123!",
            "email": "new-user@example.com",
            "first_name": "Ngọc",
            "last_name": "Anh",
            "phone": "+849012345678",
            "region_id": 79,
        }
        request = self.factory.post("/api/auth/users/", payload, format="json")

        response = UserListCreateView.as_view()(request)

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["username"], payload["username"])
        created_user = User.objects.get(username=payload["username"])
        self.assertEqual(created_user.email, payload["email"])
        self.assertTrue(created_user.check_password(payload["password"]))

    def test_public_register_ignores_admin_role_payload(self):
        payload = {
            "username": "role_safe_user",
            "password": "Strongpass123!",
            "email": "role-safe@example.com",
            "first_name": "Role",
            "last_name": "Safe",
            "phone": "0123456796",
            "region_id": 79,
            "role": "ADMIN",
        }
        request = self.factory.post("/api/auth/users/", payload, format="json")

        response = UserListCreateView.as_view()(request)

        self.assertEqual(response.status_code, 201)
        created_user = User.objects.get(username=payload["username"])
        self.assertEqual(created_user.role, User.Role.CIVILIAN)
        self.assertNotEqual(created_user.role, User.Role.ADMIN)

    @override_settings(
        REST_FRAMEWORK={
            "DEFAULT_AUTHENTICATION_CLASSES": ("api.authentication.CookieJWTAuthentication",),
            "DEFAULT_PERMISSION_CLASSES": ("rest_framework.permissions.IsAuthenticated",),
            "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
            "DEFAULT_THROTTLE_RATES": {"signup": "1000/min"},
        }
    )
    def test_register_uses_agency_phone_when_phone_is_blank(self):
        agency = Agency.objects.create(
            name="Registration Agency",
            email="registration-agency@example.gov.vn",
            domain="registration-agency.gov.vn",
            location="Hanoi",
            is_verified=True,
            contact_information={"phone": "84 901 222 333"},
        )
        payload = {
            "username": "agency_user_1",
            "password": "Strongpass123!",
            "email": "agency-user-1@example.com",
            "first_name": "Agency",
            "last_name": "Registrant",
            "phone": "",
            "agency": str(agency.id),
            "region_id": 79,
        }
        request = self.factory.post(
            "/api/auth/users/",
            payload,
            format="json",
            REMOTE_ADDR="127.0.0.99",
        )

        response = UserListCreateView.as_view()(request)

        self.assertEqual(response.status_code, 201)
        created_user = User.objects.get(username=payload["username"])
        self.assertEqual(created_user.phone, "+84901222333")

    @patch("api.views.should_enforce_csrf", return_value=False)
    def test_login_returns_format_errors_and_generic_bad_credentials_message(self, _):
        invalid_format_response = self.client.post(
            reverse("login"),
            data=json.dumps({"username": "Bad User", "password": "bad pass"}),
            content_type="application/json",
        )
        self.assertEqual(invalid_format_response.status_code, 400)
        self.assertIn("username", invalid_format_response.json())
        self.assertEqual(
            invalid_format_response.json()["password"][0],
            "Password must not contain spaces.",
        )

        bad_credentials_response = self.client.post(
            reverse("login"),
            data=json.dumps({"username": self.user.username, "password": "Wrongpass123!"}),
            content_type="application/json",
        )
        self.assertEqual(bad_credentials_response.status_code, 401)
        self.assertEqual(
            bad_credentials_response.json()["detail"][0],
            "Unable to log in with the provided username and password.",
        )
        failure_log = AuditLog.objects.filter(action_code="auth.login.failure").latest("created_at")
        expected_hash = hash_audit_identifier(self.user.username)
        self.assertEqual(failure_log.target_id, expected_hash)
        self.assertEqual(failure_log.changes_json["submitted_identifier_hash"], expected_hash)
        self.assertNotIn(self.user.username, json.dumps(failure_log.changes_json))

    @patch("api.views.auth_views.should_enforce_csrf", return_value=False)
    @patch("api.views.auth_views.CustomTokenObtainPairSerializer.is_valid")
    def test_login_internal_token_error_returns_json_not_debug_html(self, mocked_is_valid, _):
        mocked_is_valid.side_effect = RuntimeError("token backend unavailable")

        response = self.client.post(
            reverse("login"),
            data=json.dumps({"username": self.user.username, "password": "Strongpass123!"}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response["Content-Type"], "application/json")
        self.assertEqual(
            response.json(),
            {"detail": "Login is temporarily unavailable. Please try again later."},
        )
        self.assertNotIn(b"<!DOCTYPE html>", response.content)

    @patch("api.views.should_enforce_csrf", return_value=False)
    def test_profile_update_validates_only_editable_profile_fields(self, _):
        payload = {
            "first_name": "A",
            "last_name": "Minh",
            "phone": "8490123456",
            "region_id": "79",
        }
        request = self._authenticate(
            self.factory.patch("/api/auth/users/profile/", payload, format="json")
        )

        response = UserProfileUpdateView.as_view()(request)

        self.assertEqual(response.status_code, 400)
        self.assertNotIn("username", response.data)
        self.assertNotIn("email", response.data)
        self.assertNotIn("password", response.data)
        self.assertEqual(str(response.data["first_name"][0]), "First name must be at least 2 characters.")
        self.assertEqual(str(response.data["phone"][0]), "Phone must start with 0 or +84.")
        self.assertEqual(str(response.data["region_id"][0]), "Region must be an integer.")

    @patch("api.views.user_views.should_enforce_csrf", return_value=False)
    def test_password_change_updates_password_and_revokes_other_sessions(self, _):
        other_session = UserSession.objects.create(
            user=self.user,
            refresh_jti="other-refresh-jti",
            user_agent="other browser",
        )
        payload = {
            "current_password": "Strongpass123!",
            "password": "Newstrong123!",
            "confirm_password": "Newstrong123!",
        }
        request = self._authenticate(
            self.factory.post("/api/auth/users/me/password/", payload, format="json")
        )

        response = UserPasswordChangeView.as_view()(request)

        self.assertEqual(response.status_code, 200)
        self.user.refresh_from_db()
        other_session.refresh_from_db()
        self.assertTrue(self.user.check_password("Newstrong123!"))
        self.assertTrue(other_session.is_revoked)
        self.assertTrue(
            AuditLog.objects.filter(
                action_code="auth.password_change",
                target_id=str(self.user.id),
            ).exists()
        )

    @patch("api.views.user_views.should_enforce_csrf", return_value=False)
    def test_password_change_requires_current_password(self, _):
        payload = {
            "current_password": "Wrongpass123!",
            "password": "Newstrong123!",
            "confirm_password": "Newstrong123!",
        }
        request = self._authenticate(
            self.factory.post("/api/auth/users/me/password/", payload, format="json")
        )

        response = UserPasswordChangeView.as_view()(request)

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            str(response.data["current_password"][0]),
            "Current password is incorrect.",
        )
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("Strongpass123!"))

    @patch("api.views.should_enforce_csrf", return_value=False)
    def test_admin_edit_returns_profile_validation_errors(self, _):
        payload = {
            "first_name": "Bad  Name",
            "phone": "0901abc567",
            "region_id": 100,
        }
        request = self._authenticate(
            self.factory.patch(
                f"/api/auth/users/{self.user.id}/",
                payload,
                format="json",
            ),
            user=self.admin_user,
        )

        response = UserRetrieveUpdateDestroyView.as_view()(request, id=self.user.id)

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            str(response.data["first_name"][0]),
            "First name must not contain multiple consecutive spaces.",
        )
        self.assertEqual(
            str(response.data["phone"][0]),
            "Phone must contain digits only, with an optional + at the start.",
        )
        self.assertEqual(str(response.data["region_id"][0]), "Region must be between 0 and 99.")
