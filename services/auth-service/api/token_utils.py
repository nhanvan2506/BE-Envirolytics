from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from .models import User, VerifyToken

EMAIL_VERIFY_OTP_LENGTH = 6
PASSWORD_RESET_TOKEN_BYTES = 32
EMAIL_VERIFY_TTL_MINUTES = 10
PASSWORD_RESET_TTL_MINUTES = 30


def hash_token_value(raw_value: str, token_type: str = "legacy") -> str:
    pepper = getattr(settings, "OTP_PEPPER", None) or settings.SECRET_KEY
    message = f"{token_type}:{raw_value}".encode("utf-8")
    return hmac.new(str(pepper).encode("utf-8"), message, hashlib.sha256).hexdigest()


def legacy_hash_token_value(raw_value: str) -> str:
    return hashlib.sha256(raw_value.encode("utf-8")).hexdigest()


def generate_email_verify_otp() -> str:
    digits = "0123456789"
    return "".join(secrets.choice(digits) for _ in range(EMAIL_VERIFY_OTP_LENGTH))


def generate_password_reset_token() -> str:
    return secrets.token_urlsafe(PASSWORD_RESET_TOKEN_BYTES)


def build_expiry(*, minutes: int) -> timezone.datetime:
    return timezone.now() + timedelta(minutes=minutes)


def get_active_token(*, user: User, token_type: str) -> VerifyToken | None:
    now = timezone.now()
    return (
        VerifyToken.objects.filter(
            user=user,
            type=token_type,
            used=False,
            expires_at__gt=now,
        )
        .order_by("-created_at")
        .first()
    )


def invalidate_active_tokens(*, user: User, token_type: str) -> int:
    now = timezone.now()
    return VerifyToken.objects.filter(
        user=user,
        type=token_type,
        used=False,
        expires_at__gt=now,
    ).update(used=True, consumed_at=now, updated_at=now)


def create_email_verify_token(*, user: User) -> tuple[VerifyToken, str]:
    otp_code = generate_email_verify_otp()
    invalidate_active_tokens(user=user, token_type=VerifyToken.TokenType.EMAIL_VERIFY)
    token = VerifyToken.objects.create(
        user=user,
        type=VerifyToken.TokenType.EMAIL_VERIFY,
        token_hash=hash_token_value(otp_code, VerifyToken.TokenType.EMAIL_VERIFY),
        expires_at=build_expiry(minutes=EMAIL_VERIFY_TTL_MINUTES),
    )
    return token, otp_code


def create_password_reset_token(*, user: User) -> tuple[VerifyToken, str]:
    reset_token = generate_password_reset_token()
    invalidate_active_tokens(user=user, token_type=VerifyToken.TokenType.PASSWORD_RESET)
    token = VerifyToken.objects.create(
        user=user,
        type=VerifyToken.TokenType.PASSWORD_RESET,
        token_hash=hash_token_value(reset_token, VerifyToken.TokenType.PASSWORD_RESET),
        expires_at=build_expiry(minutes=PASSWORD_RESET_TTL_MINUTES),
    )
    return token, reset_token


def consume_token(*, token: VerifyToken) -> VerifyToken:
    now = timezone.now()
    token.used = True
    token.consumed_at = now
    token.save(update_fields=["used", "consumed_at", "updated_at"])
    return token


def find_matching_active_token(*, user: User, token_type: str, raw_value: str) -> VerifyToken | None:
    token_hashes = [
        hash_token_value(raw_value, token_type),
        legacy_hash_token_value(raw_value),
    ]
    now = timezone.now()
    return (
        VerifyToken.objects.filter(
            user=user,
            type=token_type,
            token_hash__in=token_hashes,
            used=False,
            expires_at__gt=now,
        )
        .order_by("-created_at")
        .first()
    )
