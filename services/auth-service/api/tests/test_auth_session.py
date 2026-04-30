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
    AgencyMembership,
    AgencyReport,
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
    AgencyReportCreateView,
    AgencyReportPreviewView,
    AgencyRetrieveView,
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

class AuthCsrfFlowTests(TestCase):
    def setUp(self):
        self.client = Client(enforce_csrf_checks=True)
        self.user = User.objects.create_user(
            username="csrf_user",
            email="csrf@example.com",
            password="Strongpass123!",
            first_name="Csrf",
            last_name="User",
            phone="0123456799",
            region_id=1,
            role=User.Role.LOCAL_GOV,
            status=User.Status.ACTIVE,
        )

    def test_csrf_endpoint_sets_cookie(self):
        response = self.client.get(
            reverse("csrf"),
            HTTP_ORIGIN="http://localhost:5173",
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn("csrftoken", response.cookies)
        self.assertEqual(response.json()["detail"], "CSRF cookie set")

    def test_login_requires_bootstrapped_csrf_cookie_and_header(self):
        login_payload = json.dumps(
            {
                "username": self.user.username,
                "password": "Strongpass123!",
            }
        )
        login_url = reverse("login")

        rejected_response = self.client.post(
            login_url,
            data=login_payload,
            content_type="application/json",
            HTTP_ORIGIN="http://localhost:5173",
        )
        self.assertEqual(rejected_response.status_code, 403)

        csrf_response = self.client.get(
            reverse("csrf"),
            HTTP_ORIGIN="http://localhost:5173",
        )
        csrf_token = csrf_response.cookies["csrftoken"].value

        successful_response = self.client.post(
            login_url,
            data=login_payload,
            content_type="application/json",
            HTTP_ORIGIN="http://localhost:5173",
            HTTP_X_CSRFTOKEN=csrf_token,
        )

        self.assertEqual(successful_response.status_code, 200)
        self.assertIn("access_token", successful_response.cookies)
        self.assertIn("refresh_token", successful_response.cookies)

class AuthSessionHardeningTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user_agent = "pytest-auth-session"
        self.origin = "http://localhost:5173"
        self.client = Client(enforce_csrf_checks=True)
        self.user = User.objects.create_user(
            username="session_user",
            email="session@example.com",
            password="Strongpass123!",
            first_name="Session",
            last_name="User",
            phone="0123456788",
            region_id=1,
            role=User.Role.CIVILIAN,
            status=User.Status.ACTIVE,
        )
        self.second_user = User.objects.create_user(
            username="device_user",
            email="device@example.com",
            password="Strongpass123!",
            first_name="Device",
            last_name="User",
            phone="0123456787",
            region_id=2,
            role=User.Role.LOCAL_GOV,
            status=User.Status.ACTIVE,
        )

    def _bootstrap_csrf(self, client=None):
        active_client = client or self.client
        response = active_client.get(
            reverse("csrf"),
            HTTP_ORIGIN=self.origin,
            HTTP_USER_AGENT=self.user_agent,
            REMOTE_ADDR="127.0.0.1",
        )
        self.assertEqual(response.status_code, 200)
        return response.cookies["csrftoken"].value

    def _login(self, username, password="Strongpass123!", client=None):
        active_client = client or self.client
        csrf_token = self._bootstrap_csrf(active_client)
        response = active_client.post(
            reverse("login"),
            data=json.dumps(
                {
                    "username": username,
                    "password": password,
                }
            ),
            content_type="application/json",
            HTTP_ORIGIN=self.origin,
            HTTP_X_CSRFTOKEN=csrf_token,
            HTTP_USER_AGENT=self.user_agent,
            REMOTE_ADDR="127.0.0.1",
        )
        self.assertEqual(response.status_code, 200)
        return {
            "csrf_token": csrf_token,
            "access_token": response.cookies["access_token"].value,
            "refresh_token": response.cookies["refresh_token"].value,
        }

    def test_login_sets_only_http_only_auth_cookies(self):
        login_result = self._login(self.user.username)

        self.assertTrue(login_result["access_token"])
        self.assertTrue(login_result["refresh_token"])
        self.assertEqual(
            self.client.cookies["access_token"]["httponly"],
            True,
        )
        self.assertEqual(
            self.client.cookies["refresh_token"]["httponly"],
            True,
        )
        self.assertNotIn("user_id", self.client.cookies)
        self.assertNotIn("first_name", self.client.cookies)
        self.assertNotIn("avatar_url", self.client.cookies)
        self.assertNotIn("full_name", self.client.cookies)

    @patch("api.security.UserSession.objects.create")
    def test_create_user_session_returns_none_when_session_table_is_missing(self, mocked_create):
        from api.security import create_user_session

        mocked_create.side_effect = ProgrammingError(
            'relation "api_usersession" does not exist'
        )

        session = create_user_session(
            user=self.user,
            refresh_jti="bootstrap:test",
            user_agent=self.user_agent,
            ip_address="127.0.0.1",
        )

        self.assertIsNone(session)

    @patch("api.views.auth_views.revoke_prior_device_sessions", return_value=0)
    @patch("api.views.auth_views.create_user_session", return_value=None)
    def test_login_degrades_when_user_session_table_is_missing(
        self,
        mocked_create_user_session,
        mocked_revoke_prior_device_sessions,
    ):
        login_result = self._login(self.user.username)

        self.assertTrue(login_result["access_token"])
        self.assertTrue(login_result["refresh_token"])
        self.assertFalse(UserSession.objects.filter(user=self.user).exists())
        mocked_create_user_session.assert_called_once()
        mocked_revoke_prior_device_sessions.assert_called_once()
        self.assertEqual(mocked_revoke_prior_device_sessions.call_args.kwargs["user"], self.user)

    def test_authenticated_request_fails_closed_when_user_session_table_is_missing(self):
        from api.security import SessionSchemaUnavailable

        login_result = self._login(self.user.username)
        replay_client = Client(enforce_csrf_checks=True)
        replay_client.cookies["access_token"] = login_result["access_token"]

        with patch(
            "api.authentication.resolve_session_by_sid",
            side_effect=SessionSchemaUnavailable,
        ):
            response = replay_client.get(
                reverse("user-profile-update"),
                HTTP_ORIGIN=self.origin,
                HTTP_USER_AGENT=self.user_agent,
                REMOTE_ADDR="127.0.0.1",
            )

        self.assertEqual(response.status_code, 401)

    @override_settings(ALLOW_SESSIONLESS_JWT_FALLBACK=True)
    def test_authenticated_request_degrades_when_sessionless_fallback_is_enabled(self):
        from api.security import SessionSchemaUnavailable

        login_result = self._login(self.user.username)
        replay_client = Client(enforce_csrf_checks=True)
        replay_client.cookies["access_token"] = login_result["access_token"]

        with patch(
            "api.authentication.resolve_session_by_sid",
            side_effect=SessionSchemaUnavailable,
        ):
            response = replay_client.get(
                reverse("user-profile-update"),
                HTTP_ORIGIN=self.origin,
                HTTP_USER_AGENT=self.user_agent,
                REMOTE_ADDR="127.0.0.1",
            )

        self.assertEqual(response.status_code, 200)

    def test_refresh_fails_closed_when_user_session_table_is_missing(self):
        from api.security import SessionSchemaUnavailable

        login_result = self._login(self.user.username)
        refresh_client = Client(enforce_csrf_checks=True)
        refresh_csrf_token = self._bootstrap_csrf(refresh_client)
        refresh_client.cookies["refresh_token"] = login_result["refresh_token"]

        with patch(
            "api.views.auth_views.resolve_session_by_sid",
            side_effect=SessionSchemaUnavailable,
        ):
            refresh_response = refresh_client.post(
                reverse("refresh"),
                data=json.dumps({}),
                content_type="application/json",
                HTTP_ORIGIN=self.origin,
                HTTP_X_CSRFTOKEN=refresh_csrf_token,
                HTTP_USER_AGENT=self.user_agent,
                REMOTE_ADDR="127.0.0.1",
            )

        self.assertEqual(refresh_response.status_code, 401)
        self.assertIn("access_token", refresh_response.cookies)
        self.assertIn("refresh_token", refresh_response.cookies)

    def test_logout_degrades_when_user_session_table_is_missing(self):
        from api.security import SessionSchemaUnavailable

        login_result = self._login(self.user.username)
        logout_client = Client(enforce_csrf_checks=True)
        logout_csrf_token = self._bootstrap_csrf(logout_client)
        logout_client.cookies["refresh_token"] = login_result["refresh_token"]

        with patch(
            "api.views.auth_views.resolve_session_by_sid",
            side_effect=SessionSchemaUnavailable,
        ):
            logout_response = logout_client.post(
                reverse("logout"),
                data=json.dumps({}),
                content_type="application/json",
                HTTP_ORIGIN=self.origin,
                HTTP_X_CSRFTOKEN=logout_csrf_token,
                HTTP_USER_AGENT=self.user_agent,
                REMOTE_ADDR="127.0.0.1",
            )

        self.assertEqual(logout_response.status_code, 200)
        self.assertIn("access_token", logout_response.cookies)
        self.assertIn("refresh_token", logout_response.cookies)

    def test_logout_revokes_session_and_blocks_profile_and_refresh_replay(self):
        login_result = self._login(self.user.username)
        session = UserSession.objects.get(user=self.user, is_revoked=False)

        profile_before_logout = self.client.get(
            reverse("user-profile-update"),
            HTTP_ORIGIN=self.origin,
            HTTP_USER_AGENT=self.user_agent,
            REMOTE_ADDR="127.0.0.1",
        )
        self.assertEqual(profile_before_logout.status_code, 200)

        logout_response = self.client.post(
            reverse("logout"),
            data=json.dumps({}),
            content_type="application/json",
            HTTP_ORIGIN=self.origin,
            HTTP_X_CSRFTOKEN=login_result["csrf_token"],
            HTTP_USER_AGENT=self.user_agent,
            REMOTE_ADDR="127.0.0.1",
        )
        self.assertEqual(logout_response.status_code, 200)
        self.assertIn("access_token", logout_response.cookies)
        self.assertIn("refresh_token", logout_response.cookies)

        session.refresh_from_db()
        self.assertTrue(session.is_revoked)

        replay_client = Client(enforce_csrf_checks=True)
        replay_client.cookies["access_token"] = login_result["access_token"]
        profile_after_logout = replay_client.get(
            reverse("user-profile-update"),
            HTTP_ORIGIN=self.origin,
            HTTP_USER_AGENT=self.user_agent,
            REMOTE_ADDR="127.0.0.1",
        )
        self.assertEqual(profile_after_logout.status_code, 401)

        refresh_client = Client(enforce_csrf_checks=True)
        refresh_csrf_token = self._bootstrap_csrf(refresh_client)
        refresh_client.cookies["refresh_token"] = login_result["refresh_token"]
        refresh_after_logout = refresh_client.post(
            reverse("refresh"),
            data=json.dumps({}),
            content_type="application/json",
            HTTP_ORIGIN=self.origin,
            HTTP_X_CSRFTOKEN=refresh_csrf_token,
            HTTP_USER_AGENT=self.user_agent,
            REMOTE_ADDR="127.0.0.1",
        )
        self.assertEqual(refresh_after_logout.status_code, 401)

    def test_login_from_same_device_does_not_revoke_other_user_session(self):
        first_login = self._login(self.user.username)
        second_client = Client(enforce_csrf_checks=True)
        self._login(self.second_user.username, client=second_client)

        active_device_sessions = UserSession.objects.select_related("user").filter(
            user_agent=self.user_agent,
            ip_address="127.0.0.1",
            is_revoked=False,
        )
        self.assertEqual(active_device_sessions.count(), 2)
        self.assertTrue(active_device_sessions.filter(user=self.user).exists())
        self.assertTrue(active_device_sessions.filter(user=self.second_user).exists())

        replay_client = Client(enforce_csrf_checks=True)
        replay_client.cookies["access_token"] = first_login["access_token"]
        profile_after_second_login = replay_client.get(
            reverse("user-profile-update"),
            HTTP_ORIGIN=self.origin,
            HTTP_USER_AGENT=self.user_agent,
            REMOTE_ADDR="127.0.0.1",
        )
        self.assertEqual(profile_after_second_login.status_code, 200)

    @patch("api.views.auth_views.LoginRateThrottle.allow_request", return_value=True)
    @patch("api.views.auth_views.should_enforce_csrf", return_value=False)
    def test_failed_login_locks_and_success_resets_counter(self, _, __):
        for _attempt in range(5):
            response = self.client.post(
                reverse("login"),
                data=json.dumps({"username": self.user.username, "password": "Wrongpass123!"}),
                content_type="application/json",
                HTTP_USER_AGENT=self.user_agent,
                REMOTE_ADDR="127.0.0.1",
            )
            self.assertEqual(response.status_code, 401)

        self.user.refresh_from_db()
        self.assertEqual(self.user.failed_login_count, 5)
        self.assertIsNotNone(self.user.locked_until)

        locked_response = self.client.post(
            reverse("login"),
            data=json.dumps({"username": self.user.username, "password": "Strongpass123!"}),
            content_type="application/json",
            HTTP_USER_AGENT=self.user_agent,
            REMOTE_ADDR="127.0.0.1",
        )
        self.assertEqual(locked_response.status_code, 401)

        User.objects.filter(id=self.user.id).update(
            failed_login_count=2,
            locked_until=timezone.now() - timedelta(minutes=1),
        )
        success_response = self.client.post(
            reverse("login"),
            data=json.dumps({"username": self.user.username, "password": "Strongpass123!"}),
            content_type="application/json",
            HTTP_USER_AGENT=self.user_agent,
            REMOTE_ADDR="127.0.0.1",
        )
        self.assertEqual(success_response.status_code, 200)
        self.user.refresh_from_db()
        self.assertEqual(self.user.failed_login_count, 0)
        self.assertIsNone(self.user.locked_until)
