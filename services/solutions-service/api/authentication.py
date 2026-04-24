from dataclasses import dataclass

from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.authentication import JWTAuthentication


@dataclass
class JwtUser:
    """Lightweight user object reconstructed from JWT claims."""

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
    """JWT authentication that supports header and cookie transport."""

    def authenticate(self, request):
        try:
            header = self.get_header(request)
            raw_token = self.get_raw_token(header) if header is not None else None
            if raw_token is None:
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
            return user, validated_token
        except AuthenticationFailed:
            raise
        except Exception as exc:
            raise AuthenticationFailed(f"Token validation failed: {exc}") from exc
