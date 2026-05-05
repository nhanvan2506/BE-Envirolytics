from django.db import models


class WhatIfSimulationRun(models.Model):
    forecast_id = models.CharField(max_length=64, primary_key=True)
    scenario = models.CharField(max_length=50)
    province = models.CharField(max_length=255)

    created_at = models.DateTimeField()
    latest_observation_timestamp = models.DateTimeField(null=True, blank=True)

    forecast_horizon_hours = models.IntegerField()
    forecast_horizon_days = models.FloatField()

    request_payload = models.JSONField(default=dict, blank=True)
    summary = models.JSONField(default=dict, blank=True)
    predictions = models.JSONField(default=list, blank=True)
    result_payload = models.JSONField(default=dict, blank=True)

    class Meta:
        db_table = "whatif_simulation_runs"
        ordering = ["-created_at"]
