import hashlib
import hmac
import json
import logging
import os
from datetime import timedelta
from urllib.parse import urlparse

from django.conf import settings
from django.core.cache import cache
from django.db import OperationalError, ProgrammingError, transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from drf_spectacular.utils import OpenApiExample, extend_schema, extend_schema_view
from rest_framework import generics, status
from rest_framework.decorators import api_view, permission_classes, throttle_classes
from rest_framework.exceptions import APIException, PermissionDenied, Throttled
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle
from rest_framework.views import APIView
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.tokens import RefreshToken
from rest_framework_simplejwt.views import TokenObtainPairView
from uuid6 import uuid7

from ..audit import build_changes, build_instance_snapshot, hash_audit_identifier, log_audit_event
from ..models import Agency, AuditLog, User, UserSession, VerifyToken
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
    revoke_sessions,
    should_enforce_csrf,
)
from ..serializers import (
    ActivationConfirmSerializer,
    ActivationResendSerializer,
    AdminUserUpdateSerializer,
    AgencyCreateSerializer,
    AgencyReadSerializer,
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
    hash_token_value,
    legacy_hash_token_value,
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
TOKEN_CONFIRM_LOCK_MESSAGE = "Too many invalid verification attempts. Try again later."
ACTIVATION_RESEND_RESPONSE = {
    "detail": "If the account requires activation, a new code has been sent."
}


def _get_public_email_sender(sender_name: str):
    try:
        from api import views as public_views
        return getattr(public_views, sender_name)
    except (AttributeError, ImportError):
        return globals()[sender_name]
 
class LoginRateThrottle(AnonRateThrottle):
    scope = "login"


class ActivationResendRateThrottle(AnonRateThrottle):
    scope = "activation_resend"


class ForgotPasswordRateThrottle(AnonRateThrottle):
    scope = "forgot_password"


class RefreshRateThrottle(AnonRateThrottle):
    scope = "refresh"


class LogoutRateThrottle(AnonRateThrottle):
    scope = "logout"


class ResetPasswordConfirmRateThrottle(AnonRateThrottle):
    scope = "reset_password_confirm"


class SignupRateThrottle(AnonRateThrottle):
    scope = "signup"


class OtpRateThrottle(AnonRateThrottle):
    scope = "otp"

def _token_confirm_cache_digest(kind: str, identifier: str) -> str | None:
    normalized_identifier = str(identifier or "").strip().lower()
    if not normalized_identifier:
        return None
    pepper = getattr(settings, "AUDIT_IDENTIFIER_HMAC_KEY", "") or settings.SECRET_KEY
    message = f"{kind}:{normalized_identifier}".encode("utf-8")
    return hmac.new(str(pepper).encode("utf-8"), message, hashlib.sha256).hexdigest()


def _token_confirm_cache_keys(kind: str, identifier: str) -> tuple[str | None, str | None]:
    digest = _token_confirm_cache_digest(kind, identifier)
    if digest is None:
        return None, None
    return f"auth:token-confirm:{kind}:fail:{digest}", f"auth:token-confirm:{kind}:lock:{digest}"


def _password_reset_lock_identifier(email: str) -> str:
    return str(email or "").strip().lower()


def _password_reset_token_identifier(email: str, raw_token: str) -> str:
    normalized_email = _password_reset_lock_identifier(email)
    token_digest = hash_token_value(raw_token, VerifyToken.TokenType.PASSWORD_RESET)
    return f"{normalized_email}:{token_digest}"


def _check_token_confirm_lock(kind: str, identifier: str) -> None:
    _, lock_key = _token_confirm_cache_keys(kind, identifier)
    if lock_key and cache.get(lock_key):
        raise Throttled(detail=TOKEN_CONFIRM_LOCK_MESSAGE)


def _record_token_confirm_failure(kind: str, identifier: str) -> None:
    fail_key, lock_key = _token_confirm_cache_keys(kind, identifier)
    if not fail_key or not lock_key:
        return
    current_failures = cache.get(fail_key)
    if current_failures is None:
        current_failures = 0
    current_failures = int(current_failures) + 1
    cache.set(
        fail_key,
        current_failures,
        timeout=getattr(settings, "TOKEN_CONFIRM_FAILURE_WINDOW_SECONDS", 15 * 60),
    )
    if current_failures >= getattr(settings, "TOKEN_CONFIRM_FAILURE_LIMIT", 5):
        cache.set(
            lock_key,
            True,
            timeout=getattr(settings, "TOKEN_CONFIRM_LOCK_SECONDS", 15 * 60),
        )
        raise Throttled(detail=TOKEN_CONFIRM_LOCK_MESSAGE)


def _clear_token_confirm_failures(kind: str, identifier: str) -> None:
    fail_key, lock_key = _token_confirm_cache_keys(kind, identifier)
    for cache_key in (fail_key, lock_key):
        if cache_key:
            cache.delete(cache_key)


def _record_failed_login(username):
    user = User.objects.filter(username=username, deleted_at__isnull=True).first()
    if user is None:
        return
    user.failed_login_count += 1
    update_fields = ["failed_login_count", "updated_at"]
    if user.failed_login_count >= LOGIN_FAILURE_LOCK_THRESHOLD:
        user.locked_until = timezone.now() + timedelta(minutes=LOGIN_LOCKOUT_MINUTES)
        update_fields.append("locked_until")
    user.save(update_fields=update_fields)


def _reset_login_failures(user):
    if user.failed_login_count or user.locked_until:
        user.failed_login_count = 0
        user.locked_until = None
        user.save(update_fields=["failed_login_count", "locked_until", "updated_at"])
def _get_error_value(errors, key: str) -> str | None:
    value = errors.get(key) if isinstance(errors, dict) else None
    if isinstance(value, list) and value:
        value = value[0]
    return str(value) if value is not None else None


def _is_activation_required_error(errors) -> bool:
    return _get_error_value(errors, "code") == "email_activation_required"


def _normalize_origin(value: str | None) -> str | None:
    if not value:
        return None
    parsed = urlparse(value.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return None
    return f"{parsed.scheme}://{parsed.netloc}".rstrip("/")


def _build_frontend_origin(request: Request) -> str:
    origin = _normalize_origin(request.META.get("HTTP_ORIGIN"))
    allowed_origins = {
        normalized_origin
        for configured_origin in getattr(settings, "FRONTEND_ALLOWED_ORIGINS", [])
        if (normalized_origin := _normalize_origin(configured_origin)) is not None
    }
    if origin in allowed_origins:
        return origin
    return _normalize_origin(getattr(settings, "FRONTEND_DEFAULT_ORIGIN", None)) or "http://localhost:5173"


def _build_password_reset_url(request: Request, email: str, token: str) -> str:
    from urllib.parse import urlencode

    fragment = urlencode({"email": email, "token": token})
    return f"{_build_frontend_origin(request)}/reset-password#{fragment}"


def _send_activation_otp(user: User) -> VerifyToken:
    token, otp_code = create_email_verify_token(user=user)
    _get_public_email_sender("send_otp_email")(
        recipient=user.email,
        otp_code=otp_code,
        expires_in_minutes=EMAIL_VERIFY_TTL_MINUTES,
        recipient_name=user.first_name,
    )
    return token


def _send_password_reset_link(request: Request, user: User) -> VerifyToken:
    token, reset_token = create_password_reset_token(user=user)
    _get_public_email_sender("send_password_reset_email")(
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


@extend_schema(auth=[])
class CustomTokenObtainPairView(TokenObtainPairView):
    serializer_class = CustomTokenObtainPairSerializer
    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = [LoginRateThrottle]

    def post(self, request, *args, **kwargs):
        """Login and issue device-scoped JWT cookies tied to a session id."""
        if should_enforce_csrf(request):
            enforce_csrf(request)
        ensure_csrf_cookie(request)

        submitted_username = request.data.get("username")
        serializer = self.get_serializer(data=request.data)
        try:
            is_valid = serializer.is_valid()
        except Exception:
            logger.exception("Login failed while validating credentials or issuing tokens.")
            response = Response(
                {"detail": "Login is temporarily unavailable. Please try again later."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
            clear_auth_cookies(response)
            return response

        if not is_valid:
            error_status = status.HTTP_400_BAD_REQUEST
            if "detail" in serializer.errors and len(serializer.errors) == 1:
                error_status = status.HTTP_401_UNAUTHORIZED
            _record_failed_login(submitted_username)
            response = Response(serializer.errors, status=error_status)
            clear_auth_cookies(response)
            submitted_username_hash = hash_audit_identifier(submitted_username)
            log_audit_event(
                request=request,
                action_code="auth.login.failure",
                target_entity="UserSession",
                target_id=submitted_username_hash,
                changes_json={
                    "submitted_identifier_hash": submitted_username_hash,
                    "result": {
                        "before": "anonymous",
                        "after": "failed",
                    },
                },
            )
            return response

        user = serializer.user
        _reset_login_failures(user)
        client_ip = get_client_ip(request)
        user_agent = request.META.get("HTTP_USER_AGENT", "")
        revoke_prior_device_sessions(user=user, user_agent=user_agent, ip_address=client_ip)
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
            "submitted_identifier_hash": hash_audit_identifier(submitted_username),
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
    throttle_classes = [RefreshRateThrottle]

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
                if not getattr(settings, "ALLOW_SESSIONLESS_JWT_FALLBACK", False):
                    raise TokenError("Session validation is unavailable")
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
@throttle_classes([LogoutRateThrottle])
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
@extend_schema(auth=[], request=ActivationConfirmSerializer)
class ActivationConfirmView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = [OtpRateThrottle]

    def post(self, request: Request, *args, **kwargs) -> Response:
        serializer = ActivationConfirmSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        email = serializer.validated_data["email"]
        otp_code = serializer.validated_data["otp_code"]

        _check_token_confirm_lock("activation", email)

        user = User.objects.filter(email__iexact=email, deleted_at__isnull=True).first()
        if user is None:
            _record_token_confirm_failure("activation", email)
            return Response(
                {"detail": "Invalid or expired activation code."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if user.email_verified_at is not None and user.status == User.Status.ACTIVE:
            _record_token_confirm_failure("activation", email)
            return Response(
                {"detail": "Invalid or expired activation code."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        token = find_matching_active_token(
            user=user,
            token_type=VerifyToken.TokenType.EMAIL_VERIFY,
            raw_value=otp_code,
        )
        if token is None:
            _record_token_confirm_failure("activation", email)
            return Response(
                {"detail": "Invalid or expired activation code."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        _clear_token_confirm_failures("activation", email)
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
    throttle_classes = [ActivationResendRateThrottle]

    def post(self, request: Request, *args, **kwargs) -> Response:
        serializer = ActivationResendSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        email = serializer.validated_data["email"]

        user = User.objects.filter(email__iexact=email, deleted_at__isnull=True).first()
        if (
            user is None
            or (user.email_verified_at is not None and user.status == User.Status.ACTIVE)
        ):
            return Response(ACTIVATION_RESEND_RESPONSE, status=status.HTTP_200_OK)

        verification_token = _send_activation_otp(user)
        log_audit_event(
            request=request,
            actor_id=user.id,
            action_code="auth.user.activation_resend",
            target_entity="VerifyToken",
            target_id=verification_token.id,
            changes_json={"user_id": str(user.id)},
        )
        return Response(ACTIVATION_RESEND_RESPONSE, status=status.HTTP_200_OK)


@extend_schema(auth=[], request=ForgotPasswordSerializer)
class ForgotPasswordView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = [ForgotPasswordRateThrottle]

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
    throttle_classes = [ResetPasswordConfirmRateThrottle]

    def post(self, request: Request, *args, **kwargs) -> Response:
        serializer = ResetPasswordConfirmSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        email = serializer.validated_data["email"]
        raw_token = serializer.validated_data["token"]
        password = serializer.validated_data["password"]

        reset_identity = _password_reset_lock_identifier(email)
        reset_token_identity = _password_reset_token_identifier(email, raw_token)
        _check_token_confirm_lock("password-reset", reset_identity)
        _check_token_confirm_lock("password-reset-token", reset_token_identity)

        user = User.objects.filter(email__iexact=email, deleted_at__isnull=True).first()
        if user is None:
            _record_token_confirm_failure("password-reset", reset_identity)
            _record_token_confirm_failure("password-reset-token", reset_token_identity)
            return Response(
                {"detail": "Invalid or expired password reset token."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        token_hashes = [
            hash_token_value(raw_token, VerifyToken.TokenType.PASSWORD_RESET),
            legacy_hash_token_value(raw_token),
        ]
        with transaction.atomic():
            token = (
                VerifyToken.objects.select_for_update()
                .filter(
                    user=user,
                    type=VerifyToken.TokenType.PASSWORD_RESET,
                    token_hash__in=token_hashes,
                    used=False,
                    expires_at__gt=timezone.now(),
                )
                .first()
            )
            if token is None:
                _record_token_confirm_failure("password-reset", reset_identity)
                _record_token_confirm_failure("password-reset-token", reset_token_identity)
                return Response(
                    {"detail": "Invalid or expired password reset token."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            _clear_token_confirm_failures("password-reset", reset_identity)
            _clear_token_confirm_failures("password-reset-token", reset_token_identity)
            consume_token(token=token)
            user.set_password(password)
            user.save(update_fields=["password", "updated_at"])
            revoked_session_count = revoke_sessions(UserSession.objects.filter(user=user))
        log_audit_event(
            request=request,
            actor_id=user.id,
            action_code="auth.password_reset.confirm",
            target_entity="User",
            target_id=user.id,
            changes_json={
                "token_id": str(token.id),
                "revoked_session_count": revoked_session_count,
            },
        )
        return Response(
            {"detail": "Password has been reset successfully."},
            status=status.HTTP_200_OK,
        )
