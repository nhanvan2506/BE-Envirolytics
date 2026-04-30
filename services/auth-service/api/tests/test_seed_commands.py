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

class DeploySeedAccountsCommandTests(TestCase):
    def _build_seed_env(self, **overrides):
        env = {
            "AUTH_SEED_ADMIN_USERNAME": "deploy_admin",
            "AUTH_SEED_ADMIN_PASSWORD": "Strongadmin123!",
            "AUTH_SEED_ADMIN_EMAIL": "deploy.admin@example.com",
            "AUTH_SEED_ADMIN_FIRST_NAME": "Deploy",
            "AUTH_SEED_ADMIN_LAST_NAME": "Admin",
            "AUTH_SEED_ADMIN_PHONE": "0123456719",
            "AUTH_SEED_ADMIN_REGION_ID": "79",
            "AUTH_SEED_LOCAL_GOV_USERNAME": "deploy_localgov",
            "AUTH_SEED_LOCAL_GOV_PASSWORD": "Stronggov123!",
            "AUTH_SEED_LOCAL_GOV_EMAIL": "deploy.localgov@example.com",
            "AUTH_SEED_LOCAL_GOV_FIRST_NAME": "Deploy",
            "AUTH_SEED_LOCAL_GOV_LAST_NAME": "Government",
            "AUTH_SEED_LOCAL_GOV_PHONE": "0123456720",
            "AUTH_SEED_LOCAL_GOV_REGION_ID": "1",
        }
        env.update(overrides)
        return env

    def test_seed_deploy_accounts_creates_active_verified_accounts(self):
        with patch.dict(os.environ, self._build_seed_env(), clear=False):
            call_command("seed_deploy_accounts")

        admin_user = User.objects.get(username="deploy_admin")
        local_gov_user = User.objects.get(username="deploy_localgov")

        self.assertEqual(User.objects.count(), 2)
        self.assertEqual(admin_user.role, User.Role.ADMIN)
        self.assertEqual(admin_user.status, User.Status.ACTIVE)
        self.assertIsNotNone(admin_user.email_verified_at)
        self.assertTrue(admin_user.check_password("Strongadmin123!"))
        self.assertEqual(local_gov_user.role, User.Role.LOCAL_GOV)
        self.assertEqual(local_gov_user.status, User.Status.ACTIVE)
        self.assertIsNotNone(local_gov_user.email_verified_at)
        self.assertTrue(local_gov_user.check_password("Stronggov123!"))

    def test_seed_deploy_accounts_updates_existing_records_without_duplicates(self):
        with patch.dict(os.environ, self._build_seed_env(), clear=False):
            call_command("seed_deploy_accounts")

        admin_user = User.objects.get(username="deploy_admin")
        local_gov_user = User.objects.get(username="deploy_localgov")

        updated_env = self._build_seed_env(
            AUTH_SEED_ADMIN_PASSWORD="Updatedadmin123!",
            AUTH_SEED_ADMIN_EMAIL="deploy.admin.updated@example.com",
            AUTH_SEED_ADMIN_PHONE="0123456721",
            AUTH_SEED_ADMIN_REGION_ID="1",
            AUTH_SEED_LOCAL_GOV_PASSWORD="Updatedgov123!",
            AUTH_SEED_LOCAL_GOV_EMAIL="deploy.localgov.updated@example.com",
            AUTH_SEED_LOCAL_GOV_PHONE="0123456722",
            AUTH_SEED_LOCAL_GOV_REGION_ID="79",
        )
        with patch.dict(os.environ, updated_env, clear=False):
            call_command("seed_deploy_accounts")

        admin_user.refresh_from_db()
        local_gov_user.refresh_from_db()

        self.assertEqual(User.objects.count(), 2)
        self.assertEqual(admin_user.email, "deploy.admin.updated@example.com")
        self.assertEqual(admin_user.phone, "0123456721")
        self.assertEqual(admin_user.region_id, 1)
        self.assertTrue(admin_user.check_password("Updatedadmin123!"))
        self.assertEqual(local_gov_user.email, "deploy.localgov.updated@example.com")
        self.assertEqual(local_gov_user.phone, "0123456722")
        self.assertEqual(local_gov_user.region_id, 79)
        self.assertTrue(local_gov_user.check_password("Updatedgov123!"))
