import ipaddress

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
    auth_cookie_domain = getattr(settings, "AUTH_COOKIE_DOMAIN", None)
    if auth_cookie_domain:
        cookie_settings["domain"] = auth_cookie_domain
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



def _configured_service_bearer_tokens():
    tokens = {
        str(token).strip()
        for token in getattr(settings, "CSRF_TRUSTED_BEARER_TOKENS", [])
        if str(token).strip()
    }
    monitoring_token = str(getattr(settings, "MONITORING_SERVICE_TOKEN", "")).strip()
    if monitoring_token:
        tokens.add(monitoring_token)
    return tokens


def _is_service_bearer_token(token):
    token = str(token or "").strip()
    if not token:
        return False
    return token in _configured_service_bearer_tokens()


def should_enforce_csrf(request):
    if request.method in SAFE_METHODS:
        return False
    authorization = request.META.get("HTTP_AUTHORIZATION", "")
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() == "bearer" and _is_service_bearer_token(token):
        return False
    return True



def _is_trusted_proxy(remote_addr):
    if not remote_addr:
        return False
    try:
        remote_ip = ipaddress.ip_address(remote_addr.strip())
    except ValueError:
        return False
    for cidr in getattr(settings, "TRUSTED_PROXY_CIDRS", []):
        try:
            if remote_ip in ipaddress.ip_network(cidr, strict=False):
                return True
        except ValueError:
            continue
    return False


def get_client_ip(request):
    remote_addr = (request.META.get("REMOTE_ADDR") or "").strip()
    forwarded_for = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if forwarded_for and _is_trusted_proxy(remote_addr):
        return forwarded_for.split(",")[0].strip() or remote_addr or None
    return remote_addr or None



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
    token["role"] = user.role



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



def revoke_prior_device_sessions(user, user_agent, ip_address):
    normalized_user_agent = (user_agent or "").strip()
    if not normalized_user_agent or not ip_address:
        return 0

    return revoke_sessions(
        UserSession.objects.filter(
            user=user,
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
