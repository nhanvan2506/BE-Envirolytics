from __future__ import annotations

from typing import Any, cast

from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework import generics, permissions, status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from .audit import build_instance_snapshot, log_audit_event
from .models import (
    AuditLog,
    GenerationStatus,
    GenerationTrace,
    RecommendationCard,
    RecommendationRequest,
    RequestMode,
)
from .permissions import IsAdmin, normalize_role_name
from .serializers import (
    AuditLogReadSerializer,
    GenerateRecommendationRequestSerializer,
    RecommendationRequestListQuerySerializer,
    RecommendationRequestSerializer,
)
from .services.forecast_client import ForecastClientError, fetch_forecast_payload
from .services.recommendation_engine import generate_recommendation_bundle


def _is_admin_user(user) -> bool:
    return bool(
        getattr(user, "is_authenticated", False)
        and normalize_role_name(getattr(user, "role", None)) == "admin"
    )


def _get_requester_id(request) -> str:
    user = getattr(request, "user", None)
    user_id = getattr(user, "id", "") if user else ""
    return str(user_id or "")


class HealthCheckView(APIView):
    permission_classes = [AllowAny]

    def get(self, request):
        return Response({"status": "ok"}, status=status.HTTP_200_OK)


class RecommendationGenerateView(APIView):
    permission_classes = [permissions.IsAuthenticated]
    throttle_scope = "solutions_generate"

    def post(self, request):
        serializer = GenerateRecommendationRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        validated_data = cast(dict[str, Any], serializer.validated_data)

        recommendation_request = RecommendationRequest.objects.create(
            requester_id=_get_requester_id(request),
            region_id=validated_data["region_id"],
            region_name=validated_data.get("region_name", ""),
            forecast_time=validated_data.get("forecast_time", timezone.now()),
            scenario_type=validated_data["scenario_type"],
            time_range=validated_data.get("time_range", "24hours"),
            request_mode=validated_data.get("request_mode", RequestMode.DIRECT),
            status=GenerationStatus.PENDING,
            forecast_reference=validated_data.get("forecast_reference", {}),
            scenario_overrides=validated_data.get("scenario_overrides", {}),
        )

        trace_records = []
        try:
            forecast_payload = validated_data.get("forecast_payload", {})
            if recommendation_request.request_mode == RequestMode.FORECAST_REFERENCE:
                forecast_payload, forecast_trace = fetch_forecast_payload(
                    recommendation_request.forecast_reference
                )
                trace_records.append(forecast_trace)
                if not recommendation_request.region_name:
                    recommendation_request.region_name = (
                        recommendation_request.forecast_reference.get("region_name")
                        or recommendation_request.forecast_reference.get("province_name", "")
                    )

            bundle = generate_recommendation_bundle(
                region_name=recommendation_request.region_name,
                region_id=recommendation_request.region_id,
                forecast_time=recommendation_request.forecast_time,
                scenario_type=recommendation_request.scenario_type,
                time_range=recommendation_request.time_range,
                forecast_payload=forecast_payload,
                scenario_overrides=recommendation_request.scenario_overrides,
            )
            trace_records.extend(bundle["traces"])

            with transaction.atomic():
                recommendation_request.forecast_payload = forecast_payload
                recommendation_request.generation_metadata = bundle["generation_metadata"]
                recommendation_request.raw_response = bundle["raw_response"]
                recommendation_request.latest_error = ""
                recommendation_request.status = GenerationStatus.COMPLETED
                recommendation_request.save(
                    update_fields=[
                        "region_name",
                        "forecast_payload",
                        "generation_metadata",
                        "raw_response",
                        "latest_error",
                        "status",
                        "updated_at",
                    ]
                )

                RecommendationCard.objects.bulk_create(
                    [
                        RecommendationCard(
                            request=recommendation_request,
                            rank=card["rank"],
                            title=card["title"],
                            summary=card["summary"],
                            category=card["category"],
                            priority=card["priority"],
                            score=card["score"],
                            rationale=card["rationale"],
                            actions=card["actions"],
                            inputs_used=card["inputs_used"],
                            trace=card["trace"],
                        )
                        for card in bundle["cards"]
                    ]
                )
                GenerationTrace.objects.bulk_create(
                    [GenerationTrace(request=recommendation_request, **trace) for trace in trace_records]
                )
        except ForecastClientError as exc:
            recommendation_request.status = GenerationStatus.FAILED
            recommendation_request.latest_error = str(exc)
            recommendation_request.save(update_fields=["status", "latest_error", "updated_at"])
            log_audit_event(
                request=request,
                action_code="solutions.recommendation.generate.failed",
                target_entity="RecommendationRequest",
                target_id=recommendation_request.id,
                changes_json={
                    "after": build_instance_snapshot(recommendation_request),
                    "error": str(exc),
                },
            )
            return Response(
                {
                    "detail": str(exc),
                    "request_id": str(recommendation_request.id),
                },
                status=status.HTTP_502_BAD_GATEWAY,
            )
        except Exception as exc:
            recommendation_request.status = GenerationStatus.FAILED
            recommendation_request.latest_error = str(exc)
            recommendation_request.save(update_fields=["status", "latest_error", "updated_at"])
            log_audit_event(
                request=request,
                action_code="solutions.recommendation.generate.failed",
                target_entity="RecommendationRequest",
                target_id=recommendation_request.id,
                changes_json={
                    "after": build_instance_snapshot(recommendation_request),
                    "error": str(exc),
                },
            )
            return Response(
                {
                    "detail": str(exc),
                    "request_id": str(recommendation_request.id),
                },
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        log_audit_event(
            request=request,
            action_code="solutions.recommendation.generate.completed",
            target_entity="RecommendationRequest",
            target_id=recommendation_request.id,
            changes_json={
                "after": build_instance_snapshot(recommendation_request),
                "card_count": RecommendationCard.objects.filter(
                    request=recommendation_request
                ).count(),
                "trace_count": GenerationTrace.objects.filter(
                    request=recommendation_request
                ).count(),
                "request_mode": recommendation_request.request_mode,
            },
        )
        response_serializer = RecommendationRequestSerializer(recommendation_request)
        return Response(response_serializer.data, status=status.HTTP_201_CREATED)


class ScenarioEvaluateView(RecommendationGenerateView):
    """Alias endpoint for scenario-driven recommendation generation."""


class RecommendationRequestListView(generics.ListAPIView):
    serializer_class = RecommendationRequestSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        queryset = RecommendationRequest.objects.prefetch_related("cards", "traces").all()
        query_params = getattr(self.request, "query_params", self.request.GET)
        query_serializer = RecommendationRequestListQuerySerializer(data=query_params)
        query_serializer.is_valid(raise_exception=True)
        filters = cast(dict[str, Any], query_serializer.validated_data)

        if region_id := filters.get("region_id"):
            queryset = queryset.filter(region_id=region_id)
        if status_filter := filters.get("status"):
            queryset = queryset.filter(status=status_filter)
        if scenario_type := filters.get("scenario_type"):
            queryset = queryset.filter(scenario_type=scenario_type)

        if _is_admin_user(self.request.user):
            return queryset
        return queryset.filter(requester_id=_get_requester_id(self.request))


class RecommendationRequestDetailView(generics.RetrieveAPIView):
    serializer_class = RecommendationRequestSerializer
    permission_classes = [permissions.IsAuthenticated]
    lookup_field = "id"
    queryset = RecommendationRequest.objects.prefetch_related("cards", "traces")

    def get_queryset(self):
        queryset = super().get_queryset()
        if _is_admin_user(self.request.user):
            return queryset
        return queryset.filter(requester_id=_get_requester_id(self.request))


class AuditLogListView(generics.ListAPIView):
    serializer_class = AuditLogReadSerializer
    permission_classes = [IsAdmin]

    def get_queryset(self):
        queryset = AuditLog.objects.all().order_by("-created_at")
        params = getattr(self.request, "query_params", self.request.GET)

        actor_id = params.get("actor_id")
        if actor_id:
            queryset = queryset.filter(actor_id=actor_id)

        action_code = params.get("action_code")
        if action_code:
            queryset = queryset.filter(action_code=action_code)

        service_name = params.get("service_name")
        if service_name:
            queryset = queryset.filter(service_name=service_name)

        target_entity = params.get("target_entity")
        if target_entity:
            queryset = queryset.filter(target_entity=target_entity)

        target_id = params.get("target_id")
        if target_id:
            queryset = queryset.filter(target_id=target_id)

        created_from = params.get("created_from")
        if created_from:
            parsed_created_from = parse_datetime(created_from)
            if parsed_created_from is not None:
                queryset = queryset.filter(created_at__gte=parsed_created_from)

        created_to = params.get("created_to")
        if created_to:
            parsed_created_to = parse_datetime(created_to)
            if parsed_created_to is not None:
                queryset = queryset.filter(created_at__lte=parsed_created_to)

        return queryset
