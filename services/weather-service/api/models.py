from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.db import models
from django.utils import timezone
from uuid6 import uuid7

# Create your models here.


class QualityFlag(models.TextChoices):
    QC_PASSED = "QC_PASSED", "QC Passed"
    SUSPECT = "SUSPECT", "Suspect"
    CORRECTED = "CORRECTED", "Corrected"
    ESTIMATED = "ESTIMATED", "Estimated"


class DataType(models.TextChoices):
    AIR = "AIR", "Air Quality"
    WEATHER = "WEATHER", "Weather"
    RAINFALL = "RAINFALL", "Rainfall"
    SATELLITEIMG = "SATELLITEIMG", "Satellite Image"


class DataProvider(models.Model):
    id = models.AutoField(primary_key=True)
    name = models.CharField(max_length=255)
    api_endpoint = models.URLField(max_length=500, blank=True, default="")
    auth_config = models.JSONField(blank=True, null=True)  # Store API token/config
    last_sync_at = models.DateTimeField(blank=True, null=True)
    is_active = models.BooleanField(default=True)

    def __str__(self):
        return self.name


class EnvironmentData(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)

    observed_at = models.DateTimeField()
    region_id = models.IntegerField()

    # Tọa độ địa lý
    location_lat = models.DecimalField(
        max_digits=9, decimal_places=6, null=True, blank=True
    )
    location_lon = models.DecimalField(
        max_digits=9, decimal_places=6, null=True, blank=True
    )

    type = models.CharField(max_length=20, choices=DataType.choices)
    quality = models.CharField(
        max_length=20, choices=QualityFlag.choices, null=True, blank=True
    )
    ingested_at = models.DateTimeField(auto_now_add=True)

    provider = models.ForeignKey(DataProvider, on_delete=models.SET_NULL, null=True)

    class Meta:
        abstract = True  # Quan trọng: Class này sẽ không tạo bảng riêng trong DB
        indexes = [
            models.Index(fields=["observed_at", "region_id"]),
        ]


class Weather(EnvironmentData):
    temp_c = models.DecimalField(max_digits=5, decimal_places=2)
    humidity_pct = models.DecimalField(max_digits=5, decimal_places=2)
    wind_speed_mps = models.DecimalField(max_digits=6, decimal_places=2)
    # Optional peak gust speed (meters per second)
    wind_gust_mps = models.DecimalField(
        max_digits=6, decimal_places=2, null=True, blank=True
    )
    wind_dir_deg = models.DecimalField(
        max_digits=5, decimal_places=1, null=True, blank=True
    )
    # UV index / value (e.g., 15.67)
    uv = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    weather_code = models.CharField(max_length=50, null=True, blank=True)

    class Meta(EnvironmentData.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["provider", "observed_at", "region_id"],
                name="unique_weather_provider_obs_region",
            ),
        ]

    def save(self, *args, **kwargs):
        self.type = DataType.WEATHER
        super().save(*args, **kwargs)


class Air(EnvironmentData):
    aqi = models.IntegerField()
    pm2_5 = models.DecimalField(max_digits=6, decimal_places=2)
    pm10 = models.DecimalField(max_digits=6, decimal_places=2)

    class Meta(EnvironmentData.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["provider", "observed_at", "region_id"],
                name="unique_air_provider_obs_region",
            ),
        ]

    def save(self, *args, **kwargs):
        self.type = DataType.AIR
        super().save(*args, **kwargs)


class Rainfall(EnvironmentData):
    rainfall_mm = models.DecimalField(max_digits=6, decimal_places=2)
    intensity_mmph = models.DecimalField(
        max_digits=6, decimal_places=2, null=True, blank=True
    )
    acc_24h_mm = models.DecimalField(
        max_digits=6, decimal_places=2, null=True, blank=True
    )

    class Meta(EnvironmentData.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["provider", "observed_at", "region_id"],
                name="unique_rainfall_provider_obs_region",
            ),
        ]

    def save(self, *args, **kwargs):
        self.type = DataType.RAINFALL
        super().save(*args, **kwargs)
