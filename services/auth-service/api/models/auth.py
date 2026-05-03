from django.contrib.auth.models import AbstractBaseUser, BaseUserManager
from django.core.validators import (
    MaxLengthValidator,
    MinLengthValidator,
    MinValueValidator,
    RegexValidator,
)
from django.db import models
from django.db.models import Q
from django.utils import timezone
from uuid6 import uuid7


from .users import User

class UserSession(models.Model):
    """Track device-scoped authentication state for the current user session."""

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="sessions",
    )
    session_key = models.UUIDField(default=uuid7, unique=True, db_index=True)
    refresh_jti = models.CharField(max_length=255, unique=True, db_index=True)
    user_agent = models.TextField(blank=True, default="")
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    is_revoked = models.BooleanField(default=False, db_index=True)
    revoked_at = models.DateTimeField(null=True, blank=True)
    last_seen_at = models.DateTimeField(default=timezone.now)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        app_label = "api"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["user", "-created_at"]),
            models.Index(fields=["user", "is_revoked"]),
        ]

    def __str__(self):
        state = "revoked" if self.is_revoked else "active"
        return f"{self.user.id}:{self.session_key}:{state}"


class VerifyToken(models.Model):
    """One-time verification token for email activation and password reset flows."""

    class TokenType(models.TextChoices):
        EMAIL_VERIFY = "EMAIL_VERIFY", "Email verification"
        PASSWORD_RESET = "PASSWORD_RESET", "Password reset"

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="verify_tokens",
    )
    token_hash = models.CharField(max_length=64, db_index=True)
    type = models.CharField(max_length=32, choices=TokenType.choices, db_index=True)
    expires_at = models.DateTimeField(db_index=True)
    used = models.BooleanField(default=False, db_index=True)
    consumed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        app_label = "api"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["user", "type", "used", "expires_at"]),
            models.Index(fields=["token_hash", "type"]),
        ]

    def __str__(self):
        state = "used" if self.used else "active"
        return f"{self.user.id}:{self.type}:{state}"
