from django.db import migrations, models


class Migration(migrations.Migration):

    initial = True

    dependencies = []

    operations = [
        migrations.CreateModel(
            name="WhatIfSimulationRun",
            fields=[
                ("forecast_id", models.CharField(max_length=64, primary_key=True, serialize=False)),
                ("scenario", models.CharField(max_length=50)),
                ("province", models.CharField(max_length=255)),
                ("created_at", models.DateTimeField()),
                ("latest_observation_timestamp", models.DateTimeField(blank=True, null=True)),
                ("forecast_horizon_hours", models.IntegerField()),
                ("forecast_horizon_days", models.FloatField()),
                ("request_payload", models.JSONField(blank=True, default=dict)),
                ("summary", models.JSONField(blank=True, default=dict)),
                ("predictions", models.JSONField(blank=True, default=list)),
                ("result_payload", models.JSONField(blank=True, default=dict)),
            ],
            options={
                "db_table": "whatif_simulation_runs",
                "ordering": ["-created_at"],
            },
        ),
    ]
