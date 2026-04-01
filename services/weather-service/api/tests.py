import json
from unittest.mock import patch

from django.test import Client, TestCase, override_settings

from api.models import DataProvider, Weather


@override_settings(WEATHER_INGEST_API_KEY="test-api-key-12345")
class APITests(TestCase):
    """
    Integration-style tests for the weather-service API endpoints.
    URLs are mounted at /api/weather/ as per apps/urls.py.
    """

    def setUp(self):
        self.client = Client()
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

        resp = self.client.post(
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

        resp = self.client.post(
            "/api/weather/ingest/weather/",
            data=json.dumps(payload),
            content_type="application/json",
            **self.api_key_header,
        )
        self.assertEqual(resp.status_code, 200)
        # Verify ingest_payload was called and the type was injected
        call_args = mock_ingest.call_args
        ingested_payload = call_args[0][0]  # first positional arg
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
        resp = self.client.post(
            "/api/weather/ingest/",
            data=json.dumps(payload),
            content_type="application/json",
        )
        self.assertIn(resp.status_code, [401, 403])

    def test_ingest_with_wrong_api_key_rejected(self):
        """POST with an invalid API key should be rejected."""
        payload = {"type": "WEATHER", "observed_at": "2026-03-14T10:00:00Z", "region_id": 1}
        resp = self.client.post(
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
                "observed_at": f"2026-03-14T{10+i}:00:00Z",
                "region_id": 1,
                "temp_c": 20.0 + i,
                "humidity_pct": 50.0,
                "wind_speed_mps": 2.0,
            }
            for i in range(5)
        ]
        payload = {"payload": records, "provider_id": self.provider.id}
        mock_ingest.return_value = {"created": 5, "errors": [], "total_received": 5}

        resp = self.client.post(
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

        resp = self.client.put(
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

        # First ingest
        resp1 = self.client.post(
            "/api/weather/ingest/",
            data=json.dumps(body),
            content_type="application/json",
            **self.api_key_header,
        )
        self.assertEqual(resp1.status_code, 200)

        # Second ingest — same data
        resp2 = self.client.post(
            "/api/weather/ingest/",
            data=json.dumps(body),
            content_type="application/json",
            **self.api_key_header,
        )
        self.assertEqual(resp2.status_code, 200)

        # Only 1 row should exist
        count = Weather.objects.filter(
            provider=self.provider, region_id=1
        ).count()
        self.assertEqual(count, 1)
