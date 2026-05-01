from django.http import HttpResponse
from django.middleware.csrf import get_token
from rest_framework.authentication import CSRFCheck
from rest_framework.exceptions import PermissionDenied

import ipaddress

from django.conf import settings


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


def ensure_csrf_cookie(request):
    get_token(request)


def enforce_csrf(request):
    check = CSRFCheck(lambda request: HttpResponse())
    check.process_request(request)
    reason = check.process_view(request, None, (), {})
    if reason:
        raise PermissionDenied("Request verification failed. Refresh the page and try again.")
