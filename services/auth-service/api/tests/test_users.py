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

class AdminUserManagementViewTests(TestCase):
    def setUp(self):
        self.factory = APIRequestFactory()
        self.admin_user = User.objects.create_user(
            username="admin_manage",
            email="admin-manage@example.com",
            password="Strongpass123!",
            first_name="Admin",
            last_name="Manage",
            phone="0123456701",
            region_id=1,
            role=User.Role.ADMIN,
            status=User.Status.ACTIVE,
        )
        self.managed_user = User.objects.create_user(
            username="managed_user",
            email="managed@example.com",
            password="Strongpass123!",
            first_name="Managed",
            last_name="User",
            phone="0123456702",
            region_id=2,
            role=User.Role.CIVILIAN,
            status=User.Status.ACTIVE,
        )

    def _authenticate(self, request, user=None):
        force_authenticate(request, user=user or self.admin_user)
        return request

    def test_admin_create_user_returns_read_payload_and_persists_user(self):
        payload = {
            "username": "created_user",
            "password": "Strongpass123!",
            "email": "created@example.com",
            "first_name": "Created",
            "last_name": "User",
            "phone": "0123456703",
            "region_id": 4,
        }
        request = self._authenticate(
            self.factory.post("/api/auth/users/", payload, format="json")
        )

        response = UserListCreateView.as_view()(request)

        self.assertEqual(response.status_code, 201)
        self.assertIn("id", response.data)
        self.assertEqual(response.data["username"], payload["username"])
        self.assertEqual(response.data["status"], User.Status.ACTIVE)
        self.assertTrue(User.objects.filter(username=payload["username"]).exists())

    def test_admin_list_users_returns_database_status(self):
        self.managed_user.status = User.Status.SUSPENDED
        self.managed_user.save(update_fields=["status", "updated_at"])
        request = self._authenticate(self.factory.get("/api/auth/users/"))

        response = UserListCreateView.as_view()(request)

        self.assertEqual(response.status_code, 200)
        users_by_id = {str(user["id"]): user for user in response.data}
        self.assertEqual(
            users_by_id[str(self.managed_user.id)]["status"],
            User.Status.SUSPENDED,
        )

    def test_admin_detail_returns_database_status(self):
        self.managed_user.status = User.Status.INACTIVE
        self.managed_user.save(update_fields=["status", "updated_at"])
        request = self._authenticate(
            self.factory.get(f"/api/auth/users/{self.managed_user.id}/")
        )

        response = UserRetrieveUpdateDestroyView.as_view()(request, id=self.managed_user.id)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["status"], User.Status.INACTIVE)

    def test_admin_create_user_uses_agency_phone_when_phone_is_blank(self):
        agency = Agency.objects.create(
            name="Admin Create Agency",
            email="admin-create-agency@example.gov.vn",
            domain="admin-create-agency.gov.vn",
            location="Da Nang",
            contact_information={"phone": "(024) 1234-5678"},
        )
        payload = {
            "username": "created_from_agency",
            "password": "Strongpass123!",
            "email": "created-from-agency@example.com",
            "first_name": "Created",
            "last_name": "Agency",
            "phone": "",
            "agency": str(agency.id),
            "region_id": 4,
        }
        request = self._authenticate(
            self.factory.post("/api/auth/users/", payload, format="json")
        )

        response = UserListCreateView.as_view()(request)

        self.assertEqual(response.status_code, 201)
        created_user = User.objects.get(username=payload["username"])
        self.assertEqual(created_user.phone, "02412345678")

    def test_admin_create_user_accepts_frontend_role_and_status_aliases(self):
        payload = {
            "username": "created_alias",
            "password": "Strongpass123!",
            "email": "created-alias@example.com",
            "first_name": "Created",
            "last_name": "Alias",
            "phone": "0123456704",
            "region_id": 6,
            "role": "citizen",
            "status": "active",
        }
        request = self._authenticate(
            self.factory.post("/api/auth/users/", payload, format="json")
        )

        response = UserListCreateView.as_view()(request)

        self.assertEqual(response.status_code, 201)
        created_user = User.objects.get(username=payload["username"])
        self.assertEqual(created_user.role, User.Role.CIVILIAN)
        self.assertEqual(created_user.status, User.Status.ACTIVE)

    @patch("api.views.should_enforce_csrf", return_value=False)
    def test_admin_patch_role_and_status_accepts_frontend_values_and_persists(self, _):
        payload = {
            "role": "local_government",
            "status": "suspended",
        }
        request = self._authenticate(
            self.factory.patch(
                f"/api/auth/users/{self.managed_user.id}/",
                payload,
                format="json",
            )
        )

        response = UserRetrieveUpdateDestroyView.as_view()(request, id=self.managed_user.id)

        self.assertEqual(response.status_code, 200)
        self.managed_user.refresh_from_db()
        self.assertEqual(self.managed_user.role, User.Role.LOCAL_GOV)
        self.assertEqual(self.managed_user.status, User.Status.SUSPENDED)

    @patch("api.views.should_enforce_csrf", return_value=False)
    def test_admin_patch_uses_agency_phone_when_phone_is_blank(self, _):
        agency = Agency.objects.create(
            name="Admin Update Agency",
            email="admin-update-agency@example.gov.vn",
            domain="admin-update-agency.gov.vn",
            location="Hue",
            contact_information={"phone": "84-987-654-321"},
        )
        payload = {
            "phone": "",
            "agency": str(agency.id),
        }
        request = self._authenticate(
            self.factory.patch(
                f"/api/auth/users/{self.managed_user.id}/",
                payload,
                format="json",
            )
        )

        response = UserRetrieveUpdateDestroyView.as_view()(request, id=self.managed_user.id)

        self.assertEqual(response.status_code, 200)
        self.managed_user.refresh_from_db()
        self.assertEqual(self.managed_user.phone, "+84987654321")

    @patch("api.views.should_enforce_csrf", return_value=False)
    def test_admin_delete_soft_deletes_user_and_hides_from_list(self, _):
        request = self._authenticate(
            self.factory.delete(f"/api/auth/users/{self.managed_user.id}/")
        )

        response = UserRetrieveUpdateDestroyView.as_view()(request, id=self.managed_user.id)

        self.assertEqual(response.status_code, 204)
        self.assertTrue(User.objects.filter(id=self.managed_user.id).exists())
        self.managed_user.refresh_from_db()
        self.assertIsNotNone(self.managed_user.deleted_at)
        self.assertEqual(self.managed_user.status, User.Status.INACTIVE)

        list_request = self._authenticate(self.factory.get("/api/auth/users/"))
        list_response = UserListCreateView.as_view()(list_request)
        returned_user_ids = {str(user["id"]) for user in list_response.data}
        self.assertNotIn(str(self.managed_user.id), returned_user_ids)

    def test_active_email_can_be_reused_after_soft_delete(self):
        self.managed_user.deleted_at = timezone.now()
        self.managed_user.save(update_fields=["deleted_at", "updated_at"])
        replacement = User.objects.create_user(
            username="managed_replacement",
            email=self.managed_user.email,
            password="Strongpass123!",
            first_name="Managed",
            last_name="Replacement",
            phone="0123456705",
            region_id=2,
            role=User.Role.CIVILIAN,
            status=User.Status.ACTIVE,
        )

        self.assertEqual(replacement.email, self.managed_user.email)

    def test_user_name_endpoint_hides_private_metadata_from_non_owner_non_admin(self):
        third_user = User.objects.create_user(
            username="third_viewer",
            email="third-viewer@example.com",
            password="Strongpass123!",
            first_name="Third",
            last_name="Viewer",
            phone="0123456706",
            region_id=2,
            role=User.Role.CIVILIAN,
            status=User.Status.ACTIVE,
        )
        request = self.factory.get(f"/api/auth/users/{self.managed_user.id}/name/")
        force_authenticate(request, user=third_user)

        response = get_user_name(request, self.managed_user.id)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["id"], str(self.managed_user.id))
        self.assertNotIn("email", response.data)
        self.assertNotIn("phone", response.data)
        self.assertNotIn("status", response.data)
        self.assertNotIn("role", response.data)
        self.assertNotIn("first_name", response.data)
        self.assertNotIn("last_name", response.data)

    def test_user_name_endpoint_returns_full_metadata_to_owner_and_admin(self):
        owner_request = self.factory.get(f"/api/auth/users/{self.managed_user.id}/name/")
        force_authenticate(owner_request, user=self.managed_user)
        owner_response = get_user_name(owner_request, self.managed_user.id)

        admin_request = self.factory.get(f"/api/auth/users/{self.managed_user.id}/name/")
        force_authenticate(admin_request, user=self.admin_user)
        admin_response = get_user_name(admin_request, self.managed_user.id)

        self.assertEqual(owner_response.data["email"], self.managed_user.email)
        self.assertEqual(admin_response.data["email"], self.managed_user.email)
        self.assertEqual(owner_response.data["phone"], self.managed_user.phone)
        self.assertEqual(admin_response.data["status"], self.managed_user.status)



    def test_audit_logs_reject_invalid_datetime_filter(self):
        request = self._authenticate(
            self.factory.get("/api/auth/audit-logs/?created_from=not-a-date"),
            user=self.admin_user,
        )

        response = AuditLogListView.as_view()(request)

        self.assertEqual(response.status_code, 400)
        self.assertIn("created_from", response.data)
