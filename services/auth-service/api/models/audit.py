from django.contrib.auth.models import AbstractBaseUser, BaseUserManager
from django.core.validators import (
    MaxLengthValidator,
    MinLengthValidator,
    MinValueValidator,
    RegexValidator,
)
from django.db import models
from django.db.models import Q
from django.utils import timezone
from uuid6 import uuid7


class AuditLog(models.Model):
    """Immutable audit log entry for sensitive authentication events."""

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    service_name = models.CharField(max_length=100, default="auth-service", editable=False)
    actor_id = models.UUIDField(null=True, blank=True, db_index=True)
    action_code = models.CharField(max_length=100, db_index=True)
    target_entity = models.CharField(max_length=100, db_index=True)
    target_id = models.CharField(max_length=255, null=True, blank=True, db_index=True)
    changes_json = models.JSONField(default=dict, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        app_label = "api"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["service_name", "-created_at"]),
            models.Index(fields=["actor_id", "-created_at"]),
            models.Index(fields=["action_code", "-created_at"]),
            models.Index(fields=["target_entity", "target_id"]),
        ]

    def __str__(self):
        return f"{self.service_name}:{self.action_code}:{self.target_entity}:{self.target_id}"


class AuthAnalyticsSnapshot(models.Model):
    """Persist a reusable auth dashboard analytics snapshot for admin summary views."""

    id = models.BigAutoField(primary_key=True)
    snapshot_key = models.CharField(max_length=100, db_index=True)
    window_label = models.CharField(max_length=32, default="default", db_index=True)
    source = models.CharField(max_length=100, default="audit_log_aggregation")
    payload_json = models.JSONField(default=dict, blank=True)
    coverage_started_at = models.DateTimeField(null=True, blank=True)
    coverage_ended_at = models.DateTimeField(null=True, blank=True)
    generated_at = models.DateTimeField(auto_now=True, db_index=True)

    class Meta:
        app_label = "api"
        ordering = ["-generated_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["snapshot_key", "window_label"],
                name="api_authanalyticssnapshot_unique_key_window",
            )
        ]
        indexes = [
            models.Index(fields=["snapshot_key", "-generated_at"]),
            models.Index(fields=["window_label", "-generated_at"]),
        ]

    def __str__(self):
        return f"{self.snapshot_key}:{self.window_label}@{self.generated_at.isoformat()}"
