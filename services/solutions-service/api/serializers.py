from rest_framework import serializers

from .models import (
    AuditLog,
    GenerationStatus,
    RecommendationCard,
    RecommendationRequest,
    ScenarioType,
    TraceStatus,
    TraceType,
)


class HealthSerializer(serializers.Serializer):
    status = serializers.CharField()


class RecommendationCardSerializer(serializers.ModelSerializer):
    class Meta:
        model = RecommendationCard
        fields = [
            "id",
            "rank",
            "title",
            "summary",
            "category",
            "priority",
            "score",
            "rationale",
            "actions",
            "inputs_used",
            "trace",
        ]


class GenerationTraceSerializer(serializers.Serializer):
    trace_type = serializers.ChoiceField(choices=TraceType.choices)
    provider_name = serializers.CharField(allow_blank=True, required=False, default="")
    model_name = serializers.CharField(allow_blank=True, required=False, default="")
    status = serializers.ChoiceField(choices=TraceStatus.choices)
    latency_ms = serializers.FloatField(required=False, allow_null=True)
    input_payload = serializers.JSONField(required=False)
    output_payload = serializers.JSONField(required=False)
    error_message = serializers.CharField(allow_blank=True, required=False, default="")


class ForecastReferenceSerializer(serializers.Serializer):
    province_name = serializers.CharField(required=False, allow_blank=True)
    region_name = serializers.CharField(required=False, allow_blank=True)
    endpoint = serializers.CharField(required=False, allow_blank=True)


class GenerateRecommendationRequestSerializer(serializers.Serializer):
    region_id = serializers.IntegerField()
    region_name = serializers.CharField(required=False, allow_blank=True, default="")
    forecast_time = serializers.DateTimeField(required=False)
    scenario_type = serializers.ChoiceField(choices=ScenarioType.choices)
    time_range = serializers.CharField(required=False, allow_blank=True, default="24hours")
    request_mode = serializers.ChoiceField(
        choices=RecommendationRequest._meta.get_field("request_mode").choices,
        required=False,
        default=RecommendationRequest._meta.get_field("request_mode").default,
    )
    forecast_payload = serializers.JSONField(required=False, default=dict)
    forecast_reference = ForecastReferenceSerializer(required=False, default=dict)
    scenario_overrides = serializers.JSONField(required=False, default=dict)

    def validate(self, attrs):
        request_mode = attrs.get("request_mode")
        forecast_payload = attrs.get("forecast_payload") or {}
        forecast_reference = attrs.get("forecast_reference") or {}

        if request_mode == RecommendationRequest._meta.get_field("request_mode").default:
            if not forecast_payload:
                raise serializers.ValidationError(
                    {"forecast_payload": "forecast_payload is required for DIRECT request mode."}
                )
        else:
            province_name = forecast_reference.get("province_name") or forecast_reference.get("region_name")
            if not province_name:
                raise serializers.ValidationError(
                    {"forecast_reference": "province_name or region_name is required for FORECAST_REFERENCE mode."}
                )

        scenario_overrides = attrs.get("scenario_overrides")
        if scenario_overrides is not None and not isinstance(scenario_overrides, dict):
            raise serializers.ValidationError(
                {"scenario_overrides": "scenario_overrides must be a JSON object."}
            )

        return attrs


class RecommendationRequestSerializer(serializers.ModelSerializer):
    cards = RecommendationCardSerializer(many=True, read_only=True)
    traces = GenerationTraceSerializer(many=True, read_only=True)
    request_id = serializers.UUIDField(source="id", read_only=True)
    scenario = serializers.SerializerMethodField()

    class Meta:
        model = RecommendationRequest
        fields = [
            "request_id",
            "region_id",
            "region_name",
            "forecast_time",
            "scenario",
            "request_mode",
            "status",
            "generation_metadata",
            "latest_error",
            "cards",
            "traces",
            "created_at",
            "updated_at",
        ]

    def get_scenario(self, obj):
        return {
            "type": obj.scenario_type,
            "time_range": obj.time_range,
            "overrides": obj.scenario_overrides,
        }


class RecommendationRequestListQuerySerializer(serializers.Serializer):
    region_id = serializers.IntegerField(required=False)
    status = serializers.ChoiceField(choices=GenerationStatus.choices, required=False)
    scenario_type = serializers.ChoiceField(choices=ScenarioType.choices, required=False)


class AuditLogReadSerializer(serializers.ModelSerializer):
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
