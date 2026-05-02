from django.db import models


# =========================
# AIR QUALITY DATA
# =========================
class AirQualityData(models.Model):
    timestamp = models.DateTimeField(help_text="force-migrate")
    province = models.CharField(max_length=100)

    latitude = models.FloatField(null=True, blank=True)
    longitude = models.FloatField(null=True, blank=True)

    us_aqi = models.IntegerField(null=True, blank=True)
    us_aqi_pm2_5 = models.IntegerField(null=True, blank=True)
    us_aqi_pm10 = models.IntegerField(null=True, blank=True)
    us_aqi_nitrogen_dioxide = models.IntegerField(null=True, blank=True)
    us_aqi_carbon_monoxide = models.IntegerField(null=True, blank=True)
    us_aqi_ozone = models.IntegerField(null=True, blank=True)
    us_aqi_sulphur_dioxide = models.IntegerField(null=True, blank=True)

    class Meta:
        db_table = "air_quality_data"
        unique_together = ("province", "timestamp")


# =========================
# WEATHER DATA
# =========================
class WeatherData(models.Model):
    province = models.TextField()
    timestamp = models.DateTimeField(help_text="force-migrate")

    latitude = models.FloatField(null=True, blank=True)
    longitude = models.FloatField(null=True, blank=True)

    temperature_2m = models.FloatField(null=True, blank=True)
    relative_humidity_2m = models.FloatField(null=True, blank=True)
    rain = models.FloatField(null=True, blank=True)
    dew_point_2m = models.FloatField(null=True, blank=True)

    weather_code = models.IntegerField(null=True, blank=True)
    surface_pressure = models.FloatField(null=True, blank=True)

    cloud_cover = models.FloatField(null=True, blank=True)
    cloud_cover_low = models.FloatField(null=True, blank=True)
    cloud_cover_mid = models.FloatField(null=True, blank=True)
    cloud_cover_high = models.FloatField(null=True, blank=True)

    wind_speed_10m = models.FloatField(null=True, blank=True)
    wind_speed_100m = models.FloatField(null=True, blank=True)
    wind_direction_10m = models.FloatField(null=True, blank=True)
    wind_direction_100m = models.FloatField(null=True, blank=True)
    wind_gusts_10m = models.FloatField(null=True, blank=True)

    class Meta:
        db_table = "weather_data"
        unique_together = ("province", "timestamp")


# =========================
# PREDICTION (WEATHER)
# =========================
class Prediction(models.Model):
    province = models.CharField(max_length=100)
    created_at = models.DateTimeField()

    target_timestamp = models.DateTimeField()
    horizon_hour = models.IntegerField()

    temperature = models.FloatField()
    rain_probability = models.FloatField()
    rain_class = models.IntegerField()

    class Meta:
        
        db_table = "prediction"
        unique_together = ("province", "created_at", "target_timestamp")


# =========================
# AIR PREDICTION
# =========================
class AirPrediction(models.Model):
    forecast_id = models.UUIDField()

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


# =========================
# HAZARD ALERTS
# =========================
class HazardAlert(models.Model):
    id = models.CharField(primary_key=True, max_length=255)

    province = models.CharField(max_length=255)

    type = models.CharField(max_length=50)
    severity = models.CharField(max_length=50)

    alert_value = models.DecimalField(max_digits=10, decimal_places=2)

    timestamp = models.DateTimeField()
    date = models.CharField(max_length=100)

    description = models.TextField()

    class Meta:
        db_table = "hazard_alerts"