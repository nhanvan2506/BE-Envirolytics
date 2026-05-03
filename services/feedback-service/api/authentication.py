import logging
from dataclasses import dataclass

from django.conf import settings
from django.utils.crypto import constant_time_compare
from rest_framework.authentication import BaseAuthentication, get_authorization_header
from rest_framework.exceptions import AuthenticationFailed, PermissionDenied
from rest_framework_simplejwt.authentication import JWTAuthentication

from .security import enforce_csrf

logger = logging.getLogger(__name__)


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

        if not constant_time_compare(token.strip(), expected_token):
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
    Unsafe cookie-authenticated requests must pass CSRF validation.
    """

    def authenticate(self, request):
        try:
            header = self.get_header(request)

            token_from_cookie = False
            if header is not None:
                raw_token = self.get_raw_token(header)
            else:
                raw_token = request.COOKIES.get("access_token")
                token_from_cookie = raw_token is not None

            if raw_token is None:
                return None

            if token_from_cookie and request.method not in ("GET", "HEAD", "OPTIONS", "TRACE"):
                enforce_csrf(request)

            validated_token = self.get_validated_token(raw_token)

            user = JwtUser(
                id=validated_token.get("user_id"),
                username=validated_token.get("username", ""),
                email=validated_token.get("email", ""),
                first_name=validated_token.get("first_name", ""),
                last_name=validated_token.get("last_name", ""),
                role=validated_token.get("role", ""),
            )

            return (user, validated_token)

        except (AuthenticationFailed, PermissionDenied):
            # Re-raise expected auth and CSRF errors so DRF preserves the correct status code.
            raise
        except Exception:
            logger.exception("Unexpected feedback-service JWT validation failure.")
            raise AuthenticationFailed("Token validation failed.")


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
