import json
from unittest.mock import MagicMock, patch

from django.test import RequestFactory, TestCase, override_settings

from api.models import AuditLog, ServiceAdminControl
from api.service_control import (
    ServiceAdminControlMiddleware,
    get_service_admin_control_snapshot,
    get_service_control_redis_state,
    sync_service_admin_control_to_redis,
)

@override_settings(SERVICE_CONTROL_REDIS_URL="redis://localhost:6379/0")
class ServiceControlRedisTests(TestCase):
    def test_sync_service_admin_control_to_redis_writes_snapshot(self):
        control = ServiceAdminControl.objects.create(
            service_name="auth-service",
            is_enabled=False,
            rate_limit_per_minute=5,
        )
        redis_client = MagicMock()

        with patch("api.service_control._get_redis_client", return_value=redis_client):
            synced = sync_service_admin_control_to_redis(control)

        self.assertTrue(synced)
        redis_client.set.assert_called_once()
        key, raw_payload = redis_client.set.call_args.args
        self.assertEqual(key, "auth:service-control:auth-service")
        payload = json.loads(raw_payload)
        self.assertEqual(payload["service_name"], "auth-service")
        self.assertFalse(payload["is_enabled"])
        self.assertEqual(payload["rate_limit_per_minute"], 5)

    def test_middleware_enforcement_does_not_query_database(self):
        request = RequestFactory().get("/api/auth/users/me/profile/", REMOTE_ADDR="127.0.0.1")
        get_response = MagicMock(return_value=MagicMock(status_code=200))
        middleware = ServiceAdminControlMiddleware(get_response)

        with patch(
            "api.service_control.get_service_admin_control_snapshot",
            return_value={"is_enabled": True, "rate_limit_per_minute": None},
        ), patch("api.service_control.is_rate_limited", return_value=False), self.assertNumQueries(0):
            response = middleware(request)

        self.assertEqual(response.status_code, 200)
        get_response.assert_called_once_with(request)

    def test_middleware_rate_limits_from_redis_snapshot(self):
        request = RequestFactory().get("/api/auth/users/me/profile/", REMOTE_ADDR="127.0.0.1")
        middleware = ServiceAdminControlMiddleware(MagicMock())

        with patch(
            "api.service_control.get_service_admin_control_snapshot",
            return_value={"is_enabled": True, "rate_limit_per_minute": 1},
        ), patch("api.service_control.is_rate_limited", return_value=True), self.assertNumQueries(0):
            response = middleware(request)

        self.assertEqual(response.status_code, 429)

    @override_settings(DEBUG=False, SERVICE_CONTROL_FAIL_CLOSED=True)
    def test_get_snapshot_fails_closed_when_redis_unavailable(self):
        with patch("api.service_control._get_redis_client", side_effect=RuntimeError("redis down")):
            snapshot = get_service_admin_control_snapshot("auth-service")

        self.assertEqual(snapshot["unavailable_reason"], "service_control_redis_unavailable")
        self.assertFalse(snapshot["is_enabled"])

    @override_settings(DEBUG=True, SERVICE_CONTROL_FAIL_CLOSED=False)
    def test_get_snapshot_can_fail_open_for_development(self):
        with patch("api.service_control._get_redis_client", side_effect=RuntimeError("redis down")):
            snapshot = get_service_admin_control_snapshot("auth-service")

        self.assertIsNone(snapshot)

    @override_settings(DEBUG=False, SERVICE_CONTROL_FAIL_CLOSED=True)
    def test_get_snapshot_fails_closed_on_drifted_snapshot(self):
        redis_client = MagicMock()
        redis_client.get.return_value = json.dumps(
            {"service_name": "other-service", "is_enabled": True, "rate_limit_per_minute": None}
        )

        with patch("api.service_control._get_redis_client", return_value=redis_client):
            snapshot = get_service_admin_control_snapshot("auth-service")

        self.assertEqual(snapshot["unavailable_reason"], "service_control_redis_unavailable")

    def test_middleware_fails_closed_when_redis_unavailable(self):
        request = RequestFactory().get("/api/auth/admin/services/", REMOTE_ADDR="127.0.0.1")
        middleware = ServiceAdminControlMiddleware(MagicMock())

        with patch(
            "api.service_control.get_service_admin_control_snapshot",
            return_value={"unavailable_reason": "service_control_redis_unavailable"},
        ), self.assertNumQueries(0):
            response = middleware(request)

        self.assertEqual(response.status_code, 503)

    @override_settings(DEBUG=False, SERVICE_CONTROL_FAIL_CLOSED=True)
    def test_get_snapshot_reconciles_missing_redis_snapshot_from_database(self):
        control = ServiceAdminControl.objects.create(
            service_name="auth-service",
            is_enabled=True,
            rate_limit_per_minute=9,
        )
        redis_client = MagicMock()
        redis_client.get.return_value = None

        with patch("api.service_control._get_redis_client", return_value=redis_client):
            snapshot = get_service_admin_control_snapshot("auth-service")

        self.assertEqual(snapshot["service_name"], control.service_name)
        self.assertTrue(snapshot["is_enabled"])
        self.assertEqual(snapshot["rate_limit_per_minute"], 9)
        redis_client.set.assert_called_once()

    @override_settings(
        DEBUG=False,
        SERVICE_CONTROL_FAIL_CLOSED=True,
        SERVICE_CONTROL_RECONCILE_MISSING_DEFAULT_ENABLED=False,
    )
    def test_reconcile_missing_database_row_uses_conservative_disabled_default(self):
        redis_client = MagicMock()
        redis_client.get.return_value = None

        with patch("api.service_control._get_redis_client", return_value=redis_client), self.assertLogs(
            "api.service_control",
            level="CRITICAL",
        ) as captured_logs:
            snapshot = get_service_admin_control_snapshot("auth-service")

        control = ServiceAdminControl.objects.get(service_name="auth-service")
        self.assertFalse(control.is_enabled)
        self.assertFalse(snapshot["is_enabled"])
        self.assertTrue(
            AuditLog.objects.filter(
                action_code="auth.service_control.missing_db_row_reconciled",
                target_entity="ServiceAdminControl",
                target_id="auth-service",
            ).exists()
        )
        self.assertIn("Seed this row explicitly before production traffic", "\n".join(captured_logs.output))
        redis_client.set.assert_called_once()

    @override_settings(DEBUG=False, SERVICE_CONTROL_FAIL_CLOSED=True, SERVICE_CONTROL_BREAK_GLASS_FAIL_OPEN=True)
    def test_break_glass_allows_request_when_redis_unavailable(self):
        request = RequestFactory().get("/api/auth/users/me/profile/", REMOTE_ADDR="127.0.0.1")
        get_response = MagicMock(return_value=MagicMock(status_code=200))
        middleware = ServiceAdminControlMiddleware(get_response)

        with patch("api.service_control._get_redis_client", side_effect=RuntimeError("redis down")):
            response = middleware(request)

        self.assertEqual(response.status_code, 200)
        get_response.assert_called_once_with(request)

    @override_settings(DEBUG=False, SERVICE_CONTROL_FAIL_CLOSED=True)
    def test_service_control_exempts_health_paths_when_redis_unavailable(self):
        request = RequestFactory().get("/health", REMOTE_ADDR="127.0.0.1")
        get_response = MagicMock(return_value=MagicMock(status_code=200))
        middleware = ServiceAdminControlMiddleware(get_response)

        with patch("api.service_control.get_service_admin_control_snapshot") as mocked_snapshot:
            response = middleware(request)

        self.assertEqual(response.status_code, 200)
        mocked_snapshot.assert_not_called()
        get_response.assert_called_once_with(request)

    @override_settings(DEBUG=False, SERVICE_CONTROL_FAIL_CLOSED=True)
    def test_get_service_control_redis_state_reports_missing_snapshot(self):
        redis_client = MagicMock()
        redis_client.get.return_value = None

        with patch("api.service_control._get_redis_client", return_value=redis_client):
            state = get_service_control_redis_state("auth-service")

        self.assertEqual(state["status"], "missing_snapshot")
        self.assertEqual(state["reason"], "service_control_snapshot_missing")
        self.assertTrue(state["can_reconcile_from_database"])
