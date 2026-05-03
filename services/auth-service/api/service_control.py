import json
import logging
import time

from django.conf import settings
from django.http import JsonResponse

from .audit import log_audit_event
from .security import get_client_ip

try:
    import redis
except ImportError:  # pragma: no cover - exercised only when dependency is missing
    redis = None

try:
    from prometheus_client import Counter
except ImportError:  # pragma: no cover - metrics are optional at runtime
    Counter = None

logger = logging.getLogger(__name__)

SERVICE_CONTROL_KEY_PREFIX = "auth:service-control"
SERVICE_CONTROL_RATE_PREFIX = "auth:service-control-rate"
DEFAULT_SERVICE_NAME = "auth-service"
SERVICE_CONTROL_REDIS_UNAVAILABLE_REASON = "service_control_redis_unavailable"
SERVICE_CONTROL_REDIS_SNAPSHOT_MISSING_REASON = "service_control_snapshot_missing"
SERVICE_CONTROL_BREAK_GLASS_REASON = "service_control_break_glass_fail_open"
DEFAULT_EXEMPT_PATH_PREFIXES = (
    "/health",
    "/metrics",
    "/api/auth/health",
    "/api/auth/admin/monitoring-summary",
)
REDIS_UNAVAILABLE_SENTINEL = {
    "is_enabled": False,
    "rate_limit_per_minute": 0,
    "unavailable_reason": SERVICE_CONTROL_REDIS_UNAVAILABLE_REASON,
}

if Counter is not None:
    SERVICE_CONTROL_REDIS_EVENTS_TOTAL = Counter(
        "auth_service_control_redis_events_total",
        "Service-control Redis guardrail events.",
        ["event"],
    )
else:  # pragma: no cover - only used when prometheus_client is unavailable
    SERVICE_CONTROL_REDIS_EVENTS_TOTAL = None


def _missing_db_row_reconcile_enabled_by_default():
    if getattr(settings, "SERVICE_CONTROL_BREAK_GLASS_FAIL_OPEN", False):
        return True
    return getattr(
        settings,
        "SERVICE_CONTROL_RECONCILE_MISSING_DEFAULT_ENABLED",
        settings.DEBUG,
    )


def _record_redis_event(event):
    if SERVICE_CONTROL_REDIS_EVENTS_TOTAL is None:
        return
    try:
        SERVICE_CONTROL_REDIS_EVENTS_TOTAL.labels(event=event).inc()
    except Exception:  # pragma: no cover - metrics must not affect request flow
        logger.debug("Failed to record service-control Redis metric.", exc_info=True)


def _break_glass_fail_open_enabled():
    enabled = getattr(settings, "SERVICE_CONTROL_BREAK_GLASS_FAIL_OPEN", False)
    if enabled:
        _record_redis_event(SERVICE_CONTROL_BREAK_GLASS_REASON)
        logger.critical(
            "SERVICE_CONTROL_BREAK_GLASS_FAIL_OPEN is enabled. "
            "Service-control Redis failures will fail open; use only during emergency recovery."
        )
    return enabled


def _fail_closed_on_redis_unavailable():
    if _break_glass_fail_open_enabled():
        return False
    return getattr(settings, "SERVICE_CONTROL_FAIL_CLOSED", not settings.DEBUG)


def _redis_unavailable_snapshot():
    if _fail_closed_on_redis_unavailable():
        return REDIS_UNAVAILABLE_SENTINEL
    return None


def _get_redis_client():
    if redis is None:
        logger.warning("Redis client package is not installed; skipping service control enforcement.")
        _record_redis_event("redis_client_missing")
        return None
    redis_url = getattr(settings, "SERVICE_CONTROL_REDIS_URL", "")
    if not redis_url:
        if getattr(settings, "SERVICE_CONTROL_FAIL_CLOSED", not settings.DEBUG):
            logger.warning("SERVICE_CONTROL_REDIS_URL is not configured; service-control Redis is unavailable.")
            _record_redis_event("redis_url_missing")
        return None
    return redis.Redis.from_url(redis_url, socket_connect_timeout=0.2, socket_timeout=0.2)


def _control_key(service_name):
    return f"{SERVICE_CONTROL_KEY_PREFIX}:{service_name}"


def _rate_key(service_name, client_key, window_start):
    return f"{SERVICE_CONTROL_RATE_PREFIX}:{service_name}:{client_key}:{window_start}"


def serialize_service_admin_control(control):
    return {
        "service_name": control.service_name,
        "is_enabled": bool(control.is_enabled),
        "rate_limit_per_minute": control.rate_limit_per_minute,
        "updated_at": control.updated_at.isoformat() if control.updated_at else None,
        "updated_by": str(control.updated_by_id) if control.updated_by_id else None,
    }


def sync_service_admin_control_to_redis(control):
    client = _get_redis_client()
    if client is None:
        _record_redis_event("sync_redis_unavailable")
        return False
    try:
        client.set(_control_key(control.service_name), json.dumps(serialize_service_admin_control(control)))
        return True
    except Exception:
        _record_redis_event("sync_failed")
        logger.exception("Failed to sync service admin control to Redis for %s.", control.service_name)
        return False


def reconcile_service_admin_control_snapshot_from_db(service_name=DEFAULT_SERVICE_NAME, client=None):
    try:
        from api.models import ServiceAdminControl

        default_enabled = bool(_missing_db_row_reconcile_enabled_by_default())
        control, created = ServiceAdminControl.objects.get_or_create(
            service_name=service_name,
            defaults={"is_enabled": default_enabled},
        )
        if created:
            _record_redis_event("snapshot_reconcile_created_missing_db_row")
            logger.critical(
                "Created missing ServiceAdminControl row for %s during Redis snapshot reconcile with is_enabled=%s. "
                "Seed this row explicitly before production traffic.",
                service_name,
                default_enabled,
            )
            try:
                log_audit_event(
                    request=None,
                    action_code="auth.service_control.missing_db_row_reconciled",
                    target_entity="ServiceAdminControl",
                    target_id=service_name,
                    changes_json={
                        "service_name": service_name,
                        "created_by": "redis_snapshot_reconcile",
                        "is_enabled": default_enabled,
                    },
                )
            except Exception:
                _record_redis_event("snapshot_reconcile_audit_failed")
                logger.exception(
                    "Failed to audit missing ServiceAdminControl row reconcile for %s.",
                    service_name,
                )
        snapshot = serialize_service_admin_control(control)
        if client is not None:
            try:
                client.set(_control_key(service_name), json.dumps(snapshot))
                _record_redis_event("snapshot_reconciled")
                logger.warning(
                    "Reconciled missing service admin control Redis snapshot for %s from database.",
                    service_name,
                )
            except Exception:
                _record_redis_event("snapshot_reconcile_sync_failed")
                logger.exception(
                    "Failed to write reconciled service admin control snapshot to Redis for %s.",
                    service_name,
                )
        return snapshot
    except Exception:
        _record_redis_event("snapshot_reconcile_failed")
        logger.exception("Failed to reconcile service admin control snapshot from database for %s.", service_name)
        return None


def _validate_snapshot(snapshot, service_name):
    if not isinstance(snapshot, dict):
        return None
    if snapshot.get("service_name") and snapshot.get("service_name") != service_name:
        logger.warning("Ignoring drifted service admin control snapshot for %s.", service_name)
        _record_redis_event("snapshot_drifted")
        return _redis_unavailable_snapshot()
    if "is_enabled" not in snapshot:
        logger.warning("Ignoring incomplete service admin control snapshot for %s.", service_name)
        _record_redis_event("snapshot_incomplete")
        return _redis_unavailable_snapshot()
    return snapshot


def get_service_admin_control_snapshot(service_name=DEFAULT_SERVICE_NAME):
    try:
        client = _get_redis_client()
        if client is None:
            _record_redis_event("redis_unavailable")
            return _redis_unavailable_snapshot()
        raw_snapshot = client.get(_control_key(service_name))
    except Exception:
        _record_redis_event("redis_read_failed")
        logger.exception("Failed to read service admin control from Redis for %s.", service_name)
        return _redis_unavailable_snapshot()
    if not raw_snapshot:
        _record_redis_event(SERVICE_CONTROL_REDIS_SNAPSHOT_MISSING_REASON)
        logger.warning("Service admin control snapshot is missing in Redis for %s.", service_name)
        reconciled_snapshot = reconcile_service_admin_control_snapshot_from_db(service_name, client=client)
        if reconciled_snapshot is not None:
            return reconciled_snapshot
        return _redis_unavailable_snapshot()
    try:
        if isinstance(raw_snapshot, bytes):
            raw_snapshot = raw_snapshot.decode("utf-8")
        return _validate_snapshot(json.loads(str(raw_snapshot)), service_name)
    except (TypeError, ValueError):
        _record_redis_event("snapshot_invalid_json")
        logger.warning("Invalid service admin control snapshot in Redis for %s.", service_name)
        return _redis_unavailable_snapshot()


def get_service_control_redis_state(service_name=DEFAULT_SERVICE_NAME):
    state = {
        "service_name": service_name,
        "redis_configured": bool(getattr(settings, "SERVICE_CONTROL_REDIS_URL", "")),
        "fail_closed": getattr(settings, "SERVICE_CONTROL_FAIL_CLOSED", not settings.DEBUG),
        "break_glass_fail_open": getattr(settings, "SERVICE_CONTROL_BREAK_GLASS_FAIL_OPEN", False),
        "status": "unknown",
        "reason": None,
    }
    try:
        client = _get_redis_client()
        if client is None:
            state.update(
                {
                    "status": "fail_open" if _break_glass_fail_open_enabled() else "unavailable",
                    "reason": SERVICE_CONTROL_REDIS_UNAVAILABLE_REASON,
                }
            )
            return state
        client.ping()
        raw_snapshot = client.get(_control_key(service_name))
    except Exception:
        _record_redis_event("readiness_redis_unavailable")
        logger.warning("Service-control Redis readiness check failed for %s.", service_name, exc_info=True)
        state.update(
            {
                "status": "fail_open" if _break_glass_fail_open_enabled() else "unavailable",
                "reason": SERVICE_CONTROL_REDIS_UNAVAILABLE_REASON,
            }
        )
        return state

    if not raw_snapshot:
        _record_redis_event("readiness_snapshot_missing")
        state.update(
            {
                "status": "missing_snapshot",
                "reason": SERVICE_CONTROL_REDIS_SNAPSHOT_MISSING_REASON,
                "can_reconcile_from_database": True,
            }
        )
        return state

    try:
        if isinstance(raw_snapshot, bytes):
            raw_snapshot = raw_snapshot.decode("utf-8")
        snapshot = _validate_snapshot(json.loads(str(raw_snapshot)), service_name)
    except (TypeError, ValueError):
        state.update({"status": "invalid_snapshot", "reason": "service_control_snapshot_invalid"})
        return state

    if snapshot and snapshot.get("unavailable_reason"):
        state.update({"status": "invalid_snapshot", "reason": snapshot.get("unavailable_reason")})
        return state

    state.update(
        {
            "status": "ready",
            "reason": None,
            "snapshot_present": True,
            "service_enabled": bool(snapshot.get("is_enabled")) if snapshot else None,
            "rate_limit_per_minute": snapshot.get("rate_limit_per_minute") if snapshot else None,
        }
    )
    return state


def is_service_control_exempt_path(path):
    exempt_prefixes = getattr(
        settings,
        "SERVICE_CONTROL_EXEMPT_PATH_PREFIXES",
        DEFAULT_EXEMPT_PATH_PREFIXES,
    )
    normalized_path = str(path or "")
    for raw_prefix in exempt_prefixes:
        prefix = str(raw_prefix or "").strip()
        if not prefix:
            continue
        if normalized_path == prefix or normalized_path.startswith(prefix.rstrip("/") + "/"):
            return True
    return False


def _get_client_key(request):
    return get_client_ip(request) or "unknown"


def is_rate_limited(service_name, client_key, rate_limit_per_minute):
    client = _get_redis_client()
    if client is None:
        return _fail_closed_on_redis_unavailable()
    if not rate_limit_per_minute:
        return False
    window_start = int(time.time() // 60)
    key = _rate_key(service_name, client_key, window_start)
    try:
        raw_count = client.incr(key)
        current_count = int(str(raw_count))
        if current_count == 1:
            client.expire(key, 70)
        return current_count > int(rate_limit_per_minute)
    except Exception:
        _record_redis_event("rate_limit_failed")
        logger.exception("Failed to apply Redis rate limit for %s.", service_name)
        return _fail_closed_on_redis_unavailable()


class ServiceAdminControlMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response
        self.service_name = getattr(settings, "SERVICE_CONTROL_SERVICE_NAME", DEFAULT_SERVICE_NAME)

    def __call__(self, request):
        if is_service_control_exempt_path(request.path):
            return self.get_response(request)

        snapshot = get_service_admin_control_snapshot(self.service_name)
        if snapshot and snapshot.get("unavailable_reason") == SERVICE_CONTROL_REDIS_UNAVAILABLE_REASON:
            return JsonResponse(
                {"detail": "Service control enforcement is temporarily unavailable."},
                status=503,
            )
        if not snapshot:
            return self.get_response(request)

        if snapshot.get("is_enabled") is False:
            return JsonResponse(
                {"detail": "Service is temporarily disabled by administrator."},
                status=503,
            )

        rate_limit_per_minute = snapshot.get("rate_limit_per_minute")
        if rate_limit_per_minute and is_rate_limited(
            self.service_name,
            _get_client_key(request),
            rate_limit_per_minute,
        ):
            return JsonResponse(
                {"detail": "Rate limit exceeded."},
                status=429,
            )

        return self.get_response(request)
