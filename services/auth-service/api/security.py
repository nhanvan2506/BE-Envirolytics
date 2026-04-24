from django.conf import settings
from django.db import OperationalError, ProgrammingError
from django.http import HttpResponse
from django.middleware.csrf import get_token
from django.utils import timezone
from rest_framework.authentication import CSRFCheck
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import SAFE_METHODS
from rest_framework_simplejwt.tokens import RefreshToken
from uuid6 import uuid7

from .models import UserSession

SESSION_CLAIM = "sid"


class SessionSchemaUnavailable(Exception):
    pass


AUTH_COOKIE_NAMES = (
    "access_token",
    "refresh_token",
    "csrftoken",
)
LEGACY_USER_COOKIE_NAMES = (
    "user_id",
    "first_name",
    "avatar_url",
    "full_name",
)


def build_cookie_settings():
    cookie_settings = {
        "secure": not settings.DEBUG,
        "samesite": "Lax",
        "path": "/",
    }
    if not settings.DEBUG:
        cookie_settings["domain"] = ".envirolytics.app"
    return cookie_settings



def clear_auth_cookies(response):
    cookie_settings = build_cookie_settings()
    delete_cookie_settings = {
        key: value
        for key, value in cookie_settings.items()
        if key in {"path", "domain", "samesite"}
    }
    for cookie_name in AUTH_COOKIE_NAMES + LEGACY_USER_COOKIE_NAMES:
        response.delete_cookie(cookie_name, **delete_cookie_settings)



def ensure_csrf_cookie(request):
    get_token(request)



def enforce_csrf(request):
    check = CSRFCheck(lambda request: HttpResponse())
    check.process_request(request)
    reason = check.process_view(request, None, (), {})
    if reason:
        raise PermissionDenied(
            "Request verification failed. Refresh the page and try again."
        )



def should_enforce_csrf(request):
    return request.method not in SAFE_METHODS



def get_client_ip(request):
    forwarded_for = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if forwarded_for:
        return forwarded_for.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR")



def build_avatar_url(user):
    if user.avatar_key:
        return f"{settings.MINIO_ENDPOINT_EXTERNAL}/{settings.MINIO_BUCKET_IAM}/{user.avatar_key}"
    return None



def is_missing_user_session_table(error):
    error_message = str(error).lower()
    table_name = UserSession._meta.db_table.lower()
    if table_name not in error_message:
        return False
    return (
        "does not exist" in error_message
        or "undefined table" in error_message
        or "no such table" in error_message
    )



def apply_token_claims(token, user, session=None):
    token[SESSION_CLAIM] = str(getattr(session, "session_key", uuid7()))
    token["username"] = user.username
    token["email"] = user.email
    token["role"] = user.role
    token["first_name"] = user.first_name
    token["last_name"] = user.last_name
    token["avatar_url"] = build_avatar_url(user)
    token["full_name"] = f"{user.first_name} {user.last_name}".strip()



def issue_tokens_for_session(user, session=None):
    refresh = RefreshToken.for_user(user)
    apply_token_claims(refresh, user, session)
    access_token = refresh.access_token
    return str(refresh), str(access_token), str(refresh["jti"])



def create_user_session(user, refresh_jti, user_agent, ip_address):
    try:
        return UserSession.objects.create(
            user=user,
            refresh_jti=refresh_jti,
            user_agent=user_agent,
            ip_address=ip_address,
        )
    except (OperationalError, ProgrammingError) as error:
        if is_missing_user_session_table(error):
            return None
        raise



def resolve_session_by_sid(session_key):
    if not session_key:
        return None
    try:
        return (
            UserSession.objects.select_related("user")
            .filter(session_key=session_key, is_revoked=False)
            .first()
        )
    except (OperationalError, ProgrammingError) as error:
        if is_missing_user_session_table(error):
            raise SessionSchemaUnavailable from error
        raise



def revoke_sessions(queryset):
    try:
        session_ids = list(queryset.filter(is_revoked=False).values_list("id", flat=True))
    except (OperationalError, ProgrammingError) as error:
        if is_missing_user_session_table(error):
            return 0
        raise

    if not session_ids:
        return 0

    revoked_at = timezone.now()
    try:
        return UserSession.objects.filter(id__in=session_ids, is_revoked=False).update(
            is_revoked=True,
            revoked_at=revoked_at,
            updated_at=revoked_at,
        )
    except (OperationalError, ProgrammingError) as error:
        if is_missing_user_session_table(error):
            return 0
        raise



def revoke_prior_device_sessions(user_agent, ip_address):
    normalized_user_agent = (user_agent or "").strip()
    if not normalized_user_agent or not ip_address:
        return 0

    return revoke_sessions(
        UserSession.objects.filter(
            user_agent=normalized_user_agent,
            ip_address=ip_address,
        )
    )



def limit_active_user_sessions(user, current_session=None, max_active_sessions=5):
    preserved_session_id = getattr(current_session, "id", None)
    allowed_other_sessions = max_active_sessions
    if preserved_session_id is not None:
        allowed_other_sessions = max(max_active_sessions - 1, 0)

    try:
        active_session_ids = list(
            UserSession.objects.filter(user=user, is_revoked=False)
            .exclude(id=preserved_session_id)
            .order_by("-last_seen_at", "-created_at")
            .values_list("id", flat=True)
        )
    except (OperationalError, ProgrammingError) as error:
        if is_missing_user_session_table(error):
            return 0
        raise

    overflow_ids = active_session_ids[allowed_other_sessions:]
    if not overflow_ids:
        return 0

    return revoke_sessions(UserSession.objects.filter(id__in=overflow_ids))



def mark_session_revoked(session):
    if session is None:
        return
    revoke_sessions(UserSession.objects.filter(id=session.id))



def touch_session(session):
    if session is None:
        return
    session.last_seen_at = timezone.now()
    try:
        session.save(update_fields=["last_seen_at", "updated_at"])
    except (OperationalError, ProgrammingError) as error:
        if not is_missing_user_session_table(error):
            raise
