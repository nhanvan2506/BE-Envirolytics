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
    temp_c = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    humidity_pct = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    wind_speed_mps = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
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
            models.CheckConstraint(
                condition=models.Q(location_lat__isnull=True)
                | models.Q(location_lat__gte=-90, location_lat__lte=90),
                name="weather_location_lat_range",
            ),
            models.CheckConstraint(
                condition=models.Q(location_lon__isnull=True)
                | models.Q(location_lon__gte=-180, location_lon__lte=180),
                name="weather_location_lon_range",
            ),
            models.CheckConstraint(condition=models.Q(region_id__gte=0), name="weather_region_non_negative"),
            models.CheckConstraint(
                condition=models.Q(temp_c__isnull=True)
                | models.Q(temp_c__gte=-100, temp_c__lte=100),
                name="weather_temp_c_range",
            ),
            models.CheckConstraint(
                condition=models.Q(humidity_pct__isnull=True)
                | models.Q(humidity_pct__gte=0, humidity_pct__lte=100),
                name="weather_humidity_range",
            ),
            models.CheckConstraint(
                condition=models.Q(wind_speed_mps__isnull=True) | models.Q(wind_speed_mps__gte=0),
                name="weather_wind_speed_non_negative",
            ),
            models.CheckConstraint(
                condition=models.Q(wind_gust_mps__isnull=True) | models.Q(wind_gust_mps__gte=0),
                name="weather_wind_gust_non_negative",
            ),
            models.CheckConstraint(
                condition=models.Q(wind_dir_deg__isnull=True)
                | models.Q(wind_dir_deg__gte=0, wind_dir_deg__lt=360),
                name="weather_wind_dir_range",
            ),
            models.CheckConstraint(condition=models.Q(uv__isnull=True) | models.Q(uv__gte=0), name="weather_uv_non_negative"),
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
            models.CheckConstraint(
                condition=models.Q(location_lat__isnull=True)
                | models.Q(location_lat__gte=-90, location_lat__lte=90),
                name="air_location_lat_range",
            ),
            models.CheckConstraint(
                condition=models.Q(location_lon__isnull=True)
                | models.Q(location_lon__gte=-180, location_lon__lte=180),
                name="air_location_lon_range",
            ),
            models.CheckConstraint(condition=models.Q(region_id__gte=0), name="air_region_non_negative"),
            models.CheckConstraint(condition=models.Q(aqi__gte=0), name="air_aqi_non_negative"),
            models.CheckConstraint(condition=models.Q(pm2_5__gte=0), name="air_pm2_5_non_negative"),
            models.CheckConstraint(condition=models.Q(pm10__gte=0), name="air_pm10_non_negative"),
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
            models.CheckConstraint(
                condition=models.Q(location_lat__isnull=True)
                | models.Q(location_lat__gte=-90, location_lat__lte=90),
                name="rainfall_location_lat_range",
            ),
            models.CheckConstraint(
                condition=models.Q(location_lon__isnull=True)
                | models.Q(location_lon__gte=-180, location_lon__lte=180),
                name="rainfall_location_lon_range",
            ),
            models.CheckConstraint(condition=models.Q(region_id__gte=0), name="rainfall_region_non_negative"),
            models.CheckConstraint(condition=models.Q(rainfall_mm__gte=0), name="rainfall_mm_non_negative"),
            models.CheckConstraint(
                condition=models.Q(intensity_mmph__isnull=True) | models.Q(intensity_mmph__gte=0),
                name="rainfall_intensity_non_negative",
            ),
            models.CheckConstraint(
                condition=models.Q(acc_24h_mm__isnull=True) | models.Q(acc_24h_mm__gte=0),
                name="rainfall_acc_24h_non_negative",
            ),
        ]

    def save(self, *args, **kwargs):
        self.type = DataType.RAINFALL
        super().save(*args, **kwargs)


class AuditLog(models.Model):
    """Immutable audit log entry for sensitive weather service events."""

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    service_name = models.CharField(
        max_length=100,
        default="weather-service",
        editable=False,
    )
    actor_id = models.UUIDField(null=True, blank=True, db_index=True)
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
        return f"{self.service_name}:{self.action_code}:{self.target_entity}:{self.target_id}"
