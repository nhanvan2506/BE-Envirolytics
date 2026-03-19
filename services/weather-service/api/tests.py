import json
from unittest.mock import patch

from django.test import Client, TestCase


class APITests(TestCase):
    """
    Basic integration-style tests for the weather-service API endpoints.

    These tests assume the app's urls are mounted at /api/weather/ as per
    services/weather-service/apps/urls.py.
    """

    def setUp(self):
        self.client = Client()

    def test_health_check(self):
        """
        GET /api/weather/health/ should return 200 with {"status": "ok"}.
        """
        resp = self.client.get("/api/weather/health/")
        self.assertEqual(resp.status_code, 200)
        # Use resp.json() for convenience (Django returns JSON when Response used)
        self.assertEqual(resp.json(), {"status": "ok"})

    @patch("api.ingestion_service.ingest_payload")
    def test_ingest_single_weather(self, mock_ingest):
        """
        POST a single weather record to /api/weather/ingest/ and ensure the
        ingestion service is called and the endpoint returns the expected summary.
        The actual DB interaction is patched out.
        """
        payload = {
            "type": "WEATHER",
            "observed_at": "2026-03-14T10:00:00Z",
            "region_id": 1,
            "temp_c": 20.5,
            "humidity_pct": 50.0,
            "wind_speed_mps": 2.0,
        }

        # Mock the ingestion service response to avoid hitting DB
        mock_ingest.return_value = {"created": 1, "errors": [], "total_received": 1}

        resp = self.client.post(
            "/api/weather/ingest/",
            data=json.dumps(payload),
            content_type="application/json",
        )

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json().get("created"), 1)
        mock_ingest.assert_called_once()
