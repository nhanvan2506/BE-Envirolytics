import json
import os
from datetime import timedelta
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.db import ProgrammingError
from django.test import Client, TestCase
from django.urls import resolve, reverse
from django.utils import timezone
from rest_framework.test import APIRequestFactory, force_authenticate

from api.models import (
    Agency,
    AgencyReport,
    AuditLog,
    AuthAnalyticsSnapshot,
    User,
    UserSession,
    VerifyToken,
)
from api.token_utils import create_email_verify_token, create_password_reset_token
from api.views import (
    AgencyListCreateView,
    AgencyLogoUploadView,
    AgencyReportCreateView,
    AgencyReportPreviewView,
    AgencyRetrieveView,
    AgencyVerifyView,
    UserListCreateView,
    UserProfileUpdateView,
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
    UserAdministrationSummaryView,
    _build_admin_response_envelope,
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

    @patch("api.views.revoke_prior_device_sessions", return_value=0)
    @patch("api.views.create_user_session", return_value=None)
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

    def test_authenticated_request_degrades_when_user_session_table_is_missing(self):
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

    def test_refresh_degrades_when_user_session_table_is_missing(self):
        from api.security import SessionSchemaUnavailable

        login_result = self._login(self.user.username)
        refresh_client = Client(enforce_csrf_checks=True)
        refresh_csrf_token = self._bootstrap_csrf(refresh_client)
        refresh_client.cookies["refresh_token"] = login_result["refresh_token"]

        with patch(
            "api.views.resolve_session_by_sid",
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

        self.assertEqual(refresh_response.status_code, 200)
        self.assertIn("access_token", refresh_response.cookies)
        self.assertIn("refresh_token", refresh_response.cookies)

    def test_logout_degrades_when_user_session_table_is_missing(self):
        from api.security import SessionSchemaUnavailable

        login_result = self._login(self.user.username)
        logout_client = Client(enforce_csrf_checks=True)
        logout_csrf_token = self._bootstrap_csrf(logout_client)
        logout_client.cookies["refresh_token"] = login_result["refresh_token"]

        with patch(
            "api.views.resolve_session_by_sid",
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

    def test_login_from_same_device_revokes_prior_device_session(self):
        first_login = self._login(self.user.username)
        second_client = Client(enforce_csrf_checks=True)
        self._login(self.second_user.username, client=second_client)

        active_device_sessions = UserSession.objects.select_related("user").filter(
            user_agent=self.user_agent,
            ip_address="127.0.0.1",
            is_revoked=False,
        )
        self.assertEqual(active_device_sessions.count(), 1)
        active_session = active_device_sessions.first()
        self.assertIsNotNone(active_session)
        self.assertEqual(active_session.user.id, self.second_user.id)

        replay_client = Client(enforce_csrf_checks=True)
        replay_client.cookies["access_token"] = first_login["access_token"]
        profile_after_second_login = replay_client.get(
            reverse("user-profile-update"),
            HTTP_ORIGIN=self.origin,
            HTTP_USER_AGENT=self.user_agent,
            REMOTE_ADDR="127.0.0.1",
        )
        self.assertEqual(profile_after_second_login.status_code, 401)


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
        request = self.factory.post("/api/auth/users/", payload, format="json")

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

    def _authenticate(self, request):
        force_authenticate(request, user=self.admin_user)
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
        self.assertTrue(User.objects.filter(username=payload["username"]).exists())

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
            domain="logo.gov.vn",
            location="Hue",
        )
        logo = SimpleUploadedFile(
            "agency-logo.png",
            b"fake-png-content",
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
        self.assertEqual(agency.logo_key, f"agencies/{agency.id}/agency-logo.png")
        self.assertEqual(
            response.data["logo_url"],
            f"http://localhost:9000/iam/agencies/{agency.id}/agency-logo.png",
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
    def test_agency_logo_upload_rejects_invalid_extension(self, mock_boto_client):
        agency = Agency.objects.create(
            name="Invalid Logo Agency",
            email="invalid-logo@example.gov.vn",
            domain="invalid-logo.gov.vn",
            location="Hue",
        )
        logo = SimpleUploadedFile(
            "agency-logo.txt",
            b"plain-text-content",
            content_type="text/plain",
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
        self.assertIn("Logo must be", response.data["logo"][0])
        mock_boto_client.assert_not_called()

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
    def test_directory_user_can_submit_agency_report_without_agency_associations(self, _):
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

        self.assertEqual(response.status_code, 201)
        created_report = AgencyReport.objects.get(id=response.data["id"])
        self.assertIsNone(created_report.agency)
        self.assertEqual(created_report.reporter_id, self.directory_user.id)
        self.assertEqual(created_report.format, AgencyReport.ReportFormat.EXCEL)
        self.assertEqual(created_report.scenario, payload["scenario"])
        self.assertEqual(created_report.action_plan, payload["action_plan"])
        self.assertEqual(created_report.forecast_data, payload["forecast_data"])
        self.assertFalse(created_report.agencies.exists())
        self.assertEqual(created_report.contact_email, "")
        self.assertEqual(created_report.contact_information, {})
        self.assertEqual(created_report.title, payload["scenario"])
        self.assertEqual(created_report.summary, payload["action_plan"])
        self.assertEqual(created_report.location, "")
        self.assertTrue(
            AuditLog.objects.filter(
                action_code="auth.agency.report.create",
                target_entity="AgencyReport",
            ).exists()
        )

    @patch("api.views.should_enforce_csrf", return_value=False)
    def test_report_create_returns_service_unavailable_when_schema_missing(self, _):
        primary_agency = Agency.objects.create(
            name="Migration Gap Agency",
            email="migration-gap@example.gov.vn",
            domain="migration-gap.gov.vn",
            location="Can Tho",
            is_verified=True,
            accepts_situational_reports=True,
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
    def test_report_preview_returns_excel_grid_without_persisting_report(self, _):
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

        self.assertEqual(response.status_code, 200)
        self.assertEqual(AgencyReport.objects.count(), 0)
        self.assertEqual(response.data["format"], AgencyReport.ReportFormat.EXCEL)
        self.assertIsNone(response.data["report"]["primary_agency"])
        self.assertEqual(response.data["report"]["agencies"], [])
        self.assertEqual(response.data["report"]["title"], payload["scenario"])
        self.assertEqual(response.data["report"]["summary"], payload["action_plan"])
        self.assertEqual(response.data["report"]["location"], "")
        self.assertEqual(response.data["preview"]["kind"], "workbook")
        self.assertEqual(response.data["preview"]["sheets"][0]["name"], "Summary")
        self.assertEqual(response.data["preview"]["sheets"][0]["rows"][5]["value"], "")
        self.assertEqual(response.data["preview"]["sheets"][1]["rows"], [])

    @patch("api.views.should_enforce_csrf", return_value=False)
    def test_report_preview_returns_pdf_text_blocks(self, _):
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
            user=self.directory_user,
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


class AuthDashboardAnalyticsTests(TestCase):
    def setUp(self):
        now = timezone.now()
        self.admin_user = User.objects.create_user(
            username="admin_user",
            email="admin@example.com",
            password="Strongpass123!",
            first_name="Admin",
            last_name="User",
            phone="0123456789",
            region_id=1,
            role=User.Role.ADMIN,
            status=User.Status.ACTIVE,
        )
        self.gov_user = User.objects.create_user(
            username="gov_user",
            email="gov@example.com",
            password="Strongpass123!",
            first_name="Gov",
            last_name="User",
            phone="0123456790",
            region_id=2,
            role=User.Role.LOCAL_GOV,
            status=User.Status.ACTIVE,
        )

        self.admin_user.last_login = now - timedelta(minutes=5)
        self.admin_user.save(update_fields=["last_login", "updated_at"])

        self.gov_user.last_login = now - timedelta(minutes=4)
        self.gov_user.save(update_fields=["last_login", "updated_at"])

        AuditLog.objects.create(
            actor_id=self.admin_user.id,
            action_code="auth.login.success",
            target_entity="UserSession",
            target_id=str(self.admin_user.id),
            changes_json={"result": {"after": "authenticated"}},
            ip_address="10.0.0.1",
        )
        AuditLog.objects.create(
            actor_id=self.gov_user.id,
            action_code="auth.login.success",
            target_entity="UserSession",
            target_id=str(self.gov_user.id),
            changes_json={"result": {"after": "authenticated"}},
            ip_address="10.0.0.2",
        )
        AuditLog.objects.create(
            action_code="auth.login.failure",
            target_entity="UserSession",
            target_id="unknown.user",
            changes_json={"result": {"after": "failed"}},
            ip_address="203.0.113.10",
        )
        AuditLog.objects.create(
            actor_id=self.admin_user.id,
            action_code="auth.logout",
            target_entity="UserSession",
            target_id=str(self.admin_user.id),
            changes_json={"result": {"after": "logged_out"}},
            ip_address="10.0.0.1",
        )

    def _mock_prometheus_query(self, query):
        if "django_http_requests_total_by_method_total" in query and "rate" in query:
            return [{"value": [0, "0.25"]}]
        if "django_http_requests_total_by_method_total" in query:
            return [{"value": [0, "120"]}]
        if "topk" in query:
            return [
                {"metric": {"status": "500"}, "value": [0, "3"]},
                {"metric": {"status": "404"}, "value": [0, "2"]},
            ]
        if "django_http_responses_total_by_status_total" in query:
            return [{"value": [0, "5"]}]
        return []

    @patch("api.monitoring._query_prometheus")
    def test_build_auth_dashboard_analytics_summary_uses_live_metrics(self, mock_query_prometheus):
        mock_query_prometheus.side_effect = self._mock_prometheus_query
        analytics = build_auth_dashboard_analytics_summary()

        self.assertEqual(analytics["status"], "healthy")
        self.assertEqual(
            analytics["online_users"]["estimated_from"],
            "user.last_login_with_recent_logout_suppression",
        )
        self.assertEqual(analytics["online_users"]["approximate_online_users"], 1)
        self.assertEqual(analytics["online_users"]["users_by_role"]["admin"], 0)
        self.assertEqual(
            analytics["online_users"]["users_by_role"]["local_government"],
            1,
        )
        self.assertEqual(
            analytics["usage_metrics"]["windows"]["24h"]["authentication"]["login_success_count"],
            2,
        )
        self.assertEqual(
            analytics["usage_metrics"]["windows"]["24h"]["authentication"]["logout_count"],
            1,
        )
        self.assertEqual(
            analytics["login_summary"]["windows"]["24h"]["failure_count"],
            1,
        )
        self.assertEqual(analytics["request_metrics"]["status"], "healthy")
        self.assertEqual(analytics["request_metrics"]["source"], "prometheus")
        self.assertEqual(analytics["request_metrics"]["total_requests"], 120)
        self.assertEqual(analytics["request_metrics"]["request_rate_per_minute"], 0.25)
        self.assertEqual(analytics["error_metrics"]["status"], "healthy")
        self.assertEqual(analytics["error_metrics"]["source"], "prometheus")
        self.assertEqual(analytics["error_metrics"]["total_errors"], 5)
        self.assertEqual(analytics["error_metrics"]["error_rate"], 0.0417)
        self.assertEqual(analytics["error_metrics"]["top_error_codes"], ["500", "404"])
        self.assertFalse(analytics["snapshot"]["available"])

    @patch("api.monitoring._query_prometheus")
    def test_refresh_auth_analytics_snapshot_persists_dashboard_payload(self, mock_query_prometheus):
        mock_query_prometheus.side_effect = self._mock_prometheus_query
        snapshot = refresh_auth_analytics_snapshot()

        self.assertEqual(snapshot.snapshot_key, ANALYTICS_SNAPSHOT_KEY)
        self.assertEqual(snapshot.window_label, ANALYTICS_SNAPSHOT_WINDOW)
        self.assertTrue(
            AuthAnalyticsSnapshot.objects.filter(
                snapshot_key=ANALYTICS_SNAPSHOT_KEY,
                window_label=ANALYTICS_SNAPSHOT_WINDOW,
            ).exists()
        )

        analytics = build_auth_dashboard_analytics_summary()
        self.assertTrue(analytics["snapshot"]["available"])
        self.assertEqual(
            analytics["snapshot"]["snapshot_key"],
            ANALYTICS_SNAPSHOT_KEY,
        )
        self.assertEqual(
            analytics["online_users"]["approximate_online_users"],
            snapshot.payload_json["online_users"]["approximate_online_users"],
        )

    @patch("api.monitoring._query_prometheus")
    def test_build_admin_dashboard_summary_exposes_auth_analytics_payload(self, mock_query_prometheus):
        mock_query_prometheus.side_effect = self._mock_prometheus_query
        refresh_auth_analytics_snapshot()

        summary = build_admin_dashboard_summary()

        self.assertIn("generated_at", summary)
        self.assertIn("stale_after", summary)
        self.assertIn("partial_data", summary)
        self.assertIn("unavailable_dependencies", summary)
        self.assertIn("data", summary)
        self.assertIn("analytics", summary["data"])
        self.assertIn("online_users", summary["data"]["analytics"])
        self.assertIn("security_alerts", summary["data"]["analytics"])
        self.assertEqual(
            summary["data"]["analytics"]["request_metrics"]["status"],
            "healthy",
        )
        self.assertEqual(summary["generated_at"], summary["data"]["generated_at"])
        self.assertTrue(summary["partial_data"])


class AdminSummaryContractTests(TestCase):
    def setUp(self):
        self.factory = APIRequestFactory()
        self.now = timezone.now()

        self.admin_user = User.objects.create_user(
            username="admin_summary",
            email="admin-summary@example.com",
            password="Strongpass123!",
            first_name="Admin",
            last_name="Summary",
            phone="0123456781",
            region_id=1,
            role=User.Role.ADMIN,
            status=User.Status.ACTIVE,
        )
        self.gov_user = User.objects.create_user(
            username="gov_summary",
            email="gov-summary@example.com",
            password="Strongpass123!",
            first_name="Gov",
            last_name="Summary",
            phone="0123456782",
            region_id=2,
            role=User.Role.LOCAL_GOV,
            status=User.Status.ACTIVE,
        )
        self.civilian_user = User.objects.create_user(
            username="civil_summary",
            email="civil-summary@example.com",
            password="Strongpass123!",
            first_name="Civil",
            last_name="Summary",
            phone="0123456783",
            region_id=4,
            role=User.Role.CIVILIAN,
            status=User.Status.SUSPENDED,
        )
        self.inactive_user = User.objects.create_user(
            username="inactive_summary",
            email="inactive-summary@example.com",
            password="Strongpass123!",
            first_name="Inactive",
            last_name="Summary",
            phone="0123456784",
            region_id=4,
            role=User.Role.CIVILIAN,
            status=User.Status.INACTIVE,
        )

        User.objects.filter(id=self.inactive_user.id).update(
            created_at=self.now - timedelta(days=10)
        )
        User.objects.filter(id=self.gov_user.id).update(
            locked_until=self.now + timedelta(hours=2)
        )

    def _assert_admin_envelope(self, payload):
        self.assertIn("status", payload)
        self.assertIn("generated_at", payload)
        self.assertIn("stale_after", payload)
        self.assertIn("partial_data", payload)
        self.assertIn("unavailable_dependencies", payload)
        self.assertIn("data", payload)
        self.assertEqual(payload["status"], payload["data"]["status"])
        self.assertEqual(payload["generated_at"], payload["data"]["generated_at"])

    def _build_remote_service_summary_entry(self, service_name):
        service_map = {
            "campaign-service": {
                "service_domain": "campaign",
                "usage_counters": {
                    "campaigns": 11,
                    "activities": 23,
                    "participants": 89,
                },
                "domain_counts": {},
                "data_freshness": {
                    "status": "healthy",
                    "last_sync_at": "2026-04-07T16:54:00Z",
                    "age_seconds": 360,
                    "is_stale": False,
                    "stale_threshold_seconds": 3600,
                    "source": "test_fixture",
                },
                "ingestion_summary": {
                    "status": "healthy",
                    "total_records_ingested": 123,
                    "recent_ingestion_count": 11,
                    "recent_received_count": 11,
                    "recent_failed_record_count": 0,
                    "recent_job_count": 2,
                    "activity_window_hours": 24,
                    "window_started_at": "2026-04-06T17:00:00Z",
                    "window_ended_at": "2026-04-07T17:00:00Z",
                    "latest_job_at": "2026-04-07T16:54:00Z",
                    "source": "test_fixture",
                },
                "quality_summary": {
                    "status": "healthy",
                    "flagged_count": 0,
                    "flagged_records_by_type": {},
                    "quality_flags_by_value": {},
                    "records_missing_quality_flag": 0,
                    "source": "test_fixture",
                },
            },
            "feedback-service": {
                "service_domain": "feedback",
                "usage_counters": {
                    "feedback_items": 8,
                },
                "domain_counts": {
                    "moderation_state": {
                        "pending": 2,
                        "moderated": 6,
                    }
                },
                "data_freshness": {
                    "status": "healthy",
                    "last_sync_at": "2026-04-07T16:56:00Z",
                    "age_seconds": 240,
                    "is_stale": False,
                    "stale_threshold_seconds": 3600,
                    "source": "test_fixture",
                },
                "ingestion_summary": {
                    "status": "healthy",
                    "total_records_ingested": 8,
                    "recent_ingestion_count": 6,
                    "recent_received_count": 6,
                    "recent_failed_record_count": 0,
                    "recent_job_count": 1,
                    "activity_window_hours": 24,
                    "window_started_at": "2026-04-06T17:00:00Z",
                    "window_ended_at": "2026-04-07T17:00:00Z",
                    "latest_job_at": "2026-04-07T16:56:00Z",
                    "source": "test_fixture",
                },
                "quality_summary": {
                    "status": "healthy",
                    "flagged_count": 1,
                    "flagged_records_by_type": {"feedback": 1},
                    "quality_flags_by_value": {"pending_review": 1},
                    "records_missing_quality_flag": 0,
                    "source": "test_fixture",
                },
            },
            "weather-service": {
                "service_domain": "weather",
                "usage_counters": {
                    "providers": 3,
                    "active_providers": 2,
                },
                "domain_counts": {
                    "provider_sync_state": {
                        "synced": 2,
                    },
                    "quality_flags_by_value": {
                        "passed": 28,
                        "flagged": 2,
                    },
                },
                "data_freshness": {
                    "status": "healthy",
                    "last_sync_at": "2026-04-07T16:58:00Z",
                    "age_seconds": 120,
                    "is_stale": False,
                    "stale_threshold_seconds": 21600,
                    "source": "provider_sync_and_record_ingestion_markers",
                },
                "ingestion_summary": {
                    "status": "healthy",
                    "total_records_ingested": 30,
                    "recent_ingestion_count": 3,
                    "recent_received_count": 3,
                    "recent_failed_record_count": 0,
                    "recent_job_count": 1,
                    "activity_window_hours": 24,
                    "window_started_at": "2026-04-06T17:00:00Z",
                    "window_ended_at": "2026-04-07T17:00:00Z",
                    "latest_job_at": "2026-04-07T16:58:00Z",
                    "source": "weather_ingestion_audit_logs",
                },
                "quality_summary": {
                    "status": "healthy",
                    "flagged_count": 2,
                    "flagged_records_by_type": {
                        "weather": 1,
                        "air": 1,
                        "rainfall": 0,
                    },
                    "quality_flags_by_value": {
                        "passed": 28,
                        "flagged": 2,
                    },
                    "records_missing_quality_flag": 0,
                    "source": "weather_quality_indicators",
                },
            },
            "forecast-service": {
                "service_domain": "forecast",
                "usage_counters": {
                    "prediction_records": 14,
                    "supported_province_count": 4,
                    "latest_model_available": 1,
                    "available_models": 2,
                },
                "domain_counts": {
                    "model_inventory": {
                        "available_models": 2,
                        "supported_province_count": 4,
                    },
                },
                "data_freshness": {
                    "status": "healthy",
                    "last_sync_at": "2026-04-07T16:59:00Z",
                    "age_seconds": 60,
                    "is_stale": False,
                    "stale_threshold_seconds": 86400,
                    "source": "prediction_records",
                },
                "ingestion_summary": {
                    "status": "healthy",
                    "total_records_ingested": 14,
                    "recent_ingestion_count": 14,
                    "recent_received_count": 14,
                    "recent_failed_record_count": 0,
                    "recent_job_count": None,
                    "activity_window_hours": 24,
                    "window_started_at": "2026-04-06T17:00:00Z",
                    "window_ended_at": "2026-04-07T17:00:00Z",
                    "latest_job_at": "2026-04-07T16:59:00Z",
                    "source": "prediction_records",
                },
                "quality_summary": {
                    "status": "unknown",
                    "flagged_count": None,
                    "flagged_records_by_type": {},
                    "quality_flags_by_value": {},
                    "records_missing_quality_flag": None,
                    "source": "telemetry_not_configured",
                },
            },
            "solutions-service": {
                "service_domain": "solutions",
                "usage_counters": {
                    "recommendation_requests": 12,
                    "completed_requests": 9,
                    "stored_recommendation_cards": 21,
                },
                "domain_counts": {},
                "data_freshness": {
                    "status": "healthy",
                    "last_sync_at": "2026-04-07T16:57:00Z",
                    "age_seconds": 180,
                    "is_stale": False,
                    "stale_threshold_seconds": 3600,
                    "source": "test_fixture",
                },
                "ingestion_summary": {
                    "status": "healthy",
                    "total_records_ingested": 21,
                    "recent_ingestion_count": 9,
                    "recent_received_count": 9,
                    "recent_failed_record_count": 0,
                    "recent_job_count": 2,
                    "activity_window_hours": 24,
                    "window_started_at": "2026-04-06T17:00:00Z",
                    "window_ended_at": "2026-04-07T17:00:00Z",
                    "latest_job_at": "2026-04-07T16:57:00Z",
                    "source": "test_fixture",
                },
                "quality_summary": {
                    "status": "healthy",
                    "flagged_count": 0,
                    "flagged_records_by_type": {},
                    "quality_flags_by_value": {},
                    "records_missing_quality_flag": 0,
                    "source": "test_fixture",
                },
            },
        }
        service_payload = service_map[service_name]
        service_domain = service_payload["service_domain"]

        return {
            "service_name": service_name,
            "service_domain": service_domain,
            "available": True,
            "reachability": "reachable",
            "health_state": "healthy",
            "status": "healthy",
            "summary": {
                "service_name": service_name,
                "service_identity": {
                    "service_name": service_name,
                    "service_domain": service_domain,
                },
                "status": "healthy",
                "health": {
                    "status": "healthy",
                    "dependencies": {
                        "database": {
                            "status": "healthy",
                            "latency_ms": 4.2,
                        }
                    },
                },
                "usage_counters": service_payload["usage_counters"],
                "domain_counts": service_payload["domain_counts"],
                "data_freshness": service_payload["data_freshness"],
                "ingestion_summary": service_payload["ingestion_summary"],
                "quality_summary": service_payload["quality_summary"],
                "uptime": {
                    "uptime_seconds": 86400,
                    "started_at": "2026-04-06T17:00:00Z",
                    "source": "process_start_time",
                },
                "issues": {
                    "errors": [],
                    "warnings": [],
                },
                "last_updated_at": "2026-04-07T16:55:00Z",
                "generated_at": "2026-04-07T17:00:00Z",
            },
            "error": None,
            "latency_ms": 12.5,
            "fetched_at": "2026-04-07T17:00:01Z",
            "source": "remote_monitoring_summary",
        }

    def test_build_admin_response_envelope_deduplicates_issues_and_prunes_empty_values(self):
        envelope = _build_admin_response_envelope(
            {
                "status": "healthy",
                "overview": {
                    "zero_count": 0,
                    "feature_enabled": False,
                    "empty_string": "",
                    "empty_object": {},
                    "empty_list": [],
                    "placeholder": "Unavailable",
                },
                "issues": {
                    "errors": [],
                    "warnings": [
                        {
                            "code": "shared_warning",
                            "message": "Shared warning",
                            "service_name": "weather-service",
                            "details": {
                                "source": "first",
                            },
                        },
                        {
                            "issue_code": "shared_warning",
                            "message": "Shared warning",
                            "service_name": "campaign-service",
                            "details": {
                                "source": "second",
                            },
                        },
                        {
                            "code": "distinct_warning",
                            "message": "Distinct warning",
                            "service_name": "feedback-service",
                        },
                    ],
                },
            },
            status="healthy",
            generated_at=self.now,
            stale_after_delta=timedelta(minutes=5),
            partial_data=False,
            unavailable_dependencies=[],
        )

        self._assert_admin_envelope(envelope)
        self.assertEqual(envelope["data"]["overview"]["zero_count"], 0)
        self.assertFalse(envelope["data"]["overview"]["feature_enabled"])
        self.assertNotIn("empty_string", envelope["data"]["overview"])
        self.assertNotIn("empty_object", envelope["data"]["overview"])
        self.assertNotIn("empty_list", envelope["data"]["overview"])
        self.assertNotIn("placeholder", envelope["data"]["overview"])
        self.assertEqual(len(envelope["issues"]["warnings"]), 2)

        shared_warning = next(
            warning
            for warning in envelope["issues"]["warnings"]
            if warning["code"] == "shared_warning"
        )
        self.assertEqual(
            shared_warning["affected_services"],
            ["campaign-service", "weather-service"],
        )
        self.assertEqual(shared_warning["message"], "Shared warning")
        self.assertEqual(shared_warning["details"]["source"], "first")

    def test_build_user_administration_summary_returns_safe_counts(self):
        summary = build_user_administration_summary(self.now)

        self.assertEqual(summary["status"], "healthy")
        self.assertEqual(summary["totals"]["total_users"], 4)
        self.assertEqual(summary["totals"]["active_users"], 2)
        self.assertEqual(summary["totals"]["inactive_users"], 1)
        self.assertEqual(summary["totals"]["suspended_users"], 1)
        self.assertEqual(summary["totals"]["locked_users"], 1)
        self.assertEqual(summary["counts_by_role"]["admin"], 1)
        self.assertEqual(summary["counts_by_role"]["local_government"], 1)
        self.assertEqual(summary["counts_by_role"]["civilian"], 2)
        self.assertEqual(summary["recently_created_users"]["window"], "7d")
        self.assertEqual(summary["recently_created_users"]["count"], 3)
        self.assertEqual(summary["issues"]["errors"], [])

    @patch("api.monitoring._fetch_remote_service_summary")
    def test_build_feedback_moderation_summary_uses_remote_payload_when_available(
        self,
        mock_fetch_remote_service_summary,
    ):
        mock_fetch_remote_service_summary.return_value = {
            "service_name": "feedback-service",
            "service_domain": "feedback",
            "available": True,
            "reachability": "reachable",
            "health_state": "healthy",
            "status": "healthy",
            "summary": {
                "status": "healthy",
                "usage_counters": {
                    "feedback_items": 8,
                    "comments": 3,
                    "attachments": 2,
                    "likes": 9,
                },
                "domain_counts": {
                    "moderation_state": {
                        "pending": 1,
                        "approved": 4,
                        "rejected": 2,
                        "canceled": 1,
                        "moderated": 7,
                    }
                },
                "issues": {
                    "errors": [],
                    "warnings": [
                        {
                            "code": "moderation_sla_telemetry_unavailable",
                            "message": "Moderation SLA telemetry is not configured in this service.",
                        }
                    ],
                },
                "generated_at": "2026-04-07T17:00:00Z",
                "last_updated_at": "2026-04-07T16:55:00Z",
            },
            "error": None,
            "latency_ms": 12.5,
            "fetched_at": "2026-04-07T17:00:01Z",
            "source": "remote_monitoring_summary",
        }

        summary = build_feedback_moderation_summary(self.now)

        self.assertEqual(summary["status"], "healthy")
        self.assertTrue(summary["upstream"]["available"])
        self.assertEqual(summary["upstream"]["reachability"], "reachable")
        self.assertEqual(summary["upstream"]["health_state"], "healthy")
        self.assertEqual(summary["moderation_counts"]["pending"], 1)
        self.assertEqual(summary["moderation_counts"]["approved"], 4)
        self.assertEqual(summary["totals"]["feedback_items"], 8)
        self.assertEqual(summary["totals"]["comments"], 3)
        self.assertEqual(
            summary["upstream"]["reported_generated_at"],
            "2026-04-07T17:00:00Z",
        )
        self.assertEqual(summary["issues"]["errors"], [])
        self.assertTrue(
            any(
                metric["field"] == "moderation_sla_breaches"
                for metric in summary["unavailable_metrics"]
            )
        )

    @patch("api.monitoring._fetch_remote_service_summary")
    def test_build_feedback_moderation_summary_returns_partial_data_when_remote_unavailable(
        self,
        mock_fetch_remote_service_summary,
    ):
        mock_fetch_remote_service_summary.return_value = {
            "service_name": "feedback-service",
            "service_domain": "feedback",
            "available": False,
            "reachability": "unreachable",
            "health_state": "critical",
            "status": "critical",
            "summary": None,
            "error": {
                "code": "remote_timeout",
                "message": "Remote monitoring request timed out.",
            },
            "latency_ms": 1500.0,
            "fetched_at": "2026-04-07T17:00:02Z",
            "source": "remote_monitoring_summary",
        }

        summary = build_feedback_moderation_summary(self.now)

        self.assertEqual(summary["status"], "critical")
        self.assertFalse(summary["upstream"]["available"])
        self.assertEqual(summary["upstream"]["reachability"], "unreachable")
        self.assertEqual(summary["upstream"]["health_state"], "critical")
        self.assertIsNone(summary["moderation_counts"]["pending"])
        self.assertEqual(
            summary["issues"]["errors"][0]["code"],
            "feedback_moderation_summary_unavailable",
        )
        self.assertTrue(
            any(
                metric["field"] == "oldest_pending_feedback_age_seconds"
                for metric in summary["unavailable_metrics"]
            )
        )

    def test_user_administration_summary_view_allows_admin_only(self):
        view = UserAdministrationSummaryView.as_view()

        non_admin_request = self.factory.get("/api/auth/admin/users/summary/")
        force_authenticate(non_admin_request, user=self.gov_user)
        non_admin_response = view(non_admin_request)
        self.assertEqual(non_admin_response.status_code, 403)

        admin_request = self.factory.get("/api/auth/admin/users/summary/")
        force_authenticate(admin_request, user=self.admin_user)
        admin_response = view(admin_request)
        self.assertEqual(admin_response.status_code, 200)
        self.assertIn("totals", admin_response.data)

    @patch("api.monitoring._fetch_remote_service_summary")
    def test_feedback_moderation_summary_view_allows_admin_only(
        self,
        mock_fetch_remote_service_summary,
    ):
        mock_fetch_remote_service_summary.return_value = {
            "service_name": "feedback-service",
            "service_domain": "feedback",
            "available": False,
            "reachability": "unreachable",
            "health_state": "critical",
            "status": "critical",
            "summary": None,
            "error": {
                "code": "remote_timeout",
                "message": "Remote monitoring request timed out.",
            },
            "latency_ms": 1500.0,
            "fetched_at": "2026-04-07T17:00:02Z",
            "source": "remote_monitoring_summary",
        }

        view = FeedbackModerationSummaryView.as_view()

        non_admin_request = self.factory.get("/api/auth/admin/feedback/summary/")
        force_authenticate(non_admin_request, user=self.gov_user)
        non_admin_response = view(non_admin_request)
        self.assertEqual(non_admin_response.status_code, 403)

        admin_request = self.factory.get("/api/auth/admin/feedback/summary/")
        force_authenticate(admin_request, user=self.admin_user)
        admin_response = view(admin_request)
        self.assertEqual(admin_response.status_code, 200)
        self.assertIn("upstream", admin_response.data)

    def test_canonical_admin_control_plane_routes_resolve_expected_views(self):
        self.assertEqual(
            resolve(reverse("admin-feedback-moderation-summary")).func.view_class,
            FeedbackModerationSummaryView,
        )
        self.assertEqual(
            resolve(reverse("admin-pipeline-monitoring-summary")).func.view_class,
            resolve("/api/auth/admin/pipelines/").func.view_class,
        )
        self.assertEqual(
            resolve(reverse("admin-service-management-summary")).func.view_class,
            resolve("/api/auth/admin/services/").func.view_class,
        )
        self.assertEqual(
            resolve(reverse("admin-logs-summary")).func.view_class,
            AdminLogsSummaryView,
        )
        self.assertEqual(
            resolve(reverse("admin-centralized-logs")).func.view_class,
            AdminCentralizedLogsView,
        )
        self.assertEqual(
            resolve(reverse("admin-security-summary")).func.view_class,
            AdminSecuritySummaryView,
        )
        self.assertEqual(
            resolve("/api/auth/admin/feedback/summary/").func.view_class,
            FeedbackModerationSummaryView,
        )

    def test_build_admin_centralized_logs_payload_uses_materialized_service_records(self):
        shared_created_at = self.now - timedelta(minutes=2)
        campaign_log = AuditLog.objects.create(
            service_name="campaign-service",
            action_code="campaign-service.audit.test",
            target_entity="AuditLog",
            target_id="campaign-service",
            changes_json={},
            ip_address=None,
        )
        AuditLog.objects.filter(pk=campaign_log.pk).update(created_at=shared_created_at)
        second_campaign_log = AuditLog.objects.create(
            service_name="campaign-service",
            action_code="campaign-service.audit.test",
            target_entity="AuditLog",
            target_id="campaign-service-second",
            changes_json={},
            ip_address=None,
        )
        AuditLog.objects.filter(pk=second_campaign_log.pk).update(created_at=shared_created_at)
        feedback_log = AuditLog.objects.create(
            service_name="feedback-service",
            action_code="feedback-service.audit.test",
            target_entity="AuditLog",
            target_id="feedback-service",
            changes_json={},
            ip_address=None,
        )
        AuditLog.objects.filter(pk=feedback_log.pk).update(created_at=shared_created_at)
        weather_log = AuditLog.objects.create(
            service_name="weather-service",
            action_code="weather-service.audit.test",
            target_entity="AuditLog",
            target_id="weather-service",
            changes_json={},
            ip_address=None,
        )
        AuditLog.objects.filter(pk=weather_log.pk).update(created_at=shared_created_at)

        payload = build_admin_centralized_logs_payload(include_records=True)

        self._assert_admin_envelope(payload)
        self.assertEqual(payload["status"], "available")
        self.assertEqual(payload["overview"]["source_count"], 4)
        self.assertEqual(payload["overview"]["available_source_count"], 4)
        self.assertEqual(payload["overview"]["unavailable_source_count"], 0)
        self.assertEqual(len(payload["sources"]), 4)
        self.assertEqual(payload["overview"]["total_logs"], 4)
        self.assertEqual(payload["overview"]["returned_logs"], 4)
        self.assertEqual(payload["overview"]["duplicate_logs_removed"], 0)
        self.assertEqual(payload.get("unavailable_services", []), [])
        self.assertEqual(payload["unavailable_dependencies"], [])
        self.assertEqual(
            sorted(record["service_name"] for record in payload["records"]),
            [
                "campaign-service",
                "campaign-service",
                "feedback-service",
                "weather-service",
            ],
        )
        self.assertIn(
            str(campaign_log.id),
            [record["id"] for record in payload["records"]],
        )
        self.assertIn(
            str(second_campaign_log.id),
            [record["id"] for record in payload["records"]],
        )

    def test_build_admin_logs_summary_uses_local_materialized_audit_records(self):
        AuditLog.objects.create(
            service_name="campaign-service",
            action_code="campaign-service.audit.test",
            target_entity="AuditLog",
            target_id="campaign-service",
            changes_json={},
            ip_address=None,
        )
        AuditLog.objects.create(
            service_name="feedback-service",
            action_code="feedback-service.audit.test",
            target_entity="AuditLog",
            target_id="feedback-service",
            changes_json={},
            ip_address=None,
        )
        AuditLog.objects.create(
            service_name="weather-service",
            action_code="weather-service.audit.test",
            target_entity="AuditLog",
            target_id="weather-service",
            changes_json={},
            ip_address=None,
        )

        summary = build_admin_logs_summary()

        self._assert_admin_envelope(summary)
        self.assertEqual(summary["status"], "available")
        self.assertEqual(summary["audit_overview"]["total_logs"], 3)
        self.assertEqual(summary["centralized_overview"]["source_count"], 4)
        self.assertEqual(summary["centralized_overview"]["available_source_count"], 4)
        self.assertEqual(summary["centralized_overview"]["unavailable_source_count"], 0)
        self.assertEqual(summary.get("unavailable_services", []), [])
        self.assertEqual(summary["unavailable_dependencies"], [])
        self.assertFalse(summary["partial_data"])
        self.assertEqual(len(summary.get("issues", {}).get("errors", [])), 0)

    @patch("api.monitoring._fetch_remote_service_summary")
    def test_build_pipeline_monitoring_summary_returns_envelope_and_upstream_metrics(
        self,
        mock_fetch_remote_service_summary,
    ):
        def _build_remote_service_summary(service_config, request=None):
            return self._build_remote_service_summary_entry(service_config["service_name"])

        mock_fetch_remote_service_summary.side_effect = _build_remote_service_summary

        summary = build_pipeline_monitoring_summary()

        self._assert_admin_envelope(summary)
        self.assertEqual(summary["status"], "healthy")
        self.assertFalse(summary["partial_data"])
        self.assertEqual(summary["unavailable_dependencies"], [])
        self.assertEqual(summary["data"]["overview"]["pipeline_count"], 5)
        self.assertEqual(summary["data"]["overview"]["reachable_pipeline_count"], 5)
        self.assertEqual(summary["data"]["overview"]["healthy_pipeline_count"], 5)
        campaign_pipeline = next(
            pipeline
            for pipeline in summary["data"]["pipelines"]
            if pipeline["pipeline_key"] == "campaign-operations"
        )
        self.assertEqual(campaign_pipeline["reachability"], "reachable")
        self.assertEqual(campaign_pipeline["health_state"], "healthy")
        self.assertEqual(campaign_pipeline["upstream"]["reachability"], "reachable")
        self.assertEqual(campaign_pipeline["upstream"]["health_state"], "healthy")
        self.assertNotIn("latency_ms", campaign_pipeline)
        self.assertNotIn("health_dependencies", campaign_pipeline)
        self.assertNotIn("health_dependency_state", campaign_pipeline)
        self.assertEqual(campaign_pipeline["observed_metrics"][0]["value"], 11)
        self.assertEqual(campaign_pipeline["telemetry"]["source"], "upstream_monitoring_summary")
        self.assertEqual(campaign_pipeline["telemetry"]["status"], "healthy")
        self.assertEqual(campaign_pipeline["telemetry"]["available_metric_count"], 3)
        self.assertEqual(campaign_pipeline["data_freshness"]["last_sync_at"], "2026-04-07T16:54:00Z")
        self.assertEqual(campaign_pipeline["ingestion_summary"]["recent_ingestion_count"], 11)
        self.assertEqual(campaign_pipeline["quality_summary"]["total_flagged_records"], 0)
        self.assertEqual(
            [stage["stage_key"] for stage in campaign_pipeline["pipeline_stages"]],
            ["campaign-domain", "operations-aggregate", "campaign-database"],
        )
        self.assertEqual(
            [stage["status"] for stage in campaign_pipeline["pipeline_stages"]],
            ["healthy", "healthy", "healthy"],
        )
        self.assertEqual(campaign_pipeline["control_plane"]["status"], "unsupported")
        self.assertEqual(
            campaign_pipeline["freshness"]["availability"],
            "available",
        )
        self.assertNotIn("reason", campaign_pipeline["telemetry"])

        weather_pipeline = next(
            pipeline
            for pipeline in summary["data"]["pipelines"]
            if pipeline["pipeline_key"] == "weather-provider-ingestion"
        )
        self.assertEqual(weather_pipeline["data_freshness"]["status"], "healthy")
        self.assertEqual(weather_pipeline["ingestion_summary"]["total_records_ingested"], 30)
        self.assertEqual(weather_pipeline["quality_summary"]["total_flagged_records"], 2)
        self.assertEqual(
            weather_pipeline["quality_summary"]["flagged_records_by_type"],
            {"weather": 1, "air": 1, "rainfall": 0},
        )
        self.assertEqual(
            [stage["stage_type"] for stage in weather_pipeline["pipeline_stages"]],
            ["source", "processor", "sink"],
        )
        self.assertEqual(
            [stage["status"] for stage in weather_pipeline["pipeline_stages"]],
            ["healthy", "healthy", "healthy"],
        )

    @patch("api.monitoring._fetch_remote_service_summary")
    def test_build_pipeline_monitoring_summary_marks_contract_outdated_without_loose_fallbacks(
        self,
        mock_fetch_remote_service_summary,
    ):
        def _build_remote_service_summary(service_config, request=None):
            service_entry = self._build_remote_service_summary_entry(service_config["service_name"])
            if service_config["service_name"] == "campaign-service":
                del service_entry["summary"]["data_freshness"]
                del service_entry["summary"]["ingestion_summary"]
                del service_entry["summary"]["quality_summary"]
            return service_entry

        mock_fetch_remote_service_summary.side_effect = _build_remote_service_summary

        summary = build_pipeline_monitoring_summary()

        self._assert_admin_envelope(summary)
        self.assertEqual(summary["status"], "degraded")
        self.assertTrue(summary["partial_data"])
        self.assertEqual(summary["unavailable_dependencies"], [])
        self.assertEqual(summary["data"]["overview"]["healthy_pipeline_count"], 4)
        self.assertEqual(summary["data"]["overview"]["degraded_pipeline_count"], 1)

        campaign_pipeline = next(
            pipeline
            for pipeline in summary["data"]["pipelines"]
            if pipeline["pipeline_key"] == "campaign-operations"
        )
        self.assertEqual(campaign_pipeline["reachability"], "reachable")
        self.assertEqual(campaign_pipeline["health_state"], "degraded")
        self.assertEqual(campaign_pipeline["freshness"]["availability"], "degraded")
        self.assertEqual(campaign_pipeline["control_plane"]["status"], "unsupported")
        self.assertEqual(campaign_pipeline["telemetry"]["status"], "healthy")
        self.assertIsNone(campaign_pipeline["data_freshness"]["last_sync_at"])
        self.assertEqual(campaign_pipeline["data_freshness"]["source"], "contract_outdated")
        self.assertIsNone(campaign_pipeline["ingestion_summary"]["total_records_ingested"])
        self.assertEqual(campaign_pipeline["ingestion_summary"]["source"], "contract_outdated")
        self.assertIsNone(campaign_pipeline["quality_summary"]["total_flagged_records"])
        self.assertEqual(campaign_pipeline["quality_summary"]["source"], "contract_outdated")
        self.assertEqual(
            [stage["status"] for stage in campaign_pipeline["pipeline_stages"]],
            ["degraded", "degraded", "degraded"],
        )

        contract_issue = next(
            issue
            for issue in campaign_pipeline["issues"]["errors"]
            if issue["code"] == "contract_outdated"
        )
        self.assertEqual(
            contract_issue["details"]["missing_blocks"],
            [
                {
                    "block": "data_freshness",
                    "missing_keys": ["status", "last_sync_at"],
                },
                {
                    "block": "ingestion_summary",
                    "missing_keys": ["status", "total_records_ingested"],
                },
                {
                    "block": "quality_summary",
                    "missing_keys": ["status", "flagged_count"],
                },
            ],
        )
        self.assertTrue(
            any(
                issue["code"] == "contract_outdated"
                and issue["service_name"] == "campaign-service"
                and issue["pipeline_key"] == "campaign-operations"
                for issue in summary["issues"]["errors"]
            )
        )

    @patch("api.monitoring._fetch_remote_service_summary")
    def test_build_system_service_management_summary_returns_envelope_and_live_dependency_counts(
        self,
        mock_fetch_remote_service_summary,
    ):
        def _build_remote_service_summary(service_config, request=None):
            return self._build_remote_service_summary_entry(service_config["service_name"])

        mock_fetch_remote_service_summary.side_effect = _build_remote_service_summary

        summary = build_system_service_management_summary()

        self._assert_admin_envelope(summary)
        self.assertEqual(summary["status"], "healthy")
        self.assertTrue(summary["partial_data"])
        self.assertEqual(summary["unavailable_dependencies"], [])
        self.assertEqual(summary["data"]["overview"]["service_count"], 6)
        self.assertEqual(summary["data"]["overview"]["reachable_service_count"], 6)
        self.assertEqual(summary["data"]["overview"]["healthy_service_count"], 6)
        campaign_service = next(
            service
            for service in summary["data"]["services"]
            if service["service_name"] == "campaign-service"
        )
        self.assertEqual(campaign_service["reachability"], "reachable")
        self.assertEqual(campaign_service["health_state"], "healthy")
        self.assertEqual(campaign_service["upstream"]["reachability"], "reachable")
        self.assertEqual(campaign_service["upstream"]["health_state"], "healthy")
        self.assertEqual(campaign_service["health_dependencies"][0]["status"], "healthy")
        self.assertEqual(campaign_service["uptime"]["uptime_seconds"], 86400)
        self.assertEqual(campaign_service.get("error_rate", {}).get("status"), "placeholder")
        self.assertIsNone(campaign_service.get("error_rate", {}).get("error_rate"))
        self.assertEqual(
            campaign_service["control_actions"]["source"],
            "auth_service_control_plane_capabilities",
        )
        self.assertTrue(campaign_service["control_actions"]["service_available"])
        self.assertEqual(campaign_service["control_actions"]["dependency_count"], 1)
        self.assertEqual(
            campaign_service["control_actions"]["healthy_dependency_count"],
            1,
        )

    @patch("api.monitoring._fetch_remote_service_summary")
    def test_build_admin_dashboard_summary_returns_envelope_and_live_service_summaries(
        self,
        mock_fetch_remote_service_summary,
    ):
        def _build_remote_service_summary(service_config, request=None):
            return self._build_remote_service_summary_entry(service_config["service_name"])

        mock_fetch_remote_service_summary.side_effect = _build_remote_service_summary

        summary = build_admin_dashboard_summary()

        self._assert_admin_envelope(summary)
        self.assertEqual(summary["status"], "healthy")
        self.assertEqual(summary["unavailable_dependencies"], [])
        self.assertTrue(summary["partial_data"])
        self.assertEqual(summary["data"]["overview"]["service_count"], 6)
        self.assertEqual(summary["data"]["overview"]["reachable_service_count"], 6)
        self.assertEqual(summary["data"]["overview"]["healthy_service_count"], 6)
        self.assertEqual(
            summary["data"]["services"]["auth-service"]["reachability"],
            "reachable",
        )
        self.assertEqual(
            summary["data"]["services"]["auth-service"]["health_state"],
            "healthy",
        )
        self.assertEqual(
            summary["data"]["services"]["campaign-service"]["health_state"],
            "healthy",
        )
        self.assertEqual(
            summary["data"]["services"]["campaign-service"]["summary"]["usage_counters"]["campaigns"],
            11,
        )
        self.assertEqual(
            summary["data"]["services"]["feedback-service"]["summary"]["domain_counts"]["moderation_state"]["pending"],
            2,
        )
        self.assertEqual(
            summary["data"]["services"]["weather-service"]["summary"]["usage_counters"]["providers"],
            3,
        )

    @patch("api.monitoring._fetch_remote_service_summary")
    def test_build_admin_dashboard_summary_separates_reachability_from_health_state(
        self,
        mock_fetch_remote_service_summary,
    ):
        def _build_remote_service_summary(service_config, request=None):
            service_name = service_config["service_name"]
            if service_name == "feedback-service":
                degraded_entry = self._build_remote_service_summary_entry(service_name)
                degraded_entry["health_state"] = "degraded"
                degraded_entry["status"] = "degraded"
                degraded_entry["summary"]["status"] = "degraded"
                degraded_entry["summary"]["health"]["status"] = "degraded"
                return degraded_entry
            if service_name == "weather-service":
                return {
                    "service_name": "weather-service",
                    "service_domain": "weather",
                    "available": False,
                    "reachability": "unreachable",
                    "health_state": "critical",
                    "status": "critical",
                    "summary": None,
                    "error": {
                        "code": "remote_timeout",
                        "message": "Remote monitoring request timed out.",
                    },
                    "latency_ms": 1500.0,
                    "fetched_at": "2026-04-07T17:00:02Z",
                    "source": "remote_monitoring_summary",
                }
            return self._build_remote_service_summary_entry(service_name)

        mock_fetch_remote_service_summary.side_effect = _build_remote_service_summary

        summary = build_admin_dashboard_summary()

        self._assert_admin_envelope(summary)
        self.assertEqual(summary["status"], "critical")
        self.assertTrue(summary["partial_data"])
        self.assertEqual(summary["unavailable_dependencies"], ["weather-service"])
        self.assertEqual(summary["data"]["overview"]["service_count"], 6)
        self.assertEqual(summary["data"]["overview"]["reachable_service_count"], 5)
        self.assertEqual(summary["data"]["overview"]["unreachable_service_count"], 1)
        self.assertEqual(summary["data"]["overview"]["healthy_service_count"], 4)
        self.assertEqual(summary["data"]["overview"]["degraded_service_count"], 1)
        self.assertEqual(summary["data"]["overview"]["critical_service_count"], 1)
        self.assertEqual(
            summary["data"]["services"]["feedback-service"]["reachability"],
            "reachable",
        )
        self.assertEqual(
            summary["data"]["services"]["feedback-service"]["health_state"],
            "degraded",
        )
        self.assertEqual(
            summary["data"]["services"]["weather-service"]["reachability"],
            "unreachable",
        )
        self.assertEqual(
            summary["data"]["services"]["weather-service"]["health_state"],
            "critical",
        )

    def test_build_admin_security_summary_returns_security_alert_contract(self):
        summary = build_admin_security_summary(self.now)

        self.assertIn("security_alerts", summary)
        self.assertIn("login_summary", summary)
        self.assertIn("request_metrics", summary)
        self.assertIn("error_metrics", summary)
        self.assertEqual(summary["security_alerts"]["status"], "healthy")
        self.assertEqual(summary["login_summary"]["status"], "healthy")

    def test_admin_logs_summary_view_allows_admin_only(self):
        view = AdminLogsSummaryView.as_view()

        non_admin_request = self.factory.get("/api/auth/admin/logs/summary/")
        force_authenticate(non_admin_request, user=self.gov_user)
        non_admin_response = view(non_admin_request)
        self.assertEqual(non_admin_response.status_code, 403)

        admin_request = self.factory.get("/api/auth/admin/logs/summary/")
        force_authenticate(admin_request, user=self.admin_user)
        admin_response = view(admin_request)
        self.assertEqual(admin_response.status_code, 200)
        admin_payload = getattr(admin_response, "data", None)
        self.assertIsInstance(admin_payload, dict)
        if not isinstance(admin_payload, dict):
            self.fail("Expected admin logs summary payload to be a dict")
        self._assert_admin_envelope(admin_payload)
        self.assertIn("audit_overview", admin_payload["data"])

    @patch("api.monitoring._fetch_remote_service_summary")
    def test_admin_control_plane_summary_views_return_envelope(
        self,
        mock_fetch_remote_service_summary,
    ):
        def _build_remote_service_summary(service_config, request=None):
            return self._build_remote_service_summary_entry(service_config["service_name"])

        mock_fetch_remote_service_summary.side_effect = _build_remote_service_summary

        for path, view_class in [
            ("/api/auth/admin/dashboard/summary/", AdminDashboardSummaryView),
            ("/api/auth/admin/pipelines/", PipelineMonitoringSummaryView),
            ("/api/auth/admin/services/", ServiceManagementSummaryView),
        ]:
            request = self.factory.get(path)
            force_authenticate(request, user=self.admin_user)
            response = view_class.as_view()(request)
            self.assertEqual(response.status_code, 200)
            response_payload = getattr(response, "data", None)
            self.assertIsInstance(response_payload, dict)
            if not isinstance(response_payload, dict):
                self.fail("Expected admin control plane payload to be a dict")
            self._assert_admin_envelope(response_payload)

    def test_admin_security_summary_view_allows_admin_only(self):
        view = AdminSecuritySummaryView.as_view()

        non_admin_request = self.factory.get("/api/auth/admin/security/summary/")
        force_authenticate(non_admin_request, user=self.gov_user)
        non_admin_response = view(non_admin_request)
        self.assertEqual(non_admin_response.status_code, 403)

        admin_request = self.factory.get("/api/auth/admin/security/summary/")
        force_authenticate(admin_request, user=self.admin_user)
        admin_response = view(admin_request)
        self.assertEqual(admin_response.status_code, 200)
        admin_payload = getattr(admin_response, "data", None)
        self.assertIsInstance(admin_payload, dict)
        if not isinstance(admin_payload, dict):
            self.fail("Expected admin security payload to be a dict")
        self.assertIn("security_alerts", admin_payload)


class AuthTokenFlowTests(TestCase):
    def setUp(self):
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

    @patch("api.views.should_enforce_csrf", return_value=False)
    def test_login_returns_403_for_unverified_user(self, _):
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

        self.assertEqual(response.status_code, 403)
        payload = response.json()
        self.assertEqual(payload["detail"][0], "Email activation is required before login.")
        self.assertEqual(payload["code"][0], "email_activation_required")
        self.assertEqual(payload["email"][0], user.email)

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
        self.assertTrue(user.check_password("Newstrong123!"))
        self.assertTrue(token.used)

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
