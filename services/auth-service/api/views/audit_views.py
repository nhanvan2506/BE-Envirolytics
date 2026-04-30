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
from rest_framework import generics, serializers, status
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

class AuditLogListView(generics.ListAPIView):
    """Allow admins to query and filter audit log records."""

    serializer_class = AuditLogReadSerializer
    permission_classes = [IsAdmin]

    def get_queryset(self):
        queryset = AuditLog.objects.all().order_by("-created_at")
        params = self.request.query_params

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
            try:
                parsed_created_from = parse_datetime(created_from)
            except ValueError:
                parsed_created_from = None
            if parsed_created_from is None:
                raise serializers.ValidationError({"created_from": "Invalid datetime format."})
            queryset = queryset.filter(created_at__gte=parsed_created_from)

        created_to = params.get("created_to")
        if created_to:
            try:
                parsed_created_to = parse_datetime(created_to)
            except ValueError:
                parsed_created_to = None
            if parsed_created_to is None:
                raise serializers.ValidationError({"created_to": "Invalid datetime format."})
            queryset = queryset.filter(created_at__lte=parsed_created_to)

        return queryset
