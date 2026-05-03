from __future__ import annotations

from typing import cast
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from rest_framework.response import Response
from rest_framework.test import APIRequestFactory, force_authenticate
from django.test import TestCase

from api.models import Attachment
from api.tests.helpers import build_user, create_campaign
from api.views import attachment_views


class CampaignAttachmentContractTests(TestCase):
    def setUp(self):
        self.factory = APIRequestFactory()
        self.owner_user = build_user(role="LocalGovernment")
        self.viewer_user = build_user(role="Civilian")
        self.campaign = create_campaign(
            creator_gov_id=self.owner_user.id,
            creator_name="Campaign Owner",
            status="published",
        )

    @patch("api.serializers.upload_file_to_s3")
    def test_uploaded_campaign_attachment_is_listed_by_campaign_id_for_visible_campaign(self, mock_upload_file_to_s3):
        uploaded_file = SimpleUploadedFile(
            "report.txt",
            b"campaign attachment report",
            content_type="text/plain",
        )
        upload_request = self.factory.post(
            reverse("attachment-upload"),
            {
                "file": uploaded_file,
                "owner_type": "campaign",
                "owner_id": str(self.campaign.id),
            },
            format="multipart",
        )
        force_authenticate(upload_request, user=self.owner_user)
        upload_response = cast(
            Response,
            attachment_views.AttachmentUploadView.as_view()(upload_request),
        )
        upload_response.render()

        self.assertEqual(upload_response.status_code, 201)
        self.assertEqual(Attachment.objects.count(), 1)
        attachment = Attachment.objects.get()
        self.assertEqual(str(attachment.owner_id), str(self.campaign.id))
        self.assertEqual(attachment.owner_type.model, "campaign")
        self.assertFalse(attachment.is_deleted)
        mock_upload_file_to_s3.assert_called_once()

        list_request = self.factory.get(
            reverse("campaign-attachments", kwargs={"owner_id": self.campaign.id})
        )
        force_authenticate(list_request, user=self.viewer_user)
        list_response = cast(
            Response,
            attachment_views.AttachmentsByOwnerView.as_view()(
                list_request,
                owner_type="campaign",
                owner_id=self.campaign.id,
            ),
        )
        list_response.render()

        self.assertEqual(list_response.status_code, 200)
        upload_data = cast(dict[str, object], upload_response.data)
        list_data = cast(dict[str, object], list_response.data)
        results = cast(list[dict[str, object]], list_data["results"])
        self.assertEqual(list_data["count"], 1)
        self.assertEqual(results[0]["id"], str(upload_data["id"]))
