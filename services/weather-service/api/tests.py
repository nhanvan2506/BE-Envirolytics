import json
from datetime import timedelta
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch
from uuid import uuid4

from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.response import Response
from rest_framework.test import APIRequestFactory, force_authenticate

from api.models import Air, AuditLog, DataProvider, Rainfall, Weather
from api.monitoring import MonitoringSummaryView


@override_settings(WEATHER_INGEST_API_KEY="test-api-key-12345")
class APITests(TestCase):
    """
    Integration-style tests for the weather-service API endpoints.
    URLs are mounted at /api/weather/ as per apps/urls.py.
    """

    def setUp(self):
        self.client = Client()
        self.http_client = cast(Any, self.client)
        self.api_key_header = {"HTTP_X_API_KEY": "test-api-key-12345"}
        self.provider = DataProvider.objects.create(
            name="Test Provider",
            api_endpoint="https://example.com/api",
            is_active=True,
        )

    # ---------------------------------------------------------------
    # Health check
    # ---------------------------------------------------------------
    def test_health_check(self):
        """GET /api/weather/health/ should return 200."""
        resp = self.client.get("/api/weather/health/")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {"status": "ok"})

    # ---------------------------------------------------------------
    # Ingestion with API key
    # ---------------------------------------------------------------
    @patch("api.ingestion_service.ingest_payload")
    def test_ingest_single_weather(self, mock_ingest):
        """POST a single weather record via the generic ingest endpoint."""
        payload = {
            "type": "WEATHER",
            "observed_at": "2026-03-14T10:00:00Z",
            "region_id": 1,
            "temp_c": 20.5,
            "humidity_pct": 50.0,
            "wind_speed_mps": 2.0,
        }
        mock_ingest.return_value = {"created": 1, "errors": [], "total_received": 1}

        resp = self.http_client.post(
            "/api/weather/ingest/",
            data=json.dumps(payload),
            content_type="application/json",
            **self.api_key_header,
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json().get("created"), 1)
        mock_ingest.assert_called_once()

    @patch("api.ingestion_service.ingest_payload")
    def test_ingest_weather_typed_endpoint(self, mock_ingest):
        """POST to /api/weather/ingest/weather/ auto-sets type=WEATHER."""
        payload = {
            "observed_at": "2026-03-14T10:00:00Z",
            "region_id": 1,
            "temp_c": 25.0,
            "humidity_pct": 60.0,
            "wind_speed_mps": 3.0,
        }
        mock_ingest.return_value = {"created": 1, "errors": [], "total_received": 1}

        resp = self.http_client.post(
            "/api/weather/ingest/weather/",
            data=json.dumps(payload),
            content_type="application/json",
            **self.api_key_header,
        )
        self.assertEqual(resp.status_code, 200)
        call_args = mock_ingest.call_args
        ingested_payload = call_args[0][0]
        if isinstance(ingested_payload, dict):
            self.assertEqual(ingested_payload.get("type"), "WEATHER")

    # ---------------------------------------------------------------
    # Auth enforcement
    # ---------------------------------------------------------------
    def test_ingest_without_auth_rejected(self):
        """POST to ingest without any auth should return 401 or 403."""
        payload = {
            "type": "WEATHER",
            "observed_at": "2026-03-14T10:00:00Z",
            "region_id": 1,
            "temp_c": 20.5,
            "humidity_pct": 50.0,
            "wind_speed_mps": 2.0,
        }
        resp = self.http_client.post(
            "/api/weather/ingest/",
            data=json.dumps(payload),
            content_type="application/json",
        )
        self.assertIn(resp.status_code, [401, 403])

    def test_ingest_with_wrong_api_key_rejected(self):
        """POST with an invalid API key should be rejected."""
        payload = {
            "type": "WEATHER",
            "observed_at": "2026-03-14T10:00:00Z",
            "region_id": 1,
        }
        resp = self.http_client.post(
            "/api/weather/ingest/",
            data=json.dumps(payload),
            content_type="application/json",
            HTTP_X_API_KEY="wrong-key",
        )
        self.assertIn(resp.status_code, [401, 403])

    # ---------------------------------------------------------------
    # Batch ingestion
    # ---------------------------------------------------------------
    @patch("api.ingestion_service.ingest_payload")
    def test_ingest_batch(self, mock_ingest):
        """POST a list of records to the generic ingest endpoint."""
        records = [
            {
                "type": "WEATHER",
                "observed_at": f"2026-03-14T{10 + i}:00:00Z",
                "region_id": 1,
                "temp_c": 20.0 + i,
                "humidity_pct": 50.0,
                "wind_speed_mps": 2.0,
            }
            for i in range(5)
        ]
        payload = {"payload": records, "provider_id": self.provider.id}
        mock_ingest.return_value = {"created": 5, "errors": [], "total_received": 5}

        resp = self.http_client.post(
            "/api/weather/ingest/",
            data=json.dumps(payload),
            content_type="application/json",
            **self.api_key_header,
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json().get("created"), 5)

    # ---------------------------------------------------------------
    # Mark sync
    # ---------------------------------------------------------------
    def test_mark_sync_updates_timestamp(self):
        """PUT /api/weather/providers/<id>/mark_sync/ updates last_sync_at."""
        self.assertIsNone(self.provider.last_sync_at)

        resp = self.http_client.put(
            f"/api/weather/providers/{self.provider.id}/mark_sync/",
            content_type="application/json",
            **self.api_key_header,
        )
        self.assertEqual(resp.status_code, 200)

        self.provider.refresh_from_db()
        self.assertIsNotNone(self.provider.last_sync_at)
        self.assertEqual(resp.json()["id"], self.provider.id)

    # ---------------------------------------------------------------
    # Duplicate handling (integration — hits real DB)
    # ---------------------------------------------------------------
    def test_ingest_duplicate_skipped(self):
        """
        POST the same weather record twice. The second should be silently
        skipped by the unique constraint + ignore_conflicts.
        """
        payload = [
            {
                "type": "WEATHER",
                "observed_at": "2026-03-19T12:00:00Z",
                "region_id": 1,
                "temp_c": 28.5,
                "humidity_pct": 65.0,
                "wind_speed_mps": 3.2,
                "provider_id": self.provider.id,
            }
        ]
        body = {"payload": payload, "provider_id": self.provider.id}

        resp1 = self.http_client.post(
            "/api/weather/ingest/",
            data=json.dumps(body),
            content_type="application/json",
            **self.api_key_header,
        )
        self.assertEqual(resp1.status_code, 200)

        resp2 = self.http_client.post(
            "/api/weather/ingest/",
            data=json.dumps(body),
            content_type="application/json",
            **self.api_key_header,
        )
        self.assertEqual(resp2.status_code, 200)

        count = Weather.objects.filter(provider=self.provider, region_id=1).count()
        self.assertEqual(count, 1)


@override_settings(
    MINIO_BUCKET_WEATHER="weather-tests",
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

    def _set_ingested_at(self, instance, value):
        instance.__class__.objects.filter(pk=instance.pk).update(ingested_at=value)
        instance.refresh_from_db()

    def test_monitoring_summary_returns_wave_one_weather_contract(self):
        now = timezone.now()
        primary_provider = DataProvider.objects.create(
            name="Primary Weather Provider",
            api_endpoint="https://provider.example/weather",
            auth_config={"token": "provider-token"},
            is_active=True,
            last_sync_at=now - timedelta(minutes=5),
        )
        DataProvider.objects.create(
            name="Inactive Backup Provider",
            api_endpoint="https://backup.example/weather",
            auth_config={"token": "backup-token"},
            is_active=False,
            last_sync_at=None,
        )

        weather = Weather.objects.create(
            observed_at=now - timedelta(hours=1),
            region_id=1,
            temp_c=29.5,
            humidity_pct=80.0,
            wind_speed_mps=4.2,
            provider=primary_provider,
            quality="QC_PASSED",
        )
        air = Air.objects.create(
            observed_at=now - timedelta(hours=2),
            region_id=1,
            aqi=55,
            pm2_5=12.4,
            pm10=24.8,
            provider=primary_provider,
            quality="SUSPECT",
        )
        rainfall = Rainfall.objects.create(
            observed_at=now - timedelta(hours=3),
            region_id=1,
            rainfall_mm=5.5,
            intensity_mmph=2.1,
            acc_24h_mm=11.0,
            provider=primary_provider,
            quality="ESTIMATED",
        )

        self._set_ingested_at(weather, now - timedelta(minutes=10))
        self._set_ingested_at(air, now - timedelta(minutes=20))
        self._set_ingested_at(rainfall, now - timedelta(minutes=30))

        AuditLog.objects.create(
            actor_id=uuid4(),
            action_code="weather.provider.mark_sync",
            target_entity="DataProvider",
            target_id=str(primary_provider.id),
            changes_json={"status": "ok"},
            ip_address="127.0.0.1",
        )
        AuditLog.objects.create(
            actor_id=uuid4(),
            action_code="weather.ingest.generic",
            target_entity="IngestionBatch",
            target_id=str(primary_provider.id),
            changes_json={
                "result": {
                    "created": 3,
                    "errors": [],
                    "total_received": 3,
                }
            },
            ip_address="127.0.0.1",
        )

        status_code, data = self._get_response_data()

        self.assertEqual(status_code, 200)
        self.assertEqual(data["contract_version"], "weather-admin-monitoring.v1")
        self.assertEqual(data["service_name"], "weather-service")
        self.assertEqual(data["service_identity"]["service_name"], "weather-service")
        self.assertEqual(data["service_identity"]["service_domain"], "weather")
        self.assertEqual(data["status"], "healthy")
        self.assertEqual(data["health"]["status"], "healthy")
        self.assertEqual(data["health"]["dependencies"]["database"]["status"], "healthy")
        self.assertEqual(
            data["health"]["dependencies"]["provider_ingestion"]["status"],
            "healthy",
        )
        self.assertEqual(
            data["health"]["dependencies"]["provider_ingestion"]["telemetry_scope"],
            "partial_database_visibility",
        )
        self.assertEqual(
            data["health"]["dependencies"]["object_storage"]["status"],
            "healthy",
        )
        self.assertTrue(data["health"]["dependencies"]["object_storage"]["configured"])
        self.assertEqual(
            data["health"]["dependencies"]["object_storage"]["bucket_name"],
            "weather-tests",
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
                "total_records": 3,
                "weather_records": 1,
                "air_records": 1,
                "rainfall_records": 1,
                "providers": 2,
                "active_providers": 1,
                "providers_with_sync_marker": 1,
                "audit_logs": 2,
            },
        )
        self.assertEqual(
            data["domain_counts"],
            {
                "records_by_type": {"weather": 1, "air": 1, "rainfall": 1},
                "providers_by_status": {"active": 1, "inactive": 1},
                "provider_sync_state": {"synced": 1, "not_synced": 1},
                "provider_endpoint_state": {
                    "with_api_endpoint": 2,
                    "missing_api_endpoint": 0,
                },
                "provider_auth_config_state": {"configured": 2, "missing": 0},
                "quality_flagged_records": {
                    "weather": 0,
                    "air": 1,
                    "rainfall": 1,
                },
                "quality_flags_by_value": {
                    "QC_PASSED": 1,
                    "SUSPECT": 1,
                    "CORRECTED": 0,
                    "ESTIMATED": 1,
                },
            },
        )

        self.assertEqual(data["providers"]["status"], "healthy")
        self.assertEqual(
            data["providers"]["summary"],
            {
                "total": 2,
                "active": 1,
                "inactive": 1,
                "with_sync_marker": 1,
                "never_synced": 1,
                "never_synced_active": 0,
                "stale_active_over_threshold": 0,
                "latest_provider_sync_at": data["providers"]["summary"][
                    "latest_provider_sync_at"
                ],
            },
        )
        self.assertTrue(
            data["providers"]["summary"]["latest_provider_sync_at"].endswith("Z")
        )
        self.assertEqual(len(data["providers"]["recent_syncs"]), 1)
        self.assertEqual(
            data["providers"]["recent_syncs"][0]["provider_name"],
            "Primary Weather Provider",
        )
        self.assertEqual(data["providers"]["recent_syncs"][0]["sync_state"], "fresh")
        self.assertEqual(
            data["providers"]["telemetry"]["source"],
            "database_last_sync_markers_with_ingestion_audit",
        )
        self.assertEqual(
            data["providers"]["recent_syncs"][0]["success_rate"],
            1.0,
        )
        self.assertEqual(
            data["providers"]["recent_syncs"][0]["ingestion_stats"],
            {
                "jobs_in_window": 1,
                "successful_records": 3,
                "failed_records": 0,
                "received_records": 3,
                "success_rate": 1.0,
            },
        )
        self.assertEqual(
            data["providers"]["success_rates"][str(primary_provider.id)],
            {
                "jobs_in_window": 1,
                "successful_records": 3,
                "failed_records": 0,
                "received_records": 3,
                "success_rate": 1.0,
            },
        )

        self.assertEqual(data["ingestion"]["status"], "healthy")
        self.assertTrue(
            data["ingestion"]["latest_activity"]["latest_provider_sync_at"].endswith("Z")
        )
        self.assertTrue(
            data["ingestion"]["latest_activity"]["latest_record_ingested_at"].endswith("Z")
        )
        self.assertTrue(
            data["ingestion"]["latest_activity"]["latest_record_observed_at"].endswith("Z")
        )
        self.assertTrue(
            data["ingestion"]["latest_activity"]["latest_ingestion_job_at"].endswith("Z")
        )
        self.assertEqual(len(data["ingestion"]["recent_syncs"]), 1)
        self.assertEqual(data["ingestion"]["dataset_freshness"]["weather"]["status"], "healthy")
        self.assertEqual(data["ingestion"]["dataset_freshness"]["air"]["status"], "healthy")
        self.assertEqual(
            data["ingestion"]["dataset_freshness"]["rainfall"]["status"],
            "healthy",
        )
        self.assertEqual(data["ingestion"]["backlog"]["status"], "healthy")
        self.assertEqual(data["ingestion"]["backlog"]["queued_jobs"], 0)
        self.assertEqual(data["ingestion"]["backlog"]["pending_records"], 0)
        self.assertEqual(data["ingestion"]["backlog"]["failed_jobs"], 0)
        self.assertEqual(data["ingestion"]["backlog"]["stale_active_providers"], 0)
        self.assertEqual(
            data["ingestion"]["backlog"]["never_synced_active_providers"],
            0,
        )
        self.assertTrue(data["ingestion"]["backlog"]["telemetry"]["configured"])
        self.assertEqual(
            data["ingestion"]["backlog"]["telemetry"]["source"],
            "audit_logs_and_provider_state",
        )
        self.assertEqual(
            data["ingestion"]["backlog"]["telemetry"]["recent_jobs_by_action"],
            {"weather.ingest.generic": 1},
        )
        self.assertEqual(
            data["ingestion"]["backlog"]["telemetry"]["recent_job_total"],
            1,
        )
        self.assertEqual(
            data["ingestion"]["backlog"]["telemetry"]["received_records"],
            3,
        )
        self.assertEqual(
            data["ingestion"]["backlog"]["telemetry"]["successful_records"],
            3,
        )
        self.assertEqual(
            data["ingestion"]["backlog"]["telemetry"]["failed_records"],
            0,
        )
        self.assertEqual(
            data["ingestion"]["backlog"]["telemetry"]["overall_success_rate"],
            1.0,
        )
        self.assertEqual(
            data["ingestion"]["telemetry"]["overall_success_rate"],
            1.0,
        )
        self.assertEqual(data["ingestion"]["telemetry"]["unavailable_metrics"], [])

        self.assertEqual(data["data_freshness"]["status"], "healthy")
        self.assertTrue(data["data_freshness"]["last_sync_at"].endswith("Z"))
        self.assertTrue(
            data["data_freshness"]["last_provider_sync_at"].endswith("Z")
        )
        self.assertTrue(
            data["data_freshness"]["latest_record_ingested_at"].endswith("Z")
        )
        self.assertTrue(
            data["data_freshness"]["latest_record_observed_at"].endswith("Z")
        )
        self.assertFalse(data["data_freshness"]["is_stale"])
        self.assertEqual(
            data["data_freshness"]["stale_threshold_seconds"],
            6 * 60 * 60,
        )
        self.assertEqual(data["data_freshness"]["last_sync_at"], data["data_freshness"]["last_provider_sync_at"])
        self.assertEqual(
            data["data_freshness"]["source"],
            "provider_sync_markers",
        )
        self.assertIsInstance(data["data_freshness"]["age_seconds"], int)
        self.assertGreaterEqual(data["data_freshness"]["age_seconds"], 0)

        self.assertEqual(data["ingestion_summary"]["status"], "healthy")
        self.assertEqual(data["ingestion_summary"]["total_records_ingested"], 3)
        self.assertEqual(data["ingestion_summary"]["recent_ingestion_count"], 3)
        self.assertEqual(data["ingestion_summary"]["recent_received_count"], 3)
        self.assertEqual(data["ingestion_summary"]["recent_failed_record_count"], 0)
        self.assertEqual(data["ingestion_summary"]["recent_job_count"], 1)
        self.assertEqual(data["ingestion_summary"]["activity_window_hours"], 24)
        self.assertTrue(data["ingestion_summary"]["window_started_at"].endswith("Z"))
        self.assertTrue(data["ingestion_summary"]["window_ended_at"].endswith("Z"))
        self.assertTrue(data["ingestion_summary"]["latest_job_at"].endswith("Z"))
        self.assertEqual(
            data["ingestion_summary"]["source"],
            "weather_domain_tables_and_audit_logs",
        )

        self.assertEqual(data["data_quality"]["status"], "healthy")
        self.assertEqual(
            data["data_quality"]["indicators"]["records_missing_provider"],
            {"weather": 0, "air": 0, "rainfall": 0, "total": 0},
        )
        self.assertEqual(
            data["data_quality"]["indicators"]["records_missing_quality_flag"],
            {"weather": 0, "air": 0, "rainfall": 0, "total": 0},
        )
        self.assertEqual(
            data["data_quality"]["indicators"]["future_observed_records"],
            {"weather": 0, "air": 0, "rainfall": 0, "total": 0},
        )
        self.assertEqual(
            data["data_quality"]["indicators"]["quality_flagged_records"],
            {"weather": 0, "air": 1, "rainfall": 1, "total": 2},
        )
        self.assertEqual(
            data["data_quality"]["indicators"]["provider_configuration_gaps"],
            {
                "missing_api_endpoint": 0,
                "active_missing_api_endpoint": 0,
                "missing_auth_config": 0,
                "active_missing_auth_config": 0,
            },
        )

        self.assertEqual(data["quality_summary"]["status"], "healthy")
        self.assertEqual(data["quality_summary"]["flagged_count"], 2)
        self.assertEqual(data["quality_summary"]["total_flagged_records"], 2)
        self.assertEqual(
            data["quality_summary"]["flagged_records_by_type"],
            {"weather": 0, "air": 1, "rainfall": 1},
        )
        self.assertEqual(
            data["quality_summary"]["quality_flags_by_value"],
            {
                "QC_PASSED": 1,
                "SUSPECT": 1,
                "CORRECTED": 0,
                "ESTIMATED": 1,
            },
        )
        self.assertEqual(
            data["quality_summary"]["records_missing_quality_flag"],
            {"weather": 0, "air": 0, "rainfall": 0, "total": 0},
        )
        self.assertEqual(
            data["quality_summary"]["source"],
            "database_aggregations",
        )

        self.assertEqual(data["error_indicators"]["status"], "healthy")
        self.assertEqual(data["error_indicators"]["recent_application_errors"], 0)
        self.assertEqual(data["error_indicators"]["recent_dependency_errors"], 0)
        self.assertEqual(data["error_indicators"]["recent_ingestion_failures"], 0)
        self.assertTrue(data["error_indicators"]["telemetry"]["configured"])
        self.assertEqual(
            data["error_indicators"]["telemetry"]["source"],
            "audit_logs_and_provider_state",
        )
        self.assertEqual(data["issues"]["errors"], [])
        self.assertEqual(data["issues"]["warnings"], [])
        self.assertTrue(data["last_updated_at"].endswith("Z"))
        self.assertTrue(data["generated_at"].endswith("Z"))

    def test_monitoring_summary_surfaces_degraded_ingestion_and_data_quality(self):
        now = timezone.now()
        stale_provider = DataProvider.objects.create(
            name="Stale Provider",
            api_endpoint="https://stale.example/weather",
            auth_config={"token": "stale-token"},
            is_active=True,
            last_sync_at=now - timedelta(hours=8),
        )

        degraded_weather = Weather.objects.create(
            observed_at=now + timedelta(hours=2),
            region_id=7,
            temp_c=31.2,
            humidity_pct=72.0,
            wind_speed_mps=5.6,
            provider=None,
            quality=None,
        )
        self._set_ingested_at(degraded_weather, now - timedelta(minutes=15))
        AuditLog.objects.create(
            actor_id=uuid4(),
            action_code="weather.ingest.generic",
            target_entity="IngestionBatch",
            target_id=str(stale_provider.id),
            changes_json={
                "result": {
                    "created": 0,
                    "errors": [
                        {"error": "missing region mapping"},
                        {"error": "provider payload invalid"},
                    ],
                    "total_received": 2,
                }
            },
            ip_address="127.0.0.1",
        )

        status_code, data = self._get_response_data()

        self.assertEqual(status_code, 200)
        self.assertEqual(data["status"], "degraded")
        self.assertEqual(data["health"]["status"], "degraded")
        self.assertEqual(data["providers"]["status"], "degraded")
        self.assertEqual(data["ingestion"]["status"], "degraded")
        self.assertEqual(data["data_quality"]["status"], "degraded")
        self.assertEqual(
            data["health"]["dependencies"]["provider_ingestion"]["status"],
            "degraded",
        )
        self.assertEqual(data["providers"]["summary"]["stale_active_over_threshold"], 1)
        self.assertEqual(data["providers"]["summary"]["never_synced_active"], 0)
        self.assertEqual(data["providers"]["recent_syncs"][0]["provider_id"], stale_provider.id)
        self.assertEqual(data["providers"]["recent_syncs"][0]["sync_state"], "stale")
        self.assertEqual(data["ingestion"]["backlog"]["status"], "degraded")
        self.assertEqual(data["ingestion"]["backlog"]["queued_jobs"], 1)
        self.assertEqual(data["ingestion"]["backlog"]["pending_records"], 2)
        self.assertEqual(data["ingestion"]["backlog"]["failed_jobs"], 1)
        self.assertEqual(data["ingestion"]["backlog"]["stale_active_providers"], 1)
        self.assertEqual(
            data["ingestion"]["backlog"]["never_synced_active_providers"],
            0,
        )
        self.assertTrue(data["ingestion"]["backlog"]["telemetry"]["configured"])
        self.assertEqual(
            data["ingestion"]["backlog"]["telemetry"]["recent_jobs_by_action"],
            {"weather.ingest.generic": 1},
        )
        self.assertEqual(
            data["ingestion"]["backlog"]["telemetry"]["recent_job_total"],
            1,
        )
        self.assertEqual(
            data["ingestion"]["backlog"]["telemetry"]["received_records"],
            2,
        )
        self.assertEqual(
            data["ingestion"]["backlog"]["telemetry"]["successful_records"],
            0,
        )
        self.assertEqual(
            data["ingestion"]["backlog"]["telemetry"]["failed_records"],
            2,
        )
        self.assertEqual(
            data["ingestion"]["backlog"]["telemetry"]["overall_success_rate"],
            0.0,
        )
        self.assertEqual(
            data["providers"]["recent_syncs"][0]["success_rate"],
            0.0,
        )
        self.assertEqual(
            data["providers"]["recent_syncs"][0]["ingestion_stats"],
            {
                "jobs_in_window": 1,
                "successful_records": 0,
                "failed_records": 2,
                "received_records": 2,
                "success_rate": 0.0,
            },
        )
        self.assertEqual(data["data_freshness"]["status"], "degraded")
        self.assertTrue(data["data_freshness"]["last_sync_at"].endswith("Z"))
        self.assertEqual(data["data_freshness"]["last_sync_at"], data["data_freshness"]["last_provider_sync_at"])
        self.assertEqual(data["data_freshness"]["source"], "provider_sync_markers")
        self.assertTrue(data["data_freshness"]["is_stale"])
        self.assertGreater(data["data_freshness"]["age_seconds"], 6 * 60 * 60)
        self.assertEqual(data["ingestion_summary"]["status"], "degraded")
        self.assertEqual(data["ingestion_summary"]["total_records_ingested"], 1)
        self.assertEqual(data["ingestion_summary"]["recent_ingestion_count"], 0)
        self.assertEqual(data["ingestion_summary"]["recent_received_count"], 2)
        self.assertEqual(data["ingestion_summary"]["recent_failed_record_count"], 2)
        self.assertEqual(data["ingestion_summary"]["recent_job_count"], 1)
        self.assertEqual(
            data["quality_summary"]["status"],
            "degraded",
        )
        self.assertEqual(data["quality_summary"]["flagged_count"], 0)
        self.assertEqual(data["quality_summary"]["total_flagged_records"], 0)
        self.assertEqual(
            data["quality_summary"]["flagged_records_by_type"],
            {"weather": 0, "air": 0, "rainfall": 0},
        )
        self.assertEqual(
            data["data_quality"]["indicators"]["records_missing_provider"],
            {"weather": 1, "air": 0, "rainfall": 0, "total": 1},
        )
        self.assertEqual(
            data["data_quality"]["indicators"]["records_missing_quality_flag"],
            {"weather": 1, "air": 0, "rainfall": 0, "total": 1},
        )
        self.assertEqual(
            data["data_quality"]["indicators"]["future_observed_records"],
            {"weather": 1, "air": 0, "rainfall": 0, "total": 1},
        )
        self.assertEqual(
            data["data_quality"]["indicators"]["quality_flagged_records"],
            {"weather": 0, "air": 0, "rainfall": 0, "total": 0},
        )
        self.assertEqual(data["error_indicators"]["status"], "degraded")
        self.assertEqual(data["error_indicators"]["recent_application_errors"], 2)
        self.assertEqual(data["error_indicators"]["recent_dependency_errors"], 1)
        self.assertEqual(data["error_indicators"]["recent_ingestion_failures"], 2)
        self.assertEqual(data["issues"]["errors"], [])
        self.assertTrue(data["last_updated_at"].endswith("Z"))

    def test_monitoring_summary_degrades_when_object_storage_dependency_fails(self):
        now = timezone.now()
        provider = DataProvider.objects.create(
            name="Healthy Provider",
            api_endpoint="https://provider.example/weather",
            auth_config={"token": "provider-token"},
            is_active=True,
            last_sync_at=now - timedelta(minutes=10),
        )
        weather = Weather.objects.create(
            observed_at=now - timedelta(hours=1),
            region_id=5,
            temp_c=28.3,
            humidity_pct=70.0,
            wind_speed_mps=3.5,
            provider=provider,
            quality="QC_PASSED",
        )
        self._set_ingested_at(weather, now - timedelta(minutes=5))
        AuditLog.objects.create(
            actor_id=uuid4(),
            action_code="weather.ingest.generic",
            target_entity="IngestionBatch",
            target_id=str(provider.id),
            changes_json={
                "result": {
                    "created": 1,
                    "errors": [],
                    "total_received": 1,
                }
            },
            ip_address="127.0.0.1",
        )
        self.mock_get_s3_client.return_value.head_bucket.side_effect = RuntimeError(
            "bucket unavailable"
        )

        status_code, data = self._get_response_data()

        self.assertEqual(status_code, 200)
        self.assertEqual(data["status"], "degraded")
        self.assertEqual(data["health"]["status"], "degraded")
        self.assertEqual(data["providers"]["status"], "healthy")
        self.assertEqual(data["ingestion"]["status"], "healthy")
        self.assertEqual(
            data["health"]["dependencies"]["object_storage"]["status"],
            "unhealthy",
        )
        self.assertEqual(
            data["issues"]["errors"][-1]["code"],
            "object_storage_unhealthy",
        )

    @patch("api.monitoring._get_database_dependency")
    def test_monitoring_summary_returns_unhealthy_when_database_dependency_fails(
        self,
        mock_database_dependency,
    ):
        mock_database_dependency.return_value = {
            "status": "unhealthy",
            "latency_ms": None,
            "error": "database down",
        }

        status_code, data = self._get_response_data()

        self.assertEqual(status_code, 200)
        self.assertEqual(data["contract_version"], "weather-admin-monitoring.v1")
        self.assertEqual(data["status"], "unhealthy")
        self.assertEqual(data["health"]["status"], "unhealthy")
        self.assertEqual(data["usage_counters"]["total_records"], None)
        self.assertEqual(data["providers"]["status"], "unknown")
        self.assertEqual(data["ingestion"]["status"], "unknown")
        self.assertEqual(data["data_freshness"]["status"], "unknown")
        self.assertEqual(data["data_freshness"]["last_sync_at"], None)
        self.assertEqual(data["ingestion_summary"]["status"], "unknown")
        self.assertEqual(data["ingestion_summary"]["total_records_ingested"], None)
        self.assertEqual(data["quality_summary"]["status"], "unknown")
        self.assertEqual(data["quality_summary"]["flagged_count"], None)
        self.assertEqual(data["quality_summary"]["total_flagged_records"], None)
        self.assertEqual(data["data_quality"]["status"], "unknown")
        self.assertEqual(data["issues"]["errors"][0]["code"], "database_unavailable")
        self.assertEqual(data["last_updated_at"], None)

    def test_monitoring_summary_returns_standard_blocks_when_weather_data_is_empty(self):
        status_code, data = self._get_response_data()

        self.assertEqual(status_code, 200)
        self.assertEqual(data["status"], "healthy")
        self.assertEqual(data["data_freshness"]["status"], "healthy")
        self.assertEqual(data["data_freshness"]["last_sync_at"], None)
        self.assertEqual(data["data_freshness"]["source"], "provider_sync_markers")
        self.assertEqual(data["ingestion_summary"]["status"], "healthy")
        self.assertEqual(data["ingestion_summary"]["total_records_ingested"], 0)
        self.assertEqual(data["ingestion_summary"]["recent_ingestion_count"], 0)
        self.assertEqual(data["ingestion_summary"]["recent_received_count"], 0)
        self.assertEqual(data["ingestion_summary"]["recent_failed_record_count"], 0)
        self.assertEqual(data["ingestion_summary"]["recent_job_count"], 0)
        self.assertEqual(data["ingestion_summary"]["activity_window_hours"], 24)
        self.assertTrue(data["ingestion_summary"]["window_started_at"].endswith("Z"))
        self.assertTrue(data["ingestion_summary"]["window_ended_at"].endswith("Z"))
        self.assertEqual(data["ingestion_summary"]["latest_job_at"], None)
        self.assertEqual(
            data["ingestion_summary"]["source"],
            "weather_domain_tables_and_audit_logs",
        )
        self.assertEqual(data["quality_summary"]["status"], "healthy")
        self.assertEqual(data["quality_summary"]["flagged_count"], 0)
        self.assertEqual(data["quality_summary"]["total_flagged_records"], 0)
        self.assertEqual(
            data["quality_summary"]["flagged_records_by_type"],
            {"weather": 0, "air": 0, "rainfall": 0},
        )

    @patch("api.monitoring._build_monitoring_sections", side_effect=RuntimeError("boom"))
    def test_monitoring_summary_returns_placeholder_sections_when_aggregation_fails(
        self,
        mock_build_monitoring_sections,
    ):
        status_code, data = self._get_response_data()

        self.assertEqual(status_code, 200)
        self.assertEqual(data["status"], "degraded")
        self.assertEqual(data["health"]["status"], "degraded")
        self.assertEqual(data["usage_counters"]["total_records"], None)
        self.assertEqual(data["providers"]["status"], "unknown")
        self.assertEqual(data["ingestion"]["status"], "unknown")
        self.assertEqual(data["data_freshness"]["status"], "unknown")
        self.assertEqual(data["ingestion_summary"]["status"], "unknown")
        self.assertEqual(data["quality_summary"]["status"], "unknown")
        self.assertEqual(data["data_quality"]["status"], "unknown")
        self.assertEqual(data["error_indicators"]["status"], "unknown")
        self.assertEqual(
            data["issues"]["errors"][0],
            {"code": "summary_aggregation_failed", "message": "boom"},
        )
        self.assertEqual(data["last_updated_at"], None)
        mock_build_monitoring_sections.assert_called_once()
