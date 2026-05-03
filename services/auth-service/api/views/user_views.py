import json
import logging
import os
import smtplib
from datetime import timedelta
from urllib.parse import urlparse

from django.conf import settings
from django.core.mail import BadHeaderError
from django.db import OperationalError, ProgrammingError
from django.db.models import Q
from django.http import FileResponse, Http404
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from drf_spectacular.utils import OpenApiExample, extend_schema, extend_schema_view
from rest_framework import generics, status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.exceptions import APIException, PermissionDenied
from rest_framework.parsers import FormParser, MultiPartParser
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
from ..avatar_urls import build_user_avatar_url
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
    UserUpdatePasswordSerializer,
    UserUpdateSerializer,
)
from ..serializers.common_validators import (
    MINIO_ACCESS_KEY,
    MINIO_BUCKET_IAM,
    MINIO_ENDPOINT_INTERNAL,
    MINIO_SECRET_KEY,
    boto3,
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
from .auth_views import _send_activation_otp
logger = logging.getLogger(__name__)

LOGIN_FAILURE_LOCK_THRESHOLD = getattr(settings, "LOGIN_FAILURE_LOCK_THRESHOLD", 5)
LOGIN_LOCKOUT_MINUTES = getattr(settings, "LOGIN_LOCKOUT_MINUTES", 15)
ACTIVATION_RESEND_RESPONSE = {
    "detail": "If the account requires activation, a new code has been sent."
}
ACTIVATION_EMAIL_SENT_RESPONSE = {
    "delivery_status": "sent",
    "message": "Registration completed. Please check your email for the activation code.",
}
ACTIVATION_EMAIL_FAILED_RESPONSE = {
    "delivery_status": "failed",
    "message": (
        "Registration completed, but the activation email could not be sent. "
        "Please request a new activation code later."
    ),
}
EMAIL_DELIVERY_EXCEPTIONS = (smtplib.SMTPException, OSError, BadHeaderError)

def _is_last_active_admin(user: User) -> bool:
    if user.role != User.Role.ADMIN or user.status != User.Status.ACTIVE or user.deleted_at is not None:
        return False
    return not User.objects.filter(
        role=User.Role.ADMIN,
        status=User.Status.ACTIVE,
        deleted_at__isnull=True,
    ).exclude(id=user.id).exists()


def _would_remove_active_admin(instance: User, updates: dict) -> bool:
    next_role = updates.get("role", instance.role)
    next_status = updates.get("status", instance.status)
    return next_role != User.Role.ADMIN or next_status != User.Status.ACTIVE
class SignupRateThrottle(AnonRateThrottle):
    scope = "signup"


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
            if getattr(self.request.user, "role", None) == User.Role.ADMIN:
                return UserCreateSerializer
            return PublicUserCreateSerializer
        return UserReadSerializer

    def get_permissions(self):
        if self.request.method == "POST" and not self.request.user.is_authenticated:
            return [AllowAny()]
        if self.request.method == "POST":
            return [IsAdmin()]
        return [IsAdmin()]

    def get_throttles(self):
        if self.request.method != "POST" or self.request.user.is_authenticated:
            return super().get_throttles()
        if getattr(self.request, "accepted_renderer", None) is None:
            return []
        return [SignupRateThrottle()]

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        self.perform_create(serializer)
        read_serializer = UserReadSerializer(serializer.instance, context=self.get_serializer_context())
        response_data = dict(read_serializer.data)
        activation_email_delivery = getattr(self, "activation_email_delivery", None)
        if activation_email_delivery is not None:
            response_data["email_verification"] = activation_email_delivery
        headers = self.get_success_headers(response_data)
        return Response(response_data, status=status.HTTP_201_CREATED, headers=headers)

    def perform_create(self, serializer):
        self.activation_email_delivery = None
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
            try:
                verification_token = _send_activation_otp(created_user)
            except EMAIL_DELIVERY_EXCEPTIONS as exc:
                self.activation_email_delivery = ACTIVATION_EMAIL_FAILED_RESPONSE
                logger.warning(
                    "Activation email delivery failed for newly registered user.",
                    extra={
                        "user_id": str(created_user.id),
                        "exception_type": type(exc).__name__,
                    },
                )
            else:
                self.activation_email_delivery = ACTIVATION_EMAIL_SENT_RESPONSE
                changes_json["activation_token_id"] = str(verification_token.id)

        log_audit_event(
            request=self.request,
            actor_id=created_user.id,
            action_code="auth.user.create",
            target_entity="User",
            target_id=created_user.id,
            changes_json=changes_json,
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
        if _is_last_active_admin(user) and _would_remove_active_admin(user, serializer.validated_data):
            raise PermissionDenied("At least one active admin account must remain.")
        if user.id == self.request.user.id and _would_remove_active_admin(user, serializer.validated_data):
            raise PermissionDenied("Admins cannot demote or deactivate their own account.")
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
        if _is_last_active_admin(instance):
            raise PermissionDenied("At least one active admin account must remain.")
        if instance.id == self.request.user.id:
            raise PermissionDenied("Admins cannot delete their own account.")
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
        if _is_last_active_admin(user) and _would_remove_active_admin(user, serializer.validated_data):
            raise PermissionDenied("At least one active admin account must remain.")
        if user.id == self.request.user.id and _would_remove_active_admin(user, serializer.validated_data):
            raise PermissionDenied("Admins cannot demote or deactivate their own account.")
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


class UserPasswordChangeView(APIView):
    """Update the authenticated user's password after validating the current password."""

    permission_classes = [IsAuthenticated]

    def post(self, request: Request, *args, **kwargs) -> Response:
        if should_enforce_csrf(request):
            enforce_csrf(request)

        user = request.user
        serializer = UserUpdatePasswordSerializer(
            user,
            data=request.data,
            context={"request": request},
        )
        serializer.is_valid(raise_exception=True)
        serializer.save()

        current_session = getattr(request, "auth_session", None)
        current_session_id = getattr(current_session, "id", None)
        sessions_to_revoke = UserSession.objects.filter(user=user)
        if current_session_id is not None:
            sessions_to_revoke = sessions_to_revoke.exclude(id=current_session_id)
        revoked_session_count = revoke_sessions(sessions_to_revoke)

        log_audit_event(
            request=request,
            action_code="auth.password_change",
            target_entity="User",
            target_id=user.id,
            changes_json={"revoked_session_count": revoked_session_count},
        )

        response = Response(
            {"detail": "Password changed successfully."},
            status=status.HTTP_200_OK,
        )
        if current_session is None:
            clear_auth_cookies(response)
        return response


def _generate_avatar_url(user, request=None):
    """Generate the authenticated API URL for a user's avatar image."""
    return build_user_avatar_url(user, request=request)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def get_user_profile(request):
    """
    Get current authenticated user's profile.

    Returns the authenticated user's full profile including the current avatar URL.
    """
    serializer = UserReadSerializer(request.user, context={"request": request})
    return Response(serializer.data, status=status.HTTP_200_OK)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def get_user_name(request, user_id):
    """
    Lightweight endpoint to get specific user details by ID.

    Returns user information including the current avatar URL.
    The avatar URL points to the authenticated avatar API endpoint.

    Note: Standard UserRetrieveUpdateDestroyView also covers this,
    but this function allows specific json formatting.
    """
    try:
        user = User.objects.get(id=user_id, deleted_at__isnull=True)
        can_view_full_metadata = (
            request.user.id == user.id
            or getattr(request.user, "role", None) == User.Role.ADMIN
        )
        payload = {"id": str(user.id)}
        if can_view_full_metadata:
            payload.update(
                {
                    "first_name": user.first_name,
                    "last_name": user.last_name,
                    "email": user.email,
                    "phone": user.phone,
                    "status": user.status,
                    "role": user.role,
                    "avatar_url": _generate_avatar_url(user, request=request),
                }
            )
        else:
            payload["display_name"] = " ".join(
                part for part in [user.first_name, user.last_name] if part
            ).strip()
            payload["avatar_url"] = _generate_avatar_url(user, request=request)
        return Response(payload, status=status.HTTP_200_OK)
    except User.DoesNotExist:
        return Response({"detail": "User not found"}, status=status.HTTP_404_NOT_FOUND)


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
            "avatar_url": "/api/auth/users/<user_uuid>/avatar/",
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
    parser_classes = [MultiPartParser, FormParser]

    def get_queryset(self):
        return User.objects.filter(deleted_at__isnull=True)

    def get_permissions(self):
        if self.request.method == "GET":
            return [IsAuthenticated()]
        return [IsAuthenticated(), IsOwnerOrAdmin()]

    def get_serializer_class(self):
        """Return appropriate serializer based on HTTP method."""
        if self.request.method in ["POST", "PUT", "PATCH"]:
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

    def get(self, request, *args, **kwargs):
        user = self.get_object()
        if not user.avatar_key:
            raise Http404("User avatar not found.")

        s3_client = boto3.client(
            "s3",
            endpoint_url=MINIO_ENDPOINT_INTERNAL,
            aws_access_key_id=MINIO_ACCESS_KEY,
            aws_secret_access_key=MINIO_SECRET_KEY,
            region_name="us-east-1",
        )
        try:
            s3_response = s3_client.get_object(
                Bucket=MINIO_BUCKET_IAM,
                Key=user.avatar_key,
            )
        except Exception as exc:
            logger.warning(
                "Avatar object could not be loaded. User ID: %s, Error type: %s",
                user.id,
                type(exc).__name__,
            )
            raise Http404("User avatar not found.") from exc

        content_type = s3_response.get("ContentType") or "image/jpeg"
        response = FileResponse(s3_response["Body"], content_type=content_type)
        response["Cache-Control"] = "private, max-age=300"
        return response

    def post(self, request, *args, **kwargs):
        """
        Handle POST request for avatar upload.

        Uploads new avatar and returns full updated user profile.
        """
        return self.partial_update(request, *args, **kwargs)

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
        read_serializer = UserReadSerializer(instance, context=self.get_serializer_context())
        return Response(read_serializer.data)

    def perform_update(self, serializer):
        """Save the updated user with new avatar."""
        if should_enforce_csrf(self.request):
            enforce_csrf(self.request)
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
