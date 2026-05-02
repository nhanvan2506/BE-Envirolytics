from django.utils import timezone
from rest_framework import serializers

from .models import Air, AuditLog, DataProvider, Rainfall, Weather


class DataProviderSerializer(serializers.ModelSerializer):
    """
    Serializer for DataProvider model.

    - `last_sync_at` is read-only (managed by ingestion / sync processes).
    """

    class Meta:
        model = DataProvider
        fields = [
            "id",
            "name",
            "api_endpoint",
            "auth_config",
            "last_sync_at",
            "is_active",
        ]
        read_only_fields = ["id", "last_sync_at"]
        extra_kwargs = {"auth_config": {"write_only": True, "required": False}}


class _BaseEnvironmentSerializer(serializers.ModelSerializer):
    """
    Base serializer with common environment data fields and validations.

    Concrete serializers for each model (Weather, Air, Rainfall) inherit from this.
    This base serializer exposes `provider` as a nested read representation and
    accepts `provider_id` on write.
    """

    # Provide full provider details on read, accept provider id on write
    provider = DataProviderSerializer(read_only=True)
    provider_id = serializers.PrimaryKeyRelatedField(
        queryset=DataProvider.objects.all(),
        source="provider",
        write_only=True,
        required=False,
        allow_null=True,
    )

    class Meta:
        # `model` set on concrete serializers
        abstract = True

    def validate_region_id(self, value):
        if value is None:
            raise serializers.ValidationError("region_id is required.")
        if value < 0:
            raise serializers.ValidationError(
                "region_id must be a non-negative integer."
            )
        return value

    def validate_location_lat(self, value):
        if value is None:
            return value
        if not (-90 <= float(value) <= 90):
            raise serializers.ValidationError(
                "location_lat must be between -90 and 90."
            )
        return value

    def validate_location_lon(self, value):
        if value is None:
            return value
        if not (-180 <= float(value) <= 180):
            raise serializers.ValidationError(
                "location_lon must be between -180 and 180."
            )
        return value

    def validate_observed_at(self, value):
        # Disallow observations that are far in the future (small clock skews allowed)
        if value and value > timezone.now() + timezone.timedelta(minutes=5):
            raise serializers.ValidationError(
                "observed_at cannot be more than 5 minutes in the future."
            )
        return value


class WeatherSerializer(_BaseEnvironmentSerializer):
    """
    Serializer for Weather model.
    """

    class Meta:
        model = Weather
        fields = [
            "id",
            "observed_at",
            "region_id",
            "location_lat",
            "location_lon",
            "type",
            "quality",
            "ingested_at",
            "provider",
            "provider_id",
            # Weather-specific fields
            "temp_c",
            "humidity_pct",
            "wind_speed_mps",
            "wind_gust_mps",
            "wind_dir_deg",
            "uv",
            "weather_code",
        ]
        read_only_fields = ["id", "ingested_at", "type", "provider"]

    def validate_temp_c(self, value):
        # Reasonable bounds for temperature in Celsius
        if value < -100 or value > 100:
            raise serializers.ValidationError(
                "temp_c appears out of reasonable range (-100 to 100 C)."
            )
        return value

    def validate_humidity_pct(self, value):
        if value < 0 or value > 100:
            raise serializers.ValidationError("humidity_pct must be between 0 and 100.")
        return value

    def validate_wind_speed_mps(self, value):
        if value < 0:
            raise serializers.ValidationError("wind_speed_mps must be non-negative.")
        return value

    def validate_wind_dir_deg(self, value):
        if value is None:
            return value
        if value < 0 or value >= 360:
            raise serializers.ValidationError("wind_dir_deg must be in [0, 360).")
        return value

    def validate_wind_gust_mps(self, value):
        # Optional field — allow None, otherwise must be non-negative
        if value is None:
            return value
        if value < 0:
            raise serializers.ValidationError("wind_gust_mps must be non-negative.")
        return value

    def validate_uv(self, value):
        # UV value / index must be non-negative if provided
        if value is None:
            return value
        if value < 0:
            raise serializers.ValidationError("uv must be non-negative.")
        return value


class AirSerializer(_BaseEnvironmentSerializer):
    """
    Serializer for Air model.
    """

    class Meta:
        model = Air
        fields = [
            "id",
            "observed_at",
            "region_id",
            "location_lat",
            "location_lon",
            "type",
            "quality",
            "ingested_at",
            "provider",
            "provider_id",
            # Air-specific fields
            "aqi",
            "pm2_5",
            "pm10",
        ]
        read_only_fields = ["id", "ingested_at", "type", "provider"]

    def validate_aqi(self, value):
        if value < 0:
            raise serializers.ValidationError("aqi must be non-negative.")
        return value

    def validate_pm2_5(self, value):
        if value < 0:
            raise serializers.ValidationError("pm2_5 must be non-negative.")
        return value

    def validate_pm10(self, value):
        if value < 0:
            raise serializers.ValidationError("pm10 must be non-negative.")
        return value


class RainfallSerializer(_BaseEnvironmentSerializer):
    """
    Serializer for Rainfall model.
    """

    class Meta:
        model = Rainfall
        fields = [
            "id",
            "observed_at",
            "region_id",
            "location_lat",
            "location_lon",
            "type",
            "quality",
            "ingested_at",
            "provider",
            "provider_id",
            # Rainfall-specific fields
            "rainfall_mm",
            "intensity_mmph",
            "acc_24h_mm",
        ]
        read_only_fields = ["id", "ingested_at", "type", "provider"]

    def validate_rainfall_mm(self, value):
        if value < 0:
            raise serializers.ValidationError("rainfall_mm must be non-negative.")
        return value

    def validate_intensity_mmph(self, value):
        if value is None:
            return value
        if value < 0:
            raise serializers.ValidationError("intensity_mmph must be non-negative.")
        return value

    def validate_acc_24h_mm(self, value):
        if value is None:
            return value
        if value < 0:
            raise serializers.ValidationError("acc_24h_mm must be non-negative.")
        return value


class AuditLogReadSerializer(serializers.ModelSerializer):
    """Read-only serializer for weather service audit log records."""

    class Meta:
        model = AuditLog
        fields = [
            "id",
            "service_name",
            "actor_id",
            "action_code",
            "target_entity",
            "target_id",
            "changes_json",
            "ip_address",
            "created_at",
        ]
        read_only_fields = fields
