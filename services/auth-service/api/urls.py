"""
Authentication Service URL Configuration

This module defines all URL routes for the authentication service API.
It maps HTTP requests to appropriate view functions and classes for user
authentication, registration, profile management, avatar uploads, and token operations.

URL Patterns Overview:
    Authentication:
        POST   /login/              - User login (obtain JWT tokens via cookies)
        POST   /refresh/            - Refresh access token (using cookie-based refresh token)
        POST   /logout/             - User logout (clear all auth cookies)

    User Management:
        GET    /users/              - List all users (admin only)
        POST   /users/              - Register a new user (public)
        GET    /users/<id>/         - Retrieve specific user (owner or admin)
        PUT    /users/<id>/         - Update specific user (owner or admin)
        PATCH  /users/<id>/         - Partial update of user (owner or admin)
        DELETE /users/<id>/         - Delete specific user (admin only)

    User Profile (Self):
        GET    /users/profile/      - Retrieve current user's profile (authenticated)
        PUT    /users/profile/      - Update current user's profile (authenticated)
        PATCH  /users/profile/      - Partial update of current user's profile (authenticated)

    User Avatar:
        POST   /users/<id>/avatar/  - Upload/update user avatar (owner or admin)

    User Data Lookup:
        GET    /users/<id>/name/    - Get user details and avatar URL by ID (authenticated)

Security:
    - JWT tokens are stored in HttpOnly cookies, not in response bodies
    - Access tokens are short-lived (default 15 minutes)
    - Refresh tokens are long-lived (default 24 hours)
    - User ID and first name cookies are readable by JavaScript for frontend use
    - All sensitive endpoints require authentication or admin role
    - Avatar uploads are validated and stored in MinIO S3 storage
    - CSRF protection via Django middleware and Lax SameSite cookie policy
"""

from django.urls import path

from . import views
from .monitoring import dashboards, logs_viewer, pipelines, services_control

urlpatterns = [
    # ========================================================================
    # AUTHENTICATION ENDPOINTS
    # ========================================================================
    # GET /api/auth/csrf/
    # Description: Bootstrap CSRF cookie before unsafe cookie-auth requests
    # Response: 200 OK {"detail": "CSRF cookie set"}
    # Cookies Set:
    #   - csrftoken (readable by JavaScript for X-CSRFToken header)
    path("csrf/", views.csrf, name="csrf"),
    # POST /api/auth/login/
    # Description: User login endpoint that validates credentials and sets JWT tokens
    # Request:  {"username": "johndoe", "password": "securepassword123"}
    # Response: 200 OK (tokens set as HttpOnly cookies)
    #          401 Unauthorized (invalid credentials)
    # Permissions: AllowAny
    # Cookies Set:
    #   - access_token (HttpOnly): JWT access token (15 min default)
    #   - refresh_token (HttpOnly): JWT refresh token (24 hr default)
    #   - user_id: User's UUID (readable by JavaScript)
    #   - first_name: User's first name (readable by JavaScript)
    # View: CustomTokenObtainPairView
    # Serializer: CustomTokenObtainPairSerializer
    path("login/", views.CustomTokenObtainPairView.as_view(), name="login"),
    # POST /api/auth/refresh/
    # Description: Refresh access token using refresh_token from cookie
    # Request:  No body; refresh_token read from HTTP cookie
    # Response: 200 OK (new access_token set as HttpOnly cookie)
    #          401 Unauthorized (missing or invalid refresh_token)
    # Permissions: AllowAny (uses cookie-based token)
    # Cookies:
    #   - Reads: refresh_token (HttpOnly)
    #   - Sets: access_token (HttpOnly), optionally refresh_token (rotation)
    #   - On failure: Deletes auth cookies (forces re-login)
    # View: CookieTokenRefreshView
    path("refresh/", views.CookieTokenRefreshView.as_view(), name="refresh"),
    # POST /api/auth/logout/
    # Description: Clear all authentication cookies to log out user
    # Request:  No body required
    # Response: 200 OK {"detail": "Successfully logged out"}
    # Permissions: AllowAny
    # Cookies Deleted:
    #   - access_token
    #   - refresh_token
    #   - user_id
    #   - first_name
    # View: logout (function-based view)
    path("logout/", views.logout, name="logout"),
    path(
        "users/activate/confirm/",
        views.ActivationConfirmView.as_view(),
        name="user-activate-confirm",
    ),
    path(
        "users/activate/resend/",
        views.ActivationResendView.as_view(),
        name="user-activate-resend",
    ),
    path(
        "forgot-password/",
        views.ForgotPasswordView.as_view(),
        name="forgot-password",
    ),
    path(
        "reset-password/confirm/",
        views.ResetPasswordConfirmView.as_view(),
        name="reset-password-confirm",
    ),
    # ========================================================================
    # USER MANAGEMENT ENDPOINTS
    # ========================================================================
    # GET /api/auth/users/
    # Description: List all users (admin only)
    # Response: 200 OK [{"id": "...", "username": "...", ...}, ...]
    # Permissions: IsAdmin
    #
    # POST /api/auth/users/
    # Description: Register a new user (public endpoint)
    # Request:  {
    #     "username": "johndoe",
    #     "password": "securepassword123",
    #     "email": "john@example.com",
    #     "first_name": "John",
    #     "last_name": "Doe",
    #     "phone": "0123456789",
    #     "region_id": 1
    # }
    # Response: 201 Created {"id": "...", "username": "...", ...}
    #          400 Bad Request (validation errors)
    # Permissions: AllowAny
    # Notes:
    #   - New users created with "LocalGovernment" role
    #   - New users created with "Active" status
    #   - Password is automatically hashed
    # View: UserListCreateView
    # Serializers: UserCreateSerializer (POST), UserReadSerializer (GET/POST response)
    path("users/", views.UserListCreateView.as_view(), name="user-list"),
    # GET /api/auth/users/<uuid:id>/
    # Description: Retrieve a specific user by ID (owner or admin)
    # Response: 200 OK {"id": "...", "username": "...", "email": "...", ...}
    #          404 Not Found
    # Permissions: IsAuthenticated, IsOwnerOrAdmin
    #
    # PUT /api/auth/users/<uuid:id>/
    # Description: Full update of user profile (owner or admin)
    # Request:  {"first_name": "...", "last_name": "...", "phone": "...", "region_id": ...}
    # Response: 200 OK (updated user data)
    #          400 Bad Request (validation errors)
    # Permissions: IsAuthenticated, IsOwnerOrAdmin
    # Notes: All UserUpdateSerializer fields must be provided
    #
    # PATCH /api/auth/users/<uuid:id>/
    # Description: Partial update of user profile (owner or admin)
    # Request:  {"first_name": "..."} or any subset of fields
    # Response: 200 OK (updated user data)
    # Permissions: IsAuthenticated, IsOwnerOrAdmin
    # Notes: Only provided fields are updated
    #
    # DELETE /api/auth/users/<uuid:id>/
    # Description: Delete user account (admin only)
    # Response: 204 No Content
    #          404 Not Found
    # Permissions: IsAdmin
    # View: UserRetrieveUpdateDestroyView
    # Serializers: UserUpdateSerializer (PUT/PATCH), UserReadSerializer (GET/response)
    path(
        "users/<uuid:id>/",
        views.UserRetrieveUpdateDestroyView.as_view(),
        name="user-detail",
    ),
    path("agencies/", views.AgencyListCreateView.as_view(), name="agency-list"),
    path(
        "agencies/<uuid:id>/verify/",
        views.AgencyVerifyView.as_view(),
        name="agency-verify",
    ),
    path(
        "agencies/<uuid:id>/logo/",
        views.AgencyLogoUploadView.as_view(),
        name="agency-logo-upload",
    ),
    path(
        "agencies/report/preview/",
        views.AgencyReportPreviewView.as_view(),
        name="agency-report-preview",
    ),
    path(
        "agencies/report/",
        views.AgencyReportCreateView.as_view(),
        name="agency-report-create",
    ),
    path(
        "agencies/<uuid:id>/",
        views.AgencyRetrieveView.as_view(),
        name="agency-detail",
    ),
    # ========================================================================
    # USER PROFILE ENDPOINTS (SELF)
    # ========================================================================
    # GET /api/auth/users/profile/
    # Description: Retrieve current authenticated user's own profile
    # Response: 200 OK {"id": "...", "username": "...", "email": "...", ...}
    #          401 Unauthorized (not authenticated)
    # Permissions: IsAuthenticated
    # Notes:
    #   - No URL parameter needed; uses authenticated user from request
    #   - Convenience endpoint to avoid exposing user ID in URL
    #
    # PUT /api/auth/users/profile/
    # Description: Full update of current user's profile
    # Request:  {"first_name": "...", "last_name": "...", "phone": "...", "region_id": ...}
    # Response: 200 OK (updated user data)
    # Permissions: IsAuthenticated
    #
    # PATCH /api/auth/users/profile/
    # Description: Partial update of current user's profile
    # Request:  {"first_name": "..."} or any subset of fields
    # Response: 200 OK (updated user data)
    # Permissions: IsAuthenticated
    # View: UserProfileUpdateView
    # Serializers: UserUpdateSerializer (PUT/PATCH), UserReadSerializer (GET/response)
    path(
        "users/profile/",
        views.UserProfileUpdateView.as_view(),
        name="user-profile-update",
    ),
    # ========================================================================
    # USER DATA LOOKUP ENDPOINTS
    # ========================================================================
    # GET /api/auth/users/me/profile/
    # Description: Get current authenticated user's full profile
    # Response: 200 OK {"id": "...", "username": "...", "email": "...", "avatar_url": "...", ...}
    #          401 Unauthorized (not authenticated)
    # Permissions: IsAuthenticated
    # View: get_user_profile (function-based view)
    # Serializer: UserReadSerializer
    # Notes:
    #   - Returns full user profile including avatar URL
    #   - Convenience endpoint for fetching current user data
    #   - Alternative to GET /users/profile/ with explicit naming
    path(
        "users/me/profile/",
        views.get_user_profile,
        name="user-profile-current",
    ),
    path(
        "users/me/activity/",
        views.get_user_activity_summary,
        name="user-activity-summary",
    ),
    # ========================================================================
    # USER AVATAR ENDPOINTS
    # ========================================================================
    # POST /api/auth/users/<uuid:id>/avatar/
    # Description: Upload or update user avatar image (owner or admin)
    # Request:  FormData with 'avatar' field containing image file
    #           Content-Type: multipart/form-data
    # Response: 200 OK {"avatar_key": "<user_uuid>/<filename>"}
    #          400 Bad Request (invalid image or validation error)
    #          401 Unauthorized (not authenticated)
    #          403 Forbidden (user is not the owner or admin)
    #          404 Not Found (user does not exist)
    # Permissions: IsAuthenticated, IsOwnerOrAdmin
    # View: UserAvatarUploadView
    # Serializer: UserUpdateAvatarSerializer
    # Notes:
    #   - Old avatar is automatically deleted from MinIO S3 if it exists
    #   - New avatar is uploaded to MinIO with user-scoped key
    #   - Avatar URL format: {MINIO_ENDPOINT_EXTERNAL}/{MINIO_BUCKET_IAM}/{user_uuid}/{filename}
    #   - Supports common image formats (JPEG, PNG, GIF, etc.)
    #   - Non-admin users can only upload avatars for themselves
    path(
        "users/<uuid:id>/avatar/",
        views.UserAvatarUploadView.as_view(),
        name="user-avatar-upload",
    ),
    # POST /api/auth/users/me/avatar/
    # Description: Upload or update current authenticated user's avatar
    # Request:  FormData with 'avatar' field containing image file
    #           Content-Type: multipart/form-data
    # Response: 200 OK {"avatar_key": "<user_uuid>/<filename>"}
    #          400 Bad Request (invalid image or validation error)
    #          401 Unauthorized (not authenticated)
    # Permissions: IsAuthenticated
    # View: UserAvatarUploadView
    # Serializer: UserUpdateAvatarSerializer
    # Notes:
    #   - Convenience endpoint for users to upload their own avatar
    #   - No UUID needed; automatically uses authenticated user
    #   - Same upload process as /users/<uuid:id>/avatar/
    #   - Preferred endpoint for frontend avatar upload forms
    path(
        "users/me/avatar/",
        views.UserAvatarUploadView.as_view(),
        name="user-avatar-upload-self",
    ),
    # GET /api/auth/users/<uuid:user_id>/name/
    # Description: Lightweight endpoint to get user details and avatar URL by ID
    # Response: 200 OK {
    #     "id": "...",
    #     "first_name": "...",
    #     "last_name": "...",
    #     "email": "...",
    #     "avatar_url": "http://localhost:9000/iam/<user_uuid>/<filename>" or null
    # }
    #          404 Not Found (user does not exist)
    # Permissions: IsAuthenticated
    # View: get_user_name (function-based view)
    # Notes:
    #   - Returns only essential user information
    #   - Avatar URL is generated from the stored avatar key
    #   - Useful for user mentions, comments, team lists
    #   - More lightweight than GET /users/<uuid:id>/
    path(
        "users/<uuid:user_id>/name/",
        views.get_user_name,
        name="user-name",
    ),
    path("audit-logs/", views.AuditLogListView.as_view(), name="audit-log-list"),
    path(
        "admin/monitoring-summary/",
        dashboards.AuthMonitoringSummaryView.as_view(),
        name="auth-monitoring-summary",
    ),
    path(
        "admin/dashboard/summary/",
        dashboards.AdminDashboardSummaryView.as_view(),
        name="admin-dashboard-summary",
    ),
    path(
        "admin/users/summary/",
        dashboards.UserAdministrationSummaryView.as_view(),
        name="admin-user-administration-summary",
    ),
    path(
        "admin/feedback-moderation/summary/",
        dashboards.FeedbackModerationSummaryView.as_view(),
        name="admin-feedback-moderation-summary",
    ),
    path(
        "admin/feedback/summary/",
        dashboards.FeedbackModerationSummaryView.as_view(),
        name="admin-feedback-summary-legacy",
    ),
    path(
        "admin/pipelines/",
        pipelines.PipelineMonitoringSummaryView.as_view(),
        name="admin-pipeline-monitoring-summary",
    ),
    path(
        "admin/pipelines/summary/",
        pipelines.PipelineMonitoringSummaryView.as_view(),
        name="admin-pipeline-monitoring-summary-legacy",
    ),
    path(
        "admin/services/",
        services_control.ServiceManagementSummaryView.as_view(),
        name="admin-service-management-summary",
    ),
    path(
        "admin/services/summary/",
        services_control.ServiceManagementSummaryView.as_view(),
        name="admin-service-management-summary-legacy",
    ),
    path(
        "admin/services/metric/<str:service_name>/rate/",
        services_control.ServiceRateLimitView.as_view(),
        name="admin-service-rate-limit",
    ),
    path(
        "admin/services/metric/<str:service_name>/status/",
        services_control.ServiceStatusView.as_view(),
        name="admin-service-status",
    ),
    path(
        "admin/logs/summary/",
        logs_viewer.AdminLogsSummaryView.as_view(),
        name="admin-logs-summary",
    ),
    path(
        "admin/logs/centralized/",
        logs_viewer.AdminCentralizedLogsView.as_view(),
        name="admin-centralized-logs",
    ),
    path(
        "admin/security/summary/",
        dashboards.AdminSecuritySummaryView.as_view(),
        name="admin-security-summary",
    ),
]

# ============================================================================
# URL ROUTING SUMMARY
# ============================================================================
#
# Authentication Flow:
#   1. POST /login/    → Validate credentials, set JWT tokens as cookies
#   2. POST /refresh/  → Refresh access token using refresh_token cookie
#   3. POST /logout/   → Clear all authentication cookies
#
# User Registration & Management:
#   - POST   /users/             → Register new user (public)
#   - GET    /users/             → List all users (admin only)
#   - GET    /users/<id>/        → Retrieve user (owner or admin)
#   - PUT    /users/<id>/        → Full update (owner or admin)
#   - PATCH  /users/<id>/        → Partial update (owner or admin)
#   - DELETE /users/<id>/        → Delete user (admin only)
#
# Self-Profile Management:
#   - GET    /users/profile/     → Get own profile (authenticated)
#   - PUT    /users/profile/     → Full update own profile (authenticated)
#   - PATCH  /users/profile/     → Partial update own profile (authenticated)
#   - GET    /users/me/profile/  → Get own profile (alternative naming)
#
# User Avatar Uploads:
#   - POST   /users/<id>/avatar/  → Upload/update user avatar (owner or admin)
#
# User Data Lookups:
#   - GET    /users/<id>/name/    → Quick user info + avatar (authenticated)
#
# ============================================================================
# IMPLEMENTATION NOTES
# ============================================================================
#
# 1. Cookie-Based JWT Authentication
#    - Access and refresh tokens stored in HttpOnly cookies
#    - Cookies are automatically sent with each request (browser handles)
#    - User ID and first name stored in non-HttpOnly cookies for JS access
#    - Clients should NOT manually manage tokens; let cookies handle it
#
# 2. Avatar Upload & Storage
#    - Avatars uploaded to MinIO S3 storage via POST /users/<id>/avatar/
#    - Old avatars automatically deleted before new upload
#    - Stored with user-scoped key: {user_uuid}/{filename}
#    - Avatar URLs generated dynamically: {MINIO_ENDPOINT}/{MINIO_BUCKET}/{user_uuid}/{filename}
#    - MinIO credentials & endpoints loaded from environment variables
#    - Supports common image formats (JPEG, PNG, GIF, WebP, etc.)
#
# 3. Avatar URL Generation
#    - Avatar URLs generated dynamically using the stored MinIO key
#    - Format: {MINIO_ENDPOINT_EXTERNAL}/{MINIO_BUCKET_IAM}/{user_uuid}/{filename}
#    - MinIO endpoint and bucket configured via environment variables
#    - Avatar URLs present in UserReadSerializer.avatar_url field
#    - Returns null if user has no avatar (avatar_key is empty)
#
# 4. Permission Model
#    - IsAdmin: User.role == 'Admin'
#    - IsAuthenticated: User is logged in (valid JWT in cookie)
#    - IsOwnerOrAdmin: Authenticated AND (resource owner OR admin)
#    - AllowAny: No authentication required
#
# 5. HTTP Status Codes
#    GET:    200 OK, 401 Unauthorized, 403 Forbidden, 404 Not Found
#    POST:   201 Created, 200 OK, 400 Bad Request, 401 Unauthorized, 403 Forbidden
#    PUT:    200 OK, 400 Bad Request, 401 Unauthorized, 403 Forbidden, 404 Not Found
#    PATCH:  200 OK, 400 Bad Request, 401 Unauthorized, 403 Forbidden, 404 Not Found
#    DELETE: 204 No Content, 401 Unauthorized, 403 Forbidden, 404 Not Found
#
# 6. URL Parameter Types
#    - uuid: RFC 4122 UUID v4 or uuid6 v7 format (user IDs)
#    - All user IDs are UUIDs throughout the system
#
# 7. Query Parameters
#    - Pagination, filtering, and sorting can be added to list endpoints
#    - Example: GET /users/?page=1&page_size=20
#
# 8. Form Data & File Uploads
#    - Avatar upload uses multipart/form-data encoding
#    - Content-Type header automatically set by browsers when using FormData API
#    - Example (curl): curl -X POST -F "avatar=@image.jpg" http://localhost:8000/api/auth/users/<uuid>/avatar/
#
# ============================================================================
