from datetime import timedelta

from django.utils import timezone

SERVICE_NAME = "auth-service"
SERVICE_DOMAIN = "auth"
SERVICE_START_TIME = timezone.now()
ANALYTICS_SNAPSHOT_KEY = "admin_dashboard_summary"
ANALYTICS_SNAPSHOT_WINDOW = "default"
ONLINE_ACTIVITY_WINDOW = timedelta(minutes=15)
SNAPSHOT_STALE_AFTER = timedelta(minutes=30)
ADMIN_SUMMARY_STALE_AFTER = timedelta(minutes=5)
ADMIN_LOGS_SUMMARY_STALE_AFTER = timedelta(minutes=1)
SECURITY_ALERT_WINDOW = timedelta(minutes=15)
SECURITY_FAILURE_BURST_THRESHOLD = 5
USAGE_WINDOWS = {"24h": timedelta(hours=24), "7d": timedelta(days=7)}
LOGIN_WINDOWS = {"1h": timedelta(hours=1), "24h": timedelta(days=1)}
USER_RECENTLY_CREATED_WINDOW = timedelta(days=7)
FEEDBACK_UPSTREAM_UNAVAILABLE_METRICS = (
    {"field": "oldest_pending_feedback_age_seconds", "reason": "Feedback-service monitoring summary does not expose pending queue age."},
    {"field": "moderation_sla_breaches", "reason": "Feedback-service moderation SLA telemetry is not configured."},
)
AUTH_USAGE_ACTION_FIELDS = {
    "login_success_count": "auth.login.success",
    "login_failure_count": "auth.login.failure",
    "logout_count": "auth.logout",
    "user_create_count": "auth.user.create",
    "user_update_count": "auth.user.update",
    "profile_update_count": "auth.user.profile.update",
    "user_delete_count": "auth.user.delete",
    "avatar_update_count": "auth.user.avatar.update",
}
TELEMETRY_WARNINGS = []
PIPELINE_TELEMETRY_UNAVAILABLE_REASON = "Pipeline telemetry is not configured in the current admin control plane."
SERVICE_CONTROL_UNAVAILABLE_REASON = "Service control actions are persisted in auth-service; runtime enforcement must be handled by gateway/service middleware."
SERVICE_CONTROL_ACTION_NAMES = ("enable", "disable", "rate_limit", "maintenance")
