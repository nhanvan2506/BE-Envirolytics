import json
import logging
import os
from datetime import timedelta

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
from rest_framework.views import APIView
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.tokens import RefreshToken
from rest_framework_simplejwt.views import TokenObtainPairView
from uuid6 import uuid7

from .audit import build_changes, build_instance_snapshot, log_audit_event
from .models import Agency, AgencyReport, AuditLog, User, VerifyToken
from .permissions import IsAdmin, IsOwnerOrAdmin
from .security import (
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
from .serializers import (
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
    ResetPasswordConfirmSerializer,
    UserCreateSerializer,
    UserReadSerializer,
    UserUpdateAvatarSerializer,
    UserUpdateSerializer,
)
from .token_utils import (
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


class ServiceUnavailable(APIException):
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    default_detail = 'Service is temporarily unavailable.'
    default_code = 'service_unavailable'


def _get_error_value(errors, key: str) -> str | None:
    value = errors.get(key) if isinstance(errors, dict) else None
    if isinstance(value, list) and value:
        value = value[0]
    return str(value) if value is not None else None


def _is_activation_required_error(errors) -> bool:
    return _get_error_value(errors, "code") == "email_activation_required"


def _build_frontend_origin(request: Request) -> str:
    origin = request.META.get("HTTP_ORIGIN")
    if origin:
        return origin.rstrip("/")
    return "http://localhost:5173"


def _build_password_reset_url(request: Request, email: str, token: str) -> str:
    from urllib.parse import urlencode

    query = urlencode({"email": email, "token": token})
    return f"{_build_frontend_origin(request)}/reset-password?{query}"


def _send_activation_otp(user: User) -> VerifyToken:
    token, otp_code = create_email_verify_token(user=user)
    send_otp_email(
        recipient=user.email,
        otp_code=otp_code,
        expires_in_minutes=EMAIL_VERIFY_TTL_MINUTES,
        recipient_name=user.first_name,
    )
    return token


def _send_password_reset_link(request: Request, user: User) -> VerifyToken:
    token, reset_token = create_password_reset_token(user=user)
    send_password_reset_email(
        recipient=user.email,
        reset_url=_build_password_reset_url(request, user.email, reset_token),
        expires_in_minutes=PASSWORD_RESET_TTL_MINUTES,
        recipient_name=user.first_name,
    )
    return token


# ==========================================
# 1. HELPER: Centralized Cookie Logic
# ==========================================
def set_auth_cookies(
    response: Response,
    access_token: str | None = None,
    refresh_token: str | None = None,
) -> None:
    """Set only the HttpOnly cookies required for authentication transport."""
    cookie_settings = build_cookie_settings()

    if access_token:
        response.set_cookie(
            key="access_token",
            value=access_token,
            max_age=settings.SIMPLE_JWT["ACCESS_TOKEN_LIFETIME"].total_seconds(),
            httponly=True,
            **cookie_settings,
        )

    if refresh_token:
        response.set_cookie(
            key="refresh_token",
            value=refresh_token,
            max_age=settings.SIMPLE_JWT["REFRESH_TOKEN_LIFETIME"].total_seconds(),
            httponly=True,
            **cookie_settings,
        )


# ==========================================
# 2. AUTHENTICATION VIEWS
# ==========================================
@extend_schema(auth=[])
class CustomTokenObtainPairView(TokenObtainPairView):
    serializer_class = CustomTokenObtainPairSerializer
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request, *args, **kwargs):
        """Login and issue device-scoped JWT cookies tied to a session id."""
        if should_enforce_csrf(request):
            enforce_csrf(request)
        ensure_csrf_cookie(request)

        submitted_username = request.data.get("username")
        serializer = self.get_serializer(data=request.data)
        if not serializer.is_valid():
            error_status = status.HTTP_400_BAD_REQUEST
            if _is_activation_required_error(serializer.errors):
                error_status = status.HTTP_403_FORBIDDEN
            elif "detail" in serializer.errors and len(serializer.errors) == 1:
                error_status = status.HTTP_401_UNAUTHORIZED
            response = Response(serializer.errors, status=error_status)
            clear_auth_cookies(response)
            log_audit_event(
                request=request,
                action_code="auth.login.failure",
                target_entity="UserSession",
                target_id=submitted_username,
                changes_json={
                    "username": submitted_username,
                    "result": {
                        "before": "anonymous",
                        "after": "failed",
                    },
                },
            )
            return response

        user = serializer.user
        client_ip = get_client_ip(request)
        user_agent = request.META.get("HTTP_USER_AGENT", "")
        revoke_prior_device_sessions(user_agent=user_agent, ip_address=client_ip)
        session = create_user_session(
            user=user,
            refresh_jti=f"bootstrap:{uuid7()}",
            user_agent=user_agent,
            ip_address=client_ip,
        )
        refresh_token, access_token, refresh_jti = issue_tokens_for_session(user, session)
        target_session_id = str(user.id)
        if session is not None:
            session.refresh_jti = refresh_jti
            session.save(update_fields=["refresh_jti", "updated_at"])
            limit_active_user_sessions(user, current_session=session)
            target_session_id = str(session.session_key)

        response_data = dict(serializer.validated_data)
        response_data.pop("access", None)
        response_data.pop("refresh", None)
        response = Response(response_data, status=status.HTTP_200_OK)
        set_auth_cookies(
            response,
            access_token=access_token,
            refresh_token=refresh_token,
        )

        changes_json = {
            "username": submitted_username,
            "result": {
                "before": "anonymous",
                "after": "authenticated",
            },
        }
        if session is not None:
            changes_json["session_key"] = str(session.session_key)

        log_audit_event(
            request=request,
            actor_id=user.id,
            action_code="auth.login.success",
            target_entity="UserSession",
            target_id=target_session_id,
            changes_json=changes_json,
        )
        return response


@extend_schema(auth=[])
class CookieTokenRefreshView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request: Request, *args, **kwargs) -> Response:
        """Refresh the current device session and rotate the refresh token."""
        if should_enforce_csrf(request):
            enforce_csrf(request)
        ensure_csrf_cookie(request)

        refresh_token = request.COOKIES.get("refresh_token")
        if not refresh_token:
            response = Response(
                {"detail": "Refresh token missing"},
                status=status.HTTP_401_UNAUTHORIZED,
            )
            clear_auth_cookies(response)
            return response

        try:
            current_refresh = RefreshToken(refresh_token)
            try:
                session = resolve_session_by_sid(current_refresh.get(SESSION_CLAIM))
            except SessionSchemaUnavailable:
                user = User.objects.get(id=current_refresh[settings.SIMPLE_JWT["USER_ID_CLAIM"]])
                if not user.is_active() or user.is_suspended():
                    raise TokenError("User account is not active")

                if settings.SIMPLE_JWT.get("BLACKLIST_AFTER_ROTATION", False):
                    current_refresh.blacklist()

                new_refresh_token, access_token, _ = issue_tokens_for_session(user)
            else:
                if session is None or session.refresh_jti != str(current_refresh["jti"]):
                    raise TokenError("Refresh token does not match an active session")
                if not session.user.is_active() or session.user.is_suspended():
                    raise TokenError("User account is not active")

                if settings.SIMPLE_JWT.get("BLACKLIST_AFTER_ROTATION", False):
                    current_refresh.blacklist()

                new_refresh_token, access_token, new_refresh_jti = issue_tokens_for_session(
                    session.user,
                    session,
                )
                session.refresh_jti = new_refresh_jti
                session.last_seen_at = timezone.now()
                session.save(update_fields=["refresh_jti", "last_seen_at", "updated_at"])
        except (TokenError, User.DoesNotExist):
            response = Response(
                {"detail": "Refresh token invalid or expired"},
                status=status.HTTP_401_UNAUTHORIZED,
            )
            clear_auth_cookies(response)
            return response

        response = Response({"detail": "Token refreshed"}, status=status.HTTP_200_OK)
        set_auth_cookies(
            response,
            access_token=access_token,
            refresh_token=new_refresh_token,
        )
        return response


@api_view(["GET"])
@permission_classes([AllowAny])
def csrf(request):
    """Bootstrap the CSRF cookie for cookie-authenticated clients."""
    ensure_csrf_cookie(request)
    return Response({"detail": "CSRF cookie set"}, status=status.HTTP_200_OK)


@api_view(["POST"])
@permission_classes([AllowAny])
def logout(request):
    """Revoke the current device session and clear all auth cookies."""
    if should_enforce_csrf(request):
        enforce_csrf(request)
    ensure_csrf_cookie(request)

    session = getattr(request, "auth_session", None)
    refresh_token = request.COOKIES.get("refresh_token")
    if refresh_token:
        try:
            current_refresh = RefreshToken(refresh_token)
            try:
                session = session or resolve_session_by_sid(current_refresh.get(SESSION_CLAIM))
            except SessionSchemaUnavailable:
                session = None
                current_refresh.blacklist()
            else:
                if session is not None and session.refresh_jti == str(current_refresh["jti"]):
                    current_refresh.blacklist()
        except TokenError:
            pass

    if session is not None:
        mark_session_revoked(session)

    user_id = getattr(getattr(session, "user", None), "id", None) or getattr(
        request.user,
        "id",
        None,
    )
    target_id = str(getattr(session, "session_key", user_id)) if user_id else None

    response = Response(
        {"detail": "Successfully logged out"}, status=status.HTTP_200_OK
    )
    clear_auth_cookies(response)
    log_audit_event(
        request=request,
        actor_id=user_id,
        action_code="auth.logout",
        target_entity="UserSession",
        target_id=target_id,
        changes_json={
            "cleared_cookies": list(AUTH_COOKIE_NAMES),
            "result": {
                "before": "authenticated",
                "after": "logged_out",
            },
        },
    )
    return response


# ==========================================
# 3. USER MANAGEMENT VIEWS
# ==========================================


@extend_schema_view(
    post=extend_schema(
        summary="Register a new user",
        description="Create a new user account. No authentication required.",
        auth=[],  # Explicitly clear auth requirements for docs
        request=UserCreateSerializer,
        responses={201: UserReadSerializer},
        examples=[
            OpenApiExample(
                name="Register Example",
                value={
                    "username": "johndoe",
                    "password": "securepassword123",
                    "email": "john@example.com",
                    "first_name": "John",
                    "last_name": "Doe",
                    "phone": "0123456789",
                    "region_id": 1,
                },
            ),
        ],
    ),
    get=extend_schema(
        summary="List users (Admin)",
        description="List all users. Only accessible to admins.",
        # IMPORTANT: Remove 'request=UserReadSerializer'.
        # GET requests do not have a body.
        request=None,
        responses={200: UserReadSerializer(many=True)},
    ),
)
class UserListCreateView(generics.ListCreateAPIView):
    queryset = User.objects.all()

    def get_queryset(self):
        return User.objects.filter(deleted_at__isnull=True)

    def get_serializer_class(self):
        if self.request.method == "POST":
            return UserCreateSerializer
        return UserReadSerializer

    def get_permissions(self):
        if self.request.method == "POST":
            return [AllowAny()]
        return [IsAdmin()]

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        self.perform_create(serializer)
        read_serializer = UserReadSerializer(serializer.instance, context=self.get_serializer_context())
        headers = self.get_success_headers(read_serializer.data)
        return Response(read_serializer.data, status=status.HTTP_201_CREATED, headers=headers)

    def perform_create(self, serializer):
        created_user = serializer.save()
        changes_json = {
            "after": build_instance_snapshot(
                created_user,
                exclude_fields={"password"},
            ),
        }
        if (
            created_user.status == User.Status.INACTIVE
            and created_user.email_verified_at is None
        ):
            verification_token = _send_activation_otp(created_user)
            changes_json["activation_token_id"] = str(verification_token.id)

        log_audit_event(
            request=self.request,
            actor_id=created_user.id,
            action_code="auth.user.create",
            target_entity="User",
            target_id=created_user.id,
            changes_json=changes_json,
        )


@extend_schema(auth=[], request=ActivationConfirmSerializer)
class ActivationConfirmView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request: Request, *args, **kwargs) -> Response:
        serializer = ActivationConfirmSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        email = serializer.validated_data["email"]
        otp_code = serializer.validated_data["otp_code"]

        user = User.objects.filter(email__iexact=email, deleted_at__isnull=True).first()
        if user is None:
            return Response(
                {"detail": "Invalid or expired activation code."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if user.email_verified_at is not None and user.status == User.Status.ACTIVE:
            return Response(
                {"detail": "Account is already active."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        token = find_matching_active_token(
            user=user,
            token_type=VerifyToken.TokenType.EMAIL_VERIFY,
            raw_value=otp_code,
        )
        if token is None:
            return Response(
                {"detail": "Invalid or expired activation code."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        consume_token(token=token)
        user.status = User.Status.ACTIVE
        user.email_verified_at = timezone.now()
        user.save(update_fields=["status", "email_verified_at", "updated_at"])
        log_audit_event(
            request=request,
            actor_id=user.id,
            action_code="auth.user.activate",
            target_entity="User",
            target_id=user.id,
            changes_json={"token_id": str(token.id)},
        )
        return Response(
            {"detail": "Account activated successfully."},
            status=status.HTTP_200_OK,
        )


@extend_schema(auth=[], request=ActivationResendSerializer)
class ActivationResendView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request: Request, *args, **kwargs) -> Response:
        serializer = ActivationResendSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        email = serializer.validated_data["email"]

        user = User.objects.filter(email__iexact=email, deleted_at__isnull=True).first()
        if user is None:
            return Response(
                {"detail": "If the account requires activation, a new code has been sent."},
                status=status.HTTP_200_OK,
            )
        if user.email_verified_at is not None and user.status == User.Status.ACTIVE:
            return Response(
                {"detail": "Account is already active."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        verification_token = _send_activation_otp(user)
        log_audit_event(
            request=request,
            actor_id=user.id,
            action_code="auth.user.activation_resend",
            target_entity="VerifyToken",
            target_id=verification_token.id,
            changes_json={"user_id": str(user.id)},
        )
        return Response(
            {"detail": "A new activation code has been sent."},
            status=status.HTTP_200_OK,
        )


@extend_schema(auth=[], request=ForgotPasswordSerializer)
class ForgotPasswordView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request: Request, *args, **kwargs) -> Response:
        serializer = ForgotPasswordSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        email = serializer.validated_data["email"]

        user = User.objects.filter(email__iexact=email, deleted_at__isnull=True).first()
        if user is not None:
            reset_token = _send_password_reset_link(request, user)
            log_audit_event(
                request=request,
                actor_id=user.id,
                action_code="auth.password_reset.request",
                target_entity="VerifyToken",
                target_id=reset_token.id,
                changes_json={"user_id": str(user.id)},
            )

        return Response(
            {"detail": "If the email exists, password reset instructions have been sent."},
            status=status.HTTP_200_OK,
        )


@extend_schema(auth=[], request=ResetPasswordConfirmSerializer)
class ResetPasswordConfirmView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request: Request, *args, **kwargs) -> Response:
        serializer = ResetPasswordConfirmSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        email = serializer.validated_data["email"]
        raw_token = serializer.validated_data["token"]
        password = serializer.validated_data["password"]

        user = User.objects.filter(email__iexact=email, deleted_at__isnull=True).first()
        if user is None:
            return Response(
                {"detail": "Invalid or expired password reset token."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        token = find_matching_active_token(
            user=user,
            token_type=VerifyToken.TokenType.PASSWORD_RESET,
            raw_value=raw_token,
        )
        if token is None:
            return Response(
                {"detail": "Invalid or expired password reset token."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        consume_token(token=token)
        user.set_password(password)
        user.save(update_fields=["password", "updated_at"])
        log_audit_event(
            request=request,
            actor_id=user.id,
            action_code="auth.password_reset.confirm",
            target_entity="User",
            target_id=user.id,
            changes_json={"token_id": str(token.id)},
        )
        return Response(
            {"detail": "Password has been reset successfully."},
            status=status.HTTP_200_OK,
        )


@extend_schema(
    summary="Retrieve, update, or delete a user (Owner or Admin)",
    description="Retrieve, update, or delete a user. Only accessible to the user themselves or admins.",
    request=None,
    responses={200: UserReadSerializer, 204: None},
)
class UserRetrieveUpdateDestroyView(generics.RetrieveUpdateDestroyAPIView):
    """
    GET/PUT/PATCH: Owner or Admin.
    DELETE: Admin only.
    """

    queryset = User.objects.all()
    lookup_field = "id"

    def get_queryset(self):
        if self.request.method == "DELETE":
            return User.objects.all()
        return User.objects.filter(deleted_at__isnull=True)

    def get_serializer_class(self):
        if self.request.method in ["PUT", "PATCH"]:
            if getattr(self.request.user, "role", None) == User.Role.ADMIN:
                return AdminUserUpdateSerializer
            return UserUpdateSerializer
        return UserReadSerializer

    def get_permissions(self):
        if self.request.method == "DELETE":
            return [IsAdmin()]
        # Note: IsOwnerOrAdmin usually requires IsAuthenticated implicitly,
        # but better to be explicit.
        return [IsAuthenticated(), IsOwnerOrAdmin()]

    def perform_update(self, serializer):
        if should_enforce_csrf(self.request):
            enforce_csrf(self.request)
        user = self.get_object()
        before_snapshot = build_instance_snapshot(user, exclude_fields={"password"})
        updated_user = serializer.save()
        after_snapshot = build_instance_snapshot(updated_user, exclude_fields={"password"})
        log_audit_event(
            request=self.request,
            action_code="auth.user.update",
            target_entity="User",
            target_id=updated_user.id,
            changes_json=build_changes(before_snapshot, after_snapshot),
        )

    def perform_destroy(self, instance):
        if should_enforce_csrf(self.request):
            enforce_csrf(self.request)
        before_snapshot = build_instance_snapshot(instance, exclude_fields={"password"})
        target_id = instance.id
        instance.deleted_at = timezone.now()
        instance.status = User.Status.INACTIVE
        instance.save(update_fields=["deleted_at", "status", "updated_at"])
        log_audit_event(
            request=self.request,
            action_code="auth.user.delete",
            target_entity="User",
            target_id=target_id,
            changes_json={"before": before_snapshot},
        )


@extend_schema(
    summary="Update user profile",
    description="Endpoint for users to manage their own profile without providing ID.",
    # tags=["Users"],
    request=UserUpdateSerializer,
    responses={200: UserReadSerializer},
)
class UserProfileUpdateView(generics.RetrieveUpdateAPIView):
    """
    Endpoint for users to manage their own profile without providing ID.
    """

    permission_classes = [IsAuthenticated]  # IsOwner logic handled by get_object

    def get_serializer_class(self):
        if self.request.method in ["PUT", "PATCH"]:
            return UserUpdateSerializer
        return UserReadSerializer

    def get_object(self):
        return self.request.user

    def perform_update(self, serializer):
        if should_enforce_csrf(self.request):
            enforce_csrf(self.request)
        user = self.get_object()
        before_snapshot = build_instance_snapshot(user, exclude_fields={"password"})
        updated_user = serializer.save()
        after_snapshot = build_instance_snapshot(updated_user, exclude_fields={"password"})
        log_audit_event(
            request=self.request,
            action_code="auth.user.profile.update",
            target_entity="User",
            target_id=updated_user.id,
            changes_json=build_changes(before_snapshot, after_snapshot),
        )


def _generate_avatar_url(user):
    """
    Generate avatar URL based on user's avatar_key.

    Args:
        user (User): User instance

    Returns:
        str: Full avatar URL if user has avatar, None otherwise
             Format: {MINIO_ENDPOINT_EXTERNAL}/{MINIO_BUCKET_IAM}/{avatar_key}
    """
    if user.avatar_key:
        return f"{MINIO_ENDPOINT_EXTERNAL}/{MINIO_BUCKET_IAM}/{user.avatar_key}"
    return None


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def get_user_profile(request):
    """
    Get current authenticated user's profile.

    Returns the authenticated user's full profile including the current avatar URL.
    """
    serializer = UserReadSerializer(request.user)
    return Response(serializer.data, status=status.HTTP_200_OK)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def get_user_name(request, user_id):
    """
    Lightweight endpoint to get specific user details by ID.

    Returns user information including the current avatar URL.
    The avatar URL follows the stored MinIO key format:
    Format: http://localhost:9000/iam/<user_uuid>/<filename>

    Note: Standard UserRetrieveUpdateDestroyView also covers this,
    but this function allows specific json formatting.
    """
    try:
        user = User.objects.get(id=user_id)
        # Using a dictionary is fine for simple data,
        # but beware of exposing emails to random auth users.
        return Response(
            {
                "id": str(user.id),
                "first_name": user.first_name,
                "last_name": user.last_name,
                "email": user.email,
                "avatar_url": _generate_avatar_url(user),  # Current avatar URL
                # "username": user.username, # Uncomment if needed as per docstring
            },
            status=status.HTTP_200_OK,
        )
    except User.DoesNotExist:
        return Response({"error": "User not found"}, status=status.HTTP_404_NOT_FOUND)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def get_user_activity_summary(request):
    """Return the authenticated user's audit activity summary."""

    weekday_labels = ["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"]
    local_now = timezone.localtime(timezone.now())
    week_start = (local_now - timedelta(days=local_now.weekday())).replace(
        hour=0,
        minute=0,
        second=0,
        microsecond=0,
    )

    weekly_logs = AuditLog.objects.filter(
        actor_id=request.user.id,
        created_at__gte=week_start,
    ).only("created_at")

    daily_activity_counts = {label: 0 for label in weekday_labels}
    for created_at in weekly_logs.values_list("created_at", flat=True):
        day_label = timezone.localtime(created_at).strftime("%a").upper()
        if day_label in daily_activity_counts:
            daily_activity_counts[day_label] += 1

    user_logs = AuditLog.objects.filter(actor_id=request.user.id)

    return Response(
        {
            "daily_activity": [
                {"day": label, "count": daily_activity_counts[label]}
                for label in weekday_labels
            ],
            "stats": {
                "total_events": user_logs.count(),
                "login_success": user_logs.filter(
                    action_code="auth.login.success"
                ).count(),
                "login_failure": user_logs.filter(
                    action_code="auth.login.failure"
                ).count(),
                "logout": user_logs.filter(action_code="auth.logout").count(),
            },
        },
        status=status.HTTP_200_OK,
    )


def _can_manage_agencies(user: User) -> bool:
    role = getattr(user, "role", None)
    return role in {User.Role.ADMIN, User.Role.LOCAL_GOV}


def _parse_boolean_query_param(value: str | None) -> bool | None:
    if value is None:
        return None

    normalized_value = value.strip().lower()
    if normalized_value in {"1", "true", "yes"}:
        return True
    if normalized_value in {"0", "false", "no"}:
        return False
    return None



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
        is_admin_request = getattr(self.request.user, "role", None) == User.Role.ADMIN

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
        return AgencyReadSerializer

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
    responses={200: AgencyReadSerializer},
)
class AgencyRetrieveView(generics.RetrieveAPIView):
    queryset = Agency.objects.all()
    serializer_class = AgencyReadSerializer
    lookup_field = "id"
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        queryset = Agency.objects.all()
        if getattr(self.request.user, "role", None) == User.Role.ADMIN:
            return queryset
        return queryset.filter(status=Agency.Status.ACTIVE, is_verified=True)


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
        if not _can_manage_agencies(self.request.user):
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
            parsed_created_from = parse_datetime(created_from)
            if parsed_created_from is not None:
                queryset = queryset.filter(created_at__gte=parsed_created_from)

        created_to = params.get("created_to")
        if created_to:
            parsed_created_to = parse_datetime(created_to)
            if parsed_created_to is not None:
                queryset = queryset.filter(created_at__lte=parsed_created_to)

        return queryset


# ==========================================
# 4. AVATAR UPLOAD VIEW
# ==========================================
class UserAvatarUploadView(generics.UpdateAPIView):
    """
    Upload or update user avatar to MinIO S3 storage.

    Handles avatar uploads for a specific user (by ID) or the current authenticated user.
    Automatically deletes old avatar before uploading new one.
    Returns full user profile including the new avatar URL.

    Endpoints:
        POST /users/<uuid:id>/avatar/    - Update avatar for specific user (owner or admin)
        POST /users/me/avatar/           - Update avatar for current user (authenticated)

    Permission:
        - For /users/<uuid:id>/avatar/: IsAuthenticated + IsOwnerOrAdmin
        - For /users/me/avatar/: IsAuthenticated

    Request:
        multipart/form-data with 'avatar' field containing image file
        {
            "avatar": <image_file> (JPEG, PNG, GIF, WebP, BMP, TIFF)
        }

    Response (200 OK):
        Full user profile with new avatar_url:
        {
            "id": "...",
            "username": "...",
            "email": "...",
            "first_name": "...",
            "last_name": "...",
            "phone": "...",
            "region_id": 1,
            "avatar_url": "http://localhost:9000/iam/<user_uuid>/<filename>",
            "created_at": "...",
            "updated_at": "..."
        }

    Errors:
        400 Bad Request: Invalid image or validation failure
        401 Unauthorized: Not authenticated
        403 Forbidden: User is not the owner or admin (for /users/<uuid:id>/avatar/)
        404 Not Found: User does not exist

    Implementation:
        - Uses UserUpdateAvatarSerializer to handle upload and MinIO storage
        - Serializer automatically deletes old avatar if it exists
        - Avatar stored with user-scoped key: <user_uuid>/<filename>
        - MinIO credentials loaded from environment variables
        - Returns UserReadSerializer with updated avatar_url
    """

    queryset = User.objects.all()
    serializer_class = UserUpdateAvatarSerializer
    lookup_field = "id"
    permission_classes = [IsAuthenticated, IsOwnerOrAdmin]

    def get_serializer_class(self):
        """Return appropriate serializer based on HTTP method."""
        if self.request.method in ["PUT", "PATCH"]:
            return UserUpdateAvatarSerializer
        return UserReadSerializer

    def get_object(self):
        """
        Retrieve the user object based on URL pattern or current user.

        For /users/<uuid:id>/avatar/: Lookup by UUID
        For /users/me/avatar/: Return current authenticated user

        Returns:
            User: The user instance to update avatar for
        """
        # Check if URL contains 'id' parameter (e.g., /users/<uuid:id>/avatar/)
        if self.kwargs.get("id"):
            obj = super().get_object()
        else:
            # For /users/me/avatar/, use current authenticated user
            obj = self.request.user

        # Check permissions
        self.check_object_permissions(self.request, obj)
        return obj

    def put(self, request, *args, **kwargs):
        """
        Handle PUT request for avatar upload.

        Replaces existing avatar with new one.
        Returns full updated user profile.
        """
        return self.partial_update(request, *args, **kwargs)

    def patch(self, request, *args, **kwargs):
        """
        Handle PATCH request for avatar upload.

        Uploads new avatar (same behavior as PUT for single-field updates).
        Returns full updated user profile.
        """
        return self.partial_update(request, *args, **kwargs)

    def partial_update(self, request, *args, **kwargs):
        """
        Update user avatar.

        Uses UserUpdateAvatarSerializer to handle:
        1. Avatar file validation
        2. Old avatar deletion from MinIO
        3. New avatar upload to MinIO
        4. Store avatar_key in user model

        Returns full user profile via UserReadSerializer.
        """
        partial = kwargs.pop("partial", False)
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        self.perform_update(serializer)

        # Return full user profile with updated avatar URL
        read_serializer = UserReadSerializer(instance)
        return Response(read_serializer.data)

    def perform_update(self, serializer):
        """Save the updated user with new avatar."""
        user = self.get_object()
        before_snapshot = build_instance_snapshot(user, include_fields={"avatar_key"})
        updated_user = serializer.save()
        after_snapshot = build_instance_snapshot(updated_user, include_fields={"avatar_key"})
        log_audit_event(
            request=self.request,
            action_code="auth.user.avatar.update",
            target_entity="User",
            target_id=updated_user.id,
            changes_json=build_changes(before_snapshot, after_snapshot),
        )
