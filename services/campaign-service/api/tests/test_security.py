from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from typing import cast
from unittest.mock import patch
from uuid import uuid4

from django.contrib.contenttypes.models import ContentType
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework.exceptions import AuthenticationFailed
from rest_framework.response import Response
from rest_framework.test import APIRequestFactory, force_authenticate

from api.authentication import MicroserviceJWTAuthentication
from api.audit import build_instance_snapshot, log_audit_event
from api.models import Activity, Attachment, AuditLog, AuditOutbox, Campaign, Participant
from api.serializers import AttachmentReadSerializer, AttachmentUploadSerializer
from api.utils import _build_content_disposition, upload_file_to_s3
from api.views import activity_views, attachment_views, campaign_views, participation_views


class CampaignSecurityRegressionTests(TestCase):
    def setUp(self):
        self.factory = APIRequestFactory(enforce_csrf_checks=True)
        self.owner_id = uuid4()
        self.other_id = uuid4()
        self.owner_user = SimpleNamespace(
            id=self.owner_id,
            pk=self.owner_id,
            role="LocalGovernment",
            is_authenticated=True,
            is_active=True,
            first_name="Owner",
            last_name="User",
            username="owner",
            email="owner@example.com",
        )
        self.other_user = SimpleNamespace(
            id=self.other_id,
            pk=self.other_id,
            role="LocalGovernment",
            is_authenticated=True,
            is_active=True,
            first_name="Other",
            last_name="User",
            username="other",
            email="other@example.com",
        )
        self.civilian_id = uuid4()
        self.civilian_user = SimpleNamespace(
            id=self.civilian_id,
            pk=self.civilian_id,
            role="Civilian",
            is_authenticated=True,
            is_active=True,
            first_name="Civilian",
            last_name="User",
            username="civilian",
            email="civilian@example.com",
        )
        admin_id = uuid4()
        self.admin_user = SimpleNamespace(id=admin_id, pk=admin_id, role="admin", is_authenticated=True, is_active=True)
        self.today = timezone.localdate()
        self.campaign = Campaign.objects.create(
            creator_gov_id=self.owner_id,
            creator_name="Owner User",
            title="Campaign",
            description="Campaign description",
            start_at=self.today + timedelta(days=1),
            end_at=self.today + timedelta(days=10),
            region_id=1,
            status="published",
            categories="community",
        )
        self.activity = Activity.objects.create(
            campaign=self.campaign,
            title="Activity",
            description="Activity description",
            max_participants=1,
            category="environment",
            status="open",
            start_at=self.today + timedelta(days=2),
            end_at=self.today + timedelta(days=3),
        )

    def test_local_government_cannot_create_activity_in_foreign_campaign(self):
        request = self.factory.post(
            reverse("campaign-activity-create", kwargs={"pk": self.campaign.id}),
            {
                "title": "Foreign",
                "description": "Foreign activity",
                "max_participants": 5,
                "category": "environment",
                "start_at": self.today + timedelta(days=2),
                "end_at": self.today + timedelta(days=3),
            },
            format="json",
        )
        force_authenticate(request, user=self.other_user)
        response = cast(Response, activity_views.ActivityCreateView.as_view()(request, pk=self.campaign.id))
        response.render()
        self.assertEqual(response.status_code, 403)

    def test_participant_email_hidden_from_unauthorized_viewer(self):
        participant = Participant.objects.create(
            activity=self.activity,
            user_id=uuid4(),
            user_name="Participant",
            user_email="participant@example.com",
            status="pending",
            description="Joined",
        )
        request = self.factory.get(reverse("activity-participant-list", kwargs={"pk": self.campaign.id, "activity_pk": self.activity.id}))
        force_authenticate(request, user=self.civilian_user)
        response = cast(Response, participation_views.ActivityParticipantListView.as_view()(request, pk=self.campaign.id, activity_pk=self.activity.id))
        response.render()
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("user_id", response.data[0])
        self.assertNotIn("user_email", response.data[0])
        self.assertEqual(response.data[0]["user_name"], "Participant")
        self.assertNotIn("description", response.data[0])
        self.assertNotIn("status", response.data[0])
        self.assertEqual(str(response.data[0]["id"]), str(participant.id))

    def test_participant_detail_hides_user_id_from_unauthorized_viewer(self):
        participant = Participant.objects.create(
            activity=self.activity,
            user_id=uuid4(),
            user_name="Participant",
            user_email="participant@example.com",
            status="pending",
            description="Joined",
        )
        request = self.factory.get(
            reverse(
                "activity-participant-detail",
                kwargs={"pk": self.campaign.id, "activity_pk": self.activity.id, "participant_pk": participant.id},
            )
        )
        force_authenticate(request, user=self.civilian_user)
        response = cast(
            Response,
            participation_views.ActivityParticipantDetailView.as_view()(request, pk=self.campaign.id, activity_pk=self.activity.id, participant_pk=participant.id),
        )
        response.render()

        self.assertEqual(response.status_code, 200)
        self.assertNotIn("user_id", response.data)
        self.assertNotIn("user_email", response.data)
        self.assertNotIn("description", response.data)
        self.assertNotIn("status", response.data)

    def test_participant_user_id_visible_to_self_manager_and_admin(self):
        participant = Participant.objects.create(
            activity=self.activity,
            user_id=self.other_id,
            user_name="Participant",
            user_email="participant@example.com",
            status="pending",
            description="Joined",
        )

        for user in (self.other_user, self.owner_user, self.admin_user):
            with self.subTest(role=getattr(user, "role", None)):
                request = self.factory.get(
                    reverse("activity-participant-list", kwargs={"pk": self.campaign.id, "activity_pk": self.activity.id})
                )
                force_authenticate(request, user=user)
                response = cast(
                    Response,
                    participation_views.ActivityParticipantListView.as_view()(request, pk=self.campaign.id, activity_pk=self.activity.id),
                )
                response.render()

                self.assertEqual(response.status_code, 200)
                self.assertEqual(str(response.data[0]["user_id"]), str(participant.user_id))
                self.assertEqual(response.data[0]["user_email"], "participant@example.com")
                self.assertEqual(response.data[0]["status"], "pending")
                self.assertEqual(response.data[0]["description"], "Joined")

    def test_attachment_upload_rejects_extension_and_mime_magic_mismatch(self):
        uploaded_file = SimpleUploadedFile(
            "not-a-pdf.pdf",
            b"\x89PNG\r\n\x1a\nfake-png-content",
            content_type="application/pdf",
        )
        serializer = cast(AttachmentUploadSerializer, AttachmentUploadSerializer())

        with self.assertRaises(Exception):
            serializer.validate_file(uploaded_file)

    @patch("api.utils.get_s3_client")
    def test_upload_file_to_s3_sets_attachment_content_disposition(self, mock_get_s3_client):
        uploaded_file = SimpleUploadedFile(
            "report final.pdf",
            b"fake-pdf-content",
            content_type="application/pdf",
        )
        mock_s3_client = mock_get_s3_client.return_value

        upload_file_to_s3(
            uploaded_file,
            "campaign/report-final.pdf",
            content_type="application/pdf",
            filename='report "final".pdf',
        )

        mock_s3_client.upload_fileobj.assert_called_once_with(
            uploaded_file,
            "campaign",
            "campaign/report-final.pdf",
            ExtraArgs={
                "ContentDisposition": 'attachment; filename="report _final_.pdf"; filename*=UTF-8\'\'report%20_final_.pdf',
                "ContentType": "application/pdf",
            },
        )

    def test_content_disposition_sanitizes_unicode_crlf_and_paths(self):
        disposition = _build_content_disposition('../evil/ảnh\r\n"report".pdf')

        self.assertNotIn("../", disposition)
        self.assertNotIn("\r", disposition)
        self.assertNotIn("\n", disposition)
        self.assertIn('filename="nh__report_.pdf"', disposition)
        self.assertIn("filename*=UTF-8''%E1%BA%A3nh__report_.pdf", disposition)

    @patch("api.audit.publish_audit_log_event", return_value=False)
    def test_audit_outbox_records_pending_without_sync_publish(self, mock_publish):
        audit_log = log_audit_event(
            request=None,
            actor_id=self.owner_id,
            action_code="campaign.updated",
            target_entity="campaign",
            target_id=self.campaign.id,
            changes_json={"status": {"before": "draft", "after": "published"}},
        )

        mock_publish.assert_not_called()
        outbox_entry = AuditOutbox.objects.get(audit_log=audit_log)
        self.assertEqual(outbox_entry.status, AuditOutbox.STATUS_PENDING)
        self.assertEqual(outbox_entry.attempts, 0)
        self.assertIsNone(outbox_entry.last_attempt_at)
        self.assertEqual(outbox_entry.payload["id"], str(audit_log.id))
        self.assertEqual(outbox_entry.payload["event_id"], str(outbox_entry.event_id))
        self.assertEqual(outbox_entry.payload["target_id"], str(self.campaign.id))

    def test_capacity_is_enforced(self):
        Participant.objects.create(
            activity=self.activity,
            user_id=uuid4(),
            status="approved",
            description="Existing",
        )
        request = self.factory.post(
            reverse("activity-participant-create", kwargs={"pk": self.campaign.id, "activity_pk": self.activity.id}),
            {"description": "Join"},
            format="json",
        )
        force_authenticate(request, user=self.other_user)
        response = cast(Response, participation_views.ActivityParticipantCreateView.as_view()(request, pk=self.campaign.id, activity_pk=self.activity.id))
        response.render()
        self.assertEqual(response.status_code, 400)
        self.assertIn("capacity", str(response.data).lower())

    def test_bad_campaign_ordering_falls_back_safely(self):
        request = self.factory.get(reverse("campaign-list"), {"ordering": "?bad"})
        force_authenticate(request, user=self.other_user)
        response = cast(Response, campaign_views.CampaignListView.as_view()(request))
        response.render()
        self.assertEqual(response.status_code, 200)

    def test_invalid_campaign_filter_returns_400(self):
        request = self.factory.get(reverse("campaign-list"), {"region_id": "bad"})
        force_authenticate(request, user=self.other_user)
        response = cast(Response, campaign_views.CampaignListView.as_view()(request))
        response.render()
        self.assertEqual(response.status_code, 400)

    def test_invalid_activity_filter_returns_400(self):
        request = self.factory.get(
            reverse("campaign-activity-list", kwargs={"pk": self.campaign.id}),
            {"status": "bad"},
        )
        force_authenticate(request, user=self.other_user)
        response = cast(Response, activity_views.CampaignActivityListView.as_view()(request, pk=self.campaign.id))
        response.render()
        self.assertEqual(response.status_code, 400)

    def test_missing_campaign_activity_create_returns_404(self):
        request = self.factory.post(
            reverse("campaign-activity-create", kwargs={"pk": uuid4()}),
            {
                "title": "Missing",
                "description": "Missing campaign",
                "max_participants": 5,
                "category": "environment",
                "start_at": self.today + timedelta(days=2),
                "end_at": self.today + timedelta(days=3),
            },
            format="json",
        )
        force_authenticate(request, user=self.owner_user)
        response = cast(Response, activity_views.ActivityCreateView.as_view()(request, pk=uuid4()))
        response.render()
        self.assertEqual(response.status_code, 404)

    def test_participant_delete_marks_cancelled_without_hard_delete(self):
        participant = Participant.objects.create(
            activity=self.activity,
            user_id=self.other_id,
            status="pending",
            description="Joined",
        )
        request = self.factory.delete(
            reverse(
                "activity-participant-update-destroy",
                kwargs={"pk": self.campaign.id, "activity_pk": self.activity.id, "participant_pk": participant.id},
            )
        )
        force_authenticate(request, user=self.other_user)
        response = cast(
            Response,
            participation_views.ActivityParticipantRetrieveUpdateDestroyView.as_view()(
                request,
                pk=self.campaign.id,
                activity_pk=self.activity.id,
                participant_pk=participant.id,
            ),
        )
        response.render()
        self.assertEqual(response.status_code, 204)
        participant.refresh_from_db()
        self.assertEqual(participant.status, "cancelled")
        self.assertIsNotNone(participant.left_at)

    def test_participant_delete_cannot_bypass_cancel_eligibility_for_owner(self):
        self.activity.status = Activity.Status.IN_PROGRESS
        self.activity.start_at = self.today - timedelta(days=1)
        self.activity.end_at = self.today + timedelta(days=1)
        self.activity.save(update_fields=["status", "start_at", "end_at"])
        participant = Participant.objects.create(
            activity=self.activity,
            user_id=self.other_id,
            status=Participant.Status.APPROVED,
            description="Joined",
        )
        request = self.factory.delete(
            reverse(
                "activity-participant-update-destroy",
                kwargs={"pk": self.campaign.id, "activity_pk": self.activity.id, "participant_pk": participant.id},
            )
        )
        force_authenticate(request, user=self.other_user)
        response = cast(
            Response,
            participation_views.ActivityParticipantRetrieveUpdateDestroyView.as_view()(
                request,
                pk=self.campaign.id,
                activity_pk=self.activity.id,
                participant_pk=participant.id,
            ),
        )
        response.render()
        self.assertEqual(response.status_code, 400)
        participant.refresh_from_db()
        self.assertEqual(participant.status, Participant.Status.APPROVED)
        self.assertIsNone(participant.left_at)

    def test_admin_delete_override_cancels_and_audits_override(self):
        self.activity.status = Activity.Status.IN_PROGRESS
        self.activity.start_at = self.today - timedelta(days=1)
        self.activity.end_at = self.today + timedelta(days=1)
        self.activity.save(update_fields=["status", "start_at", "end_at"])
        participant = Participant.objects.create(
            activity=self.activity,
            user_id=self.other_id,
            status=Participant.Status.APPROVED,
            description="Joined",
        )
        request = self.factory.delete(
            reverse(
                "activity-participant-update-destroy",
                kwargs={"pk": self.campaign.id, "activity_pk": self.activity.id, "participant_pk": participant.id},
            )
        )
        force_authenticate(request, user=self.admin_user)
        response = cast(
            Response,
            participation_views.ActivityParticipantRetrieveUpdateDestroyView.as_view()(
                request,
                pk=self.campaign.id,
                activity_pk=self.activity.id,
                participant_pk=participant.id,
            ),
        )
        response.render()
        self.assertEqual(response.status_code, 204)
        participant.refresh_from_db()
        self.assertEqual(participant.status, Participant.Status.CANCELLED)
        audit_log = AuditLog.objects.filter(action_code="campaign.participant.cancel.override").latest("created_at")
        self.assertIn("override", audit_log.changes_json)

    @patch("api.views.attachment_views.generate_presigned_download_url", return_value="https://signed.example/download")
    def test_attachment_download_returns_presigned_url_no_store_and_safe_audit(self, mock_presigned):
        content_type = ContentType.objects.get_for_model(Campaign)
        attachment = Attachment.objects.create(
            owner_type=content_type,
            owner_id=self.campaign.id,
            file_key="campaign/secret.pdf",
            file_name="secret.pdf",
            file_size=100,
            mime_type="application/pdf",
            file_hash="secret-hash",
            uploader_id=self.owner_id,
            uploader_name_snapshot="Owner User",
        )
        request = self.factory.get(reverse("attachment-download", kwargs={"id": attachment.id}))
        force_authenticate(request, user=self.owner_user)
        response = cast(Response, attachment_views.AttachmentDownloadView.as_view()(request, id=attachment.id))
        response.render()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["file_url"], "https://signed.example/download")
        self.assertEqual(response["Cache-Control"], "no-store")
        mock_presigned.assert_called_once_with("campaign/secret.pdf", filename="secret.pdf")
        audit_log = AuditLog.objects.filter(action_code="campaign.attachment.download").latest("created_at")
        self.assertNotIn("campaign/secret.pdf", str(audit_log.changes_json))
        self.assertNotIn("https://signed.example/download", str(audit_log.changes_json))

    def test_attachment_read_serializer_hides_internal_metadata(self):
        content_type = ContentType.objects.get_for_model(Campaign)
        attachment = Attachment.objects.create(
            owner_type=content_type,
            owner_id=self.campaign.id,
            file_key="campaign/internal.pdf",
            file_name="internal.pdf",
            file_size=100,
            mime_type="application/pdf",
            file_hash="secret-hash",
            uploader_id=self.owner_id,
            uploader_name_snapshot="Owner User",
            deleted_by_id=self.owner_id,
        )
        data = AttachmentReadSerializer(attachment).data
        self.assertNotIn("file_key", data)
        self.assertNotIn("file_hash", data)
        self.assertNotIn("uploader_id", data)
        self.assertNotIn("deleted_by_id", data)
        self.assertNotIn("file_url", data)

    def test_audit_snapshot_uses_safe_entity_allowlists(self):
        participant = Participant.objects.create(
            activity=self.activity,
            user_id=self.other_id,
            user_name="Sensitive Name",
            user_email="sensitive@example.com",
            status=Participant.Status.PENDING,
            description="Sensitive description",
        )
        attachment = Attachment.objects.create(
            owner_type=ContentType.objects.get_for_model(Campaign),
            owner_id=self.campaign.id,
            file_key="campaign/private.pdf",
            file_name="private.pdf",
            file_size=100,
            mime_type="application/pdf",
            file_hash="hash",
            uploader_id=self.owner_id,
            uploader_name_snapshot="Owner User",
        )

        participant_snapshot = build_instance_snapshot(participant)
        attachment_snapshot = build_instance_snapshot(attachment)

        self.assertEqual(set(participant_snapshot), {"id", "activity_id", "status", "joined_at", "left_at"})
        self.assertNotIn("user_email", participant_snapshot)
        self.assertNotIn("description", participant_snapshot)
        self.assertNotIn("file_key", attachment_snapshot)
        self.assertNotIn("file_hash", attachment_snapshot)

    def test_campaign_visibility_filters_drafts_for_non_owner(self):
        draft = Campaign.objects.create(
            creator_gov_id=self.owner_id,
            creator_name="Owner User",
            title="Draft Campaign",
            description="Draft",
            start_at=self.today + timedelta(days=1),
            end_at=self.today + timedelta(days=2),
            region_id=1,
            status=Campaign.Status.DRAFT,
            categories="community",
        )
        request = self.factory.get(reverse("campaign-list"))
        force_authenticate(request, user=self.other_user)
        response = cast(Response, campaign_views.CampaignListView.as_view()(request))
        response.render()

        ids = {item["id"] for item in response.data["results"]}
        self.assertIn(str(self.campaign.id), ids)
        self.assertNotIn(str(draft.id), ids)

    def test_campaign_visibility_allows_owner_draft_and_admin_all(self):
        draft = Campaign.objects.create(
            creator_gov_id=self.owner_id,
            creator_name="Owner User",
            title="Draft Campaign",
            description="Draft",
            start_at=self.today + timedelta(days=1),
            end_at=self.today + timedelta(days=2),
            region_id=1,
            status=Campaign.Status.DRAFT,
            categories="community",
        )
        owner_request = self.factory.get(reverse("campaign-list"))
        force_authenticate(owner_request, user=self.owner_user)
        owner_response = cast(Response, campaign_views.CampaignListView.as_view()(owner_request))
        owner_response.render()
        owner_ids = {item["id"] for item in owner_response.data["results"]}
        self.assertIn(str(draft.id), owner_ids)

        admin_request = self.factory.get(reverse("campaign-list"))
        force_authenticate(admin_request, user=self.admin_user)
        admin_response = cast(Response, campaign_views.CampaignListView.as_view()(admin_request))
        admin_response.render()
        admin_ids = {item["id"] for item in admin_response.data["results"]}
        self.assertIn(str(draft.id), admin_ids)

    def test_activity_list_and_detail_reuse_campaign_visibility(self):
        draft_campaign = Campaign.objects.create(
            creator_gov_id=self.owner_id,
            creator_name="Owner User",
            title="Draft Campaign",
            description="Draft",
            start_at=self.today + timedelta(days=1),
            end_at=self.today + timedelta(days=4),
            region_id=1,
            status=Campaign.Status.DRAFT,
            categories="community",
        )
        draft_activity = Activity.objects.create(
            campaign=draft_campaign,
            title="Draft Activity",
            description="Hidden activity",
            max_participants=10,
            category="environment",
            status=Activity.Status.OPEN,
            start_at=self.today + timedelta(days=2),
            end_at=self.today + timedelta(days=3),
        )

        list_request = self.factory.get(reverse("campaign-activity-list", kwargs={"pk": draft_campaign.id}))
        force_authenticate(list_request, user=self.other_user)
        list_response = cast(
            Response,
            activity_views.CampaignActivityListView.as_view()(list_request, pk=draft_campaign.id),
        )
        list_response.render()
        self.assertEqual(list_response.status_code, 200)
        self.assertEqual(list_response.data["results"], [])

        detail_request = self.factory.get(
            reverse(
                "campaign-activity-detail",
                kwargs={"pk": draft_campaign.id, "activity_pk": draft_activity.id},
            )
        )
        force_authenticate(detail_request, user=self.other_user)
        detail_response = cast(
            Response,
            activity_views.CampaignActivityDetailView.as_view()(detail_request, pk=draft_campaign.id, activity_pk=draft_activity.id),
        )
        detail_response.render()
        self.assertEqual(detail_response.status_code, 404)

    def test_join_requires_valid_campaign_activity_status_and_active_window(self):
        blocked_cases = []
        draft_campaign = Campaign.objects.create(
            creator_gov_id=self.owner_id,
            creator_name="Owner User",
            title="Draft Campaign",
            description="Draft",
            start_at=self.today + timedelta(days=1),
            end_at=self.today + timedelta(days=4),
            region_id=1,
            status=Campaign.Status.DRAFT,
            categories="community",
        )
        blocked_cases.append(
            Activity.objects.create(
                campaign=draft_campaign,
                title="Draft Campaign Activity",
                description="Blocked by campaign status",
                max_participants=10,
                category="environment",
                status=Activity.Status.OPEN,
                start_at=self.today + timedelta(days=2),
                end_at=self.today + timedelta(days=3),
            )
        )
        blocked_cases.append(
            Activity.objects.create(
                campaign=self.campaign,
                title="Planned Activity",
                description="Blocked by activity status",
                max_participants=10,
                category="environment",
                status=Activity.Status.PLANNED,
                start_at=self.today + timedelta(days=2),
                end_at=self.today + timedelta(days=3),
            )
        )
        blocked_cases.append(
            Activity.objects.create(
                campaign=self.campaign,
                title="Ended Activity",
                description="Blocked by end date",
                max_participants=10,
                category="environment",
                status=Activity.Status.OPEN,
                start_at=self.today - timedelta(days=3),
                end_at=self.today - timedelta(days=2),
            )
        )

        for activity in blocked_cases:
            with self.subTest(activity=activity.title):
                request = self.factory.post(
                    reverse("activity-participant-create", kwargs={"pk": activity.campaign_id, "activity_pk": activity.id}),
                    {"description": "Join"},
                    format="json",
                )
                force_authenticate(request, user=self.other_user)
                response = cast(
                    Response,
                    participation_views.ActivityParticipantCreateView.as_view()(request, pk=activity.campaign_id, activity_pk=activity.id),
                )
                response.render()
                self.assertEqual(response.status_code, 400)
                self.assertFalse(Participant.objects.filter(activity=activity, user_id=self.other_id).exists())

    def test_cancelled_participant_rejoin_writes_audit_and_outbox(self):
        participant = Participant.objects.create(
            activity=self.activity,
            user_id=self.other_id,
            status=Participant.Status.CANCELLED,
            description="Previous join",
            left_at=timezone.now(),
        )
        request = self.factory.post(
            reverse("activity-participant-create", kwargs={"pk": self.campaign.id, "activity_pk": self.activity.id}),
            {"description": "Rejoin"},
            format="json",
        )
        force_authenticate(request, user=self.other_user)
        response = cast(
            Response,
            participation_views.ActivityParticipantCreateView.as_view()(request, pk=self.campaign.id, activity_pk=self.activity.id),
        )
        response.render()

        self.assertEqual(response.status_code, 200)
        participant.refresh_from_db()
        self.assertEqual(participant.status, Participant.Status.PENDING)
        self.assertIsNone(participant.left_at)
        audit_log = AuditLog.objects.filter(action_code="campaign.participant.rejoin").latest("created_at")
        self.assertEqual(audit_log.target_id, str(participant.id))
        self.assertTrue(AuditOutbox.objects.filter(audit_log=audit_log).exists())

    def test_campaign_categories_accept_list_input_and_expose_codes(self):
        request = self.factory.post(
            reverse("campaign-create"),
            {
                "title": "Multi Category",
                "description": "Campaign with multiple categories",
                "start_at": self.today + timedelta(days=2),
                "end_at": self.today + timedelta(days=5),
                "region_id": 1,
                "categories": ["community", "environment"],
            },
            format="json",
        )
        force_authenticate(request, user=self.owner_user)
        response = cast(Response, campaign_views.CampaignCreateView.as_view()(request))
        response.render()

        self.assertEqual(response.status_code, 201)
        campaign = Campaign.objects.get(title="Multi Category")
        self.assertEqual(campaign.categories, "community,environment")
        self.assertEqual(response.data["categories"], "community,environment")
        self.assertEqual(response.data["category_codes"], ["community", "environment"])

    def test_audit_log_list_is_paginated(self):
        for index in range(55):
            AuditLog.objects.create(
                actor_id=self.owner_id,
                action_code=f"campaign.test.{index}",
                target_entity="campaign",
                target_id=str(self.campaign.id),
                changes_json={},
            )
        request = self.factory.get(reverse("audit-log-list"), {"page_size": "200"})
        force_authenticate(request, user=self.admin_user)
        response = cast(Response, campaign_views.AuditLogListView.as_view()(request))
        response.render()
        self.assertEqual(response.status_code, 200)
        self.assertIn("results", response.data)
        self.assertLessEqual(len(response.data["results"]), 100)

    def test_jwt_authentication_rejects_invalid_user_id_generically(self):
        auth = MicroserviceJWTAuthentication()
        request = self.factory.get(reverse("campaign-list"), HTTP_AUTHORIZATION="Bearer token")
        with patch.object(auth, "get_validated_token", return_value={"user_id": "not-a-uuid"}):
            with self.assertRaises(AuthenticationFailed) as exc:
                auth.authenticate(request)
        self.assertEqual(str(exc.exception.detail), "Invalid authentication credentials.")
