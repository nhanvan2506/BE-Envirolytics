from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

from django.test import override_settings
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient, APITestCase, APIRequestFactory, force_authenticate
from rest_framework_simplejwt.tokens import AccessToken

from .models import (
    AuditLog,
    GenerationStatus,
    GenerationTrace,
    RecommendationCard,
    RecommendationRequest,
    RequestMode,
)
from .monitoring import MonitoringSummaryView
from .views import (
    AuditLogListView,
    RecommendationGenerateView,
    RecommendationRequestDetailView,
    RecommendationRequestListView,
)


def build_user(user_id: str, role: str) -> SimpleNamespace:
    return SimpleNamespace(id=user_id, pk=user_id, role=role, is_authenticated=True)


class RecommendationGenerateViewTests(APITestCase):
    def setUp(self):
        self.factory = APIRequestFactory()
        self.admin_user = build_user("admin-user", "admin")

    def test_generate_direct_recommendations(self):
        request = self.factory.post(
            "/api/solutions/recommendations/generate/",
            {
                "region_id": 79,
                "region_name": "Ho Chi Minh City",
                "forecast_time": timezone.now().isoformat(),
                "scenario_type": "AIR_QUALITY",
                "time_range": "24hours",
                "request_mode": "DIRECT",
                "forecast_payload": {
                    "aqi": 135,
                    "pm25": 128,
                    "pm10": 180,
                    "temperature": 34,
                },
                "scenario_overrides": {
                    "pm25_delta_pct": 30,
                    "pm10_delta_pct": 45,
                },
            },
            format="json",
        )
        force_authenticate(request, user=self.admin_user)

        response = RecommendationGenerateView.as_view()(request)
        response_data = cast(dict[str, Any], getattr(response, "data", {}))

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(len(response_data["cards"]), 5)
        self.assertEqual(response_data["scenario"]["type"], "AIR_QUALITY")
        self.assertEqual(RecommendationRequest.objects.count(), 1)
        self.assertEqual(RecommendationCard.objects.count(), 5)
        self.assertEqual(GenerationTrace.objects.count(), 1)
        self.assertEqual(AuditLog.objects.count(), 1)
        self.assertEqual(
            AuditLog.objects.get().action_code,
            "solutions.recommendation.generate.completed",
        )

    def test_generate_invalid_direct_payload_returns_400(self):
        request = self.factory.post(
            "/api/solutions/recommendations/generate/",
            {
                "region_id": 79,
                "region_name": "Ho Chi Minh City",
                "scenario_type": "AIR_QUALITY",
                "request_mode": "DIRECT",
            },
            format="json",
        )
        force_authenticate(request, user=self.admin_user)

        response = RecommendationGenerateView.as_view()(request)

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(RecommendationRequest.objects.count(), 0)
        self.assertEqual(AuditLog.objects.count(), 0)


class RecommendationAccessControlTests(APITestCase):
    def setUp(self):
        self.factory = APIRequestFactory()
        self.admin_user = build_user("admin-user", "admin")
        self.owner_user = build_user("owner-user", "local_government")
        self.other_user = build_user("other-user", "local_government")

    def create_request(
        self,
        *,
        requester_id: str,
        status_value: str = GenerationStatus.COMPLETED,
        scenario_type: str = "AIR_QUALITY",
        region_id: int = 79,
    ) -> RecommendationRequest:
        recommendation_request = RecommendationRequest.objects.create(
            requester_id=requester_id,
            region_id=region_id,
            region_name="Ho Chi Minh City",
            forecast_time=timezone.now(),
            scenario_type=scenario_type,
            time_range="24hours",
            request_mode=RequestMode.DIRECT,
            status=status_value,
            forecast_payload={"aqi": 120, "pm25": 100},
            generation_metadata={"generator": "rule-based-v1"},
            raw_response={"cards": []},
        )
        RecommendationCard.objects.create(
            request=recommendation_request,
            rank=1,
            title="Protect vulnerable household members first",
            summary="Protect high-risk residents during degraded conditions.",
            category="vulnerable_groups",
            priority="High",
            score="88.50",
            rationale="High severity justifies immediate action.",
            actions=["Keep residents indoors"],
            inputs_used={"aqi": 120},
            trace={"generator_model": "rule-based-v1"},
        )
        GenerationTrace.objects.create(
            request=recommendation_request,
            trace_type="GENERATOR",
            provider_name="internal",
            model_name="rule-based-v1",
            status="COMPLETED",
            latency_ms=0.0,
            input_payload={"region_id": region_id},
            output_payload={"card_count": 1},
        )
        return recommendation_request

    def test_list_only_returns_requester_records_for_non_admin(self):
        owned_request = self.create_request(requester_id="owner-user")
        self.create_request(requester_id="other-user", scenario_type="TEMPERATURE")

        request = self.factory.get("/api/solutions/recommendations/")
        force_authenticate(request, user=self.owner_user)

        response = RecommendationRequestListView.as_view()(request)
        response_data = cast(dict[str, Any], getattr(response, "data", {}))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response_data["count"], 1)
        self.assertEqual(len(response_data["results"]), 1)
        self.assertEqual(
            response_data["results"][0]["request_id"],
            str(owned_request.id),
        )

    def test_list_returns_all_records_for_admin(self):
        self.create_request(requester_id="owner-user")
        self.create_request(requester_id="other-user", scenario_type="TEMPERATURE")

        request = self.factory.get("/api/solutions/recommendations/")
        force_authenticate(request, user=self.admin_user)

        response = RecommendationRequestListView.as_view()(request)
        response_data = cast(dict[str, Any], getattr(response, "data", {}))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response_data["count"], 2)
        self.assertEqual(len(response_data["results"]), 2)

    def test_detail_returns_404_for_non_owner(self):
        foreign_request = self.create_request(requester_id="other-user")

        request = self.factory.get(
            f"/api/solutions/recommendations/{foreign_request.id}/"
        )
        force_authenticate(request, user=self.owner_user)

        response = RecommendationRequestDetailView.as_view()(
            request,
            id=foreign_request.id,
        )

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)


class AuditAndMonitoringTests(APITestCase):
    def setUp(self):
        self.factory = APIRequestFactory()
        self.admin_user = build_user("admin-user", "admin")
        self.non_admin_user = build_user("normal-user", "local_government")

    def create_completed_request(self) -> RecommendationRequest:
        recommendation_request = RecommendationRequest.objects.create(
            requester_id="admin-user",
            region_id=79,
            region_name="Ho Chi Minh City",
            forecast_time=timezone.now(),
            scenario_type="AIR_QUALITY",
            time_range="24hours",
            request_mode=RequestMode.DIRECT,
            status=GenerationStatus.COMPLETED,
            forecast_payload={"aqi": 140, "pm25": 120, "pm10": 160},
            generation_metadata={"generator": "rule-based-v1"},
            raw_response={"cards": [{"rank": 1}]},
        )
        RecommendationCard.objects.create(
            request=recommendation_request,
            rank=1,
            title="Reduce outdoor exposure during polluted hours",
            summary="Shift travel away from peak pollution windows.",
            category="exposure_reduction",
            priority="High",
            score="90.00",
            rationale="High-risk air quality supports immediate action.",
            actions=["Limit outdoor travel"],
            inputs_used={"aqi": 140},
            trace={"generator_model": "rule-based-v1", "severity": 0.8},
        )
        AuditLog.objects.create(
            actor_id="admin-user",
            action_code="solutions.recommendation.generate.completed",
            target_entity="RecommendationRequest",
            target_id=str(recommendation_request.id),
            changes_json={"status": "COMPLETED"},
        )
        return recommendation_request

    def test_audit_log_list_requires_admin(self):
        self.create_completed_request()

        request = self.factory.get("/api/solutions/audit-logs/")
        force_authenticate(request, user=self.non_admin_user)

        response = AuditLogListView.as_view()(request)

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_audit_log_list_returns_records_for_admin(self):
        recommendation_request = self.create_completed_request()

        request = self.factory.get(
            "/api/solutions/audit-logs/",
            {"target_id": str(recommendation_request.id)},
        )
        force_authenticate(request, user=self.admin_user)

        response = AuditLogListView.as_view()(request)
        response_data = cast(dict[str, Any], getattr(response, "data", {}))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response_data["count"], 1)
        self.assertEqual(
            response_data["results"][0]["action_code"],
            "solutions.recommendation.generate.completed",
        )

    @override_settings(MONITORING_SERVICE_TOKEN="service-token")
    def test_monitoring_summary_accepts_service_token(self):
        client = APIClient()

        response = cast(
            Any,
            client.get(
                "/api/solutions/admin/monitoring-summary/",
                HTTP_AUTHORIZATION="Bearer service-token",
            ),
        )
        response_data = cast(dict[str, Any], getattr(response, "data", {}))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response_data["service_name"], "solutions-service")

    def test_monitoring_summary_accepts_admin_jwt(self):
        token = AccessToken()
        token["user_id"] = "admin-user"
        token["role"] = "Admin"
        client = APIClient()

        response = cast(
            Any,
            client.get(
                "/api/solutions/admin/monitoring-summary/",
                HTTP_AUTHORIZATION=f"Bearer {token}",
            ),
        )
        response_data = cast(dict[str, Any], getattr(response, "data", {}))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response_data["service_name"], "solutions-service")

    def test_monitoring_summary_returns_usage_counters_for_admin(self):
        self.create_completed_request()

        request = self.factory.get("/api/solutions/admin/monitoring-summary/")
        force_authenticate(request, user=self.admin_user)

        response = MonitoringSummaryView.as_view()(request)
        response_data = cast(dict[str, Any], getattr(response, "data", {}))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response_data["service_name"], "solutions-service")
        self.assertEqual(response_data["service_domain"], "solutions")
        self.assertEqual(
            response_data["service_identity"],
            {
                "service_name": "solutions-service",
                "service_domain": "solutions",
                "service_version": None,
            },
        )
        self.assertEqual(response_data["status"], "healthy")
        self.assertEqual(response_data["service_status"], "healthy")
        self.assertEqual(response_data["health"]["status"], "healthy")
        self.assertEqual(
            response_data["health"]["dependencies"]["database"]["status"],
            "healthy",
        )
        self.assertEqual(
            response_data["usage_counters"]["recommendation_requests"],
            1,
        )
        self.assertEqual(response_data["usage_counters"]["completed_requests"], 1)
        self.assertEqual(response_data["usage_counters"]["failed_requests"], 0)
        self.assertEqual(
            response_data["usage_counters"]["stored_recommendation_cards"],
            1,
        )
        self.assertEqual(
            response_data["domain_counts"]["scenario_types"]["AIR_QUALITY"],
            1,
        )
        self.assertEqual(response_data["data_freshness"]["status"], "healthy")
        self.assertTrue(response_data["data_freshness"]["last_sync_at"].endswith("Z"))
        self.assertEqual(
            response_data["ingestion_summary"],
            {
                "status": "healthy",
                "total_records_ingested": 2,
                "recent_ingestion_count": 1,
                "recent_received_count": 1,
                "recent_failed_record_count": 0,
                "recent_job_count": 1,
                "activity_window_hours": 24,
                "window_started_at": None,
                "window_ended_at": None,
                "latest_job_at": None,
                "request_volume": 1,
                "card_volume": 1,
                "completed_requests": 1,
                "source": "recommendation_requests_and_cards",
            },
        )
        self.assertEqual(response_data["quality_summary"]["status"], "healthy")
        self.assertEqual(response_data["quality_summary"]["flagged_count"], 0)
        self.assertEqual(response_data["quality_summary"]["total_flagged_records"], 0)
        self.assertEqual(
            response_data["quality_summary"]["flagged_records_by_type"],
            {"failed_requests": 0},
        )
        self.assertEqual(
            response_data["quality_summary"]["quality_flags_by_value"],
            {"COMPLETED": 1},
        )
        self.assertEqual(response_data["quality_summary"]["warning_count"], 0)
        self.assertEqual(response_data["quality_summary"]["warnings"], [])
        self.assertEqual(
            response_data["quality_summary"]["telemetry"],
            {
                "status": "healthy",
                "source": "recommendation_request.status",
                "provider_metrics_available": True,
                "warnings": [],
            },
        )
        self.assertEqual(response_data["quality_summary"]["source"], "recommendation_request.status")
        self.assertEqual(response_data["issues"], {"errors": [], "warnings": []})
        self.assertTrue(response_data["generated_at"].endswith("Z"))
        self.assertTrue(response_data["stale_after"].endswith("Z"))
        self.assertFalse(response_data["partial_data"])
        self.assertTrue(response_data["last_updated_at"].endswith("Z"))

    def test_monitoring_summary_returns_zero_counters_when_monitoring_tables_are_missing(self):
        request = self.factory.get("/api/solutions/admin/monitoring-summary/")
        force_authenticate(request, user=self.admin_user)

        with patch("api.monitoring._get_existing_table_names", return_value=set()):
            response = MonitoringSummaryView.as_view()(request)

        response_data = cast(dict[str, Any], getattr(response, "data", {}))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response_data["status"], "healthy")
        self.assertEqual(
            response_data["usage_counters"],
            {
                "recommendation_requests": 0,
                "completed_requests": 0,
                "failed_requests": 0,
                "stored_recommendation_cards": 0,
            },
        )
        self.assertEqual(response_data["ingestion_summary"]["status"], "healthy")
        self.assertEqual(response_data["ingestion_summary"]["total_records_ingested"], 0)
        self.assertEqual(response_data["quality_summary"]["status"], "healthy")
        self.assertNotIn(
            "summary_aggregation_failed",
            [issue["code"] for issue in response_data["issues"]["errors"]],
        )

    def test_monitoring_summary_degrades_when_failed_requests_exist(self):
        RecommendationRequest.objects.create(
            requester_id="admin-user",
            region_id=79,
            region_name="Ho Chi Minh City",
            forecast_time=timezone.now(),
            scenario_type="AIR_QUALITY",
            time_range="24hours",
            request_mode=RequestMode.DIRECT,
            status=GenerationStatus.FAILED,
            forecast_payload={"aqi": 140},
            generation_metadata={"generator": "rule-based-v1"},
            raw_response={},
            latest_error="generation failed",
        )

        request = self.factory.get("/api/solutions/admin/monitoring-summary/")
        force_authenticate(request, user=self.admin_user)

        response = MonitoringSummaryView.as_view()(request)
        response_data = cast(dict[str, Any], getattr(response, "data", {}))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response_data["status"], "degraded")
        self.assertEqual(response_data["service_status"], "degraded")
        self.assertEqual(response_data["health"]["status"], "degraded")
        self.assertEqual(response_data["data_freshness"]["status"], "healthy")
        self.assertEqual(response_data["ingestion_summary"]["status"], "degraded")
        self.assertEqual(response_data["ingestion_summary"]["total_records_ingested"], 1)
        self.assertEqual(response_data["ingestion_summary"]["recent_failed_record_count"], 1)
        self.assertEqual(response_data["ingestion_summary"]["request_volume"], 1)
        self.assertEqual(response_data["ingestion_summary"]["card_volume"], 0)
        self.assertEqual(response_data["quality_summary"]["status"], "degraded")
        self.assertEqual(response_data["quality_summary"]["flagged_count"], 1)
        self.assertEqual(response_data["quality_summary"]["total_flagged_records"], 1)
        self.assertEqual(
            response_data["quality_summary"]["flagged_records_by_type"],
            {"failed_requests": 1},
        )
        self.assertEqual(
            response_data["quality_summary"]["quality_flags_by_value"],
            {"FAILED": 1},
        )
        self.assertEqual(response_data["quality_summary"]["warning_count"], 0)
        self.assertEqual(response_data["quality_summary"]["warnings"], [])
        self.assertEqual(
            response_data["quality_summary"]["telemetry"],
            {
                "status": "healthy",
                "source": "recommendation_request.status",
                "provider_metrics_available": True,
                "warnings": [],
            },
        )
