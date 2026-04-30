from datetime import timedelta
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch
from uuid import uuid4

from django.contrib.contenttypes.models import ContentType
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.response import Response
from rest_framework.test import APIRequestFactory, force_authenticate

from api.models import Activity, Attachment, AuditLog, Campaign, MasterDataItem, Participant
from api.monitoring import MonitoringSummaryView
from api.views import campaign_views, master_data_views, participation_views


@override_settings(
    MINIO_BUCKET_CAMPAIGN="campaign-tests",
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

    def test_monitoring_summary_returns_wave_one_contract_with_campaign_metrics(self):
        today = timezone.localdate()
        campaign_owner_type = ContentType.objects.get_for_model(Campaign)
        activity_owner_type = ContentType.objects.get_for_model(Activity)

        active_campaign = Campaign.objects.create(
            creator_gov_id=uuid4(),
            creator_name="Admin Owner",
            title="River Cleanup",
            description="Cleanup campaign",
            start_at=today - timedelta(days=1),
            end_at=today + timedelta(days=2),
            region_id=1,
            status="published",
            categories="environment",
        )
        upcoming_campaign = Campaign.objects.create(
            creator_gov_id=uuid4(),
            creator_name="Admin Owner",
            title="School Supplies",
            description="Donation campaign",
            start_at=today + timedelta(days=5),
            end_at=today + timedelta(days=6),
            region_id=2,
            status="draft",
            categories="community",
        )

        open_activity = Activity.objects.create(
            campaign=active_campaign,
            title="Morning Cleanup",
            description="Primary field activity",
            max_participants=5,
            category="environment",
            status="open",
            start_at=today,
            end_at=today + timedelta(days=1),
        )
        planned_activity = Activity.objects.create(
            campaign=upcoming_campaign,
            title="Sorting Donations",
            description="Preparation activity",
            max_participants=10,
            category="education",
            status="planned",
            start_at=today + timedelta(days=5),
            end_at=today + timedelta(days=6),
        )

        Participant.objects.create(
            activity=open_activity,
            user_id=uuid4(),
            user_name="Approved User",
            user_email="approved@example.com",
            status="approved",
            description="Approved participant",
        )
        left_participant = Participant.objects.create(
            activity=planned_activity,
            user_id=uuid4(),
            user_name="Former User",
            user_email="former@example.com",
            status="pending",
            description="Former participant",
        )
        left_participant.left_at = timezone.now()
        left_participant.save(update_fields=["left_at"])

        Attachment.objects.create(
            owner_type=campaign_owner_type,
            owner_id=active_campaign.id,
            file_key="campaign/cleanup-plan.pdf",
            file_name="cleanup-plan.pdf",
            file_size=128,
            mime_type="application/pdf",
            file_hash="hash-1",
            uploader_id=uuid4(),
            uploader_name_snapshot="Admin Owner",
        )
        Attachment.objects.create(
            owner_type=activity_owner_type,
            owner_id=open_activity.id,
            file_key="activity/photo.jpg",
            file_name="photo.jpg",
            file_size=256,
            mime_type="image/jpeg",
            file_hash="",
            uploader_id=uuid4(),
            uploader_name_snapshot="Admin Owner",
            is_deleted=True,
            deleted_at=timezone.now(),
            deleted_by_id=uuid4(),
        )

        AuditLog.objects.create(
            actor_id=uuid4(),
            action_code="campaign.updated",
            target_entity="campaign",
            target_id=str(active_campaign.id),
            changes_json={"status": "published"},
            ip_address="127.0.0.1",
        )

        status_code, data = self._get_response_data()

        self.assertEqual(status_code, 200)
        self.assertEqual(data["service_name"], "campaign-service")
        self.assertEqual(data["service_identity"]["service_name"], "campaign-service")
        self.assertEqual(data["service_identity"]["service_domain"], "campaign")
        self.assertEqual(data["status"], "healthy")
        self.assertEqual(data["health"]["status"], "healthy")
        self.assertEqual(data["health"]["dependencies"]["database"]["status"], "healthy")
        self.assertEqual(data["health"]["dependencies"]["object_storage"]["status"], "healthy")
        self.assertTrue(data["health"]["dependencies"]["object_storage"]["configured"])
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
                "campaigns": 2,
                "activities": 2,
                "participants": 2,
                "attachments": 2,
                "audit_logs": 1,
                "active_campaigns": 1,
                "open_activities": 1,
                "approved_participants": 1,
                "soft_deleted_attachments": 1,
            },
        )
        self.assertEqual(
            data["domain_counts"]["campaigns_by_status"],
            {"draft": 1, "published": 1},
        )
        self.assertEqual(
            data["domain_counts"]["campaigns_by_category"],
            {"community": 1, "environment": 1},
        )
        self.assertEqual(
            data["domain_counts"]["activities_by_status"],
            {"open": 1, "planned": 1},
        )
        self.assertEqual(
            data["domain_counts"]["participants_by_status"],
            {"approved": 1, "pending": 1},
        )
        self.assertEqual(
            data["domain_counts"]["campaign_schedule_state"],
            {"upcoming": 1, "active": 1, "ended": 0},
        )
        self.assertEqual(
            data["domain_counts"]["activity_schedule_state"],
            {"upcoming": 1, "active": 1, "ended": 0},
        )
        self.assertEqual(
            data["domain_counts"]["participant_membership_state"],
            {"active": 1, "left": 1},
        )
        self.assertEqual(
            data["domain_counts"]["attachments_by_owner_type"],
            {"activity": 1, "campaign": 1},
        )

        self.assertEqual(data["pipelines"]["status"], "active")
        self.assertEqual(
            data["pipelines"]["jobs"],
            {
                "queued": 1,
                "running": 2,
                "failed": 0,
                "succeeded": 1,
            },
        )
        self.assertTrue(data["pipelines"]["telemetry"]["configured"])
        self.assertEqual(
            data["pipelines"]["telemetry"]["source"],
            "audit_logs_and_domain_tables",
        )
        self.assertEqual(data["pipelines"]["telemetry"]["activity_window_hours"], 24)
        self.assertEqual(
            data["pipelines"]["operational_activity"]["recent_events"],
            1,
        )
        self.assertEqual(
            data["pipelines"]["operational_activity"]["recent_events_by_action"],
            {"campaign.updated": 1},
        )
        self.assertEqual(
            data["pipelines"]["operational_activity"]["active_campaigns"],
            1,
        )
        self.assertEqual(
            data["pipelines"]["operational_activity"]["active_activities"],
            1,
        )
        self.assertEqual(
            data["pipelines"]["operational_activity"]["pending_participant_approvals"],
            1,
        )
        self.assertTrue(data["pipelines"]["last_job_at"].endswith("Z"))

        self.assertEqual(data["data_freshness"]["status"], "healthy")
        self.assertTrue(data["data_freshness"]["last_sync_at"].endswith("Z"))
        self.assertEqual(
            data["data_freshness"]["source"],
            "campaign_domain_tables_and_audit_logs",
        )
        self.assertEqual(data["data_freshness"]["stale_threshold_seconds"], 24 * 60 * 60)
        self.assertIsInstance(data["data_freshness"]["age_seconds"], int)
        self.assertGreaterEqual(data["data_freshness"]["age_seconds"], 0)

        self.assertEqual(data["ingestion_summary"]["status"], "healthy")
        self.assertEqual(data["ingestion_summary"]["total_records_ingested"], 8)
        self.assertEqual(data["ingestion_summary"]["queued_jobs"], 1)
        self.assertEqual(data["ingestion_summary"]["running_jobs"], 2)
        self.assertEqual(data["ingestion_summary"]["recent_failed_record_count"], 0)
        self.assertEqual(data["ingestion_summary"]["recent_ingestion_count"], 1)
        self.assertEqual(data["ingestion_summary"]["recent_job_count"], 1)
        self.assertEqual(data["ingestion_summary"]["activity_window_hours"], 24)
        self.assertTrue(data["ingestion_summary"]["window_started_at"].endswith("Z"))
        self.assertTrue(data["ingestion_summary"]["window_ended_at"].endswith("Z"))
        self.assertTrue(data["ingestion_summary"]["latest_job_at"].endswith("Z"))
        self.assertEqual(
            data["ingestion_summary"]["source"],
            "audit_logs_and_domain_tables",
        )

        self.assertEqual(data["data_quality"]["status"], "healthy")
        self.assertEqual(
            data["data_quality"]["indicators"]["invalid_campaign_date_ranges"],
            0,
        )
        self.assertEqual(
            data["data_quality"]["indicators"]["invalid_activity_date_ranges"],
            0,
        )
        self.assertEqual(data["data_quality"]["indicators"]["over_capacity_activities"], 0)
        self.assertEqual(
            data["data_quality"]["indicators"]["orphan_attachments"],
            {
                "campaign_owner_missing": 0,
                "activity_owner_missing": 0,
                "unknown_owner_type": 0,
                "total": 0,
            },
        )
        self.assertEqual(data["data_quality"]["indicators"]["attachments_missing_hash"], 1)
        self.assertEqual(data["data_quality"]["telemetry"]["source"], "database_aggregations")
        self.assertEqual(
            data["data_quality"]["telemetry"]["unavailable_metrics"][0]["code"],
            "storage_integrity_telemetry_unavailable",
        )

        self.assertEqual(data["quality_summary"]["status"], "healthy")
        self.assertEqual(data["quality_summary"]["flagged_count"], 1)
        self.assertEqual(data["quality_summary"]["total_flagged_records"], 1)
        self.assertEqual(
            data["quality_summary"]["flagged_records_by_type"],
            {
                "invalid_campaign_date_ranges": 0,
                "invalid_activity_date_ranges": 0,
                "over_capacity_activities": 0,
                "orphan_attachments": 0,
                "attachments_missing_hash": 1,
            },
        )
        self.assertEqual(data["quality_summary"]["source"], "database_aggregations")

        self.assertEqual(data["issues"]["errors"], [])
        self.assertEqual(data["issues"]["warnings"], [])
        self.assertIsNotNone(data["last_updated_at"])
        self.assertTrue(data["last_updated_at"].endswith("Z"))
        self.assertTrue(data["generated_at"].endswith("Z"))
        self.assertGreaterEqual(data["uptime"]["uptime_seconds"], 0)
        self.assertEqual(data["uptime"]["source"], "process_start_time_approximation")

    def test_monitoring_summary_degrades_when_data_quality_has_blocking_indicators(self):
        today = timezone.localdate()

        invalid_campaign = Campaign.objects.create(
            creator_gov_id=uuid4(),
            creator_name="Admin Owner",
            title="Invalid Campaign",
            description="Invalid date range campaign",
            start_at=today + timedelta(days=3),
            end_at=today + timedelta(days=1),
            region_id=10,
            status="published",
            categories="charity",
        )
        overloaded_activity = Activity.objects.create(
            campaign=invalid_campaign,
            title="Limited Capacity",
            description="More approvals than capacity",
            max_participants=1,
            category="charity",
            status="open",
            start_at=today,
            end_at=today + timedelta(days=1),
        )
        Participant.objects.create(
            activity=overloaded_activity,
            user_id=uuid4(),
            status="approved",
            description="Approved participant one",
        )
        Participant.objects.create(
            activity=overloaded_activity,
            user_id=uuid4(),
            status="approved",
            description="Approved participant two",
        )

        status_code, data = self._get_response_data()

        self.assertEqual(status_code, 200)
        self.assertEqual(data["status"], "degraded")
        self.assertEqual(data["health"]["status"], "degraded")
        self.assertEqual(data["data_quality"]["status"], "degraded")
        self.assertEqual(
            data["data_quality"]["indicators"]["invalid_campaign_date_ranges"],
            1,
        )
        self.assertEqual(data["data_quality"]["indicators"]["over_capacity_activities"], 1)
        self.assertEqual(data["quality_summary"]["status"], "degraded")
        self.assertEqual(data["quality_summary"]["flagged_count"], 2)
        self.assertEqual(data["quality_summary"]["total_flagged_records"], 2)
        self.assertEqual(
            data["quality_summary"]["flagged_records_by_type"],
            {
                "invalid_campaign_date_ranges": 1,
                "invalid_activity_date_ranges": 0,
                "over_capacity_activities": 1,
                "orphan_attachments": 0,
                "attachments_missing_hash": 0,
            },
        )
        self.assertEqual(data["issues"]["errors"], [])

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
        self.assertEqual(data["usage_counters"]["campaigns"], None)
        self.assertEqual(data["usage_counters"]["activities"], None)
        self.assertEqual(data["domain_counts"]["campaign_schedule_state"]["active"], None)
        self.assertEqual(data["pipelines"]["status"], "unknown")
        self.assertEqual(data["data_freshness"]["status"], "unknown")
        self.assertEqual(data["data_freshness"]["last_sync_at"], None)
        self.assertEqual(data["ingestion_summary"]["status"], "unknown")
        self.assertEqual(data["ingestion_summary"]["total_records_ingested"], None)
        self.assertEqual(data["data_quality"]["status"], "unknown")
        self.assertEqual(data["quality_summary"]["status"], "unknown")
        self.assertEqual(data["quality_summary"]["flagged_count"], None)
        self.assertEqual(data["quality_summary"]["total_flagged_records"], None)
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
        self.assertEqual(data["usage_counters"]["campaigns"], None)
        self.assertEqual(data["domain_counts"]["campaigns_by_status"], {})
        self.assertEqual(data["data_freshness"]["status"], "unknown")
        self.assertEqual(data["ingestion_summary"]["status"], "unknown")
        self.assertEqual(data["data_quality"]["status"], "unknown")
        self.assertEqual(data["quality_summary"]["status"], "unknown")
        self.assertEqual(data["quality_summary"]["flagged_count"], None)
        self.assertEqual(data["issues"]["errors"][0]["code"], "summary_aggregation_failed")
        self.assertEqual(data["issues"]["errors"][0]["message"], "boom")


class MyParticipationSummaryViewTests(TestCase):
    def setUp(self):
        self.factory = APIRequestFactory()
        self.view = participation_views.MyParticipationSummaryView.as_view()
        self.url = reverse("my-participation-summary")
        self.user = SimpleNamespace(
            id=uuid4(),
            role="civilian",
            is_authenticated=True,
            is_active=True,
        )

    def test_returns_only_approved_participation_count_for_authenticated_user(self):
        today = timezone.localdate()
        campaign = Campaign.objects.create(
            creator_gov_id=uuid4(),
            creator_name="Campaign Owner",
            title="Community Cleanup",
            description="Cleanup event",
            start_at=today,
            end_at=today + timedelta(days=1),
            region_id=1,
            status="published",
            categories="community",
        )
        first_activity = Activity.objects.create(
            campaign=campaign,
            title="Morning Shift",
            description="First activity",
            max_participants=10,
            category="environment",
            status="open",
            start_at=today,
            end_at=today + timedelta(days=1),
        )
        second_activity = Activity.objects.create(
            campaign=campaign,
            title="Afternoon Shift",
            description="Second activity",
            max_participants=10,
            category="environment",
            status="open",
            start_at=today,
            end_at=today + timedelta(days=1),
        )

        Participant.objects.create(
            activity=first_activity,
            user_id=self.user.id,
            status="approved",
            description="Approved participation one",
        )
        Participant.objects.create(
            activity=second_activity,
            user_id=self.user.id,
            status="approved",
            description="Approved participation two",
        )
        Participant.objects.create(
            activity=second_activity,
            user_id=uuid4(),
            status="approved",
            description="Another user's participation",
        )

        pending_campaign = Campaign.objects.create(
            creator_gov_id=uuid4(),
            creator_name="Campaign Owner",
            title="Pending Campaign",
            description="Pending event",
            start_at=today,
            end_at=today + timedelta(days=1),
            region_id=2,
            status="published",
            categories="environment",
        )
        pending_activity = Activity.objects.create(
            campaign=pending_campaign,
            title="Pending Activity",
            description="Pending participation",
            max_participants=5,
            category="environment",
            status="open",
            start_at=today,
            end_at=today + timedelta(days=1),
        )
        Participant.objects.create(
            activity=pending_activity,
            user_id=self.user.id,
            status="pending",
            description="Pending participation",
        )

        request = self.factory.get(self.url)
        force_authenticate(request, user=self.user)
        response = cast(Response, self.view(request))
        response.render()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, {"participated_activities": 2})


class MasterDataViewTests(TestCase):
    def setUp(self):
        self.factory = APIRequestFactory()
        self.admin_user = SimpleNamespace(
            id=uuid4(),
            role="admin",
            is_authenticated=True,
            is_active=True,
        )
        self.user = SimpleNamespace(
            id=uuid4(),
            role="Civilian",
            is_authenticated=True,
            is_active=True,
        )

    def test_lists_active_master_data_by_type(self):
        MasterDataItem.objects.create(
            type="campaign_category",
            code="inactive",
            name="Inactive",
            is_active=False,
            sort_order=99,
        )
        request = self.factory.get(reverse("master-data-list"), {"type": "campaign_category"})
        force_authenticate(request, user=self.user)
        response = cast(Response, master_data_views.MasterDataListView.as_view()(request))
        response.render()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["type"], "campaign_category")
        codes = [item["code"] for item in response.data["items"]]
        self.assertIn("community", codes)
        self.assertNotIn("inactive", codes)

    def test_admin_can_create_master_data_item(self):
        request = self.factory.post(
            reverse("admin-master-data-list-create"),
            {
                "type": "severity_level",
                "code": "critical",
                "name": "Critical",
                "is_active": True,
                "sort_order": 40,
            },
            format="json",
        )
        force_authenticate(request, user=self.admin_user)
        response = cast(Response, master_data_views.AdminMasterDataListCreateView.as_view()(request))
        response.render()

        self.assertEqual(response.status_code, 201)
        self.assertTrue(MasterDataItem.objects.filter(type="severity_level", code="critical").exists())


class CampaignUpdateViewTests(TestCase):
    def setUp(self):
        self.factory = APIRequestFactory()
        self.owner_id = uuid4()
        self.owner_user = SimpleNamespace(
            id=self.owner_id,
            role="LocalGovernment",
            is_authenticated=True,
            is_active=True,
        )
        self.campaign = Campaign.objects.create(
            creator_gov_id=self.owner_id,
            creator_name="Campaign Owner",
            title="Original title",
            description="Original description",
            start_at=timezone.localdate() + timedelta(days=5),
            end_at=timezone.localdate() + timedelta(days=6),
            region_id=1,
            status="published",
            categories="community",
        )

    def test_campaign_detail_route_accepts_patch_for_creator(self):
        request = self.factory.patch(
            reverse("campaign-detail", kwargs={"pk": self.campaign.id}),
            {"title": "Updated title", "categories": "environment"},
            format="json",
        )
        force_authenticate(request, user=self.owner_user)
        response = cast(
            Response,
            campaign_views.CampaignRetrieveUpdateDestroyView.as_view()(request, pk=self.campaign.id),
        )
        response.render()

        self.assertEqual(response.status_code, 200)
        self.campaign.refresh_from_db()
        self.assertEqual(self.campaign.title, "Updated title")
        self.assertEqual(self.campaign.categories, "environment")


class ActivityParticipantCancelTests(TestCase):
    def setUp(self):
        self.factory = APIRequestFactory()
        self.user = SimpleNamespace(
            id=uuid4(),
            role="LocalGovernment",
            is_authenticated=True,
            is_active=True,
            first_name="Local",
            last_name="User",
            username="local-user",
            email="local@example.com",
        )
        self.campaign = Campaign.objects.create(
            creator_gov_id=uuid4(),
            creator_name="Campaign Owner",
            title="Campaign",
            description="Campaign description",
            start_at=timezone.localdate() + timedelta(days=5),
            end_at=timezone.localdate() + timedelta(days=6),
            region_id=1,
            status="published",
            categories="community",
        )

    def _create_activity(self, activity_status, start_delta_days=5):
        return Activity.objects.create(
            campaign=self.campaign,
            title="Activity",
            description="Activity description",
            max_participants=10,
            category="environment",
            status=activity_status,
            start_at=timezone.localdate() + timedelta(days=start_delta_days),
            end_at=timezone.localdate() + timedelta(days=start_delta_days + 1),
        )

    def test_check_joined_returns_participant_status_and_cancel_eligibility(self):
        activity = self._create_activity("open")
        participant = Participant.objects.create(
            activity=activity,
            user_id=self.user.id,
            status="pending",
            description="Joined",
        )
        request = self.factory.get(
            reverse("activity-participant-check-joined", kwargs={"pk": self.campaign.id, "activity_pk": activity.id})
        )
        force_authenticate(request, user=self.user)
        response = cast(
            Response,
            participation_views.ActivityParticipantCheckJoinedView.as_view()(request, pk=self.campaign.id, activity_pk=activity.id),
        )
        response.render()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["participant_id"], str(participant.id))
        self.assertEqual(response.data["status"], "pending")
        self.assertTrue(response.data["can_cancel"])

    def test_self_cancel_sets_cancelled_and_left_at_before_start(self):
        activity = self._create_activity("open")
        participant = Participant.objects.create(
            activity=activity,
            user_id=self.user.id,
            status="pending",
            description="Joined",
        )
        request = self.factory.post(
            reverse("activity-participant-self-cancel", kwargs={"pk": self.campaign.id, "activity_pk": activity.id})
        )
        force_authenticate(request, user=self.user)
        response = cast(
            Response,
            participation_views.ActivityParticipantSelfCancelView.as_view()(request, pk=self.campaign.id, activity_pk=activity.id),
        )
        response.render()

        self.assertEqual(response.status_code, 200)
        participant.refresh_from_db()
        self.assertEqual(participant.status, "cancelled")
        self.assertIsNotNone(participant.left_at)

    def test_self_cancel_in_progress_is_blocked_with_contact_message(self):
        activity = self._create_activity("in_progress", start_delta_days=-1)
        Participant.objects.create(
            activity=activity,
            user_id=self.user.id,
            status="approved",
            description="Joined",
        )
        request = self.factory.post(
            reverse("activity-participant-self-cancel", kwargs={"pk": self.campaign.id, "activity_pk": activity.id})
        )
        force_authenticate(request, user=self.user)
        response = cast(
            Response,
            participation_views.ActivityParticipantSelfCancelView.as_view()(request, pk=self.campaign.id, activity_pk=activity.id),
        )
        response.render()

        self.assertEqual(response.status_code, 409)
        self.assertIn("contact person in charge", response.data["detail"])
        self.assertIn("contact", response.data)
