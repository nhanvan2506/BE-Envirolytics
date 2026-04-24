from datetime import timedelta
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch
from uuid import uuid4

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.response import Response
from rest_framework.test import APIClient, APIRequestFactory, force_authenticate

from api.models import AuditLog, Attachment, Feedback, FeedbackComment, FeedbackLike
from api.monitoring import MonitoringSummaryView
from api.permissions import IsOwnerOrAdmin


@override_settings(
    MINIO_BUCKET_FEEDBACK="feedback-tests",
    MINIO_ENDPOINT_INTERNAL="http://minio:9000",
)
class MonitoringSummaryViewTests(TestCase):
    def setUp(self):
        self.factory = APIRequestFactory()
        self.view = MonitoringSummaryView.as_view()
        self.url = reverse("admin-monitoring-summary")
        self.admin_user = SimpleNamespace(
            id=str(uuid4()),
            role="admin",
            is_authenticated=True,
            is_active=True,
        )
        self.get_s3_client_patcher = patch("api.utils.get_s3_client")
        self.mock_get_s3_client = self.get_s3_client_patcher.start()
        self.addCleanup(self.get_s3_client_patcher.stop)
        self.mock_get_s3_client.return_value.head_bucket.return_value = None

    def _get_response_data(self) -> tuple[int, dict[str, Any]]:
        request = self.factory.get(self.url)
        force_authenticate(request, user=self.admin_user)
        response = cast(Response, self.view(request))
        self.assertIsInstance(response, Response)
        response.render()
        return response.status_code, cast(dict[str, Any], response.data)

    def test_monitoring_summary_returns_wave_one_feedback_contract(self):
        now = timezone.now()
        approved_feedback = Feedback.objects.create(
            author_role="admin",
            subject_type="system",
            text="Approved feedback",
            status="approved",
            location_code=1,
            moderation_reason="Ready for publication",
            moderation_by=uuid4(),
            created_at=now - timedelta(hours=6),
            moderated_at=now - timedelta(hours=2),
        )
        pending_feedback = Feedback.objects.create(
            author_role="civilian",
            subject_type="hazard",
            text="Pending hazard feedback",
            status="pending",
            location_code=2,
            created_at=now - timedelta(hours=3),
        )
        rejected_feedback = Feedback.objects.create(
            author_role="local_government",
            subject_type="forecast",
            text="Rejected forecast feedback",
            status="rejected",
            location_code=3,
            moderation_reason="Insufficient detail",
            moderation_by=uuid4(),
            created_at=now - timedelta(days=2),
            moderated_at=now - timedelta(days=1),
        )
        canceled_feedback = Feedback.objects.create(
            author_role="civilian",
            subject_type="system",
            text="Canceled feedback",
            status="canceled",
            location_code=4,
            moderation_reason="Withdrawn",
            moderation_by=uuid4(),
            created_at=now - timedelta(hours=3),
            moderated_at=now - timedelta(hours=1),
        )

        FeedbackComment.objects.create(
            feedback=approved_feedback,
            author_id=uuid4(),
            text="Approved comment",
        )
        FeedbackComment.objects.create(
            feedback=pending_feedback,
            author_id=uuid4(),
            text="Pending comment",
        )

        FeedbackLike.objects.create(feedback=approved_feedback, user_id=uuid4())

        Attachment.objects.create(
            feedback=pending_feedback,
            file_key="feedback/pending/photo-1.jpg",
            file_name="photo-1.jpg",
            file_size=128,
            mime_type="image/jpeg",
            file_hash="hash-1",
            uploader_id=uuid4(),
            uploader_name_snapshot="Pending User",
        )
        Attachment.objects.create(
            feedback=approved_feedback,
            file_key="feedback/approved/document.pdf",
            file_name="document.pdf",
            file_size=256,
            mime_type="application/pdf",
            file_hash="hash-2",
            uploader_id=uuid4(),
            uploader_name_snapshot="Admin User",
            is_deleted=True,
            deleted_at=now - timedelta(minutes=30),
            deleted_by_id=uuid4(),
        )

        AuditLog.objects.create(
            actor_id=uuid4(),
            action_code="feedback.moderated",
            target_entity="feedback",
            target_id=str(approved_feedback.id),
            changes_json={"status": "approved"},
            ip_address="127.0.0.1",
        )

        status_code, data = self._get_response_data()

        self.assertEqual(status_code, 200)
        self.assertEqual(data["contract_version"], "feedback-admin-monitoring.v1")
        self.assertEqual(data["service_name"], "feedback-service")
        self.assertEqual(data["service_identity"]["service_name"], "feedback-service")
        self.assertEqual(data["service_identity"]["service_domain"], "feedback")
        self.assertEqual(data["status"], "healthy")
        self.assertEqual(data["health"]["status"], "healthy")
        self.assertEqual(data["health"]["dependencies"]["database"]["status"], "healthy")
        self.assertEqual(data["health"]["dependencies"]["object_storage"]["status"], "healthy")
        self.assertTrue(data["health"]["dependencies"]["object_storage"]["configured"])
        self.assertEqual(
            data["health"]["dependencies"]["object_storage"]["bucket_name"],
            "feedback-tests",
        )
        self.assertEqual(
            data["health"]["dependencies"]["object_storage"]["telemetry_source"],
            "head_bucket_probe",
        )
        self.assertIsInstance(
            data["health"]["dependencies"]["object_storage"]["latency_ms"],
            float,
        )

        self.assertEqual(
            data["usage_counters"],
            {
                "feedback_items": 4,
                "active_feedback": 4,
                "soft_deleted_feedback": 0,
                "comments": 2,
                "likes": 1,
                "attachments": 2,
                "active_attachments": 1,
                "soft_deleted_attachments": 1,
                "audit_logs": 1,
                "moderated_feedback": 3,
            },
        )
        self.assertEqual(
            data["domain_counts"]["feedback_by_status"],
            {"approved": 1, "canceled": 1, "pending": 1, "rejected": 1},
        )
        self.assertEqual(
            data["domain_counts"]["feedback_by_subject_type"],
            {"forecast": 1, "hazard": 1, "system": 2},
        )
        self.assertEqual(
            data["domain_counts"]["feedback_by_author_role"],
            {"admin": 1, "civilian": 2, "local_government": 1},
        )
        self.assertEqual(
            data["domain_counts"]["attachments_by_deletion_state"],
            {"active": 1, "soft_deleted": 1},
        )
        self.assertEqual(
            data["domain_counts"]["moderation_state"],
            {
                "pending": 1,
                "approved": 1,
                "rejected": 1,
                "canceled": 1,
                "hidden": 0,
                "soft_deleted": 0,
                "moderated": 3,
                "escalated": None,
            },
        )

        self.assertEqual(data["moderation"]["status"], "healthy")
        self.assertEqual(
            data["moderation"]["visibility"],
            {
                "pending": 1,
                "approved": 1,
                "rejected": 1,
                "canceled": 1,
                "hidden": 0,
                "soft_deleted": 0,
                "moderated": 3,
                "escalated": None,
            },
        )
        self.assertEqual(
            data["moderation"]["backlog"]["pending_feedback"],
            1,
        )
        self.assertEqual(
            data["moderation"]["backlog"]["pending_with_attachments"],
            1,
        )
        self.assertEqual(data["moderation"]["backlog"]["stale_pending_over_24h"], 0)
        self.assertEqual(data["moderation"]["backlog"]["stale_pending_over_72h"], 0)
        self.assertTrue(
            data["moderation"]["backlog"]["oldest_pending_created_at"].endswith("Z")
        )
        self.assertGreaterEqual(
            data["moderation"]["backlog"]["oldest_pending_age_seconds"],
            0,
        )
        self.assertEqual(data["moderation"]["sla"]["status"], "healthy")
        self.assertEqual(
            data["moderation"]["sla"]["targets"],
            {
                "time_to_first_moderation_seconds": 24 * 60 * 60,
                "time_to_resolution_seconds": 72 * 60 * 60,
            },
        )
        self.assertEqual(
            data["moderation"]["sla"]["indicators"],
            {
                "resolved_feedback": 3,
                "resolved_within_24h": 3,
                "average_resolution_seconds": 36000.0,
                "pending_over_24h": 0,
                "pending_over_72h": 0,
            },
        )
        self.assertTrue(data["moderation"]["sla"]["telemetry"]["configured"])
        self.assertEqual(
            data["moderation"]["sla"]["telemetry"]["source"],
            "database_aggregations",
        )
        self.assertEqual(
            data["moderation"]["telemetry"]["unavailable_metrics"][0]["code"],
            "moderation_escalation_state_unavailable",
        )

        self.assertEqual(data["data_freshness"]["status"], "healthy")
        self.assertEqual(data["data_freshness"]["last_sync_at"], data["last_updated_at"])
        self.assertGreaterEqual(data["data_freshness"]["age_seconds"], 0)
        self.assertFalse(data["data_freshness"]["is_stale"])
        self.assertEqual(data["data_freshness"]["stale_threshold_seconds"], 24 * 60 * 60)
        self.assertEqual(
            data["data_freshness"]["source"],
            "feedback_domain_tables_and_audit_logs",
        )

        self.assertEqual(data["ingestion_summary"]["status"], "healthy")
        self.assertEqual(data["ingestion_summary"]["total_records_ingested"], 4)
        self.assertEqual(data["ingestion_summary"]["recent_ingestion_count"], 3)
        self.assertEqual(data["ingestion_summary"]["recent_received_count"], 3)
        self.assertIsNone(data["ingestion_summary"]["recent_failed_record_count"])
        self.assertIsNone(data["ingestion_summary"]["recent_job_count"])
        self.assertEqual(data["ingestion_summary"]["activity_window_hours"], 24)
        self.assertTrue(data["ingestion_summary"]["window_started_at"].endswith("Z"))
        self.assertTrue(data["ingestion_summary"]["window_ended_at"].endswith("Z"))
        self.assertIsNone(data["ingestion_summary"]["latest_job_at"])
        self.assertEqual(data["ingestion_summary"]["source"], "feedback_domain_tables")

        self.assertEqual(data["data_quality"]["status"], "healthy")
        self.assertEqual(
            data["data_quality"]["indicators"],
            {
                "moderated_without_actor": 0,
                "closed_without_moderated_at": 0,
                "pending_with_moderated_at": 0,
                "attachments_missing_hash": 0,
                "soft_deleted_feedback_without_deleted_at": 0,
                "soft_deleted_feedback_without_deleted_by": 0,
                "soft_deleted_attachments_without_deleted_at": 0,
                "soft_deleted_attachments_without_deleted_by": 0,
            },
        )
        self.assertEqual(data["data_quality"]["telemetry"]["source"], "database_aggregations")
        self.assertEqual(
            data["data_quality"]["telemetry"]["unavailable_metrics"][0]["code"],
            "cross_service_subject_validation_unavailable",
        )

        self.assertEqual(data["quality_summary"]["status"], "healthy")
        self.assertEqual(data["quality_summary"]["flagged_count"], 0)
        self.assertEqual(data["quality_summary"]["total_flagged_records"], 0)
        self.assertEqual(
            data["quality_summary"]["flagged_records_by_type"],
            {
                "moderated_without_actor": 0,
                "closed_without_moderated_at": 0,
                "pending_with_moderated_at": 0,
                "attachments_missing_hash": 0,
                "soft_deleted_feedback_without_deleted_at": 0,
                "soft_deleted_feedback_without_deleted_by": 0,
                "soft_deleted_attachments_without_deleted_at": 0,
                "soft_deleted_attachments_without_deleted_by": 0,
            },
        )
        self.assertEqual(data["quality_summary"]["source"], "database_aggregations")

        self.assertEqual(data["error_indicators"]["status"], "unknown")
        self.assertIsNone(data["error_indicators"]["recent_application_errors"])
        self.assertIsNone(data["error_indicators"]["recent_dependency_errors"])
        self.assertFalse(data["error_indicators"]["telemetry"]["configured"])
        self.assertEqual(data["error_indicators"]["telemetry"]["source"], "placeholder")

        self.assertEqual(data["issues"]["errors"], [])
        self.assertEqual(data["issues"]["warnings"], [])
        self.assertIsNotNone(data["last_updated_at"])
        self.assertTrue(data["last_updated_at"].endswith("Z"))
        self.assertTrue(data["generated_at"].endswith("Z"))
        self.assertGreaterEqual(data["uptime"]["uptime_seconds"], 0)
        self.assertEqual(data["uptime"]["source"], "process_start_time_approximation")

    def test_monitoring_summary_keeps_stale_pending_signal_without_degrading_moderation(self):
        now = timezone.now()
        Feedback.objects.create(
            author_role="civilian",
            subject_type="hazard",
            text="Stale pending feedback",
            status="pending",
            location_code=10,
            created_at=now - timedelta(days=4),
        )
        Feedback.objects.create(
            author_role="admin",
            subject_type="system",
            text="Approved without moderation timestamp",
            status="approved",
            location_code=11,
            moderation_by=uuid4(),
            created_at=now - timedelta(days=2),
        )

        status_code, data = self._get_response_data()

        self.assertEqual(status_code, 200)
        self.assertEqual(data["status"], "degraded")
        self.assertEqual(data["health"]["status"], "degraded")
        self.assertEqual(data["moderation"]["status"], "healthy")
        self.assertEqual(data["moderation"]["backlog"]["stale_pending_over_24h"], 1)
        self.assertEqual(data["moderation"]["backlog"]["stale_pending_over_72h"], 1)
        self.assertEqual(data["moderation"]["sla"]["status"], "breached")
        self.assertEqual(data["moderation"]["sla"]["indicators"]["pending_over_72h"], 1)
        self.assertEqual(data["data_quality"]["status"], "degraded")
        self.assertEqual(data["data_quality"]["indicators"]["closed_without_moderated_at"], 1)
        self.assertEqual(data["quality_summary"]["status"], "degraded")
        self.assertEqual(data["quality_summary"]["flagged_count"], 1)
        self.assertEqual(
            data["quality_summary"]["flagged_records_by_type"]["closed_without_moderated_at"],
            1,
        )
        self.assertEqual(data["issues"]["errors"], [])

    def test_monitoring_summary_stays_healthy_when_only_pending_backlog_is_old(self):
        now = timezone.now()
        Feedback.objects.create(
            author_role="civilian",
            subject_type="hazard",
            text="Old pending feedback",
            status="pending",
            location_code=99,
            created_at=now - timedelta(days=4),
        )

        status_code, data = self._get_response_data()

        self.assertEqual(status_code, 200)
        self.assertEqual(data["status"], "healthy")
        self.assertEqual(data["health"]["status"], "healthy")
        self.assertEqual(data["moderation"]["status"], "healthy")
        self.assertEqual(data["moderation"]["backlog"]["pending_feedback"], 1)
        self.assertEqual(data["moderation"]["backlog"]["stale_pending_over_72h"], 1)
        self.assertEqual(data["moderation"]["sla"]["status"], "breached")
        self.assertEqual(data["moderation"]["sla"]["indicators"]["pending_over_72h"], 1)
        self.assertEqual(data["data_quality"]["status"], "healthy")

    @patch(
        "api.monitoring._get_database_dependency",
        return_value={"status": "unhealthy", "latency_ms": None, "error": "db down"},
    )
    def test_monitoring_summary_returns_unhealthy_placeholders_when_database_check_fails(
        self, _mock_database_dependency
    ):
        status_code, data = self._get_response_data()

        self.assertEqual(status_code, 200)
        self.assertEqual(data["status"], "unhealthy")
        self.assertEqual(data["health"]["status"], "unhealthy")
        self.assertEqual(data["health"]["dependencies"]["database"]["error"], "db down")
        self.assertEqual(data["usage_counters"]["feedback_items"], None)
        self.assertEqual(data["domain_counts"]["feedback_by_status"], {})
        self.assertEqual(data["moderation"]["status"], "unknown")
        self.assertEqual(data["data_freshness"]["status"], "unknown")
        self.assertEqual(data["data_freshness"]["last_sync_at"], None)
        self.assertEqual(data["ingestion_summary"]["status"], "unknown")
        self.assertEqual(data["ingestion_summary"]["total_records_ingested"], None)
        self.assertEqual(data["quality_summary"]["status"], "unknown")
        self.assertEqual(data["quality_summary"]["flagged_count"], None)
        self.assertEqual(data["data_quality"]["status"], "unknown")
        self.assertEqual(data["error_indicators"]["status"], "unknown")
        self.assertEqual(data["last_updated_at"], None)
        self.assertEqual(data["issues"]["errors"][0]["code"], "database_unavailable")

    @patch("api.monitoring._build_monitoring_sections", side_effect=RuntimeError("boom"))
    def test_monitoring_summary_returns_degraded_placeholders_when_aggregation_fails(
        self, _mock_build_sections
    ):
        status_code, data = self._get_response_data()

        self.assertEqual(status_code, 200)
        self.assertEqual(data["status"], "degraded")
        self.assertEqual(data["health"]["status"], "degraded")
        self.assertEqual(data["usage_counters"]["feedback_items"], None)
        self.assertEqual(data["domain_counts"]["feedback_by_status"], {})
        self.assertEqual(data["moderation"]["status"], "unknown")
        self.assertEqual(data["data_freshness"]["status"], "unknown")
        self.assertEqual(data["ingestion_summary"]["status"], "unknown")
        self.assertEqual(data["ingestion_summary"]["total_records_ingested"], None)
        self.assertEqual(data["quality_summary"]["status"], "unknown")
        self.assertEqual(data["quality_summary"]["flagged_count"], None)
        self.assertEqual(data["data_quality"]["status"], "unknown")
        self.assertEqual(data["issues"]["errors"][0]["code"], "summary_aggregation_failed")
        self.assertEqual(data["issues"]["errors"][0]["message"], "boom")


class IsOwnerOrAdminPermissionTests(TestCase):
    def setUp(self):
        self.factory = APIRequestFactory()
        self.view = SimpleNamespace()
        self.permission = IsOwnerOrAdmin()

        self.owner_id = uuid4()
        self.owner_user = SimpleNamespace(
            id=self.owner_id,
            role="Civilian",
            is_authenticated=True,
            is_active=True,
        )
        self.other_user = SimpleNamespace(
            id=uuid4(),
            role="Civilian",
            is_authenticated=True,
            is_active=True,
        )
        self.admin_user = SimpleNamespace(
            id=uuid4(),
            role="admin",
            is_authenticated=True,
            is_active=True,
        )

        self.feedback = Feedback.objects.create(
            author_id=self.owner_id,
            author_role="civilian",
            subject_type="system",
            text="Owned feedback",
            status="pending",
            location_code=10,
        )
        self.comment = FeedbackComment.objects.create(
            feedback=self.feedback,
            author_id=self.owner_id,
            text="Owned comment",
        )
        self.attachment = Attachment.objects.create(
            feedback=self.feedback,
            file_key="owned/attachment.txt",
            file_name="attachment.txt",
            file_size=64,
            mime_type="text/plain",
            file_hash="owned-hash",
            uploader_id=self.owner_id,
            uploader_name_snapshot="Owner User",
        )

    def _build_request(self, user):
        request = self.factory.patch("/api/feedback/resource/")
        request.user = user
        return request

    def test_owner_matches_feedback_author_id(self):
        request = self._build_request(self.owner_user)

        self.assertTrue(
            self.permission.has_object_permission(request, self.view, self.feedback)
        )

    def test_owner_matches_comment_author_id(self):
        request = self._build_request(self.owner_user)

        self.assertTrue(
            self.permission.has_object_permission(request, self.view, self.comment)
        )

    def test_owner_matches_attachment_uploader_id(self):
        request = self._build_request(self.owner_user)

        self.assertTrue(
            self.permission.has_object_permission(request, self.view, self.attachment)
        )

    def test_non_owner_is_denied_for_attachment(self):
        request = self._build_request(self.other_user)

        self.assertFalse(
            self.permission.has_object_permission(request, self.view, self.attachment)
        )

    def test_admin_is_allowed_for_attachment(self):
        request = self._build_request(self.admin_user)

        self.assertTrue(
            self.permission.has_object_permission(request, self.view, self.attachment)
        )


class FeedbackAttachmentEndpointTests(TestCase):
    def setUp(self):
        self.api_client = APIClient()

        self.owner_id = uuid4()
        self.owner_user = SimpleNamespace(
            id=self.owner_id,
            role="Civilian",
            first_name="Owner",
            last_name="User",
            username="owner",
            email="owner@example.com",
            is_authenticated=True,
            is_active=True,
        )
        self.other_user = SimpleNamespace(
            id=uuid4(),
            role="Civilian",
            first_name="Other",
            last_name="User",
            username="other",
            email="other@example.com",
            is_authenticated=True,
            is_active=True,
        )

        self.pending_feedback = Feedback.objects.create(
            author_id=self.owner_id,
            author_role="civilian",
            subject_type="hazard",
            text="Pending feedback",
            status="pending",
            location_code=20,
        )
        self.pending_attachment = Attachment.objects.create(
            feedback=self.pending_feedback,
            file_key="feedback/pending/photo-1.jpg",
            file_name="photo-1.jpg",
            file_size=128,
            mime_type="image/jpeg",
            file_hash="pending-hash",
            uploader_id=self.owner_id,
            uploader_name_snapshot="Owner User",
        )
        Attachment.objects.create(
            feedback=self.pending_feedback,
            file_key="feedback/pending/deleted-photo.jpg",
            file_name="deleted-photo.jpg",
            file_size=256,
            mime_type="image/jpeg",
            file_hash="deleted-hash",
            uploader_id=self.owner_id,
            uploader_name_snapshot="Owner User",
            is_deleted=True,
            deleted_at=timezone.now(),
            deleted_by_id=self.owner_id,
        )

    def test_owner_can_list_pending_feedback_attachments(self):
        self.api_client.force_authenticate(user=self.owner_user)
        response = cast(
            Response,
            self.api_client.get(
                reverse("attachment-upload", kwargs={"feedback_id": self.pending_feedback.id})
            ),
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["count"], 1)
        self.assertEqual(len(response.data["results"]), 1)

        attachment_data = response.data["results"][0]
        self.assertEqual(attachment_data["id"], str(self.pending_attachment.id))
        self.assertEqual(attachment_data["owner_type"], "feedback")
        self.assertEqual(attachment_data["owner_id"], str(self.pending_feedback.id))
        self.assertEqual(attachment_data["uploaded_by"], str(self.owner_id))
        self.assertEqual(attachment_data["uploaded_by_name"], "Owner User")
        self.assertEqual(attachment_data["file"], attachment_data["file_url"])
        self.assertTrue(attachment_data["file"].endswith(self.pending_attachment.file_key))

    def test_non_owner_cannot_list_pending_feedback_attachments(self):
        self.api_client.force_authenticate(user=self.other_user)
        response = self.api_client.get(
            reverse("attachment-upload", kwargs={"feedback_id": self.pending_feedback.id})
        )

        self.assertEqual(response.status_code, 403)

    def test_owner_can_get_single_attachment(self):
        self.api_client.force_authenticate(user=self.owner_user)
        response = cast(
            Response,
            self.api_client.get(
                reverse("attachment-delete", kwargs={"id": self.pending_attachment.id})
            ),
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["id"], str(self.pending_attachment.id))
        self.assertEqual(response.data["owner_type"], "feedback")
        self.assertEqual(response.data["owner_id"], str(self.pending_feedback.id))
        self.assertEqual(response.data["uploaded_by"], str(self.owner_id))
        self.assertEqual(response.data["file"], response.data["file_url"])

    @patch("api.views.delete_file_from_s3")
    def test_owner_can_delete_own_attachment(self, mock_delete_file_from_s3):
        self.api_client.force_authenticate(user=self.owner_user)
        response = self.api_client.delete(
            reverse("attachment-delete", kwargs={"id": self.pending_attachment.id})
        )

        self.assertEqual(response.status_code, 204)
        self.assertFalse(
            Attachment.objects.filter(id=self.pending_attachment.id).exists()
        )
        mock_delete_file_from_s3.assert_called_once_with(self.pending_attachment.file_key)
