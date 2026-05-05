import json
import socket
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch
from uuid import uuid4

from django.core.management import call_command
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.exceptions import AuthenticationFailed
from rest_framework.response import Response
from rest_framework.test import APIClient, APIRequestFactory, force_authenticate
from rest_framework_simplejwt.tokens import AccessToken

from api import ingestion_service
from api.management.commands.consume_weather_ingestion import (
    decode_weather_ingestion_message,
    handle_weather_ingestion_message,
)
from api.audit import build_instance_snapshot, log_audit_event
from api.authentication import MicroserviceJWTAuthentication
from api.models import Air, AuditLog, DataProvider, Rainfall, Weather
from api.monitoring import MonitoringSummaryView
from api.views import DataProviderViewSet, IngestAPIView, MarkSyncView, WeatherViewSet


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
        self.factory = APIRequestFactory()
        self.admin_user = SimpleNamespace(
            id=str(uuid4()),
            role="Admin",
            is_authenticated=True,
            is_active=True,
        )
        citizen_id = str(uuid4())
        self.citizen_user = SimpleNamespace(
            id=citizen_id,
            pk=citizen_id,
            role="Citizen",
            is_authenticated=True,
            is_active=True,
        )
        local_government_id = str(uuid4())
        self.local_government_user = SimpleNamespace(
            id=local_government_id,
            pk=local_government_id,
            role="Local_Government",
            is_authenticated=True,
            is_active=True,
            allowed_region_ids=[1],
            allowed_provider_ids=[self.provider.id],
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

    def test_api_key_rejected_for_crud_but_allowed_for_ingest_and_mark_sync(self):
        crud_resp = self.http_client.get(
            "/api/weather/providers/",
            **self.api_key_header,
        )
        self.assertIn(crud_resp.status_code, [401, 403])

        ingest_payload = {
            "type": "WEATHER",
            "observed_at": "2026-03-14T10:00:00Z",
            "region_id": 1,
            "temp_c": 20.5,
            "humidity_pct": 50.0,
            "wind_speed_mps": 2.0,
        }
        ingest_resp = self.http_client.post(
            "/api/weather/ingest/",
            data=json.dumps(ingest_payload),
            content_type="application/json",
            **self.api_key_header,
        )
        self.assertEqual(ingest_resp.status_code, 200)

        mark_sync_resp = self.http_client.put(
            f"/api/weather/providers/{self.provider.id}/mark_sync/",
            content_type="application/json",
            **self.api_key_header,
        )
        self.assertEqual(mark_sync_resp.status_code, 200)

    def test_cookie_jwt_rejected_for_unsafe_request(self):
        request = self.factory.post("/api/weather/ingest/", {}, format="json")
        request.COOKIES["access_token"] = "cookie-token"

        with self.assertRaisesRegex(AuthenticationFailed, "Authorization Bearer token"):
            MicroserviceJWTAuthentication().authenticate(cast(Any, request))

    @patch("api.ingestion_service.ingest_payload")
    def test_ingest_with_citizen_jwt_rejected(self, mock_ingest):
        payload = {
            "type": "WEATHER",
            "observed_at": "2026-03-14T10:00:00Z",
            "region_id": 1,
            "temp_c": 20.5,
            "humidity_pct": 50.0,
            "wind_speed_mps": 2.0,
        }
        request = self.factory.post("/api/weather/ingest/", payload, format="json")
        force_authenticate(request, user=self.citizen_user)

        response = cast(Response, IngestAPIView.as_view()(request))

        self.assertEqual(response.status_code, 403)
        mock_ingest.assert_not_called()

    @patch("api.ingestion_service.ingest_payload")
    def test_ingest_with_local_government_jwt_allowed(self, mock_ingest):
        payload = {
            "type": "WEATHER",
            "observed_at": "2026-03-14T10:00:00Z",
            "region_id": 1,
            "temp_c": 20.5,
            "humidity_pct": 50.0,
            "wind_speed_mps": 2.0,
        }
        mock_ingest.return_value = {"created": 1, "errors": [], "total_received": 1}
        request = self.factory.post("/api/weather/ingest/", payload, format="json")
        force_authenticate(request, user=self.local_government_user)

        response = cast(Response, IngestAPIView.as_view()(request))

        self.assertEqual(response.status_code, 200)
        mock_ingest.assert_called_once()

    @patch("api.ingestion_service.ingest_payload")
    def test_local_government_region_outside_scope_rejected(self, mock_ingest):
        payload = {
            "type": "WEATHER",
            "observed_at": "2026-03-14T10:00:00Z",
            "region_id": 2,
            "temp_c": 20.5,
            "humidity_pct": 50.0,
            "wind_speed_mps": 2.0,
        }
        request = self.factory.post("/api/weather/ingest/", payload, format="json")
        force_authenticate(request, user=self.local_government_user)

        response = cast(Response, IngestAPIView.as_view()(request))

        self.assertEqual(response.status_code, 403)
        mock_ingest.assert_not_called()

    @patch("api.ingestion_service.ingest_payload")
    def test_local_government_provider_outside_scope_rejected(self, mock_ingest):
        other_provider = DataProvider.objects.create(
            name="Other Provider",
            api_endpoint="https://provider.example/other",
            is_active=True,
        )
        payload = {
            "payload": {
                "type": "WEATHER",
                "observed_at": "2026-03-14T10:00:00Z",
                "region_id": 1,
                "temp_c": 20.5,
                "humidity_pct": 50.0,
                "wind_speed_mps": 2.0,
            },
            "provider_id": other_provider.id,
        }
        request = self.factory.post("/api/weather/ingest/", payload, format="json")
        force_authenticate(request, user=self.local_government_user)

        response = cast(Response, IngestAPIView.as_view()(request))

        self.assertEqual(response.status_code, 403)
        mock_ingest.assert_not_called()

    def test_local_government_mark_sync_provider_outside_scope_rejected(self):
        other_provider = DataProvider.objects.create(
            name="Mark Sync Other Provider",
            api_endpoint="https://provider.example/mark-sync-other",
            is_active=True,
        )
        request = self.factory.put(
            f"/api/weather/providers/{other_provider.id}/mark_sync/",
            {},
            format="json",
        )
        force_authenticate(request, user=self.local_government_user)

        response = cast(Response, MarkSyncView.as_view()(request, id=other_provider.id))

        self.assertEqual(response.status_code, 403)

    def test_weather_read_requires_authenticated_user(self):
        request = self.factory.get("/api/weather/")

        response = cast(Response, WeatherViewSet.as_view({"get": "list"})(request))

        self.assertIn(response.status_code, [401, 403])

    def test_weather_write_denies_regular_user(self):
        request = self.factory.post(
            "/api/weather/",
            {
                "observed_at": "2026-03-14T10:00:00Z",
                "region_id": 1,
                "temp_c": "20.5",
                "humidity_pct": "50.0",
                "wind_speed_mps": "2.0",
            },
            format="json",
        )
        force_authenticate(request, user=self.citizen_user)

        response = cast(Response, WeatherViewSet.as_view({"post": "create"})(request))

        self.assertEqual(response.status_code, 403)

    def test_provider_response_does_not_expose_auth_config(self):
        DataProvider.objects.create(
            name="Secret Provider",
            api_endpoint="https://provider.example/weather",
            auth_config={"token": "provider-token"},
            is_active=True,
        )
        request = self.factory.get("/api/weather/providers/")
        force_authenticate(request, user=self.citizen_user)

        response = cast(Response, DataProviderViewSet.as_view({"get": "list"})(request))
        response.render()
        response_text = response.content.decode("utf-8")

        self.assertEqual(response.status_code, 200)
        self.assertNotIn("auth_config", response_text)
        self.assertNotIn("provider-token", response_text)

    def test_provider_write_denies_regular_user(self):
        request = self.factory.post(
            "/api/weather/providers/",
            {
                "name": "Blocked Provider",
                "api_endpoint": "https://provider.example/weather",
                "auth_config": {"token": "provider-token"},
            },
            format="json",
        )
        force_authenticate(request, user=self.citizen_user)

        response = cast(Response, DataProviderViewSet.as_view({"post": "create"})(request))

        self.assertEqual(response.status_code, 403)

    def test_audit_snapshot_and_event_redact_provider_secret(self):
        provider = DataProvider.objects.create(
            name="Audit Provider",
            api_endpoint="https://provider.example/weather",
            auth_config={"token": "provider-token"},
            is_active=True,
        )

        snapshot = build_instance_snapshot(provider)
        audit = log_audit_event(
            request=None,
            action_code="weather.provider.audit_test",
            target_entity="DataProvider",
            target_id=provider.id,
            changes_json={"after": snapshot, "api_key": "secret-value"},
        )

        self.assertEqual(audit.changes_json["after"]["auth_config"], "[REDACTED]")
        self.assertEqual(audit.changes_json["api_key"], "[REDACTED]")
        self.assertNotIn("provider-token", json.dumps(audit.changes_json))

    def test_invalid_region_filter_returns_bad_request(self):
        request = self.factory.get("/api/weather/?region_id=abc")
        force_authenticate(request, user=self.citizen_user)

        response = cast(Response, WeatherViewSet.as_view({"get": "list"})(request))

        self.assertEqual(response.status_code, 400)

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

    @patch("api.ingestion_service.ingest_from_url")
    def test_source_url_audit_is_sanitized(self, mock_ingest_from_url):
        mock_ingest_from_url.return_value = {"created": 1, "errors": [], "total_received": 1}
        source_url = (
            "https://provider.example/data?api_key=secret&city=hanoi&token=jwt"
            "&password=pw&auth_header=bearer#secret-fragment"
        )
        body = {"source_url": source_url, "provider_id": self.provider.id}

        resp = self.http_client.post(
            "/api/weather/ingest/",
            data=json.dumps(body),
            content_type="application/json",
            **self.api_key_header,
        )

        self.assertEqual(resp.status_code, 200)
        audit = AuditLog.objects.filter(action_code="weather.ingest.url").latest("created_at")
        sanitized_url = audit.changes_json["source_url"]
        self.assertIn("api_key=%5BREDACTED%5D", sanitized_url)
        self.assertIn("token=%5BREDACTED%5D", sanitized_url)
        self.assertIn("password=%5BREDACTED%5D", sanitized_url)
        self.assertIn("auth_header=%5BREDACTED%5D", sanitized_url)
        self.assertIn("city=hanoi", sanitized_url)
        self.assertNotIn("secret", sanitized_url)
        self.assertNotIn("secret-fragment", sanitized_url)

    def test_ingestion_max_records_returns_bad_request(self):
        records = [
            {
                "type": "WEATHER",
                "observed_at": "2026-03-14T10:00:00Z",
                "region_id": 1,
                "temp_c": 20.5,
                "humidity_pct": 50.0,
                "wind_speed_mps": 2.0,
            }
            for _ in range(1001)
        ]

        resp = self.http_client.post(
            "/api/weather/ingest/",
            data=json.dumps(records),
            content_type="application/json",
            **self.api_key_header,
        )

        self.assertEqual(resp.status_code, 400)
        self.assertIn("maximum record limit", resp.json()["detail"])

    def test_ingestion_errors_do_not_echo_raw_record(self):
        record = {"not_a_secret": "visible", "password": "raw-secret"}

        result = ingestion_service.ingest_payload([record], provider_info={"id": self.provider.id})

        self.assertEqual(result["created"], 0)
        self.assertEqual(result["errors"][0]["index"], 0)
        self.assertIn("message", result["errors"][0])
        self.assertNotIn("record", result["errors"][0])
        self.assertNotIn("raw-secret", json.dumps(result["errors"]))

    def test_ingestion_errors_are_capped(self):
        result = ingestion_service.ingest_payload(["bad-record"] * 51)

        self.assertEqual(len(result["errors"]), 50)
        self.assertEqual(result["error_count"], 51)
        self.assertTrue(result["errors_truncated"])

    # ---------------------------------------------------------------
    # Duplicate handling (integration — hits real DB)
    # ---------------------------------------------------------------
    def test_ingest_duplicate_skipped(self):
        """
        POST the same weather record twice. The second should be silently
        skipped by the weather upsert path.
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

        self.provider.refresh_from_db()
        first_last_sync_at = self.provider.last_sync_at

        resp2 = self.http_client.post(
            "/api/weather/ingest/",
            data=json.dumps(body),
            content_type="application/json",
            **self.api_key_header,
        )
        self.assertEqual(resp2.status_code, 200)

        self.provider.refresh_from_db()
        count = Weather.objects.filter(provider=self.provider, region_id=1).count()
        self.assertEqual(count, 1)
        self.assertEqual(resp1.json()["created"], 1)
        self.assertEqual(resp2.json()["created"], 0)
        self.assertEqual(self.provider.last_sync_at, first_last_sync_at)

    def test_ingest_weather_and_uv_updates_same_record(self):
        observed_at = "2026-03-19T12:00:00Z"
        weather_record = {
            "type": "WEATHER",
            "observed_at": observed_at,
            "region_id": 1,
            "temp_c": 28.5,
            "humidity_pct": 65.0,
            "wind_speed_mps": 3.2,
        }
        uv_record = {
            "type": "WEATHER",
            "observed_at": observed_at,
            "region_id": 1,
            "uv": 7.4,
        }

        first_result = ingestion_service.ingest_payload(
            weather_record,
            provider_info={"id": self.provider.id},
        )
        second_result = ingestion_service.ingest_payload(
            uv_record,
            provider_info={"id": self.provider.id},
        )

        self.assertEqual(first_result["created"], 1)
        self.assertEqual(second_result["created"], 0)
        self.assertEqual(Weather.objects.filter(provider=self.provider, region_id=1).count(), 1)

        weather = Weather.objects.get(provider=self.provider, region_id=1)
        self.assertEqual(weather.temp_c, Decimal("28.50"))
        self.assertEqual(weather.humidity_pct, Decimal("65.00"))
        self.assertEqual(weather.wind_speed_mps, Decimal("3.20"))
        self.assertEqual(weather.uv, Decimal("7.40"))

    def test_ingestion_validation_rejects_invalid_values_and_preserves_zero(self):
        future_time = timezone.now() + timedelta(minutes=10)
        invalid_record = {
            "type": "WEATHER",
            "observed_at": future_time.isoformat(),
            "region_id": 1,
            "location_lat": 91,
            "location_lon": 181,
            "temp_c": 0,
            "humidity_pct": 101,
            "wind_speed_mps": -1,
        }
        valid_zero_record = {
            "type": "WEATHER",
            "observed_at": "2026-03-19T12:00:00Z",
            "region_id": 1,
            "location_lat": 0,
            "location_lon": 0,
            "temp_c": 0,
            "humidity_pct": 0,
            "wind_speed_mps": 0,
            "wind_dir_deg": 0,
            "uv": 0,
        }

        invalid_instance, invalid_error = ingestion_service.parse_and_prepare_instance(
            invalid_record,
            self.provider,
        )
        valid_instance, valid_error = ingestion_service.parse_and_prepare_instance(
            valid_zero_record,
            self.provider,
        )

        self.assertIsNone(invalid_instance)
        self.assertIsNotNone(invalid_error)
        self.assertIsNotNone(valid_instance)
        self.assertIsNone(valid_error)
        self.assertEqual(valid_instance.temp_c, 0)
        self.assertEqual(valid_instance.humidity_pct, 0)
        self.assertEqual(valid_instance.wind_speed_mps, 0)

    @override_settings(WEATHER_INGEST_SOURCE_URL_ALLOWED_HOSTS=[])
    def test_source_url_ingestion_disabled_without_allowlist(self):
        with self.assertRaisesRegex(
            ingestion_service.IngestionError,
            "source_url host is not allowed",
        ):
            ingestion_service.ingest_from_url("https://api.openweathermap.org/data.json")

    @override_settings(WEATHER_INGEST_SOURCE_URL_ALLOWED_HOSTS=["api.openweathermap.org"])
    def test_source_url_ingestion_rejects_private_resolved_ip(self):
        with patch("api.ingestion_service.socket.getaddrinfo") as mock_getaddrinfo:
            mock_getaddrinfo.return_value = [
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))
            ]

            with self.assertRaisesRegex(
                ingestion_service.IngestionError,
                "source_url host does not resolve to a public IP",
            ):
                ingestion_service.ingest_from_url("https://api.openweathermap.org/data.json")


class WeatherIngestionKafkaConsumerTests(TestCase):
    def test_envelope_maps_provider_id_and_records_to_ingest_payload(self):
        raw_message = json.dumps(
            {
                "event_id": "evt-weather-1",
                "event_type": "weather.ingest.normalized",
                "provider_id": 7,
                "data_type": "WEATHER",
                "source": "nifi",
                "occurred_at": "2026-03-14T10:00:00Z",
                "records": [
                    {
                        "region_id": 1,
                        "temp_c": 20.5,
                        "humidity_pct": 50.0,
                        "wind_speed_mps": 2.0,
                    }
                ],
            }
        ).encode("utf-8")
        calls = []

        def fake_ingest(payload, provider_info=None):
            calls.append((payload, provider_info))
            return {"created": 1, "errors": [], "total_received": 1}

        should_commit = handle_weather_ingestion_message(raw_message, ingest_func=fake_ingest)

        self.assertTrue(should_commit)
        self.assertEqual(len(calls), 1)
        payload, provider_info = calls[0]
        self.assertEqual(provider_info, {"id": 7})
        self.assertEqual(payload[0]["type"], "WEATHER")
        self.assertEqual(payload[0]["observed_at"], "2026-03-14T10:00:00Z")
        self.assertEqual(payload[0]["region_id"], 1)

    def test_invalid_envelope_returns_commit_without_calling_ingest(self):
        calls = []
        raw_message = json.dumps({"event_id": "bad-event", "records": {"bad": "shape"}})

        def fake_ingest(payload, provider_info=None):
            calls.append((payload, provider_info))
            return {"created": 0, "errors": [], "total_received": 0}

        should_commit = handle_weather_ingestion_message(raw_message, ingest_func=fake_ingest)

        self.assertTrue(should_commit)
        self.assertEqual(calls, [])

    def test_legacy_payload_list_is_supported(self):
        raw_message = json.dumps(
            [
                {
                    "type": "AIR",
                    "observed_at": "2026-03-14T10:00:00Z",
                    "region_id": 1,
                    "aqi": 42,
                    "pm2_5": 12.5,
                    "pm10": 20.0,
                }
            ]
        )

        payload, provider_info, event_id = decode_weather_ingestion_message(raw_message)

        self.assertEqual(event_id, "unknown")
        self.assertIsNone(provider_info)
        self.assertEqual(payload[0]["type"], "AIR")

    def test_command_startup_check_does_not_require_kafka(self):
        call_command("consume_weather_ingestion", max_messages=0)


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

    @override_settings(MONITORING_SERVICE_TOKEN="service-token")
    def test_monitoring_summary_accepts_service_token(self):
        client = APIClient()

        response = cast(
            Response,
            client.get(
                self.url,
                HTTP_AUTHORIZATION="Bearer service-token",
            ),
        )

        self.assertEqual(response.status_code, 200)
        response_data = cast(dict[str, Any], response.data)
        self.assertEqual(response_data["service_name"], "weather-service")

    def test_monitoring_summary_accepts_admin_jwt(self):
        token = AccessToken()
        token["user_id"] = str(uuid4())
        token["role"] = "Admin"
        client = APIClient()

        response = cast(
            Response,
            client.get(
                self.url,
                HTTP_AUTHORIZATION=f"Bearer {token}",
            ),
        )

        response_data = cast(dict[str, Any], response.data)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response_data["service_name"], "weather-service")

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
        self.assertTrue(
            data["health"]["dependencies"]["object_storage"]["bucket_configured"]
        )
        self.assertTrue(
            data["health"]["dependencies"]["object_storage"]["endpoint_configured"]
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
        self.assertEqual(data["ingestion_summary"]["recent_ingestion_count"], 1)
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
            {
                "code": "summary_aggregation_failed",
                "message": "Monitoring summary aggregation failed.",
            },
        )
        self.assertEqual(data["last_updated_at"], None)
        mock_build_monitoring_sections.assert_called_once()
