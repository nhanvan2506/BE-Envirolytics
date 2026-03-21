from dataclasses import dataclass

from rest_framework.exceptions import AuthenticationFailed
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
    is_authenticated: bool = True
    is_active: bool = True

    @property
    def pk(self):
        return self.id

    @property
    def is_anonymous(self):
        return False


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
    """
    Lightweight user object for API-key authenticated requests (e.g. NiFi).
    """

    id: str = "api-key-user"
    username: str = "api-key"
    is_authenticated: bool = True
    is_active: bool = True
    role: str = "service"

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

        if api_key != expected_key:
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
