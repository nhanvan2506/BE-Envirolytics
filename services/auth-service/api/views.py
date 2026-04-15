import os
from datetime import timedelta

from django.conf import settings
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from drf_spectacular.utils import OpenApiExample, extend_schema, extend_schema_view
from rest_framework import generics, status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.serializers import TokenRefreshSerializer
from rest_framework_simplejwt.views import TokenObtainPairView

from .audit import build_changes, build_instance_snapshot, log_audit_event
from .models import AuditLog, User
from .permissions import IsAdmin, IsOwnerOrAdmin
from .serializers import (
    AdminUserUpdateSerializer,
    AuditLogReadSerializer,
    CustomTokenObtainPairSerializer,
    UserCreateSerializer,
    UserReadSerializer,
    UserUpdateAvatarSerializer,
    UserUpdateSerializer,
)

# ============================================================================
# MinIO Configuration
# ============================================================================
MINIO_ENDPOINT_EXTERNAL = settings.MINIO_ENDPOINT_EXTERNAL
MINIO_BUCKET_IAM = settings.MINIO_BUCKET_IAM


# ==========================================
# 1. HELPER: Centralized Cookie Logic
# ==========================================
def set_auth_cookies(
    response: Response,
    access_token: str = None,
    refresh_token: str = None,
    user_id: str = None,
    first_name: str = None,
    avatar_url: str = None,
    full_name: str = None,
) -> None:
    """
    Utility to set auth cookies with consistent security settings across login and refresh views.

    Sets the following cookies:
    - access_token: HTTP-only, for API authentication
    - refresh_token: HTTP-only, for token refresh
    - user_id: Readable by JS, for client-side user identification
    - first_name: Readable by JS, for display purposes
    - avatar_url: Readable by JS, for avatar display (or None)
    - full_name: Readable by JS, for display purposes
    """
    cookie_settings = {
        "secure": not settings.DEBUG,  # True in production
        "samesite": "Lax",
        "path": "/",
    }
    # Only set domain in production (not for localhost development)
    if not settings.DEBUG:
        cookie_settings["domain"] = ".envirolytics.app"

    # 1. Access Token (HTTP Only, Short lived)
    if access_token:
        response.set_cookie(
            key="access_token",
            value=access_token,
            max_age=settings.SIMPLE_JWT["ACCESS_TOKEN_LIFETIME"].total_seconds(),
            httponly=True,
            **cookie_settings,
        )

    # 2. Refresh Token (HTTP Only, Long lived)
    if refresh_token:
        response.set_cookie(
            key="refresh_token",
            value=refresh_token,
            max_age=settings.SIMPLE_JWT["REFRESH_TOKEN_LIFETIME"].total_seconds(),
            httponly=True,
            **cookie_settings,
        )

    # 3. User ID (Readable by JS)
    if user_id:
        response.set_cookie(
            key="user_id",
            value=str(user_id),
            max_age=settings.SIMPLE_JWT["ACCESS_TOKEN_LIFETIME"].total_seconds(),
            httponly=False,
            **cookie_settings,
        )

    # 4. First Name (Readable by JS)
    if first_name:
        response.set_cookie(
            key="first_name",
            value=first_name,
            max_age=settings.SIMPLE_JWT["ACCESS_TOKEN_LIFETIME"].total_seconds(),
            httponly=False,
            **cookie_settings,
        )

    # 5. Avatar URL (Readable by JS, or None)
    response.set_cookie(
        key="avatar_url",
        value=avatar_url or "",  # Empty string if None
        max_age=settings.SIMPLE_JWT["ACCESS_TOKEN_LIFETIME"].total_seconds(),
        httponly=False,
        **cookie_settings,
    )

    # 6. Full Name (Readable by JS)
    if full_name:
        response.set_cookie(
            key="full_name",
            value=full_name,
            max_age=settings.SIMPLE_JWT["ACCESS_TOKEN_LIFETIME"].total_seconds(),
            httponly=False,
            **cookie_settings,
        )


# ==========================================
# 2. AUTHENTICATION VIEWS
# ==========================================
@extend_schema(auth=[])
class CustomTokenObtainPairView(TokenObtainPairView):
    serializer_class = CustomTokenObtainPairSerializer
    permission_classes = [AllowAny]

    def post(self, request, *args, **kwargs):
        """
        Login: Validate credentials, return 200, and set HTTP-only cookies.
        """
        submitted_username = request.data.get("username")
        response = super().post(request, *args, **kwargs)

        if response.status_code == 200:
            # Extract data
            access_token = response.data.get("access")
            refresh_token = response.data.get("refresh")
            user_id = response.data.get("id")
            first_name = response.data.get("first_name")
            avatar_url = response.data.get("avatar_url")
            full_name = response.data.get("full_name")

            # Use helper to set cookies
            set_auth_cookies(
                response,
                access_token=access_token,
                refresh_token=refresh_token,
                user_id=user_id,
                first_name=first_name,
                avatar_url=avatar_url,
                full_name=full_name,
            )

            log_audit_event(
                request=request,
                actor_id=user_id,
                action_code="auth.login.success",
                target_entity="UserSession",
                target_id=user_id,
                changes_json={
                    "username": submitted_username,
                    "result": {
                        "before": "anonymous",
                        "after": "authenticated",
                    },
                },
            )

            # Security: Remove sensitive tokens from the JSON body
            del response.data["access"]
            del response.data["refresh"]
        else:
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


@extend_schema(auth=[])
class CookieTokenRefreshView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request: Request, *args, **kwargs) -> Response:
        """
        Refresh: Read 'refresh_token' from cookie, generate new access token, rotate refresh if configured.
        """
        refresh_token = request.COOKIES.get("refresh_token")

        if not refresh_token:
            return Response(
                {"detail": "Refresh token missing"},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        serializer = TokenRefreshSerializer(data={"refresh": refresh_token})

        if not serializer.is_valid():
            # If refresh is invalid, clear cookies to force re-login
            resp = Response(
                {"detail": "Refresh token invalid or expired"},
                status=status.HTTP_401_UNAUTHORIZED,
            )
            resp.delete_cookie("access_token", path="/", samesite="Lax")
            resp.delete_cookie("refresh_token", path="/", samesite="Lax")
            return resp

        # Valid Refresh
        access_token = serializer.validated_data["access"]
        new_refresh = serializer.validated_data.get("refresh")  # Handles Rotation

        resp = Response({"detail": "Token refreshed"}, status=status.HTTP_200_OK)

        # Use helper to set cookies (Only Access and optionally Refresh)
        set_auth_cookies(resp, access_token=access_token, refresh_token=new_refresh)

        return resp


@api_view(["POST"])
@permission_classes([AllowAny])
def logout(request):
    """
    Logout: Clear all auth cookies.
    """
    user_id = getattr(request.user, "id", None)
    response = Response(
        {"detail": "Successfully logged out"}, status=status.HTTP_200_OK
    )

    # Must match the path/samesite used in creation to delete successfully
    cookies_to_delete = ["access_token", "refresh_token", "user_id", "first_name"]
    for cookie in cookies_to_delete:
        response.delete_cookie(cookie, path="/", samesite="Lax")

    log_audit_event(
        request=request,
        actor_id=user_id,
        action_code="auth.logout",
        target_entity="UserSession",
        target_id=user_id,
        changes_json={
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

    def get_serializer_class(self):
        if self.request.method == "POST":
            return UserCreateSerializer
        return UserReadSerializer

    def get_permissions(self):
        if self.request.method == "POST":
            return [AllowAny()]
        return [IsAdmin()]

    def perform_create(self, serializer):
        created_user = serializer.save()
        log_audit_event(
            request=self.request,
            actor_id=created_user.id,
            action_code="auth.user.create",
            target_entity="User",
            target_id=created_user.id,
            changes_json={
                "after": build_instance_snapshot(
                    created_user,
                    exclude_fields={"password"},
                ),
            },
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
        before_snapshot = build_instance_snapshot(instance, exclude_fields={"password"})
        target_id = instance.id
        instance.delete()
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
