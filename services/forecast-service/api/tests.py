from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase
from django.urls import resolve, reverse
from django.utils import timezone

from api.models import Prediction
from api.monitoring import MonitoringSummaryView
from api.views import HealthCheckView


class ForecastRoutingTests(TestCase):
    def test_metrics_route_returns_prometheus_payload(self):
        response = self.client.get("/metrics")

        self.assertEqual(response.status_code, 200)
        self.assertIn("text/plain", response["Content-Type"])
        self.assertContains(response, "python_info", status_code=200)

    def test_admin_monitoring_route_resolves(self):
        self.assertEqual(
            resolve(reverse("admin-monitoring-summary")).func.view_class,
            MonitoringSummaryView,
        )
        self.assertEqual(
            resolve("/api/forecast/admin/monitoring-summary/").func.view_class,
            MonitoringSummaryView,
        )
        self.assertEqual(
            resolve("/api/forecast/health/").func.view_class,
            HealthCheckView,
        )


class ForecastMonitoringSummaryTests(TestCase):
    def test_monitoring_summary_returns_expected_contract(self):
        now = timezone.now()
        Prediction.objects.create(
            province="An Giang",
            target_timestamp=now + timedelta(hours=1),
            horizon_hour=1,
            temperature=30.5,
            rain_probability=0.4,
            rain_class=1,
            created_at=now - timedelta(minutes=10),
        )

        with patch(
            "api.monitoring._build_model_inventory",
            return_value={
                "dependency_status": "healthy",
                "available_models": 2,
                "latest_model_available": 1,
                "latest_model_path": "/tmp/latest.pt",
                "latest_model_filename": "latest.pt",
                "latest_model_modified_at": "2026-04-24T14:00:00Z",
            },
        ):
            response = self.client.get(reverse("admin-monitoring-summary"))

        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["contract_version"], "forecast-admin-monitoring.v1")
        self.assertEqual(data["service_name"], "forecast-service")
        self.assertEqual(data["status"], "healthy")
        self.assertEqual(data["health"]["status"], "healthy")
        self.assertEqual(data["health"]["dependencies"]["database"]["status"], "healthy")
        self.assertEqual(
            data["health"]["dependencies"]["model_artifacts"]["status"],
            "healthy",
        )
        self.assertEqual(data["usage_counters"]["latest_model_available"], 1)
        self.assertEqual(data["usage_counters"]["available_models"], 2)
        self.assertEqual(data["usage_counters"]["prediction_records"], 1)
        self.assertEqual(
            data["domain_counts"]["model_inventory"]["supported_province_count"],
            1,
        )
        self.assertEqual(data["data_freshness"]["status"], "healthy")
        self.assertTrue(data["data_freshness"]["last_sync_at"].endswith("Z"))
        self.assertEqual(data["ingestion_summary"]["status"], "healthy")
        self.assertEqual(data["ingestion_summary"]["total_records_ingested"], 1)
        self.assertEqual(data["ingestion_summary"]["recent_ingestion_count"], 1)
        self.assertEqual(data["ingestion_summary"]["recent_received_count"], 1)
        self.assertEqual(data["ingestion_summary"]["recent_failed_record_count"], 0)
        self.assertEqual(data["ingestion_summary"]["source"], "prediction_records")
        self.assertEqual(data["quality_summary"]["status"], "healthy")
        self.assertIsNone(data["quality_summary"]["message"])
        self.assertEqual(data["quality_summary"]["flagged_count"], 0)
        self.assertEqual(data["quality_summary"]["total_flagged_records"], 0)
        self.assertEqual(
            data["quality_summary"]["flagged_records_by_type"],
            {"model_artifacts_unavailable": 0},
        )
        self.assertEqual(data["quality_summary"]["latest_model_available"], 1)
        self.assertEqual(data["quality_summary"]["available_models"], 2)
        self.assertEqual(data["quality_summary"]["latest_model_filename"], "latest.pt")
        self.assertEqual(
            data["quality_summary"]["latest_model_modified_at"],
            "2026-04-24T14:00:00Z",
        )
        self.assertEqual(data["quality_summary"]["source"], "model_artifacts")
        self.assertEqual(data["issues"]["errors"], [])
        self.assertEqual(data["issues"]["warnings"], [])
        self.assertTrue(data["generated_at"].endswith("Z"))
        self.assertTrue(data["stale_after"].endswith("Z"))
        self.assertFalse(data["partial_data"])

    def test_model_inventory_detects_existing_deep_learning_artifact(self):
        from api.monitoring import _build_model_inventory

        with TemporaryDirectory() as model_dir:
            artifact_path = Path(model_dir) / "lstm_incremental.pth"
            artifact_path.write_bytes(b"test-artifact")

            with patch("api.monitoring.MODEL_DIRECTORIES", (Path(model_dir),)):
                inventory = _build_model_inventory()

        self.assertEqual(inventory["dependency_status"], "healthy")
        self.assertEqual(inventory["available_models"], 1)
        self.assertEqual(inventory["latest_model_available"], 1)
        self.assertEqual(inventory["latest_model_filename"], "lstm_incremental.pth")
        self.assertEqual(Path(inventory["latest_model_path"]).name, "lstm_incremental.pth")

    def test_monitoring_summary_degrades_when_model_artifacts_are_missing(self):
        with TemporaryDirectory() as model_dir:
            with patch("api.monitoring.MODEL_DIRECTORIES", (Path(model_dir),)):
                response = self.client.get(reverse("admin-monitoring-summary"))

        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["status"], "degraded")
        self.assertEqual(data["health"]["status"], "degraded")
        self.assertEqual(
            data["health"]["dependencies"]["model_artifacts"]["status"],
            "unhealthy",
        )
        self.assertEqual(data["usage_counters"]["latest_model_available"], 0)
        self.assertEqual(data["usage_counters"]["available_models"], 0)
        self.assertEqual(data["quality_summary"]["status"], "degraded")
        self.assertEqual(data["quality_summary"]["message"], "No model artifact")
        self.assertEqual(data["quality_summary"]["flagged_count"], 1)
        self.assertEqual(data["quality_summary"]["total_flagged_records"], 1)
        self.assertEqual(
            data["quality_summary"]["flagged_records_by_type"],
            {"model_artifacts_unavailable": 1},
        )
        self.assertEqual(data["quality_summary"]["source"], "model_artifacts")
        self.assertEqual(
            data["issues"]["warnings"][0]["code"],
            "model_artifacts_unavailable",
        )
        self.assertTrue(data["partial_data"])


class AirIncrementalTimestampParameterTests(SimpleTestCase):
    def test_load_context_binds_last_ts_as_datetime(self):
        from incremental_learning.air_incremental import incremental_learning as air_learning

        class FakeConnection:
            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc_value, traceback):
                return False

        class FakeEngine:
            def connect(self):
                return FakeConnection()

        captured = {}

        def fake_read_sql(query, conn, params):
            captured["params"] = params
            return air_learning.pd.DataFrame()

        with patch.object(air_learning, "get_db_engine", return_value=FakeEngine()), patch.object(
            air_learning.pd,
            "read_sql",
            side_effect=fake_read_sql,
        ):
            air_learning.load_context_from_db("2026-05-04T04:00:00Z", n_rows=1)

        last_ts = captured["params"]["last_ts"]
        self.assertIsInstance(last_ts, datetime)
        self.assertIsNotNone(last_ts.tzinfo)
        self.assertIsNotNone(last_ts.tzinfo.utcoffset(last_ts))
