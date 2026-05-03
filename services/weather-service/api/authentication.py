import hmac
from dataclasses import dataclass, field
from uuid import UUID

from django.conf import settings
from rest_framework.authentication import BaseAuthentication, get_authorization_header
from rest_framework.exceptions import AuthenticationFailed
from rest_framework.permissions import SAFE_METHODS
from rest_framework_simplejwt.authentication import JWTAuthentication


@dataclass
class JwtUser:
    """
    Lightweight user object built from JWT claims.
    Useful for microservices that do not have access to Django's user database.
    """

    id: int | str
    username: str = ""
    email: str = ""
    first_name: str = ""
    last_name: str = ""
    role: str = ""
    allowed_region_ids: list[int] = field(default_factory=list)
    allowed_provider_ids: list[int] | None = None
    is_authenticated: bool = True
    is_active: bool = True

    @property
    def pk(self):
        return self.id

    @property
    def is_anonymous(self):
        return False


class MonitoringServiceTokenAuthentication(BaseAuthentication):
    """Authenticate trusted service-to-service monitoring requests."""

    def authenticate(self, request):
        expected_token = str(getattr(settings, "MONITORING_SERVICE_TOKEN", "")).strip()
        if not expected_token:
            return None

        header = get_authorization_header(request).decode("utf-8")
        scheme, _, token = header.partition(" ")
        if scheme.casefold() != "bearer" or not token:
            return None

        if not hmac.compare_digest(token.strip(), expected_token):
            return None

        return (
            JwtUser(
                id="monitoring-service",
                username="monitoring-service",
                role="admin",
            ),
            {"token_type": "monitoring_service"},
        )


class MicroserviceJWTAuthentication(JWTAuthentication):
    """
    JWT authentication for microservices.
    Supports both Authorization header and HttpOnly cookie fallback.
    Builds a lightweight user object from JWT claims (user_id, username, role).
    """

    def authenticate(self, request):
        try:
            header = self.get_header(request)

            if header is not None:
                raw_token = self.get_raw_token(header)
            else:
                raw_token = request.COOKIES.get("access_token")
                if raw_token is not None and request.method not in SAFE_METHODS:
                    raise AuthenticationFailed(
                        "Authorization Bearer token is required for unsafe requests."
                    )

            if raw_token is None:
                return None

            validated_token = self.get_validated_token(raw_token)

            user = JwtUser(
                id=validated_token.get("user_id"),
                username=validated_token.get("username", ""),
                email=validated_token.get("email", ""),
                first_name=validated_token.get("first_name", ""),
                last_name=validated_token.get("last_name", ""),
                role=validated_token.get("role", ""),
                allowed_region_ids=validated_token.get("allowed_region_ids", []),
                allowed_provider_ids=validated_token.get("allowed_provider_ids"),
            )

            return (user, validated_token)

        except AuthenticationFailed:
            # Re-raise authentication errors as-is so DRF returns proper 401 responses.
            raise
        except Exception as e:
            # Convert unexpected errors to a consistent AuthenticationFailed error.
            raise AuthenticationFailed(f"Token validation failed: {str(e)}")


@dataclass
class APIKeyUser:
    """Lightweight service user for API-key authenticated ingestion requests."""

    id: UUID = UUID("00000000-0000-0000-0000-000000000004")
    username: str = "weather-ingest-api-key"
    is_authenticated: bool = True
    is_active: bool = True
    role: str = "service"
    is_service: bool = True
    scopes: tuple[str, ...] = ("weather:ingest", "weather:mark_sync")

    @property
    def pk(self):
        return self.id

    @property
    def is_anonymous(self):
        return False


class APIKeyAuthentication:
    """
    Simple API-key authentication via the X-API-Key header.
    Validates the key against settings.WEATHER_INGEST_API_KEY.
    """

    def authenticate(self, request):
        from django.conf import settings

        api_key = request.META.get("HTTP_X_API_KEY")
        if not api_key:
            return None

        expected_key = getattr(settings, "WEATHER_INGEST_API_KEY", None)
        if not expected_key:
            return None

        if not hmac.compare_digest(str(api_key), str(expected_key)):
            raise AuthenticationFailed("Invalid API key.")

        return (APIKeyUser(), None)

    def authenticate_header(self, request):
        return "X-API-Key"


# class MicroserviceJWTAuthentication(JWTAuthentication):
#     """
#     Custom JWT authentication for microservices.
#     Supports both Authorization header and HTTP-only cookies.
#     Extracts user info from JWT claims including role.
#     """

#     def get_raw_token(self, header):
#         """
#         Extract raw token from Authorization header.
#         """
#         if header is not None:
#             return super().get_raw_token(header)
#         return None

#     def authenticate(self, request):
#         try:
#             # Try to get token from Authorization header
#             raw_token = self.get_raw_token(self.get_header(request))

#             # If not in header, try to get from cookies
#             if raw_token is None:
#                 raw_token = request.COOKIES.get("access_token")

#             if raw_token is None:
#                 return None

#             # Validate the JWT token
#             validated_token = self.get_validated_token(raw_token)

#             # Extract user information from token claims
#             user_id = validated_token.get("user_id")
#             username = validated_token.get("username", "")
#             role = validated_token.get("role", "")

#             # Create a user object from token claims with all necessary attributes
#             user = type(
#                 "User",
#                 (),
#                 {
#                     "id": user_id,
#                     "username": username,
#                     "role": role,
#                     "is_authenticated": True,
#                     # Add these attributes for compatibility with permission checks
#                     "is_active": True,
#                     "is_staff": False,
#                 },
#             )()

#             return (user, validated_token)

#         except Exception as e:
#             raise AuthenticationFailed(f"Token validation failed: {str(e)}")
