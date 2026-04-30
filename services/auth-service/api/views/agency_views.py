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
from ..models import Agency, AgencyMembership, AgencyReport, AuditLog, User, VerifyToken
from ..permissions import IsAdmin, IsOwnerOrAdmin, normalize_role_name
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
    AgencyPublicReadSerializer,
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

def _can_manage_agencies(user: User) -> bool:
    role = normalize_role_name(getattr(user, "role", None))
    return role in {
        normalize_role_name(User.Role.ADMIN),
        normalize_role_name(User.Role.LOCAL_GOV),
    }


def _can_manage_agency(user: User, agency: Agency) -> bool:
    role = normalize_role_name(getattr(user, "role", None))
    if role == normalize_role_name(User.Role.ADMIN):
        return True
    if role != normalize_role_name(User.Role.LOCAL_GOV):
        return False
    has_verified_membership = AgencyMembership.objects.filter(
        user=user,
        agency=agency,
        is_verified=True,
    ).exists()
    if has_verified_membership:
        return True
    if not getattr(settings, "ALLOW_AGENCY_DOMAIN_AUTH_FALLBACK", False):
        return False
    if getattr(user, "email_verified_at", None) is None:
        return False
    if agency.status != Agency.Status.ACTIVE or not agency.is_verified:
        return False
    email_domain = str(getattr(user, "email", "")).rsplit("@", 1)[-1].lower()
    return bool(email_domain and email_domain == agency.domain.lower())


def _parse_boolean_query_param(value: str | None) -> bool | None:
    if value is None:
        return None

    normalized_value = value.strip().lower()
    if normalized_value in {"1", "true", "yes"}:
        return True
    if normalized_value in {"0", "false", "no"}:
        return False
    return None
@extend_schema_view(
    post=extend_schema(
        summary="Register a new agency",
        description="Create a new agency record.",
        request=AgencyCreateSerializer,
        responses={201: AgencyReadSerializer},
    ),
    get=extend_schema(
        summary="List agencies",
        description="List agencies for directory-style usage.",
        request=None,
        responses={200: AgencyReadSerializer(many=True)},
    ),
)
class AgencyListCreateView(generics.ListCreateAPIView):
    queryset = Agency.objects.all()
    lookup_field = "id"

    def get_queryset(self):
        queryset = Agency.objects.all().order_by("name")
        query_params = self.request.query_params
        search = query_params.get("search", "").strip()
        verified_filter = _parse_boolean_query_param(query_params.get("verified"))
        is_admin_request = normalize_role_name(getattr(self.request.user, "role", None)) == normalize_role_name(User.Role.ADMIN)

        if is_admin_request:
            logger.info(
                "Agency directory requested by admin user",
                extra={
                    "actor_id": str(getattr(self.request.user, "id", "")),
                    "verified_filter": verified_filter,
                    "search": search,
                },
            )
            if verified_filter is not None:
                queryset = queryset.filter(is_verified=verified_filter)
        else:
            queryset = queryset.filter(
                status=Agency.Status.ACTIVE,
                is_verified=True,
            )

        if search:
            queryset = queryset.filter(
                Q(name__icontains=search)
                | Q(email__icontains=search)
                | Q(domain__icontains=search)
                | Q(location__icontains=search)
            )

        return queryset

    def get_serializer_class(self):
        if self.request.method == "POST":
            return AgencyCreateSerializer
        if normalize_role_name(getattr(self.request.user, "role", None)) == normalize_role_name(User.Role.ADMIN):
            return AgencyReadSerializer
        return AgencyPublicReadSerializer

    def get_permissions(self):
        if self.request.method == "GET":
            return [AllowAny()]
        return [IsAuthenticated()]

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        self.perform_create(serializer)
        read_serializer = AgencyReadSerializer(
            serializer.instance,
            context=self.get_serializer_context(),
        )
        headers = self.get_success_headers(read_serializer.data)
        return Response(
            read_serializer.data,
            status=status.HTTP_201_CREATED,
            headers=headers,
        )

    def perform_create(self, serializer):
        if should_enforce_csrf(self.request):
            enforce_csrf(self.request)
        if not _can_manage_agencies(self.request.user):
            raise PermissionDenied("You do not have permission to register agencies.")

        created_agency = serializer.save()
        log_audit_event(
            request=self.request,
            action_code="auth.agency.create",
            target_entity="Agency",
            target_id=created_agency.id,
            changes_json={
                "after": build_instance_snapshot(created_agency),
            },
        )


@extend_schema(
    summary="Retrieve an agency",
    description="Retrieve a single agency for directory-style usage.",
    request=None,
    responses={200: AgencyPublicReadSerializer},
)
class AgencyRetrieveView(generics.RetrieveAPIView):
    queryset = Agency.objects.all()
    lookup_field = "id"
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        if normalize_role_name(getattr(self.request.user, "role", None)) == normalize_role_name(User.Role.ADMIN):
            return Agency.objects.all()
        return Agency.objects.filter(
            status=Agency.Status.ACTIVE,
            is_verified=True,
        )

    def get_serializer_class(self):
        if normalize_role_name(getattr(self.request.user, "role", None)) == normalize_role_name(User.Role.ADMIN):
            return AgencyReadSerializer
        return AgencyPublicReadSerializer


@extend_schema(
    summary="Verify an agency",
    description="Verify an agency and activate it for public directory visibility. Admin only.",
    request=None,
    responses={200: AgencyReadSerializer},
)
class AgencyVerifyView(APIView):
    permission_classes = [IsAdmin]

    def patch(self, request: Request, id) -> Response:
        if should_enforce_csrf(request):
            enforce_csrf(request)

        agency = generics.get_object_or_404(Agency, id=id)
        before_snapshot = build_instance_snapshot(
            agency,
            include_fields={"is_verified", "status"},
        )
        logger.info(
            "Agency verification requested",
            extra={
                "actor_id": str(getattr(request.user, "id", "")),
                "actor_role": getattr(request.user, "role", None),
                "agency_id": str(agency.id),
                "agency_is_verified": agency.is_verified,
                "agency_status": agency.status,
            },
        )

        updated_fields = []
        if not agency.is_verified:
            agency.is_verified = True
            updated_fields.append("is_verified")
        if agency.status != Agency.Status.ACTIVE:
            agency.status = Agency.Status.ACTIVE
            updated_fields.append("status")

        if updated_fields:
            agency.save(update_fields=[*updated_fields, "updated_at"])

        after_snapshot = build_instance_snapshot(
            agency,
            include_fields={"is_verified", "status"},
        )
        logger.info(
            "Agency verification completed",
            extra={
                "actor_id": str(getattr(request.user, "id", "")),
                "agency_id": str(agency.id),
                "updated_fields": updated_fields,
                "agency_is_verified": agency.is_verified,
                "agency_status": agency.status,
            },
        )
        log_audit_event(
            request=request,
            action_code="auth.agency.verify",
            target_entity="Agency",
            target_id=agency.id,
            changes_json=build_changes(before_snapshot, after_snapshot),
        )

        serializer = AgencyReadSerializer(
            agency,
            context={"request": request},
        )
        return Response(serializer.data, status=status.HTTP_200_OK)


@extend_schema(
    summary="Upload or replace agency logo",
    description="Upload or replace an agency logo using MinIO storage.",
    request=AgencyUpdateLogoSerializer,
    responses={200: AgencyReadSerializer},
)
class AgencyLogoUploadView(generics.UpdateAPIView):
    queryset = Agency.objects.all()
    serializer_class = AgencyUpdateLogoSerializer
    lookup_field = "id"
    permission_classes = [IsAuthenticated]

    def get_object(self):
        agency = super().get_object()
        if not _can_manage_agency(self.request.user, agency):
            raise PermissionDenied("You do not have permission to update agency logos.")
        return agency

    def put(self, request, *args, **kwargs):
        return self.partial_update(request, *args, **kwargs)

    def patch(self, request, *args, **kwargs):
        return self.partial_update(request, *args, **kwargs)

    def partial_update(self, request, *args, **kwargs):
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        self.perform_update(serializer)

        read_serializer = AgencyReadSerializer(
            instance,
            context=self.get_serializer_context(),
        )
        return Response(read_serializer.data, status=status.HTTP_200_OK)

    def perform_update(self, serializer):
        if should_enforce_csrf(self.request):
            enforce_csrf(self.request)
        agency = self.get_object()
        before_snapshot = build_instance_snapshot(agency, include_fields={"logo_key"})
        updated_agency = serializer.save()
        after_snapshot = build_instance_snapshot(updated_agency, include_fields={"logo_key"})
        log_audit_event(
            request=self.request,
            action_code="auth.agency.logo.update",
            target_entity="Agency",
            target_id=updated_agency.id,
            changes_json=build_changes(before_snapshot, after_snapshot),
        )

