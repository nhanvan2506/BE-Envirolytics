import json
import os
from datetime import timedelta
from io import BytesIO
from uuid import uuid4
from unittest.mock import Mock, patch

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.core.management.base import SystemCheckError
from django.db import ProgrammingError
from django.test import Client, TestCase, override_settings
from django.test.utils import isolate_apps
from django.urls import resolve, reverse
from django.utils import timezone
from PIL import Image
from rest_framework.exceptions import ValidationError
from rest_framework.test import APIRequestFactory, force_authenticate
from rest_framework_simplejwt.tokens import AccessToken

from api.models import (
    Agency,
    AuditLog,
    AuthAnalyticsSnapshot,
    User,
    UserSession,
    VerifyToken,
)
from api.security import should_enforce_csrf
from api.token_utils import create_email_verify_token, create_password_reset_token
from shared.kafka_config import (
    get_kafka_audit_hmac_secret,
    get_kafka_bootstrap_servers,
    sign_kafka_audit_payload,
    validate_kafka_audit_hmac_configuration,
)
from api.views import (
    AgencyListCreateView,
    AgencyLogoUploadView,
    AgencyRetrieveUpdateView,
    AgencyVerifyView,
    AuditLogListView,
    UserAvatarUploadView,
    UserListCreateView,
    UserProfileUpdateView,
    get_user_name,
    UserRetrieveUpdateDestroyView,
)
from api.monitoring import (
    ANALYTICS_SNAPSHOT_KEY,
    ANALYTICS_SNAPSHOT_WINDOW,
    AdminCentralizedLogsView,
    AdminDashboardSummaryView,
    AdminLogsSummaryView,
    AdminSecuritySummaryView,
    FeedbackModerationSummaryView,
    PipelineMonitoringSummaryView,
    ServiceManagementSummaryView,
    ServiceRateLimitView,
    ServiceStatusView,
    UserAdministrationSummaryView,
    _build_admin_response_envelope,
    _build_forwarded_auth_headers,
    build_admin_centralized_logs_payload,
    build_admin_dashboard_summary,
    build_admin_logs_summary,
    build_admin_security_summary,
    build_auth_dashboard_analytics_summary,
    build_feedback_moderation_summary,
    build_pipeline_monitoring_summary,
    build_system_service_management_summary,
    build_user_administration_summary,
    refresh_auth_analytics_snapshot,
)
from api.audit import hash_audit_identifier
from api.monitoring.utils import _validate_internal_url


def build_png_bytes(width=1, height=1):
    buffer = BytesIO()
    Image.new("RGB", (width, height), color=(255, 255, 255)).save(buffer, format="PNG")
    return buffer.getvalue()


def build_valid_tiny_png_bytes():
    return build_png_bytes()

class AuthDashboardAnalyticsTests(TestCase):
    def setUp(self):
        self.factory = APIRequestFactory()
        now = timezone.now()
        self.admin_user = User.objects.create_user(
            username="admin_user",
            email="admin@example.com",
            password="Strongpass123!",
            first_name="Admin",
            last_name="User",
            phone="0123456789",
            region_id=1,
            role=User.Role.ADMIN,
            status=User.Status.ACTIVE,
        )
        self.gov_user = User.objects.create_user(
            username="gov_user",
            email="gov@example.com",
            password="Strongpass123!",
            first_name="Gov",
            last_name="User",
            phone="0123456790",
            region_id=2,
            role=User.Role.LOCAL_GOV,
            status=User.Status.ACTIVE,
        )

        self.admin_user.last_login = now - timedelta(minutes=5)
        self.admin_user.save(update_fields=["last_login", "updated_at"])

        self.gov_user.last_login = now - timedelta(minutes=4)
        self.gov_user.save(update_fields=["last_login", "updated_at"])

        AuditLog.objects.create(
            actor_id=self.admin_user.id,
            action_code="auth.login.success",
            target_entity="UserSession",
            target_id=str(self.admin_user.id),
            changes_json={"result": {"after": "authenticated"}},
            ip_address="10.0.0.1",
        )
        AuditLog.objects.create(
            actor_id=self.gov_user.id,
            action_code="auth.login.success",
            target_entity="UserSession",
            target_id=str(self.gov_user.id),
            changes_json={"result": {"after": "authenticated"}},
            ip_address="10.0.0.2",
        )
        AuditLog.objects.create(
            action_code="auth.login.failure",
            target_entity="UserSession",
            target_id="unknown.user",
            changes_json={"result": {"after": "failed"}},
            ip_address="203.0.113.10",
        )
        AuditLog.objects.create(
            actor_id=self.admin_user.id,
            action_code="auth.logout",
            target_entity="UserSession",
            target_id=str(self.admin_user.id),
            changes_json={"result": {"after": "logged_out"}},
            ip_address="10.0.0.1",
        )

    def _mock_prometheus_query(self, query):
        if "django_http_requests_total_by_method_total" in query and "rate" in query:
            return [{"value": [0, "0.25"]}]
        if "django_http_requests_total_by_method_total" in query:
            return [{"value": [0, "120"]}]
        if "topk" in query:
            return [
                {"metric": {"status": "500"}, "value": [0, "3"]},
                {"metric": {"status": "404"}, "value": [0, "2"]},
            ]
        if "django_http_responses_total_by_status_total" in query:
            return [{"value": [0, "5"]}]
        return []

    @override_settings(MONITORING_SERVICE_TOKEN="")
    def test_monitoring_forwarded_headers_do_not_forward_user_authorization_or_cookie(self):
        request = self.factory.get(
            "/api/auth/admin/dashboard/",
            HTTP_AUTHORIZATION="Bearer user-jwt",
            HTTP_COOKIE="access_token=user-cookie; csrftoken=csrf",
        )

        headers = _build_forwarded_auth_headers(request)

        self.assertEqual(headers, {"Accept": "application/json"})

    @override_settings(MONITORING_SERVICE_TOKEN="service-token")
    def test_monitoring_forwarded_headers_use_configured_service_token(self):
        request = self.factory.get(
            "/api/auth/admin/dashboard/",
            HTTP_AUTHORIZATION="Bearer user-jwt",
            HTTP_COOKIE="access_token=user-cookie",
        )

        headers = _build_forwarded_auth_headers(request)

        self.assertEqual(
            headers,
            {
                "Accept": "application/json",
                "Authorization": "Bearer service-token",
            },
        )

    def test_monitoring_url_validation_rejects_untrusted_metadata_endpoint(self):
        with self.assertRaises(ValueError):
            _validate_internal_url(
                "http://169.254.169.254/latest/meta-data/",
                allowlist_setting="ADMIN_MONITORING_ALLOWED_URLS",
                default_allowlist=set(),
            )

    def test_remote_audit_log_fetch_rejects_untrusted_metadata_endpoint(self):
        from api.monitoring.logs_viewer import _fetch_remote_audit_logs

        entry = _fetch_remote_audit_logs(
            {
                "service_name": "campaign-service",
                "service_domain": "campaign",
                "audit_logs_url": "http://169.254.169.254/latest/meta-data/",
            }
        )

        self.assertFalse(entry["available"])
        self.assertEqual(entry["error"]["code"], "remote_endpoint_not_allowed")


    def test_monitoring_common_facade_exports_public_api(self):
        from api.monitoring.common import build_auth_monitoring_summary, build_admin_dashboard_summary

        self.assertTrue(callable(build_auth_monitoring_summary))
        self.assertTrue(callable(build_admin_dashboard_summary))

    def test_monitoring_utils_remains_pure(self):
        from pathlib import Path

        utils_source = Path("api/monitoring/utils.py").read_text()
        blocked_tokens = ("from ..models", "import requests", "import httpx", "urlopen", "connection")
        for blocked_token in blocked_tokens:
            self.assertNotIn(blocked_token, utils_source)

    @override_settings(PROMETHEUS_URL="http://169.254.169.254:9090")
    def test_prometheus_query_rejects_untrusted_endpoint(self):
        from api.monitoring.common import _query_prometheus

        with self.assertRaises(ValueError):
            _query_prometheus("up")

    @patch("api.monitoring.analytics.auth_stats._query_prometheus")
    def test_build_auth_dashboard_analytics_summary_uses_live_metrics(self, mock_query_prometheus):
        mock_query_prometheus.side_effect = self._mock_prometheus_query
        analytics = build_auth_dashboard_analytics_summary()

        self.assertEqual(analytics["status"], "healthy")
        self.assertEqual(
            analytics["online_users"]["estimated_from"],
            "user.last_login_with_recent_logout_suppression",
        )
        self.assertEqual(analytics["online_users"]["approximate_online_users"], 1)
        self.assertEqual(analytics["online_users"]["users_by_role"]["admin"], 0)
        self.assertEqual(
            analytics["online_users"]["users_by_role"]["local_government"],
            1,
        )
        self.assertEqual(
            analytics["usage_metrics"]["windows"]["24h"]["authentication"]["login_success_count"],
            2,
        )
        self.assertEqual(
            analytics["usage_metrics"]["windows"]["24h"]["authentication"]["logout_count"],
            1,
        )
        self.assertEqual(
            analytics["login_summary"]["windows"]["24h"]["failure_count"],
            1,
        )
        self.assertEqual(analytics["request_metrics"]["status"], "healthy")
        self.assertEqual(analytics["request_metrics"]["source"], "prometheus")
        self.assertEqual(analytics["request_metrics"]["total_requests"], 120)
        self.assertEqual(analytics["request_metrics"]["request_rate_per_minute"], 0.25)
        self.assertEqual(analytics["error_metrics"]["status"], "healthy")
        self.assertEqual(analytics["error_metrics"]["source"], "prometheus")
        self.assertEqual(analytics["error_metrics"]["total_errors"], 5)
        self.assertEqual(analytics["error_metrics"]["error_rate"], 0.0417)
        self.assertEqual(analytics["error_metrics"]["top_error_codes"], ["500", "404"])
        self.assertFalse(analytics["snapshot"]["available"])

    @patch("api.monitoring.analytics.auth_stats._query_prometheus")
    def test_refresh_auth_analytics_snapshot_persists_dashboard_payload(self, mock_query_prometheus):
        mock_query_prometheus.side_effect = self._mock_prometheus_query
        snapshot = refresh_auth_analytics_snapshot()

        self.assertEqual(snapshot.snapshot_key, ANALYTICS_SNAPSHOT_KEY)
        self.assertEqual(snapshot.window_label, ANALYTICS_SNAPSHOT_WINDOW)
        self.assertTrue(
            AuthAnalyticsSnapshot.objects.filter(
                snapshot_key=ANALYTICS_SNAPSHOT_KEY,
                window_label=ANALYTICS_SNAPSHOT_WINDOW,
            ).exists()
        )

        analytics = build_auth_dashboard_analytics_summary()
        self.assertTrue(analytics["snapshot"]["available"])
        self.assertEqual(
            analytics["snapshot"]["snapshot_key"],
            ANALYTICS_SNAPSHOT_KEY,
        )
        self.assertEqual(
            analytics["online_users"]["approximate_online_users"],
            snapshot.payload_json["online_users"]["approximate_online_users"],
        )

    @patch("api.monitoring.analytics.auth_stats._query_prometheus")
    def test_build_admin_dashboard_summary_exposes_auth_analytics_payload(self, mock_query_prometheus):
        mock_query_prometheus.side_effect = self._mock_prometheus_query
        refresh_auth_analytics_snapshot()

        summary = build_admin_dashboard_summary()

        self.assertIn("generated_at", summary)
        self.assertIn("stale_after", summary)
        self.assertIn("partial_data", summary)
        self.assertIn("unavailable_dependencies", summary)
        self.assertIn("data", summary)
        self.assertIn("analytics", summary["data"])
        self.assertIn("online_users", summary["data"]["analytics"])
        self.assertIn("security_alerts", summary["data"]["analytics"])
        self.assertEqual(
            summary["data"]["analytics"]["request_metrics"]["status"],
            "healthy",
        )
        self.assertEqual(summary["generated_at"], summary["data"]["generated_at"])
        self.assertTrue(summary["partial_data"])

class AdminSummaryContractTests(TestCase):
    def setUp(self):
        self.factory = APIRequestFactory()
        self.now = timezone.now()

        self.admin_user = User.objects.create_user(
            username="admin_summary",
            email="admin-summary@example.com",
            password="Strongpass123!",
            first_name="Admin",
            last_name="Summary",
            phone="0123456781",
            region_id=1,
            role=User.Role.ADMIN,
            status=User.Status.ACTIVE,
        )
        self.gov_user = User.objects.create_user(
            username="gov_summary",
            email="gov-summary@example.com",
            password="Strongpass123!",
            first_name="Gov",
            last_name="Summary",
            phone="0123456782",
            region_id=2,
            role=User.Role.LOCAL_GOV,
            status=User.Status.ACTIVE,
        )
        self.civilian_user = User.objects.create_user(
            username="civil_summary",
            email="civil-summary@example.com",
            password="Strongpass123!",
            first_name="Civil",
            last_name="Summary",
            phone="0123456783",
            region_id=4,
            role=User.Role.CIVILIAN,
            status=User.Status.SUSPENDED,
        )
        self.inactive_user = User.objects.create_user(
            username="inactive_summary",
            email="inactive-summary@example.com",
            password="Strongpass123!",
            first_name="Inactive",
            last_name="Summary",
            phone="0123456784",
            region_id=4,
            role=User.Role.CIVILIAN,
            status=User.Status.INACTIVE,
        )

        User.objects.filter(id=self.inactive_user.id).update(
            created_at=self.now - timedelta(days=10)
        )
        User.objects.filter(id=self.gov_user.id).update(
            locked_until=self.now + timedelta(hours=2)
        )

    def _centralized_logs_request(self, query_string=""):
        separator = "&" if query_string else ""
        path = (
            "/api/auth/admin/logs/centralized/?"
            f"start_date={(self.now - timedelta(days=1)).isoformat()}"
            f"&end_date={(self.now + timedelta(days=1)).isoformat()}"
            f"{separator}{query_string}"
        )
        request = self.factory.get(path)
        force_authenticate(request, user=self.admin_user)
        return request

    def _created_to_only_logs_request(self, query_string=""):
        separator = "&" if query_string else ""
        path = (
            "/api/auth/admin/logs/centralized/?"
            f"created_from={(self.now - timedelta(days=1)).isoformat()}"
            f"&created_to={(self.now + timedelta(days=1)).isoformat()}"
            f"{separator}{query_string}"
        )
        request = self.factory.get(path)
        force_authenticate(request, user=self.admin_user)
        return request

    def _assert_admin_envelope(self, payload):
        self.assertIn("status", payload)
        self.assertIn("generated_at", payload)
        self.assertIn("stale_after", payload)
        self.assertIn("partial_data", payload)
        self.assertIn("unavailable_dependencies", payload)
        self.assertIn("data", payload)
        self.assertEqual(payload["status"], payload["data"]["status"])
        self.assertEqual(payload["generated_at"], payload["data"]["generated_at"])

    def _build_remote_service_summary_entry(self, service_name):
        service_map = {
            "campaign-service": {
                "service_domain": "campaign",
                "usage_counters": {
                    "campaigns": 11,
                    "activities": 23,
                    "participants": 89,
                },
                "domain_counts": {},
                "data_freshness": {
                    "status": "healthy",
                    "last_sync_at": "2026-04-07T16:54:00Z",
                    "age_seconds": 360,
                    "is_stale": False,
                    "stale_threshold_seconds": 3600,
                    "source": "test_fixture",
                },
                "ingestion_summary": {
                    "status": "healthy",
                    "total_records_ingested": 123,
                    "recent_ingestion_count": 11,
                    "recent_received_count": 11,
                    "recent_failed_record_count": 0,
                    "recent_job_count": 2,
                    "activity_window_hours": 24,
                    "window_started_at": "2026-04-06T17:00:00Z",
                    "window_ended_at": "2026-04-07T17:00:00Z",
                    "latest_job_at": "2026-04-07T16:54:00Z",
                    "source": "test_fixture",
                },
                "quality_summary": {
                    "status": "healthy",
                    "flagged_count": 0,
                    "flagged_records_by_type": {},
                    "quality_flags_by_value": {},
                    "records_missing_quality_flag": 0,
                    "source": "test_fixture",
                },
            },
            "feedback-service": {
                "service_domain": "feedback",
                "usage_counters": {
                    "feedback_items": 8,
                },
                "domain_counts": {
                    "moderation_state": {
                        "pending": 2,
                        "moderated": 6,
                    }
                },
                "data_freshness": {
                    "status": "healthy",
                    "last_sync_at": "2026-04-07T16:56:00Z",
                    "age_seconds": 240,
                    "is_stale": False,
                    "stale_threshold_seconds": 3600,
                    "source": "test_fixture",
                },
                "ingestion_summary": {
                    "status": "healthy",
                    "total_records_ingested": 8,
                    "recent_ingestion_count": 6,
                    "recent_received_count": 6,
                    "recent_failed_record_count": 0,
                    "recent_job_count": 1,
                    "activity_window_hours": 24,
                    "window_started_at": "2026-04-06T17:00:00Z",
                    "window_ended_at": "2026-04-07T17:00:00Z",
                    "latest_job_at": "2026-04-07T16:56:00Z",
                    "source": "test_fixture",
                },
                "quality_summary": {
                    "status": "healthy",
                    "flagged_count": 1,
                    "flagged_records_by_type": {"feedback": 1},
                    "quality_flags_by_value": {"pending_review": 1},
                    "records_missing_quality_flag": 0,
                    "source": "test_fixture",
                },
            },
            "weather-service": {
                "service_domain": "weather",
                "usage_counters": {
                    "providers": 3,
                    "active_providers": 2,
                },
                "domain_counts": {
                    "provider_sync_state": {
                        "synced": 2,
                    },
                    "quality_flags_by_value": {
                        "passed": 28,
                        "flagged": 2,
                    },
                },
                "data_freshness": {
                    "status": "healthy",
                    "last_sync_at": "2026-04-07T16:58:00Z",
                    "age_seconds": 120,
                    "is_stale": False,
                    "stale_threshold_seconds": 21600,
                    "source": "provider_sync_and_record_ingestion_markers",
                },
                "ingestion_summary": {
                    "status": "healthy",
                    "total_records_ingested": 30,
                    "recent_ingestion_count": 3,
                    "recent_received_count": 3,
                    "recent_failed_record_count": 0,
                    "recent_job_count": 1,
                    "activity_window_hours": 24,
                    "window_started_at": "2026-04-06T17:00:00Z",
                    "window_ended_at": "2026-04-07T17:00:00Z",
                    "latest_job_at": "2026-04-07T16:58:00Z",
                    "source": "weather_ingestion_audit_logs",
                },
                "quality_summary": {
                    "status": "healthy",
                    "flagged_count": 2,
                    "flagged_records_by_type": {
                        "weather": 1,
                        "air": 1,
                        "rainfall": 0,
                    },
                    "quality_flags_by_value": {
                        "passed": 28,
                        "flagged": 2,
                    },
                    "records_missing_quality_flag": 0,
                    "source": "weather_quality_indicators",
                },
            },
            "forecast-service": {
                "service_domain": "forecast",
                "usage_counters": {
                    "prediction_records": 14,
                    "supported_province_count": 4,
                    "latest_model_available": 1,
                    "available_models": 2,
                },
                "domain_counts": {
                    "model_inventory": {
                        "available_models": 2,
                        "supported_province_count": 4,
                    },
                },
                "data_freshness": {
                    "status": "healthy",
                    "last_sync_at": "2026-04-07T16:59:00Z",
                    "age_seconds": 60,
                    "is_stale": False,
                    "stale_threshold_seconds": 86400,
                    "source": "prediction_records",
                },
                "ingestion_summary": {
                    "status": "healthy",
                    "total_records_ingested": 14,
                    "recent_ingestion_count": 14,
                    "recent_received_count": 14,
                    "recent_failed_record_count": 0,
                    "recent_job_count": None,
                    "activity_window_hours": 24,
                    "window_started_at": "2026-04-06T17:00:00Z",
                    "window_ended_at": "2026-04-07T17:00:00Z",
                    "latest_job_at": "2026-04-07T16:59:00Z",
                    "source": "prediction_records",
                },
                "quality_summary": {
                    "status": "unknown",
                    "flagged_count": None,
                    "flagged_records_by_type": {},
                    "quality_flags_by_value": {},
                    "records_missing_quality_flag": None,
                    "source": "telemetry_not_configured",
                },
            },
            "solutions-service": {
                "service_domain": "solutions",
                "usage_counters": {
                    "recommendation_requests": 12,
                    "completed_requests": 9,
                    "stored_recommendation_cards": 21,
                },
                "domain_counts": {},
                "data_freshness": {
                    "status": "healthy",
                    "last_sync_at": "2026-04-07T16:57:00Z",
                    "age_seconds": 180,
                    "is_stale": False,
                    "stale_threshold_seconds": 3600,
                    "source": "test_fixture",
                },
                "ingestion_summary": {
                    "status": "healthy",
                    "total_records_ingested": 21,
                    "recent_ingestion_count": 9,
                    "recent_received_count": 9,
                    "recent_failed_record_count": 0,
                    "recent_job_count": 2,
                    "activity_window_hours": 24,
                    "window_started_at": "2026-04-06T17:00:00Z",
                    "window_ended_at": "2026-04-07T17:00:00Z",
                    "latest_job_at": "2026-04-07T16:57:00Z",
                    "source": "test_fixture",
                },
                "quality_summary": {
                    "status": "healthy",
                    "flagged_count": 0,
                    "flagged_records_by_type": {},
                    "quality_flags_by_value": {},
                    "records_missing_quality_flag": 0,
                    "source": "test_fixture",
                },
            },
        }
        service_payload = service_map[service_name]
        service_domain = service_payload["service_domain"]

        return {
            "service_name": service_name,
            "service_domain": service_domain,
            "available": True,
            "reachability": "reachable",
            "health_state": "healthy",
            "status": "healthy",
            "summary": {
                "service_name": service_name,
                "service_identity": {
                    "service_name": service_name,
                    "service_domain": service_domain,
                },
                "status": "healthy",
                "health": {
                    "status": "healthy",
                    "dependencies": {
                        "database": {
                            "status": "healthy",
                            "latency_ms": 4.2,
                        }
                    },
                },
                "usage_counters": service_payload["usage_counters"],
                "domain_counts": service_payload["domain_counts"],
                "data_freshness": service_payload["data_freshness"],
                "ingestion_summary": service_payload["ingestion_summary"],
                "quality_summary": service_payload["quality_summary"],
                "uptime": {
                    "uptime_seconds": 86400,
                    "started_at": "2026-04-06T17:00:00Z",
                    "source": "process_start_time",
                },
                "issues": {
                    "errors": [],
                    "warnings": [],
                },
                "last_updated_at": "2026-04-07T16:55:00Z",
                "generated_at": "2026-04-07T17:00:00Z",
            },
            "error": None,
            "latency_ms": 12.5,
            "fetched_at": "2026-04-07T17:00:01Z",
            "source": "remote_monitoring_summary",
        }

    def test_build_admin_response_envelope_deduplicates_issues_and_prunes_empty_values(self):
        envelope = _build_admin_response_envelope(
            {
                "status": "healthy",
                "overview": {
                    "zero_count": 0,
                    "feature_enabled": False,
                    "empty_string": "",
                    "empty_object": {},
                    "empty_list": [],
                    "placeholder": "Unavailable",
                },
                "issues": {
                    "errors": [],
                    "warnings": [
                        {
                            "code": "shared_warning",
                            "message": "Shared warning",
                            "service_name": "weather-service",
                            "details": {
                                "source": "first",
                            },
                        },
                        {
                            "issue_code": "shared_warning",
                            "message": "Shared warning",
                            "service_name": "campaign-service",
                            "details": {
                                "source": "second",
                            },
                        },
                        {
                            "code": "distinct_warning",
                            "message": "Distinct warning",
                            "service_name": "feedback-service",
                        },
                    ],
                },
            },
            status="healthy",
            generated_at=self.now,
            stale_after_delta=timedelta(minutes=5),
            partial_data=False,
            unavailable_dependencies=[],
        )

        self._assert_admin_envelope(envelope)
        self.assertEqual(envelope["data"]["overview"]["zero_count"], 0)
        self.assertFalse(envelope["data"]["overview"]["feature_enabled"])
        self.assertNotIn("empty_string", envelope["data"]["overview"])
        self.assertNotIn("empty_object", envelope["data"]["overview"])
        self.assertNotIn("empty_list", envelope["data"]["overview"])
        self.assertNotIn("placeholder", envelope["data"]["overview"])
        self.assertEqual(len(envelope["issues"]["warnings"]), 2)

        shared_warning = next(
            warning
            for warning in envelope["issues"]["warnings"]
            if warning["code"] == "shared_warning"
        )
        self.assertEqual(
            shared_warning["affected_services"],
            ["campaign-service", "weather-service"],
        )
        self.assertEqual(shared_warning["message"], "Shared warning")
        self.assertEqual(shared_warning["details"]["source"], "first")

    def test_build_user_administration_summary_returns_safe_counts(self):
        summary = build_user_administration_summary(self.now)

        self.assertEqual(summary["status"], "healthy")
        self.assertEqual(summary["totals"]["total_users"], 4)
        self.assertEqual(summary["totals"]["active_users"], 2)
        self.assertEqual(summary["totals"]["inactive_users"], 1)
        self.assertEqual(summary["totals"]["suspended_users"], 1)
        self.assertEqual(summary["totals"]["locked_users"], 1)
        self.assertEqual(summary["counts_by_role"]["admin"], 1)
        self.assertEqual(summary["counts_by_role"]["local_government"], 1)
        self.assertEqual(summary["counts_by_role"]["civilian"], 2)
        self.assertEqual(summary["recently_created_users"]["window"], "7d")
        self.assertEqual(summary["recently_created_users"]["count"], 3)
        self.assertEqual(summary["issues"]["errors"], [])

    @patch("api.monitoring._fetch_remote_service_summary")
    def test_build_feedback_moderation_summary_uses_remote_payload_when_available(
        self,
        mock_fetch_remote_service_summary,
    ):
        mock_fetch_remote_service_summary.return_value = {
            "service_name": "feedback-service",
            "service_domain": "feedback",
            "available": True,
            "reachability": "reachable",
            "health_state": "healthy",
            "status": "healthy",
            "summary": {
                "status": "healthy",
                "usage_counters": {
                    "feedback_items": 8,
                    "comments": 3,
                    "attachments": 2,
                    "likes": 9,
                },
                "domain_counts": {
                    "moderation_state": {
                        "pending": 1,
                        "approved": 4,
                        "rejected": 2,
                        "canceled": 1,
                        "moderated": 7,
                    }
                },
                "issues": {
                    "errors": [],
                    "warnings": [
                        {
                            "code": "moderation_sla_telemetry_unavailable",
                            "message": "Moderation SLA telemetry is not configured in this service.",
                        }
                    ],
                },
                "generated_at": "2026-04-07T17:00:00Z",
                "last_updated_at": "2026-04-07T16:55:00Z",
            },
            "error": None,
            "latency_ms": 12.5,
            "fetched_at": "2026-04-07T17:00:01Z",
            "source": "remote_monitoring_summary",
        }

        summary = build_feedback_moderation_summary(self.now)

        self.assertEqual(summary["status"], "healthy")
        self.assertTrue(summary["upstream"]["available"])
        self.assertEqual(summary["upstream"]["reachability"], "reachable")
        self.assertEqual(summary["upstream"]["health_state"], "healthy")
        self.assertEqual(summary["moderation_counts"]["pending"], 1)
        self.assertEqual(summary["moderation_counts"]["approved"], 4)
        self.assertEqual(summary["totals"]["feedback_items"], 8)
        self.assertEqual(summary["totals"]["comments"], 3)
        self.assertEqual(
            summary["upstream"]["reported_generated_at"],
            "2026-04-07T17:00:00Z",
        )
        self.assertEqual(summary["issues"]["errors"], [])
        self.assertTrue(
            any(
                metric["field"] == "moderation_sla_breaches"
                for metric in summary["unavailable_metrics"]
            )
        )

    @patch("api.monitoring._fetch_remote_service_summary")
    def test_build_feedback_moderation_summary_returns_partial_data_when_remote_unavailable(
        self,
        mock_fetch_remote_service_summary,
    ):
        mock_fetch_remote_service_summary.return_value = {
            "service_name": "feedback-service",
            "service_domain": "feedback",
            "available": False,
            "reachability": "unreachable",
            "health_state": "critical",
            "status": "critical",
            "summary": None,
            "error": {
                "code": "remote_timeout",
                "message": "Remote monitoring request timed out.",
            },
            "latency_ms": 1500.0,
            "fetched_at": "2026-04-07T17:00:02Z",
            "source": "remote_monitoring_summary",
        }

        summary = build_feedback_moderation_summary(self.now)

        self.assertEqual(summary["status"], "critical")
        self.assertFalse(summary["upstream"]["available"])
        self.assertEqual(summary["upstream"]["reachability"], "unreachable")
        self.assertEqual(summary["upstream"]["health_state"], "critical")
        self.assertIsNone(summary["moderation_counts"]["pending"])
        self.assertEqual(
            summary["issues"]["errors"][0]["code"],
            "feedback_moderation_summary_unavailable",
        )
        self.assertTrue(
            any(
                metric["field"] == "oldest_pending_feedback_age_seconds"
                for metric in summary["unavailable_metrics"]
            )
        )

    def test_user_administration_summary_view_allows_admin_only(self):
        view = UserAdministrationSummaryView.as_view()

        non_admin_request = self.factory.get("/api/auth/admin/users/summary/")
        force_authenticate(non_admin_request, user=self.gov_user)
        non_admin_response = view(non_admin_request)
        self.assertEqual(non_admin_response.status_code, 403)

        admin_request = self.factory.get("/api/auth/admin/users/summary/")
        force_authenticate(admin_request, user=self.admin_user)
        admin_response = view(admin_request)
        self.assertEqual(admin_response.status_code, 200)
        self.assertIn("totals", admin_response.data)

    @patch("api.monitoring._fetch_remote_service_summary")
    def test_feedback_moderation_summary_view_allows_admin_only(
        self,
        mock_fetch_remote_service_summary,
    ):
        mock_fetch_remote_service_summary.return_value = {
            "service_name": "feedback-service",
            "service_domain": "feedback",
            "available": False,
            "reachability": "unreachable",
            "health_state": "critical",
            "status": "critical",
            "summary": None,
            "error": {
                "code": "remote_timeout",
                "message": "Remote monitoring request timed out.",
            },
            "latency_ms": 1500.0,
            "fetched_at": "2026-04-07T17:00:02Z",
            "source": "remote_monitoring_summary",
        }

        view = FeedbackModerationSummaryView.as_view()

        non_admin_request = self.factory.get("/api/auth/admin/feedback/summary/")
        force_authenticate(non_admin_request, user=self.gov_user)
        non_admin_response = view(non_admin_request)
        self.assertEqual(non_admin_response.status_code, 403)

        admin_request = self.factory.get("/api/auth/admin/feedback/summary/")
        force_authenticate(admin_request, user=self.admin_user)
        admin_response = view(admin_request)
        self.assertEqual(admin_response.status_code, 200)
        self.assertIn("upstream", admin_response.data)

    def test_canonical_admin_control_plane_routes_resolve_expected_views(self):
        self.assertEqual(
            resolve(reverse("admin-feedback-moderation-summary")).func.view_class,
            FeedbackModerationSummaryView,
        )
        self.assertEqual(
            resolve(reverse("admin-pipeline-monitoring-summary")).func.view_class,
            resolve("/api/auth/admin/pipelines/").func.view_class,
        )
        self.assertEqual(
            resolve(reverse("admin-service-management-summary")).func.view_class,
            resolve("/api/auth/admin/services/").func.view_class,
        )
        self.assertEqual(
            resolve(reverse("admin-logs-summary")).func.view_class,
            AdminLogsSummaryView,
        )
        self.assertEqual(
            resolve(reverse("admin-centralized-logs")).func.view_class,
            AdminCentralizedLogsView,
        )
        self.assertEqual(
            resolve(reverse("admin-security-summary")).func.view_class,
            AdminSecuritySummaryView,
        )
        self.assertEqual(
            resolve("/api/auth/admin/feedback/summary/").func.view_class,
            FeedbackModerationSummaryView,
        )

    def test_build_admin_centralized_logs_payload_masks_sensitive_changes(self):
        AuditLog.objects.create(
            service_name="auth-service",
            action_code="auth.audit.masking",
            target_entity="AuditLog",
            target_id="masking-test",
            changes_json={
                "nested": {
                    "password": "raw-password",
                    "api_key": "raw-key",
                    "items": [{"authorization": "Bearer raw-token"}],
                },
                "email": "person@example.com",
                "safe_value": "visible",
            },
            ip_address=None,
        )

        payload = build_admin_centralized_logs_payload(request=self._centralized_logs_request(), include_records=True)
        record = next(record for record in payload["records"] if record["target_id"] == "masking-test")

        self.assertEqual(record["changes_json"]["safe_value"], "visible")
        self.assertEqual(record["changes_json"]["email"], "[REDACTED]")
        self.assertEqual(record["changes_json"]["nested"]["password"], "[REDACTED]")
        self.assertEqual(record["changes_json"]["nested"]["api_key"], "[REDACTED]")
        self.assertEqual(record["changes_json"]["nested"]["items"][0]["authorization"], "[REDACTED]")

    def test_build_admin_centralized_logs_payload_enriches_user_identity_fields(self):
        self.inactive_user.deleted_at = self.now
        self.inactive_user.save(update_fields=["deleted_at", "updated_at"])
        session_log = AuditLog.objects.create(
            service_name="auth-service",
            actor_id=self.inactive_user.id,
            action_code="auth.login.success",
            target_entity="UserSession",
            target_id=str(uuid4()),
            changes_json={},
            ip_address=None,
        )
        password_log = AuditLog.objects.create(
            service_name="auth-service",
            actor_id=self.admin_user.id,
            action_code="auth.password_change",
            target_entity="User",
            target_id=str(self.inactive_user.id),
            changes_json={},
            ip_address=None,
        )

        payload = build_admin_centralized_logs_payload(request=self._centralized_logs_request(), include_records=True)
        records_by_id = {record["id"]: record for record in payload["records"]}

        self.assertEqual(
            records_by_id[str(session_log.id)]["actor_email"],
            self.inactive_user.email,
        )
        self.assertIsNone(records_by_id[str(session_log.id)]["target_email"])
        self.assertEqual(
            records_by_id[str(password_log.id)]["actor_email"],
            self.admin_user.email,
        )
        self.assertEqual(
            records_by_id[str(password_log.id)]["target_email"],
            self.inactive_user.email,
        )

    def test_build_admin_centralized_logs_payload_filters_created_aliases(self):
        old_log = AuditLog.objects.create(
            service_name="auth-service",
            actor_id=self.admin_user.id,
            action_code="auth.audit.old",
            target_entity="AuditLog",
            target_id="old-log",
            changes_json={},
            ip_address=None,
        )
        current_log = AuditLog.objects.create(
            service_name="auth-service",
            actor_id=self.admin_user.id,
            action_code="auth.audit.current",
            target_entity="AuditLog",
            target_id="current-log",
            changes_json={},
            ip_address=None,
        )
        AuditLog.objects.filter(pk=old_log.pk).update(
            created_at=self.now - timedelta(days=2)
        )
        AuditLog.objects.filter(pk=current_log.pk).update(created_at=self.now)

        payload = build_admin_centralized_logs_payload(
            request=self._created_to_only_logs_request(),
            include_records=True,
        )
        returned_ids = {record["id"] for record in payload["records"]}

        self.assertIn(str(current_log.id), returned_ids)
        self.assertNotIn(str(old_log.id), returned_ids)

    def test_build_admin_centralized_logs_payload_uses_materialized_service_records(self):
        shared_created_at = self.now - timedelta(minutes=2)
        campaign_log = AuditLog.objects.create(
            service_name="campaign-service",
            action_code="campaign-service.audit.test",
            target_entity="AuditLog",
            target_id="campaign-service",
            changes_json={},
            ip_address=None,
        )
        AuditLog.objects.filter(pk=campaign_log.pk).update(created_at=shared_created_at)
        second_campaign_log = AuditLog.objects.create(
            service_name="campaign-service",
            action_code="campaign-service.audit.test",
            target_entity="AuditLog",
            target_id="campaign-service-second",
            changes_json={},
            ip_address=None,
        )
        AuditLog.objects.filter(pk=second_campaign_log.pk).update(created_at=shared_created_at)
        feedback_log = AuditLog.objects.create(
            service_name="feedback-service",
            action_code="feedback-service.audit.test",
            target_entity="AuditLog",
            target_id="feedback-service",
            changes_json={},
            ip_address=None,
        )
        AuditLog.objects.filter(pk=feedback_log.pk).update(created_at=shared_created_at)
        weather_log = AuditLog.objects.create(
            service_name="weather-service",
            action_code="weather-service.audit.test",
            target_entity="AuditLog",
            target_id="weather-service",
            changes_json={},
            ip_address=None,
        )
        AuditLog.objects.filter(pk=weather_log.pk).update(created_at=shared_created_at)

        payload = build_admin_centralized_logs_payload(request=self._centralized_logs_request(), include_records=True)

        self._assert_admin_envelope(payload)
        self.assertEqual(payload["status"], "available")
        self.assertEqual(payload["overview"]["source_count"], 4)
        self.assertEqual(payload["overview"]["available_source_count"], 4)
        self.assertEqual(payload["overview"]["unavailable_source_count"], 0)
        self.assertEqual(len(payload["sources"]), 4)
        self.assertEqual(payload["overview"]["total_logs"], 4)
        self.assertEqual(payload["overview"]["returned_logs"], 4)
        self.assertEqual(payload["overview"]["duplicate_logs_removed"], 0)
        self.assertEqual(payload.get("unavailable_services", []), [])
        self.assertEqual(payload["unavailable_dependencies"], [])
        self.assertEqual(
            sorted(record["service_name"] for record in payload["records"]),
            [
                "campaign-service",
                "campaign-service",
                "feedback-service",
                "weather-service",
            ],
        )
        self.assertIn(
            str(campaign_log.id),
            [record["id"] for record in payload["records"]],
        )
        self.assertIn(
            str(second_campaign_log.id),
            [record["id"] for record in payload["records"]],
        )
        self.assertEqual(
            payload["pagination"],
            {
                "page": 1,
                "page_size": 100,
                "total_records": 4,
                "has_next": False,
                "has_previous": False,
            },
        )

    def test_build_admin_centralized_logs_payload_paginates_records(self):
        for index in range(3):
            AuditLog.objects.create(
                service_name="auth-service",
                action_code=f"auth.audit.test.{index}",
                target_entity="AuditLog",
                target_id=str(index),
                changes_json={},
                ip_address=None,
            )

        request = self._centralized_logs_request("page=2&page_size=2")
        payload = build_admin_centralized_logs_payload(request=request, include_records=True)

        self.assertEqual(payload["pagination"]["page"], 2)
        self.assertEqual(payload["pagination"]["page_size"], 2)
        self.assertEqual(payload["pagination"]["total_records"], 3)
        self.assertEqual(payload["pagination"]["has_previous"], True)
        self.assertEqual(payload["pagination"]["has_next"], False)
        self.assertEqual(payload["overview"]["returned_logs"], 1)
        self.assertEqual(len(payload["records"]), 1)

    def test_build_admin_centralized_logs_payload_requires_date_range(self):
        request = self.factory.get("/api/auth/admin/logs/centralized/")
        force_authenticate(request, user=self.admin_user)

        with self.assertRaises(ValidationError) as exc:
            build_admin_centralized_logs_payload(request=request, include_records=True)

        self.assertIn("start_date", exc.exception.detail)
        self.assertIn("end_date", exc.exception.detail)

    def test_admin_centralized_logs_view_returns_400_for_invalid_date_range(self):
        request = self.factory.get(
            "/api/auth/admin/logs/centralized/?start_date=not-a-date&end_date=not-a-date"
        )
        force_authenticate(request, user=self.admin_user)

        response = AdminCentralizedLogsView.as_view()(request)

        self.assertEqual(response.status_code, 400)
        self.assertIn("errors", response.data)
        self.assertIn("start_date", response.data["errors"])

    @override_settings(ADMIN_AUDIT_AGGREGATION_MAX_RECORDS=2)
    def test_build_admin_centralized_logs_payload_caps_records_before_sort(self):
        for index in range(3):
            log = AuditLog.objects.create(
                service_name="auth-service",
                action_code=f"auth.audit.limit.{index}",
                target_entity="AuditLog",
                target_id=str(index),
                changes_json={},
                ip_address=None,
            )
            AuditLog.objects.filter(pk=log.pk).update(
                created_at=self.now - timedelta(minutes=index)
            )

        payload = build_admin_centralized_logs_payload(
            request=self._centralized_logs_request("page_size=100"),
            include_records=True,
        )

        self.assertEqual(payload["pagination"]["total_records"], 2)
        self.assertEqual(payload["overview"]["returned_logs"], 2)
        self.assertEqual(len(payload["records"]), 2)

    def test_build_admin_centralized_logs_payload_uses_safe_pagination_defaults(self):
        AuditLog.objects.create(
            service_name="auth-service",
            action_code="auth.audit.pagination.invalid",
            target_entity="AuditLog",
            target_id="pagination-invalid",
            changes_json={},
            ip_address=None,
        )

        payload = build_admin_centralized_logs_payload(
            request=self._centralized_logs_request("page=bad&page_size=bad"),
            include_records=True,
        )

        self.assertEqual(payload["pagination"]["page"], 1)
        self.assertEqual(payload["pagination"]["page_size"], 100)
        self.assertEqual(
            payload["issues"]["warnings"][0]["code"],
            "invalid_pagination_defaults_applied",
        )

    def test_build_admin_logs_summary_uses_local_materialized_audit_records(self):
        AuditLog.objects.create(
            service_name="campaign-service",
            action_code="campaign-service.audit.test",
            target_entity="AuditLog",
            target_id="campaign-service",
            changes_json={},
            ip_address=None,
        )
        AuditLog.objects.create(
            service_name="feedback-service",
            action_code="feedback-service.audit.test",
            target_entity="AuditLog",
            target_id="feedback-service",
            changes_json={},
            ip_address=None,
        )
        AuditLog.objects.create(
            service_name="weather-service",
            action_code="weather-service.audit.test",
            target_entity="AuditLog",
            target_id="weather-service",
            changes_json={},
            ip_address=None,
        )

        summary = build_admin_logs_summary()

        self._assert_admin_envelope(summary)
        self.assertEqual(summary["status"], "available")
        self.assertEqual(summary["audit_overview"]["total_logs"], 3)
        self.assertEqual(summary["centralized_overview"]["source_count"], 4)
        self.assertEqual(summary["centralized_overview"]["available_source_count"], 4)
        self.assertEqual(summary["centralized_overview"]["unavailable_source_count"], 0)
        self.assertEqual(summary.get("unavailable_services", []), [])
        self.assertEqual(summary["unavailable_dependencies"], [])
        self.assertFalse(summary["partial_data"])
        self.assertEqual(len(summary.get("issues", {}).get("errors", [])), 0)

    @patch("api.monitoring._fetch_remote_service_summary")
    def test_build_pipeline_monitoring_summary_returns_envelope_and_upstream_metrics(
        self,
        mock_fetch_remote_service_summary,
    ):
        def _build_remote_service_summary(service_config, request=None):
            return self._build_remote_service_summary_entry(service_config["service_name"])

        mock_fetch_remote_service_summary.side_effect = _build_remote_service_summary

        summary = build_pipeline_monitoring_summary()

        self._assert_admin_envelope(summary)
        self.assertEqual(summary["status"], "healthy")
        self.assertFalse(summary["partial_data"])
        self.assertEqual(summary["unavailable_dependencies"], [])
        self.assertEqual(summary["data"]["overview"]["pipeline_count"], 5)
        self.assertEqual(summary["data"]["overview"]["reachable_pipeline_count"], 5)
        self.assertEqual(summary["data"]["overview"]["healthy_pipeline_count"], 5)
        campaign_pipeline = next(
            pipeline
            for pipeline in summary["data"]["pipelines"]
            if pipeline["pipeline_key"] == "campaign-operations"
        )
        self.assertEqual(campaign_pipeline["reachability"], "reachable")
        self.assertEqual(campaign_pipeline["health_state"], "healthy")
        self.assertEqual(campaign_pipeline["upstream"]["reachability"], "reachable")
        self.assertEqual(campaign_pipeline["upstream"]["health_state"], "healthy")
        self.assertNotIn("latency_ms", campaign_pipeline)
        self.assertNotIn("health_dependencies", campaign_pipeline)
        self.assertNotIn("health_dependency_state", campaign_pipeline)
        self.assertEqual(campaign_pipeline["observed_metrics"][0]["value"], 11)
        self.assertEqual(campaign_pipeline["telemetry"]["source"], "upstream_monitoring_summary")
        self.assertEqual(campaign_pipeline["telemetry"]["status"], "healthy")
        self.assertEqual(campaign_pipeline["telemetry"]["available_metric_count"], 3)
        self.assertEqual(campaign_pipeline["data_freshness"]["last_sync_at"], "2026-04-07T16:54:00Z")
        self.assertEqual(campaign_pipeline["ingestion_summary"]["recent_ingestion_count"], 11)
        self.assertEqual(campaign_pipeline["quality_summary"]["total_flagged_records"], 0)
        self.assertEqual(
            [stage["stage_key"] for stage in campaign_pipeline["pipeline_stages"]],
            ["campaign-domain", "operations-aggregate", "campaign-database"],
        )
        self.assertEqual(
            [stage["status"] for stage in campaign_pipeline["pipeline_stages"]],
            ["healthy", "healthy", "healthy"],
        )
        self.assertEqual(campaign_pipeline["control_plane"]["status"], "read_only")
        self.assertEqual(
            campaign_pipeline["freshness"]["availability"],
            "available",
        )
        self.assertNotIn("reason", campaign_pipeline["telemetry"])

        weather_pipeline = next(
            pipeline
            for pipeline in summary["data"]["pipelines"]
            if pipeline["pipeline_key"] == "weather-provider-ingestion"
        )
        self.assertEqual(weather_pipeline["data_freshness"]["status"], "healthy")
        self.assertEqual(weather_pipeline["ingestion_summary"]["total_records_ingested"], 30)
        self.assertEqual(weather_pipeline["quality_summary"]["total_flagged_records"], 2)
        self.assertEqual(
            weather_pipeline["quality_summary"]["flagged_records_by_type"],
            {"weather": 1, "air": 1, "rainfall": 0},
        )
        self.assertEqual(
            [stage["stage_type"] for stage in weather_pipeline["pipeline_stages"]],
            ["source", "processor", "sink"],
        )
        self.assertEqual(
            [stage["status"] for stage in weather_pipeline["pipeline_stages"]],
            ["healthy", "healthy", "healthy"],
        )

    @patch("api.monitoring._fetch_remote_service_summary")
    def test_build_pipeline_monitoring_summary_marks_contract_outdated_without_loose_fallbacks(
        self,
        mock_fetch_remote_service_summary,
    ):
        def _build_remote_service_summary(service_config, request=None):
            service_entry = self._build_remote_service_summary_entry(service_config["service_name"])
            if service_config["service_name"] == "campaign-service":
                del service_entry["summary"]["data_freshness"]
                del service_entry["summary"]["ingestion_summary"]
                del service_entry["summary"]["quality_summary"]
            return service_entry

        mock_fetch_remote_service_summary.side_effect = _build_remote_service_summary

        summary = build_pipeline_monitoring_summary()

        self._assert_admin_envelope(summary)
        self.assertEqual(summary["status"], "degraded")
        self.assertTrue(summary["partial_data"])
        self.assertEqual(summary["unavailable_dependencies"], [])
        self.assertEqual(summary["data"]["overview"]["healthy_pipeline_count"], 4)
        self.assertEqual(summary["data"]["overview"]["degraded_pipeline_count"], 1)

        campaign_pipeline = next(
            pipeline
            for pipeline in summary["data"]["pipelines"]
            if pipeline["pipeline_key"] == "campaign-operations"
        )
        self.assertEqual(campaign_pipeline["reachability"], "reachable")
        self.assertEqual(campaign_pipeline["health_state"], "degraded")
        self.assertEqual(campaign_pipeline["freshness"]["availability"], "degraded")
        self.assertEqual(campaign_pipeline["control_plane"]["status"], "read_only")
        self.assertEqual(campaign_pipeline["telemetry"]["status"], "healthy")
        self.assertNotIn("last_sync_at", campaign_pipeline["data_freshness"])
        self.assertEqual(campaign_pipeline["data_freshness"]["source"], "contract_outdated")
        self.assertNotIn("total_records_ingested", campaign_pipeline["ingestion_summary"])
        self.assertEqual(campaign_pipeline["ingestion_summary"]["source"], "contract_outdated")
        self.assertNotIn("total_flagged_records", campaign_pipeline["quality_summary"])
        self.assertEqual(campaign_pipeline["quality_summary"]["source"], "contract_outdated")
        self.assertEqual(
            [stage["status"] for stage in campaign_pipeline["pipeline_stages"]],
            ["degraded", "degraded", "degraded"],
        )

        contract_issue = next(
            issue
            for issue in campaign_pipeline["issues"]["errors"]
            if issue["code"] == "contract_outdated"
        )
        self.assertEqual(
            contract_issue["details"]["missing_blocks"],
            [
                {
                    "block": "data_freshness",
                    "missing_keys": ["status", "last_sync_at"],
                },
                {
                    "block": "ingestion_summary",
                    "missing_keys": ["status", "total_records_ingested"],
                },
                {
                    "block": "quality_summary",
                    "missing_keys": ["status", "flagged_count"],
                },
            ],
        )
        self.assertTrue(
            any(
                issue.get("code") == "contract_outdated"
                for issue in summary["issues"]["errors"]
            )
        )

    @patch("api.monitoring._fetch_remote_service_summary")
    def test_build_system_service_management_summary_returns_envelope_and_live_dependency_counts(
        self,
        mock_fetch_remote_service_summary,
    ):
        def _build_remote_service_summary(service_config, request=None):
            return self._build_remote_service_summary_entry(service_config["service_name"])

        mock_fetch_remote_service_summary.side_effect = _build_remote_service_summary

        summary = build_system_service_management_summary()

        self._assert_admin_envelope(summary)
        self.assertEqual(summary["status"], "healthy")
        self.assertTrue(summary["partial_data"])
        self.assertEqual(summary["unavailable_dependencies"], [])
        self.assertEqual(summary["data"]["overview"]["service_count"], 6)
        self.assertEqual(summary["data"]["overview"]["reachable_service_count"], 6)
        self.assertEqual(summary["data"]["overview"]["healthy_service_count"], 6)
        campaign_service = next(
            service
            for service in summary["data"]["services"]
            if service["service_name"] == "campaign-service"
        )
        self.assertEqual(campaign_service["reachability"], "reachable")
        self.assertEqual(campaign_service["health_state"], "healthy")
        self.assertEqual(campaign_service["upstream"]["reachability"], "reachable")
        self.assertEqual(campaign_service["upstream"]["health_state"], "healthy")
        self.assertEqual(campaign_service["health_dependencies"][0]["status"], "healthy")
        self.assertEqual(campaign_service["uptime"]["uptime_seconds"], 86400)
        self.assertEqual(campaign_service.get("error_rate", {}).get("status"), "placeholder")
        self.assertIsNone(campaign_service.get("error_rate", {}).get("error_rate"))
        self.assertEqual(
            campaign_service["control_actions"]["source"],
            "auth_service_control_plane_capabilities",
        )
        self.assertTrue(campaign_service["control_actions"]["service_available"])
        self.assertEqual(campaign_service["control_actions"]["dependency_count"], 1)
        self.assertEqual(
            campaign_service["control_actions"]["healthy_dependency_count"],
            1,
        )
        auth_service = next(
            service
            for service in summary["data"]["services"]
            if service["service_name"] == "auth-service"
        )
        self.assertFalse(auth_service["control_actions"]["disable"]["available"])
        self.assertEqual(auth_service["control_actions"]["disable"]["status"], "blocked")

    @patch("api.monitoring.services_control.should_enforce_csrf", return_value=False)
    def test_service_status_blocks_auth_service_disable_but_allows_rate_limit(self, _):
        request = self.factory.put(
            "/api/auth/admin/services/metric/auth-service/status/",
            {"is_enabled": False},
            format="json",
        )
        force_authenticate(request, user=self.admin_user)

        response = ServiceStatusView.as_view()(request, service_name="auth-service")

        self.assertEqual(response.status_code, 400)
        self.assertIn("cannot be disabled", response.data["detail"])

        rate_request = self.factory.put(
            "/api/auth/admin/services/metric/auth-service/rate/",
            {"rate_limit_per_minute": 120},
            format="json",
        )
        force_authenticate(rate_request, user=self.admin_user)

        rate_response = ServiceRateLimitView.as_view()(rate_request, service_name="auth-service")

        self.assertEqual(rate_response.status_code, 200)
        self.assertEqual(
            rate_response.data["admin_control"]["rate_limit_per_minute"],
            120,
        )

    @patch("api.monitoring._fetch_remote_service_summary")
    def test_build_admin_dashboard_summary_returns_envelope_and_live_service_summaries(
        self,
        mock_fetch_remote_service_summary,
    ):
        def _build_remote_service_summary(service_config, request=None):
            return self._build_remote_service_summary_entry(service_config["service_name"])

        mock_fetch_remote_service_summary.side_effect = _build_remote_service_summary

        summary = build_admin_dashboard_summary()

        self._assert_admin_envelope(summary)
        self.assertEqual(summary["status"], "healthy")
        self.assertEqual(summary["unavailable_dependencies"], [])
        self.assertTrue(summary["partial_data"])
        self.assertEqual(summary["data"]["overview"]["service_count"], 6)
        self.assertEqual(summary["data"]["overview"]["reachable_service_count"], 6)
        self.assertEqual(summary["data"]["overview"]["healthy_service_count"], 6)
        self.assertEqual(
            summary["data"]["services"]["auth-service"]["reachability"],
            "reachable",
        )
        self.assertEqual(
            summary["data"]["services"]["auth-service"]["health_state"],
            "healthy",
        )
        self.assertEqual(
            summary["data"]["services"]["campaign-service"]["health_state"],
            "healthy",
        )
        self.assertEqual(
            summary["data"]["services"]["campaign-service"]["summary"]["usage_counters"]["campaigns"],
            11,
        )
        self.assertEqual(
            summary["data"]["services"]["feedback-service"]["summary"]["domain_counts"]["moderation_state"]["pending"],
            2,
        )
        self.assertEqual(
            summary["data"]["services"]["weather-service"]["summary"]["usage_counters"]["providers"],
            3,
        )

    @patch("api.monitoring._fetch_remote_service_summary")
    def test_build_admin_dashboard_summary_separates_reachability_from_health_state(
        self,
        mock_fetch_remote_service_summary,
    ):
        def _build_remote_service_summary(service_config, request=None):
            service_name = service_config["service_name"]
            if service_name == "feedback-service":
                degraded_entry = self._build_remote_service_summary_entry(service_name)
                degraded_entry["health_state"] = "degraded"
                degraded_entry["status"] = "degraded"
                degraded_entry["summary"]["status"] = "degraded"
                degraded_entry["summary"]["health"]["status"] = "degraded"
                return degraded_entry
            if service_name == "weather-service":
                return {
                    "service_name": "weather-service",
                    "service_domain": "weather",
                    "available": False,
                    "reachability": "unreachable",
                    "health_state": "critical",
                    "status": "critical",
                    "summary": None,
                    "error": {
                        "code": "remote_timeout",
                        "message": "Remote monitoring request timed out.",
                    },
                    "latency_ms": 1500.0,
                    "fetched_at": "2026-04-07T17:00:02Z",
                    "source": "remote_monitoring_summary",
                }
            return self._build_remote_service_summary_entry(service_name)

        mock_fetch_remote_service_summary.side_effect = _build_remote_service_summary

        summary = build_admin_dashboard_summary()

        self._assert_admin_envelope(summary)
        self.assertEqual(summary["status"], "critical")
        self.assertTrue(summary["partial_data"])
        self.assertEqual(summary["unavailable_dependencies"], ["weather-service"])
        self.assertEqual(summary["data"]["overview"]["service_count"], 6)
        self.assertEqual(summary["data"]["overview"]["reachable_service_count"], 5)
        self.assertEqual(summary["data"]["overview"]["unreachable_service_count"], 1)
        self.assertEqual(summary["data"]["overview"]["healthy_service_count"], 4)
        self.assertEqual(summary["data"]["overview"]["degraded_service_count"], 1)
        self.assertEqual(summary["data"]["overview"]["critical_service_count"], 1)
        self.assertEqual(
            summary["data"]["services"]["feedback-service"]["reachability"],
            "reachable",
        )
        self.assertEqual(
            summary["data"]["services"]["feedback-service"]["health_state"],
            "degraded",
        )
        self.assertEqual(
            summary["data"]["services"]["weather-service"]["reachability"],
            "unreachable",
        )
        self.assertEqual(
            summary["data"]["services"]["weather-service"]["health_state"],
            "critical",
        )

    def test_build_admin_security_summary_returns_security_alert_contract(self):
        summary = build_admin_security_summary(self.now)

        self.assertIn("security_alerts", summary)
        self.assertIn("login_summary", summary)
        self.assertIn("request_metrics", summary)
        self.assertIn("error_metrics", summary)
        self.assertEqual(summary["security_alerts"]["status"], "healthy")
        self.assertEqual(summary["login_summary"]["status"], "healthy")

    def test_admin_logs_summary_view_allows_admin_only(self):
        view = AdminLogsSummaryView.as_view()

        non_admin_request = self.factory.get("/api/auth/admin/logs/summary/")
        force_authenticate(non_admin_request, user=self.gov_user)
        non_admin_response = view(non_admin_request)
        self.assertEqual(non_admin_response.status_code, 403)

        admin_request = self.factory.get("/api/auth/admin/logs/summary/")
        force_authenticate(admin_request, user=self.admin_user)
        admin_response = view(admin_request)
        self.assertEqual(admin_response.status_code, 200)
        admin_payload = getattr(admin_response, "data", None)
        self.assertIsInstance(admin_payload, dict)
        if not isinstance(admin_payload, dict):
            self.fail("Expected admin logs summary payload to be a dict")
        self._assert_admin_envelope(admin_payload)
        self.assertIn("audit_overview", admin_payload["data"])

    @patch("api.monitoring._fetch_remote_service_summary")
    def test_admin_control_plane_summary_views_return_envelope(
        self,
        mock_fetch_remote_service_summary,
    ):
        def _build_remote_service_summary(service_config, request=None):
            return self._build_remote_service_summary_entry(service_config["service_name"])

        mock_fetch_remote_service_summary.side_effect = _build_remote_service_summary

        for path, view_class in [
            ("/api/auth/admin/dashboard/summary/", AdminDashboardSummaryView),
            ("/api/auth/admin/pipelines/", PipelineMonitoringSummaryView),
            ("/api/auth/admin/services/", ServiceManagementSummaryView),
        ]:
            request = self.factory.get(path)
            force_authenticate(request, user=self.admin_user)
            response = view_class.as_view()(request)
            self.assertEqual(response.status_code, 200)
            response_payload = getattr(response, "data", None)
            self.assertIsInstance(response_payload, dict)
            if not isinstance(response_payload, dict):
                self.fail("Expected admin control plane payload to be a dict")
            self._assert_admin_envelope(response_payload)

    def test_admin_security_summary_view_allows_admin_only(self):
        view = AdminSecuritySummaryView.as_view()

        non_admin_request = self.factory.get("/api/auth/admin/security/summary/")
        force_authenticate(non_admin_request, user=self.gov_user)
        non_admin_response = view(non_admin_request)
        self.assertEqual(non_admin_response.status_code, 403)

        admin_request = self.factory.get("/api/auth/admin/security/summary/")
        force_authenticate(admin_request, user=self.admin_user)
        admin_response = view(admin_request)
        self.assertEqual(admin_response.status_code, 200)
        admin_payload = getattr(admin_response, "data", None)
        self.assertIsInstance(admin_payload, dict)
        if not isinstance(admin_payload, dict):
            self.fail("Expected admin security payload to be a dict")
        self.assertIn("security_alerts", admin_payload)
