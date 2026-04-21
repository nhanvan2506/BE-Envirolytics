import uuid

from django.db import models


class Prediction(models.Model):
    province = models.CharField(max_length=100)
    target_timestamp = models.DateTimeField()
    horizon_hour = models.PositiveIntegerField()
    temperature = models.FloatField()
    rain_probability = models.FloatField()
    rain_class = models.IntegerField()
    created_at = models.DateTimeField()

    class Meta:
        db_table = "prediction"
        ordering = ["province", "target_timestamp"]
        constraints = [
            models.UniqueConstraint(
                fields=["province", "created_at", "target_timestamp"],
                name="unique_prediction_per_province_timestamp",
            )
        ]

    def __str__(self):
        return f"{self.province} @ {self.target_timestamp:%Y-%m-%d %H:%M}"


class AirPrediction(models.Model):
    id = models.BigAutoField(primary_key=True)
    forecast_id = models.UUIDField(default=uuid.uuid4, editable=False)
    province = models.CharField(max_length=100)
    created_at = models.DateTimeField()
    forecast_horizon_hours = models.IntegerField(null=True, blank=True)
    forecast_horizon_days = models.IntegerField(null=True, blank=True)
    latest_observation_timestamp = models.DateTimeField(null=True, blank=True)
    target_timestamp = models.DateTimeField()
    horizon_hour = models.IntegerField(null=True, blank=True)
    aqi = models.FloatField(null=True, blank=True)

    class Meta:
        db_table = "air_prediction"
        ordering = ["province", "target_timestamp"]
        managed = False

    def __str__(self):
        return f"{self.province} AQI @ {self.target_timestamp:%Y-%m-%d %H:%M}"
