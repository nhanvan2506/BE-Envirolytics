import logging
from dataclasses import dataclass
from uuid import UUID

from django.conf import settings
from django.utils.crypto import constant_time_compare
from rest_framework.authentication import BaseAuthentication, get_authorization_header
from rest_framework.exceptions import AuthenticationFailed, PermissionDenied
from rest_framework.permissions import SAFE_METHODS
from rest_framework_simplejwt.authentication import JWTAuthentication

from .security import enforce_csrf

logger = logging.getLogger(__name__)


@dataclass
class JwtUser:
    """
    Lightweight user object built from JWT claims.
    Useful for microservices that do not have access to Django's user database.
    """

    id: UUID | str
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
    Builds a lightweight user object from JWT claims (user_id, username, role).
    """

    def authenticate(self, request):
        try:
            header = self.get_header(request)

            used_cookie_token = False
            if header is not None:
                raw_token = self.get_raw_token(header)
            else:
                raw_token = request.COOKIES.get("access_token")
                used_cookie_token = raw_token is not None

            if raw_token is None:
                return None

            if used_cookie_token and request.method not in SAFE_METHODS:
                enforce_csrf(request)

            validated_token = self.get_validated_token(raw_token)
            raw_user_id = validated_token.get("user_id")
            try:
                user_id = UUID(str(raw_user_id))
            except (TypeError, ValueError):
                logger.warning("JWT authentication failed: invalid user_id claim")
                raise AuthenticationFailed("Invalid authentication credentials.")

            user = JwtUser(
                id=user_id,
                username=validated_token.get("username", ""),
                email=validated_token.get("email", ""),
                first_name=validated_token.get("first_name", ""),
                last_name=validated_token.get("last_name", ""),
                role=validated_token.get("role", ""),
            )

            return (user, validated_token)

        except (AuthenticationFailed, PermissionDenied):
            # Preserve expected authentication and CSRF/permission failures so DRF returns the correct status code.
            raise
        except Exception as exc:
            logger.warning("JWT authentication failed: %s", exc.__class__.__name__)
            raise AuthenticationFailed("Invalid authentication credentials.")
