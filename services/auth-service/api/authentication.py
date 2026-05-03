from django.conf import settings
from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.authentication import JWTAuthentication

from .security import (
    SESSION_CLAIM,
    SessionSchemaUnavailable,
    resolve_session_by_sid,
    touch_session,
)


class CookieJWTAuthentication(JWTAuthentication):
    """Authenticate requests using JWT from either header or HttpOnly cookie."""

    def authenticate(self, request):
        """Authenticate using JWT from header or cookies and reject revoked sessions."""
        header = self.get_header(request)
        raw_token = self.get_raw_token(header) if header is not None else None
        if raw_token is None:
            raw_token = request.COOKIES.get("access_token") or None

        if raw_token is None:
            return None

        validated_token = self.get_validated_token(raw_token)
        user = self.get_user(validated_token)
        if not user.is_active() or user.is_suspended():
            raise AuthenticationFailed("User account is not active")

        try:
            session = resolve_session_by_sid(validated_token.get(SESSION_CLAIM))
        except SessionSchemaUnavailable:
            if getattr(settings, "ALLOW_SESSIONLESS_JWT_FALLBACK", False):
                return (user, validated_token)
            raise AuthenticationFailed("Session validation is unavailable")

        if session is None:
            raise AuthenticationFailed("Session is invalid or revoked")

        setattr(request, "auth_session", session)
        touch_session(session)
        return (user, validated_token)
