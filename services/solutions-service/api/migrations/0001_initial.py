# Generated manually for solutions-service bootstrap.

import uuid

from django.db import migrations, models


class Migration(migrations.Migration):
    initial = True

    dependencies = []

    operations = [
        migrations.CreateModel(
            name="RecommendationRequest",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("requester_id", models.CharField(blank=True, default="", max_length=255)),
                ("region_id", models.IntegerField()),
                ("region_name", models.CharField(blank=True, default="", max_length=255)),
                ("forecast_time", models.DateTimeField()),
                ("scenario_type", models.CharField(choices=[("AIR_QUALITY", "Air Quality"), ("RAINFALL", "Rainfall"), ("TEMPERATURE", "Temperature"), ("WIND_SPEED", "Wind Speed")], max_length=50)),
                ("time_range", models.CharField(blank=True, default="24hours", max_length=50)),
                ("request_mode", models.CharField(choices=[("DIRECT", "Direct Payload"), ("FORECAST_REFERENCE", "Forecast Reference")], default="DIRECT", max_length=50)),
                ("status", models.CharField(choices=[("PENDING", "Pending"), ("COMPLETED", "Completed"), ("FAILED", "Failed"), ("PARTIAL", "Partial")], default="PENDING", max_length=20)),
                ("forecast_payload", models.JSONField(blank=True, default=dict)),
                ("forecast_reference", models.JSONField(blank=True, default=dict)),
                ("scenario_overrides", models.JSONField(blank=True, default=dict)),
                ("generation_metadata", models.JSONField(blank=True, default=dict)),
                ("raw_response", models.JSONField(blank=True, default=dict)),
                ("latest_error", models.TextField(blank=True, default="")),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
            options={
                "ordering": ["-created_at"],
            },
        ),
        migrations.CreateModel(
            name="RecommendationCard",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("rank", models.PositiveIntegerField()),
                ("title", models.CharField(max_length=255)),
                ("summary", models.TextField()),
                ("category", models.CharField(max_length=100)),
                ("priority", models.CharField(choices=[("Low", "Low"), ("Medium", "Medium"), ("High", "High")], max_length=10)),
                ("score", models.DecimalField(decimal_places=2, max_digits=6)),
                ("rationale", models.TextField(blank=True, default="")),
                ("actions", models.JSONField(blank=True, default=list)),
                ("inputs_used", models.JSONField(blank=True, default=dict)),
                ("trace", models.JSONField(blank=True, default=dict)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("request", models.ForeignKey(on_delete=models.deletion.CASCADE, related_name="cards", to="api.recommendationrequest")),
            ],
            options={
                "ordering": ["rank", "created_at"],
            },
        ),
        migrations.CreateModel(
            name="GenerationTrace",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("trace_type", models.CharField(choices=[("GENERATOR", "Generator"), ("JUDGE", "Judge"), ("FALLBACK", "Fallback"), ("FORECAST_SOURCE", "Forecast Source")], max_length=30)),
                ("provider_name", models.CharField(blank=True, default="", max_length=100)),
                ("model_name", models.CharField(blank=True, default="", max_length=255)),
                ("status", models.CharField(choices=[("COMPLETED", "Completed"), ("FAILED", "Failed"), ("SKIPPED", "Skipped")], max_length=20)),
                ("latency_ms", models.FloatField(blank=True, null=True)),
                ("input_payload", models.JSONField(blank=True, default=dict)),
                ("output_payload", models.JSONField(blank=True, default=dict)),
                ("error_message", models.TextField(blank=True, default="")),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("request", models.ForeignKey(on_delete=models.deletion.CASCADE, related_name="traces", to="api.recommendationrequest")),
            ],
            options={
                "ordering": ["created_at"],
            },
        ),
        migrations.AddIndex(
            model_name="recommendationrequest",
            index=models.Index(fields=["region_id", "forecast_time"], name="api_recomme_region__9873f7_idx"),
        ),
        migrations.AddIndex(
            model_name="recommendationrequest",
            index=models.Index(fields=["scenario_type", "status"], name="api_recomme_scenari_64c51e_idx"),
        ),
        migrations.AddIndex(
            model_name="recommendationrequest",
            index=models.Index(fields=["requester_id", "-created_at"], name="api_recomme_request_9eb619_idx"),
        ),
        migrations.AddConstraint(
            model_name="recommendationcard",
            constraint=models.UniqueConstraint(fields=("request", "rank"), name="solutions_unique_request_rank"),
        ),
        migrations.AddIndex(
            model_name="generationtrace",
            index=models.Index(fields=["trace_type", "status"], name="api_generat_trace_t_8953a3_idx"),
        ),
        migrations.AddIndex(
            model_name="generationtrace",
            index=models.Index(fields=["request", "created_at"], name="api_generat_request_2028be_idx"),
        ),
    ]
