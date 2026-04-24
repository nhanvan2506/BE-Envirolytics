import uuid

from django.db import models


class ScenarioType(models.TextChoices):
    AIR_QUALITY = "AIR_QUALITY", "Air Quality"
    RAINFALL = "RAINFALL", "Rainfall"
    TEMPERATURE = "TEMPERATURE", "Temperature"
    WIND_SPEED = "WIND_SPEED", "Wind Speed"


class RequestMode(models.TextChoices):
    DIRECT = "DIRECT", "Direct Payload"
    FORECAST_REFERENCE = "FORECAST_REFERENCE", "Forecast Reference"


class GenerationStatus(models.TextChoices):
    PENDING = "PENDING", "Pending"
    COMPLETED = "COMPLETED", "Completed"
    FAILED = "FAILED", "Failed"
    PARTIAL = "PARTIAL", "Partial"


class RecommendationPriority(models.TextChoices):
    LOW = "Low", "Low"
    MEDIUM = "Medium", "Medium"
    HIGH = "High", "High"


class TraceType(models.TextChoices):
    GENERATOR = "GENERATOR", "Generator"
    JUDGE = "JUDGE", "Judge"
    FALLBACK = "FALLBACK", "Fallback"
    FORECAST_SOURCE = "FORECAST_SOURCE", "Forecast Source"


class TraceStatus(models.TextChoices):
    COMPLETED = "COMPLETED", "Completed"
    FAILED = "FAILED", "Failed"
    SKIPPED = "SKIPPED", "Skipped"


class RecommendationRequest(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    requester_id = models.CharField(max_length=255, blank=True, default="")
    region_id = models.IntegerField()
    region_name = models.CharField(max_length=255, blank=True, default="")
    forecast_time = models.DateTimeField()
    scenario_type = models.CharField(max_length=50, choices=ScenarioType.choices)
    time_range = models.CharField(max_length=50, blank=True, default="24hours")
    request_mode = models.CharField(
        max_length=50,
        choices=RequestMode.choices,
        default=RequestMode.DIRECT,
    )
    status = models.CharField(
        max_length=20,
        choices=GenerationStatus.choices,
        default=GenerationStatus.PENDING,
    )
    forecast_payload = models.JSONField(default=dict, blank=True)
    forecast_reference = models.JSONField(default=dict, blank=True)
    scenario_overrides = models.JSONField(default=dict, blank=True)
    generation_metadata = models.JSONField(default=dict, blank=True)
    raw_response = models.JSONField(default=dict, blank=True)
    latest_error = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["region_id", "forecast_time"]),
            models.Index(fields=["scenario_type", "status"]),
            models.Index(fields=["requester_id", "-created_at"]),
        ]

    def __str__(self):
        return f"{self.region_name or self.region_id}:{self.scenario_type}:{self.status}"


class RecommendationCard(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    request = models.ForeignKey(
        RecommendationRequest,
        on_delete=models.CASCADE,
        related_name="cards",
    )
    rank = models.PositiveIntegerField()
    title = models.CharField(max_length=255)
    summary = models.TextField()
    category = models.CharField(max_length=100)
    priority = models.CharField(
        max_length=10,
        choices=RecommendationPriority.choices,
    )
    score = models.DecimalField(max_digits=6, decimal_places=2)
    rationale = models.TextField(blank=True, default="")
    actions = models.JSONField(default=list, blank=True)
    inputs_used = models.JSONField(default=dict, blank=True)
    trace = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["rank", "created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["request", "rank"],
                name="solutions_unique_request_rank",
            )
        ]

    def __str__(self):
        request_identifier = getattr(self, "request_id", None) or getattr(
            self.request,
            "id",
            None,
        )
        return f"{request_identifier}:{self.rank}:{self.title}"


class GenerationTrace(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    request = models.ForeignKey(
        RecommendationRequest,
        on_delete=models.CASCADE,
        related_name="traces",
    )
    trace_type = models.CharField(max_length=30, choices=TraceType.choices)
    provider_name = models.CharField(max_length=100, blank=True, default="")
    model_name = models.CharField(max_length=255, blank=True, default="")
    status = models.CharField(max_length=20, choices=TraceStatus.choices)
    latency_ms = models.FloatField(null=True, blank=True)
    input_payload = models.JSONField(default=dict, blank=True)
    output_payload = models.JSONField(default=dict, blank=True)
    error_message = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]
        indexes = [
            models.Index(fields=["trace_type", "status"]),
            models.Index(fields=["request", "created_at"]),
        ]

    def __str__(self):
        request_identifier = getattr(self, "request_id", None) or getattr(
            self.request,
            "id",
            None,
        )
        return f"{request_identifier}:{self.trace_type}:{self.status}"


class AuditLog(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    service_name = models.CharField(
        max_length=100,
        default="solutions-service",
        editable=False,
    )
    actor_id = models.CharField(max_length=255, null=True, blank=True, db_index=True)
    action_code = models.CharField(max_length=100, db_index=True)
    target_entity = models.CharField(max_length=100, db_index=True)
    target_id = models.CharField(max_length=255, null=True, blank=True, db_index=True)
    changes_json = models.JSONField(default=dict, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["service_name", "-created_at"]),
            models.Index(fields=["actor_id", "-created_at"]),
            models.Index(fields=["action_code", "-created_at"]),
            models.Index(fields=["target_entity", "target_id"]),
        ]

    def __str__(self):
        return (
            f"{self.service_name}:{self.action_code}:"
            f"{self.target_entity}:{self.target_id}"
        )
