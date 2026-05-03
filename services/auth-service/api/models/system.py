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

class ServiceAdminControl(models.Model):
    """Persist admin-owned enablement and rate limit settings for managed services."""

    id = models.BigAutoField(primary_key=True)
    service_name = models.CharField(max_length=100, unique=True, db_index=True)
    is_enabled = models.BooleanField(default=True)
    rate_limit_per_minute = models.PositiveIntegerField(null=True, blank=True)
    updated_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="service_admin_control_updates",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        app_label = "api"
        ordering = ["service_name"]

    def __str__(self):
        return f"{self.service_name}:{'enabled' if self.is_enabled else 'disabled'}"
