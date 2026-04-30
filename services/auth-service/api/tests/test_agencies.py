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

class AgencyModelAndViewTests(TestCase):
    def setUp(self):
        self.factory = APIRequestFactory()
        self.admin_user = User.objects.create_user(
            username="agency_admin",
            email="agency-admin@example.com",
            password="Strongpass123!",
            first_name="Agency",
            last_name="Admin",
            phone="0123456711",
            region_id=1,
            role=User.Role.ADMIN,
            status=User.Status.ACTIVE,
        )
        self.directory_user = User.objects.create_user(
            username="agency_user",
            email="agency-user@example.com",
            password="Strongpass123!",
            first_name="Agency",
            last_name="User",
            phone="0123456712",
            region_id=2,
            role=User.Role.LOCAL_GOV,
            status=User.Status.ACTIVE,
        )
        self.civilian_user = User.objects.create_user(
            username="agency_civilian",
            email="agency-civilian@example.com",
            password="Strongpass123!",
            first_name="Agency",
            last_name="Civilian",
            phone="0123456714",
            region_id=2,
            role=User.Role.CIVILIAN,
            status=User.Status.ACTIVE,
        )

    def _authenticate(self, request, user=None):
        force_authenticate(request, user=user or self.admin_user)
        return request

    def test_agency_save_normalizes_email_domain_and_report_recipient(self):
        agency = Agency.objects.create(
            name="Environmental Response Unit",
            email="CONTACT@ERU.GOV.VN ",
            domain="ERU.GOV.VN ",
            location="Da Nang",
            contact_information={"phone": "0123456789"},
            report_recipient_email="REPORTS@ERU.GOV.VN ",
        )

        self.assertEqual(agency.email, "contact@eru.gov.vn")
        self.assertEqual(agency.domain, "eru.gov.vn")
        self.assertEqual(agency.report_recipient_email, "reports@eru.gov.vn")
        self.assertEqual(str(agency), "Environmental Response Unit")

    def test_admin_can_register_agency(self):
        payload = {
            "name": "National Weather Agency",
            "email": "directory@nwa.gov.vn",
            "domain": "nwa.gov.vn",
            "location": "Hanoi",
            "contact_information": {
                "phone": "0241234567",
                "contact_person": "Operations Desk",
            },
            "report_recipient_email": "reports@nwa.gov.vn",
            "accepts_situational_reports": True,
        }
        request = self._authenticate(
            self.factory.post("/api/auth/agencies/", payload, format="json")
        )

        response = AgencyListCreateView.as_view()(request)

        self.assertEqual(response.status_code, 201)
        self.assertIn("id", response.data)
        self.assertEqual(response.data["name"], payload["name"])
        self.assertEqual(response.data["status"], Agency.Status.ACTIVE)
        self.assertFalse(response.data["is_verified"])
        self.assertTrue(Agency.objects.filter(domain=payload["domain"]).exists())
        self.assertTrue(
            AuditLog.objects.filter(
                action_code="auth.agency.create",
                target_entity="Agency",
            ).exists()
        )

    def test_agency_create_returns_exact_duplicate_name_message(self):
        Agency.objects.create(
            name="Duplicate Agency",
            email="duplicate-agency@example.gov.vn",
            domain="duplicate-agency.gov.vn",
            location="Hanoi",
        )
        payload = {
            "name": "Duplicate Agency",
            "email": "duplicate-agency-2@example.gov.vn",
            "domain": "duplicate-agency-2.gov.vn",
            "location": "Da Nang",
        }
        request = self._authenticate(
            self.factory.post("/api/auth/agencies/", payload, format="json")
        )

        response = AgencyListCreateView.as_view()(request)

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            str(response.data["name"][0]),
            "Agency with this name already exists.",
        )

    def test_directory_user_can_register_agency(self):
        payload = {
            "name": "Local Response Team",
            "email": "local-response@example.gov.vn",
            "domain": "local-response.gov.vn",
            "location": "Da Nang",
            "contact_information": {
                "phone": "0901234567",
            },
            "report_recipient_email": "reports@local-response.gov.vn",
            "accepts_situational_reports": True,
        }
        request = self._authenticate(
            self.factory.post("/api/auth/agencies/", payload, format="json"),
            user=self.directory_user,
        )

        response = AgencyListCreateView.as_view()(request)

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["email"], payload["email"])
        self.assertIsNone(response.data["logo_url"])
        self.assertTrue(Agency.objects.filter(name=payload["name"]).exists())

    @patch("api.serializers.boto3.client")
    def test_admin_can_upload_agency_logo(self, mock_boto_client):
        agency = Agency.objects.create(
            name="Logo Agency",
            email="logo@example.gov.vn",
            domain="example.com",
            location="Hue",
        )
        logo = SimpleUploadedFile(
            "agency-logo.png",
            build_valid_tiny_png_bytes(),
            content_type="image/png",
        )
        request = self._authenticate(
            self.factory.patch(
                f"/api/auth/agencies/{agency.id}/logo/",
                {"logo": logo},
                format="multipart",
            )
        )

        response = AgencyLogoUploadView.as_view()(request, id=agency.id)

        self.assertEqual(response.status_code, 200)
        agency.refresh_from_db()
        self.assertTrue(agency.logo_key.startswith(f"agencies/{agency.id}/"))
        self.assertTrue(agency.logo_key.endswith(".png"))
        self.assertEqual(
            response.data["logo_url"],
            f"http://localhost:9000/iam/{agency.logo_key}",
        )
        mock_boto_client.return_value.upload_fileobj.assert_called_once()
        self.assertTrue(
            AuditLog.objects.filter(
                action_code="auth.agency.logo.update",
                target_entity="Agency",
                target_id=agency.id,
            ).exists()
        )

    @patch("api.serializers.boto3.client")
    def test_local_government_with_verified_membership_can_upload_agency_logo(self, mock_boto_client):
        agency = Agency.objects.create(
            name="Membership Logo Agency",
            email="logo@membership-logo.gov.vn",
            domain="membership-logo.gov.vn",
            location="Hue",
        )
        AgencyMembership.objects.create(
            user=self.directory_user,
            agency=agency,
            is_verified=True,
        )
        logo = SimpleUploadedFile(
            "agency-logo.png",
            build_valid_tiny_png_bytes(),
            content_type="image/png",
        )
        request = self._authenticate(
            self.factory.patch(
                f"/api/auth/agencies/{agency.id}/logo/",
                {"logo": logo},
                format="multipart",
            ),
            user=self.directory_user,
        )

        response = AgencyLogoUploadView.as_view()(request, id=agency.id)

        self.assertEqual(response.status_code, 200)
        agency.refresh_from_db()
        self.assertTrue(agency.logo_key)
        mock_boto_client.return_value.upload_fileobj.assert_called_once()

    @patch("api.serializers.boto3.client")
    def test_local_government_matching_domain_without_membership_cannot_upload_logo(self, mock_boto_client):
        agency = Agency.objects.create(
            name="Domain Match Logo Agency",
            email="logo@example.com",
            domain="example.com",
            location="Hue",
        )
        matching_domain_user = User.objects.create_user(
            username="matching_logo_user",
            email="manager@example.com",
            password="Strongpass123!",
            first_name="Matching",
            last_name="Logo",
            phone="0123456713",
            region_id=2,
            role=User.Role.LOCAL_GOV,
            status=User.Status.ACTIVE,
        )
        logo = SimpleUploadedFile(
            "agency-logo.png",
            build_valid_tiny_png_bytes(),
            content_type="image/png",
        )
        request = self._authenticate(
            self.factory.patch(
                f"/api/auth/agencies/{agency.id}/logo/",
                {"logo": logo},
                format="multipart",
            ),
            user=matching_domain_user,
        )

        response = AgencyLogoUploadView.as_view()(request, id=agency.id)

        self.assertEqual(response.status_code, 403)
        mock_boto_client.assert_not_called()

    @patch("api.serializers.boto3.client")
    def test_local_government_cannot_upload_other_agency_logo(self, mock_boto_client):
        agency = Agency.objects.create(
            name="Other Logo Agency",
            email="logo@other-logo.gov.vn",
            domain="other-logo.gov.vn",
            location="Hue",
        )
        logo = SimpleUploadedFile(
            "agency-logo.png",
            build_valid_tiny_png_bytes(),
            content_type="image/png",
        )
        request = self._authenticate(
            self.factory.patch(
                f"/api/auth/agencies/{agency.id}/logo/",
                {"logo": logo},
                format="multipart",
            ),
            user=self.directory_user,
        )

        response = AgencyLogoUploadView.as_view()(request, id=agency.id)

        self.assertEqual(response.status_code, 403)
        mock_boto_client.assert_not_called()

    @patch("api.serializers.boto3.client")
    def test_agency_logo_upload_rejects_invalid_extension(self, mock_boto_client):
        agency = Agency.objects.create(
            name="Invalid Logo Agency",
            email="invalid-logo@example.gov.vn",
            domain="invalid-logo.gov.vn",
            location="Hue",
        )
        logo = SimpleUploadedFile(
            "agency-logo.txt",
            build_valid_tiny_png_bytes(),
            content_type="image/png",
        )
        request = self._authenticate(
            self.factory.patch(
                f"/api/auth/agencies/{agency.id}/logo/",
                {"logo": logo},
                format="multipart",
            )
        )

        response = AgencyLogoUploadView.as_view()(request, id=agency.id)

        self.assertEqual(response.status_code, 400)
        self.assertIn("logo", response.data)
        self.assertIn("File extension", str(response.data["logo"][0]))
        mock_boto_client.assert_not_called()


    @patch("api.serializers.boto3.client")
    def test_agency_logo_upload_rejects_oversized_dimensions(self, mock_boto_client):
        agency = Agency.objects.create(
            name="Oversized Logo Agency",
            email="oversized-logo@example.gov.vn",
            domain="oversized-logo.gov.vn",
            location="Hue",
        )
        logo = SimpleUploadedFile(
            "agency-logo.png",
            build_png_bytes(width=4097, height=1),
            content_type="image/png",
        )
        request = self._authenticate(
            self.factory.patch(
                f"/api/auth/agencies/{agency.id}/logo/",
                {"logo": logo},
                format="multipart",
            ),
            user=self.admin_user,
        )

        response = AgencyLogoUploadView.as_view()(request, id=agency.id)

        self.assertEqual(response.status_code, 400)
        self.assertIn("logo", response.data)
        self.assertIn("4096 pixels or smaller", str(response.data["logo"][0]))
        mock_boto_client.assert_not_called()

    @patch("api.serializers.boto3.client")
    def test_avatar_upload_rejects_oversized_dimensions(self, mock_boto_client):
        avatar = SimpleUploadedFile(
            "avatar.png",
            build_png_bytes(width=1, height=4097),
            content_type="image/png",
        )
        request = self._authenticate(
            self.factory.patch(
                "/api/auth/users/me/avatar/",
                {"avatar": avatar},
                format="multipart",
            ),
            user=self.directory_user,
        )

        response = UserAvatarUploadView.as_view()(request)

        self.assertEqual(response.status_code, 400)
        self.assertIn("avatar", response.data)
        self.assertIn("4096 pixels or smaller", str(response.data["avatar"][0]))
        mock_boto_client.assert_not_called()

    @patch("api.serializers.boto3.client")
    def test_agency_logo_upload_rejects_spoofed_image_content(self, mock_boto_client):
        agency = Agency.objects.create(
            name="Spoofed Logo Agency",
            email="spoofed-logo@example.gov.vn",
            domain="spoofed-logo.gov.vn",
            location="Hue",
        )
        logo = SimpleUploadedFile(
            "agency-logo.png",
            b"not an image",
            content_type="image/png",
        )
        request = self._authenticate(
            self.factory.patch(
                f"/api/auth/agencies/{agency.id}/logo/",
                {"logo": logo},
                format="multipart",
            ),
            user=self.admin_user,
        )

        response = AgencyLogoUploadView.as_view()(request, id=agency.id)

        self.assertEqual(response.status_code, 400)
        self.assertIn("logo", response.data)
        mock_boto_client.assert_not_called()

    def test_agency_detail_allows_admin_and_local_government(self):
        agency = Agency.objects.create(
            name="Restricted Detail Agency",
            email="restricted-detail@example.gov.vn",
            domain="restricted-detail.gov.vn",
            location="Hanoi",
            status=Agency.Status.INACTIVE,
            is_verified=False,
        )

        for user in (self.admin_user, self.directory_user):
            request = self._authenticate(
                self.factory.get(f"/api/auth/agencies/{agency.id}/"),
                user=user,
            )
            response = AgencyRetrieveView.as_view()(request, id=agency.id)

            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.data["id"], str(agency.id))
            self.assertEqual(response.data["email"], agency.email)

    def test_agency_detail_blocks_civilian(self):
        agency = Agency.objects.create(
            name="Civilian Blocked Agency",
            email="civilian-blocked@example.gov.vn",
            domain="civilian-blocked.gov.vn",
            location="Hanoi",
            is_verified=True,
        )
        request = self._authenticate(
            self.factory.get(f"/api/auth/agencies/{agency.id}/"),
            user=self.civilian_user,
        )

        response = AgencyRetrieveView.as_view()(request, id=agency.id)

        self.assertEqual(response.status_code, 403)

    def test_civilian_can_list_verified_active_agencies_but_detail_is_forbidden(self):
        active_agency = Agency.objects.create(
            name="Civilian Visible Agency",
            email="civilian-visible@example.gov.vn",
            domain="civilian-visible.gov.vn",
            location="Hanoi",
            is_verified=True,
        )

        list_request = self._authenticate(
            self.factory.get("/api/auth/agencies/"),
            user=self.civilian_user,
        )
        list_response = AgencyListCreateView.as_view()(list_request)
        detail_request = self._authenticate(
            self.factory.get(f"/api/auth/agencies/{active_agency.id}/"),
            user=self.civilian_user,
        )
        detail_response = AgencyRetrieveView.as_view()(detail_request, id=active_agency.id)

        self.assertEqual(list_response.status_code, 200)
        self.assertIn(str(active_agency.id), {str(agency["id"]) for agency in list_response.data})
        self.assertEqual(detail_response.status_code, 403)

    def test_directory_user_can_list_and_retrieve_verified_active_agencies_only(self):
        active_agency = Agency.objects.create(
            name="Active Agency",
            email="active@example.gov.vn",
            domain="active.gov.vn",
            location="Hanoi",
            is_verified=True,
        )
        unverified_agency = Agency.objects.create(
            name="Unverified Agency",
            email="unverified@example.gov.vn",
            domain="unverified.gov.vn",
            location="Hue",
        )
        inactive_agency = Agency.objects.create(
            name="Inactive Agency",
            email="inactive@example.gov.vn",
            domain="inactive.gov.vn",
            location="Hue",
            is_verified=True,
            status=Agency.Status.INACTIVE,
        )

        list_request = self._authenticate(
            self.factory.get("/api/auth/agencies/?search=active"),
            user=self.directory_user,
        )
        list_response = AgencyListCreateView.as_view()(list_request)

        self.assertEqual(list_response.status_code, 200)
        returned_ids = {str(agency["id"]) for agency in list_response.data}
        self.assertIn(str(active_agency.id), returned_ids)
        self.assertNotIn(str(unverified_agency.id), returned_ids)
        self.assertNotIn(str(inactive_agency.id), returned_ids)

        retrieve_request = self._authenticate(
            self.factory.get(f"/api/auth/agencies/{active_agency.id}/"),
            user=self.directory_user,
        )
        retrieve_response = AgencyRetrieveView.as_view()(retrieve_request, id=active_agency.id)

        self.assertEqual(retrieve_response.status_code, 200)
        self.assertEqual(retrieve_response.data["domain"], active_agency.domain)
        self.assertTrue(retrieve_response.data["is_verified"])

    def test_admin_can_list_all_agencies_including_unverified_and_inactive(self):
        verified_active_agency = Agency.objects.create(
            name="Verified Active Agency",
            email="verified-active@example.gov.vn",
            domain="verified-active.gov.vn",
            location="Hanoi",
            is_verified=True,
        )
        unverified_agency = Agency.objects.create(
            name="Unverified Admin Agency",
            email="unverified-admin@example.gov.vn",
            domain="unverified-admin.gov.vn",
            location="Hue",
        )
        inactive_agency = Agency.objects.create(
            name="Inactive Admin Agency",
            email="inactive-admin@example.gov.vn",
            domain="inactive-admin.gov.vn",
            location="Da Nang",
            is_verified=True,
            status=Agency.Status.INACTIVE,
        )

        list_request = self._authenticate(
            self.factory.get("/api/auth/agencies/"),
            user=self.admin_user,
        )
        list_response = AgencyListCreateView.as_view()(list_request)

        self.assertEqual(list_response.status_code, 200)
        returned_ids = {str(agency["id"]) for agency in list_response.data}
        self.assertIn(str(verified_active_agency.id), returned_ids)
        self.assertIn(str(unverified_agency.id), returned_ids)
        self.assertIn(str(inactive_agency.id), returned_ids)

    def test_admin_can_verify_agency_and_activate_it(self):
        agency = Agency.objects.create(
            name="Pending Agency",
            email="pending@example.gov.vn",
            domain="pending.gov.vn",
            location="Da Nang",
            status=Agency.Status.INACTIVE,
            is_verified=False,
        )
        request = self._authenticate(
            self.factory.patch(f"/api/auth/agencies/{agency.id}/verify/", {}, format="json"),
            user=self.admin_user,
        )

        response = AgencyVerifyView.as_view()(request, id=agency.id)

        self.assertEqual(response.status_code, 200)
        agency.refresh_from_db()
        self.assertTrue(agency.is_verified)
        self.assertEqual(agency.status, Agency.Status.ACTIVE)
        self.assertTrue(response.data["is_verified"])
        self.assertEqual(response.data["status"], Agency.Status.ACTIVE)
        self.assertTrue(
            AuditLog.objects.filter(
                action_code="auth.agency.verify",
                target_entity="Agency",
                target_id=agency.id,
            ).exists()
        )

    def test_non_admin_cannot_verify_agency(self):
        agency = Agency.objects.create(
            name="Restricted Agency",
            email="restricted@example.gov.vn",
            domain="restricted.gov.vn",
            location="Hue",
            is_verified=False,
        )
        request = self._authenticate(
            self.factory.patch(f"/api/auth/agencies/{agency.id}/verify/", {}, format="json"),
            user=self.directory_user,
        )

        response = AgencyVerifyView.as_view()(request, id=agency.id)

        self.assertEqual(response.status_code, 403)
        agency.refresh_from_db()
        self.assertFalse(agency.is_verified)
        self.assertFalse(
            AuditLog.objects.filter(
                action_code="auth.agency.verify",
                target_entity="Agency",
                target_id=agency.id,
            ).exists()
        )

    def test_public_can_list_verified_active_agencies_only(self):
        active_agency = Agency.objects.create(
            name="Public Active Agency",
            email="public-active@example.gov.vn",
            domain="public-active.gov.vn",
            location="Can Tho",
            is_verified=True,
        )
        Agency.objects.create(
            name="Public Hidden Agency",
            email="public-hidden@example.gov.vn",
            domain="public-hidden.gov.vn",
            location="Can Tho",
            is_verified=False,
        )

        request = self.factory.get("/api/auth/agencies/")
        response = AgencyListCreateView.as_view()(request)

        self.assertEqual(response.status_code, 200)
        returned_ids = {str(agency["id"]) for agency in response.data}
        self.assertEqual(returned_ids, {str(active_agency.id)})

    @patch("api.views.should_enforce_csrf", return_value=False)
    def test_directory_user_cannot_submit_agency_report_without_agency_associations(self, _):
        payload = {
            "format": "Excel",
            "scenario": "Flood risk update",
            "action_plan": "Deploy pumps and issue public notice.",
            "forecast_data": {
                "risk_level": "high",
                "water_level_m": 2.4,
            },
            "author": {
                "name": "Can Tho monitoring desk",
                "email": "monitoring@cantho.gov.vn",
            },
        }
        request = self._authenticate(
            self.factory.post("/api/auth/agencies/report/", payload, format="json"),
            user=self.directory_user,
        )

        response = AgencyReportCreateView.as_view()(request)

        self.assertEqual(response.status_code, 400)
        self.assertIn("At least one agency is required for non-admin reports.", str(response.data))
        self.assertEqual(AgencyReport.objects.count(), 0)

    @patch("api.views.should_enforce_csrf", return_value=False)
    def test_local_government_cannot_submit_report_for_other_agency(self, _):
        other_agency = Agency.objects.create(
            name="Out Of Scope Agency",
            email="reports@out-of-scope.gov.vn",
            domain="out-of-scope.gov.vn",
            location="Can Tho",
            is_verified=True,
            accepts_situational_reports=True,
        )
        payload = {
            "agency": str(other_agency.id),
            "format": "PDF",
            "scenario": "Out of scope test",
            "action_plan": "Do not create this report.",
        }
        request = self._authenticate(
            self.factory.post("/api/auth/agencies/report/", payload, format="json"),
            user=self.directory_user,
        )

        response = AgencyReportCreateView.as_view()(request)

        self.assertEqual(response.status_code, 400)
        self.assertIn("You do not have permission to report for this agency.", str(response.data))
        self.assertEqual(AgencyReport.objects.count(), 0)

    @patch("api.views.should_enforce_csrf", return_value=False)
    def test_local_government_with_verified_membership_can_submit_agency_report(self, _):
        agency = Agency.objects.create(
            name="Membership Report Agency",
            email="reports@membership-report.gov.vn",
            domain="membership-report.gov.vn",
            location="Can Tho",
            is_verified=True,
            accepts_situational_reports=True,
        )
        AgencyMembership.objects.create(
            user=self.directory_user,
            agency=agency,
            is_verified=True,
        )
        payload = {
            "agency": str(agency.id),
            "format": "PDF",
            "scenario": "Verified membership report",
            "action_plan": "Create this report.",
        }
        request = self._authenticate(
            self.factory.post("/api/auth/agencies/report/", payload, format="json"),
            user=self.directory_user,
        )

        response = AgencyReportCreateView.as_view()(request)

        self.assertEqual(response.status_code, 201)
        created_report = AgencyReport.objects.get(id=response.data["id"])
        self.assertEqual(created_report.agency_id, agency.id)
        self.assertEqual(created_report.reporter_id, self.directory_user.id)

    @patch("api.views.should_enforce_csrf", return_value=False)
    def test_admin_can_submit_agency_report_without_membership(self, _):
        agency = Agency.objects.create(
            name="Admin Report Agency",
            email="reports@admin-report.gov.vn",
            domain="admin-report.gov.vn",
            location="Can Tho",
            is_verified=True,
            accepts_situational_reports=True,
        )
        payload = {
            "agency": str(agency.id),
            "format": "PDF",
            "scenario": "Admin report",
            "action_plan": "Create this admin report.",
        }
        request = self._authenticate(
            self.factory.post("/api/auth/agencies/report/", payload, format="json"),
            user=self.admin_user,
        )

        response = AgencyReportCreateView.as_view()(request)

        self.assertEqual(response.status_code, 201)
        created_report = AgencyReport.objects.get(id=response.data["id"])
        self.assertEqual(created_report.agency_id, agency.id)
        self.assertEqual(created_report.reporter_id, self.admin_user.id)

    @patch("api.views.should_enforce_csrf", return_value=False)
    def test_report_create_returns_service_unavailable_when_schema_missing(self, _):
        primary_agency = Agency.objects.create(
            name="Migration Gap Agency",
            email="migration-gap@example.gov.vn",
            domain="example.com",
            location="Can Tho",
            is_verified=True,
            accepts_situational_reports=True,
        )
        AgencyMembership.objects.create(
            user=self.directory_user,
            agency=primary_agency,
            is_verified=True,
        )
        payload = {
            "agency": str(primary_agency.id),
            "format": "PDF",
            "scenario": "Schema mismatch test",
            "action_plan": "Prompt operator to apply migrations.",
        }
        request = self._authenticate(
            self.factory.post("/api/auth/agencies/report/", payload, format="json"),
            user=self.directory_user,
        )

        with patch(
            "api.views.AgencyReportCreateSerializer.save",
            side_effect=ProgrammingError(
                'column "format" of relation "api_agencyreport" does not exist'
            ),
        ):
            response = AgencyReportCreateView.as_view()(request)

        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            response.data["detail"],
            "Agency report schema is out of date. Run auth-service migrations and retry.",
        )
        self.assertEqual(AgencyReport.objects.count(), 0)

    @patch("api.views.should_enforce_csrf", return_value=False)
    def test_report_preview_requires_agency_for_non_admin(self, _):
        payload = {
            "format": "Excel",
            "scenario": "Storm surge response",
            "action_plan": "Prepare shelters and coordinate logistics.",
            "forecast_data": {
                "wind_speed_kmh": 80,
                "rainfall_mm": 120,
            },
            "author": {
                "name": "Soc Trang forecasting team",
                "email": "forecasting@soctrang.gov.vn",
            },
        }

        request = self._authenticate(
            self.factory.post("/api/auth/agencies/report/preview/", payload, format="json"),
            user=self.directory_user,
        )

        response = AgencyReportPreviewView.as_view()(request)

        self.assertEqual(response.status_code, 400)
        self.assertEqual(AgencyReport.objects.count(), 0)
        self.assertIn("At least one agency is required for non-admin reports.", str(response.data))

    @patch("api.views.should_enforce_csrf", return_value=False)
    def test_admin_report_preview_returns_pdf_text_blocks_without_agency(self, _):
        payload = {
            "format": "PDF",
            "scenario": "Coastal erosion monitoring",
            "action_plan": "Inspect barriers and notify coastal teams.",
            "forecast_data": {
                "erosion_index": "moderate",
            },
        }

        request = self._authenticate(
            self.factory.post("/api/auth/agencies/report/preview/", payload, format="json"),
            user=self.admin_user,
        )

        response = AgencyReportPreviewView.as_view()(request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["format"], AgencyReport.ReportFormat.PDF)
        self.assertEqual(response.data["preview"]["kind"], "document")
        self.assertEqual(response.data["preview"]["mime_type"], "application/pdf")
        self.assertEqual(response.data["preview"]["blocks"][0]["text"], payload["scenario"])
        self.assertEqual(response.data["report"]["location"], "")
        self.assertEqual(response.data["preview"]["metadata"]["agency_count"], 0)
        self.assertEqual(response.data["preview"]["blocks"][5]["items"], [])

    def test_agency_urls_resolve(self):
        agency = Agency.objects.create(
            name="Resolver Agency",
            email="resolver@example.gov.vn",
            domain="resolver.gov.vn",
            location="Can Tho",
        )

        self.assertEqual(
            resolve(reverse("agency-list")).func.view_class,
            AgencyListCreateView,
        )
        self.assertEqual(
            resolve(reverse("agency-verify", kwargs={"id": agency.id})).func.view_class,
            AgencyVerifyView,
        )
        self.assertEqual(
            resolve(reverse("agency-logo-upload", kwargs={"id": agency.id})).func.view_class,
            AgencyLogoUploadView,
        )
        self.assertEqual(
            resolve(reverse("agency-report-preview")).func.view_class,
            AgencyReportPreviewView,
        )
        self.assertEqual(
            resolve(reverse("agency-report-create")).func.view_class,
            AgencyReportCreateView,
        )
        self.assertEqual(
            resolve(reverse("agency-detail", kwargs={"id": agency.id})).func.view_class,
            AgencyRetrieveView,
        )
