from io import BytesIO
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import resolve, reverse
from PIL import Image
from rest_framework.test import APIRequestFactory, force_authenticate

from api.models import (
    Agency,
    AuditLog,
    User,
)
from api.views import (
    AgencyListCreateView,
    AgencyLogoUploadView,
    AgencyRetrieveUpdateView,
    AgencyVerifyView,
    UserAvatarUploadView,
)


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

    def test_agency_save_normalizes_email_and_domain(self):
        agency = Agency.objects.create(
            name="Environmental Response Unit",
            email="CONTACT@ERU.GOV.VN ",
            domain="ERU.GOV.VN ",
            location="Da Nang",
            contact_information={"phone": "0123456789"},
        )

        self.assertEqual(agency.email, "contact@eru.gov.vn")
        self.assertEqual(agency.domain, "eru.gov.vn")
        self.assertEqual(str(agency), "Environmental Response Unit")

    def test_agency_can_be_created_without_domain(self):
        agency = Agency.objects.create(
            name="Domain Optional Agency",
            email="domain-optional@example.gov.vn",
            location="Hanoi",
            contact_information={"phone": "0123456789"},
        )

        self.assertIsNone(agency.domain)

    def test_admin_can_register_agency(self):
        payload = {
            "name": "National Weather Agency",
            "email": "directory@nwa.gov.vn",
            "location": "Hanoi",
            "contact_information": {
                "type": "Emergency Agency",
                "description": "Coordinates urgent weather response operations.",
                "phone": "0241234567",
                "email": "directory@nwa.gov.vn",
            },
        }
        request = self._authenticate(
            self.factory.post("/api/auth/agencies/", payload, format="json")
        )

        response = AgencyListCreateView.as_view()(request)

        self.assertEqual(response.status_code, 201)
        self.assertIn("id", response.data)
        self.assertEqual(response.data["name"], payload["name"])
        self.assertEqual(response.data["contact_information"], payload["contact_information"])
        self.assertEqual(response.data["status"], Agency.Status.ACTIVE)
        self.assertFalse(response.data["is_verified"])
        agency = Agency.objects.get(email=payload["email"])
        self.assertIsNone(agency.domain)
        self.assertEqual(agency.contact_information, payload["contact_information"])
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
            "location": "Da Nang",
            "contact_information": {
                "phone": "0901234567",
            },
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

    def test_civilian_cannot_register_agency(self):
        payload = {
            "name": "Civilian Created Agency",
            "email": "civilian-created@example.gov.vn",
            "domain": "civilian-created.gov.vn",
            "location": "Da Nang",
        }
        request = self._authenticate(
            self.factory.post("/api/auth/agencies/", payload, format="json"),
            user=self.civilian_user,
        )

        response = AgencyListCreateView.as_view()(request)

        self.assertEqual(response.status_code, 403)
        self.assertFalse(Agency.objects.filter(name=payload["name"]).exists())

    @patch("api.serializers.boto3.client")
    def test_admin_can_upload_agency_logo_with_post(self, mock_boto_client):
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
            self.factory.post(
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
        self.assertTrue(response.data["logo_url"].endswith(f"/api/auth/agencies/{agency.id}/logo/"))
        mock_boto_client.return_value.upload_fileobj.assert_called_once()
        self.assertTrue(
            AuditLog.objects.filter(
                action_code="auth.agency.logo.update",
                target_entity="Agency",
                target_id=agency.id,
            ).exists()
        )

    @patch("api.views.user_views.boto3.client")
    def test_authenticated_user_can_fetch_avatar_through_api(self, mock_boto_client):
        self.directory_user.avatar_key = f"{self.directory_user.id}/avatar.png"
        self.directory_user.save(update_fields=["avatar_key", "updated_at"])
        mock_boto_client.return_value.get_object.return_value = {
            "Body": BytesIO(build_valid_tiny_png_bytes()),
            "ContentType": "image/png",
        }
        request = self._authenticate(
            self.factory.get(f"/api/auth/users/{self.directory_user.id}/avatar/"),
            user=self.directory_user,
        )

        response = UserAvatarUploadView.as_view()(request, id=self.directory_user.id)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "image/png")
        self.assertEqual(response["Cache-Control"], "private, max-age=300")
        mock_boto_client.return_value.get_object.assert_called_once_with(
            Bucket="iam",
            Key=self.directory_user.avatar_key,
        )

    @patch("api.views.user_views.boto3.client")
    def test_avatar_fetch_returns_not_found_when_user_has_no_avatar(self, mock_boto_client):
        request = self._authenticate(
            self.factory.get(f"/api/auth/users/{self.directory_user.id}/avatar/"),
            user=self.directory_user,
        )

        response = UserAvatarUploadView.as_view()(request, id=self.directory_user.id)

        self.assertEqual(response.status_code, 404)
        mock_boto_client.assert_not_called()

    @patch("api.serializers.boto3.client")
    def test_avatar_upload_returns_authenticated_api_url(self, mock_boto_client):
        avatar = SimpleUploadedFile(
            "avatar.png",
            build_valid_tiny_png_bytes(),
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

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["avatar_url"].endswith(f"/api/auth/users/{self.directory_user.id}/avatar/"))
        self.assertNotIn("localhost:9000/iam", response.data["avatar_url"])
        mock_boto_client.return_value.upload_fileobj.assert_called_once()

    def test_admin_can_update_agency(self):
        agency = Agency.objects.create(
            name="Editable Agency",
            email="editable@example.gov.vn",
            location="Hue",
            contact_information={"phone": "0900000000"},
        )
        payload = {
            "name": "Edited Agency",
            "email": "edited@example.gov.vn",
            "location": "Da Nang",
            "contact_information": {
                "type": "Monitoring Agency",
                "description": "Updated agency description.",
                "phone": "+84 912345678",
                "email": "edited@example.gov.vn",
            },
        }
        request = self._authenticate(
            self.factory.patch(
                f"/api/auth/agencies/{agency.id}/",
                payload,
                format="json",
            )
        )

        response = AgencyRetrieveUpdateView.as_view()(request, id=agency.id)

        self.assertEqual(response.status_code, 200)
        agency.refresh_from_db()
        self.assertEqual(agency.name, payload["name"])
        self.assertEqual(agency.email, payload["email"])
        self.assertEqual(agency.location, payload["location"])
        self.assertEqual(agency.contact_information, payload["contact_information"])
        self.assertTrue(
            AuditLog.objects.filter(
                action_code="auth.agency.update",
                target_entity="Agency",
                target_id=agency.id,
            ).exists()
        )

    @patch("api.serializers.boto3.client")
    def test_local_government_can_upload_agency_logo(self, mock_boto_client):
        agency = Agency.objects.create(
            name="Local Government Logo Agency",
            email="logo@local-government-logo.gov.vn",
            domain="local-government-logo.gov.vn",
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

        self.assertEqual(response.status_code, 200)
        agency.refresh_from_db()
        self.assertTrue(agency.logo_key)
        mock_boto_client.return_value.upload_fileobj.assert_called_once()

    @patch("api.serializers.boto3.client")
    def test_civilian_matching_domain_cannot_upload_logo(self, mock_boto_client):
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
            role=User.Role.CIVILIAN,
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
    def test_civilian_cannot_upload_agency_logo(self, mock_boto_client):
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
            user=self.civilian_user,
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
    def test_avatar_upload_rejects_oversized_dimensions_with_post(self, mock_boto_client):
        avatar = SimpleUploadedFile(
            "avatar.png",
            build_png_bytes(width=1, height=4097),
            content_type="image/png",
        )
        request = self._authenticate(
            self.factory.post(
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
            response = AgencyRetrieveUpdateView.as_view()(request, id=agency.id)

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

        response = AgencyRetrieveUpdateView.as_view()(request, id=agency.id)

        self.assertEqual(response.status_code, 403)

    def test_civilian_cannot_list_or_retrieve_agencies(self):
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
        detail_response = AgencyRetrieveUpdateView.as_view()(detail_request, id=active_agency.id)

        self.assertEqual(list_response.status_code, 403)
        self.assertEqual(detail_response.status_code, 403)

    def test_directory_user_can_list_and_retrieve_all_agencies(self):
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
        self.assertIn(str(unverified_agency.id), returned_ids)
        self.assertIn(str(inactive_agency.id), returned_ids)

        retrieve_request = self._authenticate(
            self.factory.get(f"/api/auth/agencies/{active_agency.id}/"),
            user=self.directory_user,
        )
        retrieve_response = AgencyRetrieveUpdateView.as_view()(retrieve_request, id=active_agency.id)

        self.assertEqual(retrieve_response.status_code, 200)
        self.assertEqual(retrieve_response.data["domain"], active_agency.domain)
        self.assertTrue(retrieve_response.data["is_verified"])
        self.assertEqual(retrieve_response.data["email"], active_agency.email)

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

    def test_public_cannot_list_agencies(self):
        Agency.objects.create(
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

        self.assertEqual(response.status_code, 403)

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
            resolve(reverse("agency-detail", kwargs={"id": agency.id})).func.view_class,
            AgencyRetrieveUpdateView,
        )
