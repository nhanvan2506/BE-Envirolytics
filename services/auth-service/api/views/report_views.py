import json
import logging
import os
from datetime import timedelta
from urllib.parse import urlparse

from django.conf import settings
from django.db import OperationalError, ProgrammingError
from django.db.models import Q
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from drf_spectacular.utils import OpenApiExample, extend_schema, extend_schema_view
from rest_framework import generics, status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.exceptions import APIException, PermissionDenied
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle
from rest_framework.views import APIView
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.tokens import RefreshToken
from rest_framework_simplejwt.views import TokenObtainPairView
from uuid6 import uuid7

from ..audit import build_changes, build_instance_snapshot, log_audit_event
from ..models import Agency, AgencyReport, AuditLog, User, VerifyToken
from ..permissions import IsAdmin, IsOwnerOrAdmin
from .agency_views import _can_manage_agencies
from ..security import (
    AUTH_COOKIE_NAMES,
    SESSION_CLAIM,
    SessionSchemaUnavailable,
    build_cookie_settings,
    clear_auth_cookies,
    create_user_session,
    ensure_csrf_cookie,
    enforce_csrf,
    get_client_ip,
    issue_tokens_for_session,
    limit_active_user_sessions,
    mark_session_revoked,
    resolve_session_by_sid,
    revoke_prior_device_sessions,
    should_enforce_csrf,
)
from ..serializers import (
    ActivationConfirmSerializer,
    ActivationResendSerializer,
    AdminUserUpdateSerializer,
    AgencyCreateSerializer,
    AgencyReadSerializer,
    AgencyReportCreateSerializer,
    AgencyUpdateLogoSerializer,
    AuditLogReadSerializer,
    CustomTokenObtainPairSerializer,
    ForgotPasswordSerializer,
    PublicUserCreateSerializer,
    ResetPasswordConfirmSerializer,
    UserCreateSerializer,
    UserReadSerializer,
    UserUpdateAvatarSerializer,
    UserUpdateSerializer,
)
from ..token_utils import (
    EMAIL_VERIFY_TTL_MINUTES,
    PASSWORD_RESET_TTL_MINUTES,
    consume_token,
    create_email_verify_token,
    create_password_reset_token,
    find_matching_active_token,
)
from shared.email_sender import send_otp_email, send_password_reset_email
# ============================================================================
# MinIO Configuration
# ============================================================================
MINIO_ENDPOINT_EXTERNAL = settings.MINIO_ENDPOINT_EXTERNAL
MINIO_BUCKET_IAM = settings.MINIO_BUCKET_IAM
logger = logging.getLogger(__name__)

LOGIN_FAILURE_LOCK_THRESHOLD = getattr(settings, "LOGIN_FAILURE_LOCK_THRESHOLD", 5)
LOGIN_LOCKOUT_MINUTES = getattr(settings, "LOGIN_LOCKOUT_MINUTES", 15)
ACTIVATION_RESEND_RESPONSE = {
    "detail": "If the account requires activation, a new code has been sent."
}

class ServiceUnavailable(APIException):
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    default_detail = 'Service is temporarily unavailable.'
    default_code = 'service_unavailable'
def _serialize_report_agency(agency: Agency) -> dict:
    return {
        "id": str(agency.id),
        "name": agency.name,
        "email": agency.email,
        "location": agency.location,
    }



def _build_pdf_report_preview(report_payload: dict) -> dict:
    return {
        "kind": "document",
        "mime_type": "application/pdf",
        "render_mode": "text_blocks",
        "metadata": {
            "title": report_payload["title"],
            "agency_count": len(report_payload["agencies"]),
            "generated_at": report_payload["generated_at"],
        },
        "blocks": [
            {"type": "heading", "text": report_payload["title"]},
            {"type": "paragraph", "label": "Summary", "text": report_payload["summary"]},
            {"type": "paragraph", "label": "Scenario", "text": report_payload["scenario"]},
            {"type": "paragraph", "label": "Action Plan", "text": report_payload["action_plan"]},
            {"type": "paragraph", "label": "Location", "text": report_payload["location"]},
            {
                "type": "list",
                "label": "Agencies",
                "items": [agency["name"] for agency in report_payload["agencies"]],
            },
            {
                "type": "json",
                "label": "Forecast Data",
                "text": json.dumps(
                    report_payload["forecast_data"],
                    ensure_ascii=False,
                    indent=2,
                    sort_keys=True,
                ),
            },
        ],
    }



def _build_excel_report_preview(report_payload: dict) -> dict:
    forecast_data = report_payload["forecast_data"]
    forecast_rows = []
    if isinstance(forecast_data, dict):
        forecast_rows = [
            {"key": str(key), "value": value}
            for key, value in forecast_data.items()
        ]
    elif isinstance(forecast_data, list):
        forecast_rows = [
            {"index": index, "value": value}
            for index, value in enumerate(forecast_data, start=1)
        ]
    elif forecast_data not in ({}, [], None, ""):
        forecast_rows = [{"key": "value", "value": forecast_data}]

    return {
        "kind": "workbook",
        "sheets": [
            {
                "name": "Summary",
                "columns": [
                    {"key": "field", "label": "Field"},
                    {"key": "value", "label": "Value"},
                ],
                "rows": [
                    {"field": "Title", "value": report_payload["title"]},
                    {"field": "Summary", "value": report_payload["summary"]},
                    {"field": "Scenario", "value": report_payload["scenario"]},
                    {"field": "Action Plan", "value": report_payload["action_plan"]},
                    {"field": "Location", "value": report_payload["location"]},
                    {
                        "field": "Primary Agency",
                        "value": (
                            report_payload["primary_agency"]["name"]
                            if report_payload["primary_agency"] is not None
                            else ""
                        ),
                    },
                ],
            },
            {
                "name": "Agencies",
                "columns": [
                    {"key": "id", "label": "ID"},
                    {"key": "name", "label": "Name"},
                    {"key": "email", "label": "Email"},
                    {"key": "location", "label": "Location"},
                ],
                "rows": report_payload["agencies"],
            },
            {
                "name": "Forecast Data",
                "columns": [
                    {"key": "key", "label": "Key"},
                    {"key": "value", "label": "Value"},
                ],
                "rows": forecast_rows,
            },
        ],
    }



def _build_report_preview_payload(validated_data: dict) -> dict:
    primary_agency = validated_data.get("agency")
    agencies = validated_data.get("agencies") or ([] if primary_agency is None else [primary_agency])
    report_payload = {
        "title": validated_data["title"],
        "summary": validated_data["summary"],
        "location": validated_data["location"],
        "format": validated_data["format"],
        "scenario": validated_data.get("scenario", ""),
        "action_plan": validated_data.get("action_plan", ""),
        "forecast_data": validated_data.get("forecast_data", {}),
        "contact_email": validated_data.get("contact_email", ""),
        "contact_information": validated_data.get("contact_information", {}),
        "generated_at": timezone.now().isoformat(),
        "primary_agency": (
            _serialize_report_agency(primary_agency) if primary_agency is not None else None
        ),
        "agencies": [_serialize_report_agency(agency) for agency in agencies],
    }

    if validated_data["format"] == AgencyReport.ReportFormat.EXCEL:
        preview_payload = _build_excel_report_preview(report_payload)
    else:
        preview_payload = _build_pdf_report_preview(report_payload)

    return {
        "format": validated_data["format"],
        "report": report_payload,
        "preview": preview_payload,
    }

@extend_schema(
    summary="Submit situational report",
    description="Create a situational report from raw data payloads, with agency links optional.",
    request=AgencyReportCreateSerializer,
    responses={201: AgencyReportCreateSerializer},
)
class AgencyReportCreateView(generics.CreateAPIView):
    queryset = AgencyReport.objects.all()
    serializer_class = AgencyReportCreateSerializer
    permission_classes = [IsAuthenticated]

    def perform_create(self, serializer):
        if should_enforce_csrf(self.request):
            enforce_csrf(self.request)
        if not _can_manage_agencies(self.request.user):
            raise PermissionDenied(
                "You do not have permission to submit agency reports."
            )

        try:
            created_report = serializer.save(reporter=self.request.user)
            log_audit_event(
                request=self.request,
                actor_id=self.request.user.id,
                action_code="auth.agency.report.create",
                target_entity="AgencyReport",
                target_id=created_report.id,
                changes_json={
                    "after": {
                        **build_instance_snapshot(created_report),
                        "agencies": [
                            str(agency_id)
                            for agency_id in created_report.agencies.values_list("id", flat=True)
                        ],
                    },
                },
            )
        except (OperationalError, ProgrammingError) as exc:
            logger.exception(
                "Agency report creation failed because auth-service migrations are not fully applied."
            )
            raise ServiceUnavailable(
                "Agency report schema is out of date. Run auth-service migrations and retry."
            ) from exc


@extend_schema(
    summary="Preview situational report",
    description="Validate raw report input and return a preview payload without persisting a report.",
    request=AgencyReportCreateSerializer,
    responses={200: dict},
)
class AgencyReportPreviewView(generics.GenericAPIView):
    serializer_class = AgencyReportCreateSerializer
    permission_classes = [IsAuthenticated]

    def post(self, request, *args, **kwargs):
        if should_enforce_csrf(request):
            enforce_csrf(request)
        if not _can_manage_agencies(request.user):
            raise PermissionDenied(
                "You do not have permission to preview agency reports."
            )

        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        return Response(
            _build_report_preview_payload(serializer.validated_data),
            status=status.HTTP_200_OK,
        )
