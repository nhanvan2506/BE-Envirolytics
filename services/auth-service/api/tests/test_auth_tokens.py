import json
import os
import smtplib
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

class AuthTokenFlowTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = Client(enforce_csrf_checks=False)
        self.register_payload = {
            "username": "pending_user",
            "password": "Strongpass123!",
            "email": "pending@example.com",
            "first_name": "Pending",
            "last_name": "User",
            "phone": "0123456711",
            "region_id": 1,
        }

    @patch("api.views.send_otp_email")
    def test_register_creates_inactive_user_and_activation_token(self, mocked_send_otp):
        response = self.client.post(
            reverse("user-list"),
            data=json.dumps(self.register_payload),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 201)
        created_user = User.objects.get(email=self.register_payload["email"])
        self.assertEqual(created_user.status, User.Status.INACTIVE)
        self.assertIsNone(created_user.email_verified_at)
        activation_token = VerifyToken.objects.get(
            user=created_user,
            type=VerifyToken.TokenType.EMAIL_VERIFY,
        )
        self.assertFalse(activation_token.used)
        mocked_send_otp.assert_called_once()

    @patch("api.views.send_otp_email")
    def test_register_returns_json_when_activation_email_delivery_fails(self, mocked_send_otp):
        mocked_send_otp.side_effect = smtplib.SMTPSenderRefused(
            530,
            b"Authentication required",
            "",
        )
        payload = dict(self.register_payload)
        payload["username"] = "email_fail_user"
        payload["email"] = "email-fail@example.com"

        response = self.client.post(
            reverse("user-list"),
            data=json.dumps(payload),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response["Content-Type"], "application/json")
        response_body = response.content.decode("utf-8")
        self.assertNotIn("<!DOCTYPE html", response_body)
        self.assertNotIn("SMTPSenderRefused", response_body)
        self.assertTrue(User.objects.filter(email=payload["email"]).exists())
        created_user = User.objects.get(email=payload["email"])
        self.assertTrue(
            VerifyToken.objects.filter(
                user=created_user,
                type=VerifyToken.TokenType.EMAIL_VERIFY,
                used=False,
            ).exists()
        )
        self.assertEqual(response.json()["email_verification"]["delivery_status"], "failed")
        self.assertIn("activation email could not be sent", response.json()["email_verification"]["message"])

    @patch("api.views.should_enforce_csrf", return_value=False)
    def test_login_uses_generic_error_for_unverified_user(self, _):
        user = User.objects.create_user(
            username="otp_login_user",
            email="otp-login@example.com",
            password="Strongpass123!",
            first_name="Otp",
            last_name="Login",
            phone="0123456712",
            region_id=1,
            role=User.Role.CIVILIAN,
            status=User.Status.INACTIVE,
        )

        response = self.client.post(
            reverse("login"),
            data=json.dumps(
                {
                    "username": user.username,
                    "password": "Strongpass123!",
                }
            ),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 401)
        payload = response.json()
        self.assertEqual(
            payload["detail"][0],
            "Unable to log in with the provided username and password.",
        )
        self.assertNotIn("code", payload)
        self.assertNotIn("email", payload)

    @patch("api.views.send_otp_email")
    def test_activate_confirm_marks_user_active_and_consumes_token(self, mocked_send_otp):
        user = User.objects.create_user(
            username="activate_user",
            email="activate@example.com",
            password="Strongpass123!",
            first_name="Activate",
            last_name="User",
            phone="0123456713",
            region_id=1,
            role=User.Role.CIVILIAN,
            status=User.Status.INACTIVE,
        )
        token, otp_code = create_email_verify_token(user=user)

        response = self.client.post(
            reverse("user-activate-confirm"),
            data=json.dumps({"email": user.email, "otp_code": otp_code}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)
        user.refresh_from_db()
        token.refresh_from_db()
        self.assertEqual(user.status, User.Status.ACTIVE)
        self.assertIsNotNone(user.email_verified_at)
        self.assertTrue(token.used)
        mocked_send_otp.assert_not_called()

    @patch("api.views.send_otp_email")
    def test_activation_resend_replaces_prior_active_token(self, mocked_send_otp):
        user = User.objects.create_user(
            username="resend_user",
            email="resend@example.com",
            password="Strongpass123!",
            first_name="Resend",
            last_name="User",
            phone="0123456714",
            region_id=1,
            role=User.Role.CIVILIAN,
            status=User.Status.INACTIVE,
        )
        original_token, _ = create_email_verify_token(user=user)

        response = self.client.post(
            reverse("user-activate-resend"),
            data=json.dumps({"email": user.email}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)
        original_token.refresh_from_db()
        self.assertTrue(original_token.used)
        self.assertEqual(
            VerifyToken.objects.filter(
                user=user,
                type=VerifyToken.TokenType.EMAIL_VERIFY,
            ).count(),
            2,
        )
        self.assertEqual(
            VerifyToken.objects.filter(
                user=user,
                type=VerifyToken.TokenType.EMAIL_VERIFY,
                used=False,
            ).count(),
            1,
        )
        mocked_send_otp.assert_called_once()


    @patch("api.views.send_otp_email")
    def test_activation_resend_uses_generic_response_for_missing_and_active_users(self, mocked_send_otp):
        active_user = User.objects.create_user(
            username="active_resend",
            email="active-resend@example.com",
            password="Strongpass123!",
            first_name="Active",
            last_name="Resend",
            phone="0123456719",
            region_id=1,
            role=User.Role.CIVILIAN,
            status=User.Status.ACTIVE,
            email_verified_at=timezone.now(),
        )
        missing_response = self.client.post(
            reverse("user-activate-resend"),
            data=json.dumps({"email": "missing-resend@example.com"}),
            content_type="application/json",
        )
        active_response = self.client.post(
            reverse("user-activate-resend"),
            data=json.dumps({"email": active_user.email}),
            content_type="application/json",
        )

        self.assertEqual(missing_response.status_code, 200)
        self.assertEqual(active_response.status_code, 200)
        self.assertEqual(missing_response.json(), active_response.json())
        mocked_send_otp.assert_not_called()

    def test_activate_confirm_rejects_expired_token(self):
        user = User.objects.create_user(
            username="expired_activate",
            email="expired-activate@example.com",
            password="Strongpass123!",
            first_name="Expired",
            last_name="Activate",
            phone="0123456715",
            region_id=1,
            role=User.Role.CIVILIAN,
            status=User.Status.INACTIVE,
        )
        token, otp_code = create_email_verify_token(user=user)
        VerifyToken.objects.filter(id=token.id).update(expires_at=timezone.now() - timedelta(minutes=1))

        response = self.client.post(
            reverse("user-activate-confirm"),
            data=json.dumps({"email": user.email, "otp_code": otp_code}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["detail"], "Invalid or expired activation code.")

    @override_settings(TOKEN_CONFIRM_FAILURE_LIMIT=2, TOKEN_CONFIRM_LOCK_SECONDS=60)
    def test_activation_confirm_locks_after_repeated_invalid_codes(self):
        user = User.objects.create_user(
            username="locked_activation_user",
            email="locked-activation@example.com",
            password="Strongpass123!",
            first_name="Locked",
            last_name="Activation",
            phone="0123456724",
            region_id=1,
            role=User.Role.CIVILIAN,
            status=User.Status.INACTIVE,
        )
        create_email_verify_token(user=user)

        for _ in range(2):
            response = self.client.post(
                reverse("user-activate-confirm"),
                data=json.dumps({"email": user.email, "otp_code": "000000"}),
                content_type="application/json",
            )

        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.json()["detail"], "Too many invalid verification attempts. Try again later.")

    @patch("api.views.send_password_reset_email")
    def test_forgot_password_creates_reset_token_and_sends_email(self, mocked_send_reset):
        user = User.objects.create_user(
            username="forgot_user",
            email="forgot@example.com",
            password="Strongpass123!",
            first_name="Forgot",
            last_name="User",
            phone="0123456716",
            region_id=1,
            role=User.Role.CIVILIAN,
            status=User.Status.ACTIVE,
        )

        response = self.client.post(
            reverse("forgot-password"),
            data=json.dumps({"email": user.email}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)
        reset_token = VerifyToken.objects.get(
            user=user,
            type=VerifyToken.TokenType.PASSWORD_RESET,
        )
        self.assertFalse(reset_token.used)
        mocked_send_reset.assert_called_once()
        reset_url = mocked_send_reset.call_args.kwargs["reset_url"]
        self.assertTrue(reset_url.startswith("http://localhost:5173/reset-password#"))
        self.assertNotIn("evil.example", reset_url)

    @patch("api.views.send_password_reset_email")
    def test_forgot_password_does_not_reflect_untrusted_origin(self, mocked_send_reset):
        user = User.objects.create_user(
            username="malicious_origin_user",
            email="malicious-origin@example.com",
            password="Strongpass123!",
            first_name="Origin",
            last_name="User",
            phone="0123456721",
            region_id=1,
            role=User.Role.CIVILIAN,
            status=User.Status.ACTIVE,
        )

        response = self.client.post(
            reverse("forgot-password"),
            data=json.dumps({"email": user.email}),
            content_type="application/json",
            HTTP_ORIGIN="https://evil.example",
        )

        self.assertEqual(response.status_code, 200)
        reset_url = mocked_send_reset.call_args.kwargs["reset_url"]
        self.assertTrue(reset_url.startswith("http://localhost:5173/reset-password#"))
        self.assertNotIn("evil.example", reset_url)

    def test_login_jwt_excludes_profile_pii_claims(self):
        user = User.objects.create_user(
            username="minimal_jwt_user",
            email="minimal-jwt@example.com",
            password="Strongpass123!",
            first_name="Minimal",
            last_name="Jwt",
            phone="0123456722",
            region_id=1,
            role=User.Role.CIVILIAN,
            status=User.Status.ACTIVE,
            email_verified_at=timezone.now(),
        )

        with patch("api.views.should_enforce_csrf", return_value=False):
            response = self.client.post(
                reverse("login"),
                data=json.dumps({"username": user.username, "password": "Strongpass123!"}),
                content_type="application/json",
            )

        self.assertEqual(response.status_code, 200)
        token = AccessToken(str(response.cookies["access_token"].value))
        self.assertEqual(token["role"], User.Role.CIVILIAN)
        self.assertIn("sid", token)
        for claim_name in ["email", "username", "first_name", "last_name", "avatar_url", "full_name"]:
            self.assertNotIn(claim_name, token)

    @patch("api.views.send_otp_email")
    def test_register_allows_soft_deleted_email_reuse(self, mocked_send_otp):
        deleted_user = User.objects.create_user(
            username="deleted_email_user",
            email="reuse-after-delete@example.com",
            password="Strongpass123!",
            first_name="Deleted",
            last_name="User",
            phone="0123456723",
            region_id=1,
            role=User.Role.CIVILIAN,
            status=User.Status.INACTIVE,
            deleted_at=timezone.now(),
        )
        payload = dict(self.register_payload)
        payload["username"] = "replacement_user"
        payload["email"] = deleted_user.email

        response = self.client.post(
            reverse("user-list"),
            data=json.dumps(payload),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(User.objects.filter(email=deleted_user.email).count(), 2)
        mocked_send_otp.assert_called_once()

    def test_reset_password_confirm_updates_password_and_consumes_token(self):
        user = User.objects.create_user(
            username="reset_user",
            email="reset@example.com",
            password="Strongpass123!",
            first_name="Reset",
            last_name="User",
            phone="0123456717",
            region_id=1,
            role=User.Role.CIVILIAN,
            status=User.Status.ACTIVE,
        )
        token, raw_token = create_password_reset_token(user=user)
        active_session = UserSession.objects.create(
            user=user,
            refresh_jti="active-reset-session",
            user_agent="reset-password-test",
            ip_address="127.0.0.1",
        )
        revoked_session = UserSession.objects.create(
            user=user,
            refresh_jti="already-revoked-reset-session",
            user_agent="reset-password-test",
            ip_address="127.0.0.1",
            is_revoked=True,
            revoked_at=timezone.now(),
        )

        response = self.client.post(
            reverse("reset-password-confirm"),
            data=json.dumps(
                {
                    "email": user.email,
                    "token": raw_token,
                    "password": "Newstrong123!",
                    "confirm_password": "Newstrong123!",
                }
            ),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)
        user.refresh_from_db()
        token.refresh_from_db()
        active_session.refresh_from_db()
        revoked_session.refresh_from_db()
        self.assertTrue(user.check_password("Newstrong123!"))
        self.assertTrue(token.used)
        self.assertTrue(active_session.is_revoked)
        self.assertTrue(revoked_session.is_revoked)

    def test_reset_password_confirm_rejects_used_token(self):
        user = User.objects.create_user(
            username="used_reset_user",
            email="used-reset@example.com",
            password="Strongpass123!",
            first_name="Used",
            last_name="Reset",
            phone="0123456718",
            region_id=1,
            role=User.Role.CIVILIAN,
            status=User.Status.ACTIVE,
        )
        _, raw_token = create_password_reset_token(user=user)

        first_response = self.client.post(
            reverse("reset-password-confirm"),
            data=json.dumps(
                {
                    "email": user.email,
                    "token": raw_token,
                    "password": "Newstrong123!",
                    "confirm_password": "Newstrong123!",
                }
            ),
            content_type="application/json",
        )
        second_response = self.client.post(
            reverse("reset-password-confirm"),
            data=json.dumps(
                {
                    "email": user.email,
                    "token": raw_token,
                    "password": "Another123!",
                    "confirm_password": "Another123!",
                }
            ),
            content_type="application/json",
        )

        self.assertEqual(first_response.status_code, 200)
        self.assertEqual(second_response.status_code, 400)
        self.assertEqual(
            second_response.json()["detail"],
            "Invalid or expired password reset token.",
        )


    @override_settings(TOKEN_CONFIRM_FAILURE_LIMIT=2, TOKEN_CONFIRM_LOCK_SECONDS=60)
    def test_reset_password_confirm_locks_after_repeated_invalid_tokens(self):
        user = User.objects.create_user(
            username="locked_reset_user",
            email="locked-reset@example.com",
            password="Strongpass123!",
            first_name="Locked",
            last_name="Reset",
            phone="0123456725",
            region_id=1,
            role=User.Role.CIVILIAN,
            status=User.Status.ACTIVE,
        )
        create_password_reset_token(user=user)

        for _ in range(2):
            response = self.client.post(
                reverse("reset-password-confirm"),
                data=json.dumps(
                    {
                        "email": user.email,
                        "token": "invalid-token",
                        "password": "Newstrong123!",
                        "confirm_password": "Newstrong123!",
                    }
                ),
                content_type="application/json",
            )

        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.json()["detail"], "Too many invalid verification attempts. Try again later.")

    @override_settings(TOKEN_CONFIRM_FAILURE_LIMIT=2, TOKEN_CONFIRM_LOCK_SECONDS=60)
    def test_reset_password_confirm_locks_by_email_across_varying_invalid_tokens(self):
        user = User.objects.create_user(
            username="varying_locked_reset_user",
            email="varying-locked-reset@example.com",
            password="Strongpass123!",
            first_name="Varying",
            last_name="Reset",
            phone="0123456726",
            region_id=1,
            role=User.Role.CIVILIAN,
            status=User.Status.ACTIVE,
        )
        create_password_reset_token(user=user)

        for raw_token in ("invalid-token-one", "invalid-token-two"):
            response = self.client.post(
                reverse("reset-password-confirm"),
                data=json.dumps(
                    {
                        "email": user.email,
                        "token": raw_token,
                        "password": "Newstrong123!",
                        "confirm_password": "Newstrong123!",
                    }
                ),
                content_type="application/json",
            )

        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.json()["detail"], "Too many invalid verification attempts. Try again later.")

    @override_settings(TOKEN_CONFIRM_FAILURE_LIMIT=2, TOKEN_CONFIRM_LOCK_SECONDS=60)
    def test_reset_password_confirm_success_resets_email_lock(self):
        user = User.objects.create_user(
            username="reset_success_lock_user",
            email="reset-success-lock@example.com",
            password="Strongpass123!",
            first_name="Reset",
            last_name="Success",
            phone="0123456727",
            region_id=1,
            role=User.Role.CIVILIAN,
            status=User.Status.ACTIVE,
        )
        _, first_raw_token = create_password_reset_token(user=user)
        failed_response = self.client.post(
            reverse("reset-password-confirm"),
            data=json.dumps(
                {
                    "email": user.email,
                    "token": "invalid-token",
                    "password": "Newstrong123!",
                    "confirm_password": "Newstrong123!",
                }
            ),
            content_type="application/json",
        )
        success_response = self.client.post(
            reverse("reset-password-confirm"),
            data=json.dumps(
                {
                    "email": user.email,
                    "token": first_raw_token,
                    "password": "Newstrong123!",
                    "confirm_password": "Newstrong123!",
                }
            ),
            content_type="application/json",
        )
        create_password_reset_token(user=user)
        post_success_failure = self.client.post(
            reverse("reset-password-confirm"),
            data=json.dumps(
                {
                    "email": user.email,
                    "token": "another-invalid-token",
                    "password": "Anotherstrong123!",
                    "confirm_password": "Anotherstrong123!",
                }
            ),
            content_type="application/json",
        )

        self.assertEqual(failed_response.status_code, 400)
        self.assertEqual(success_response.status_code, 200)
        self.assertEqual(post_success_failure.status_code, 400)
