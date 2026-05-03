from django.core.validators import RegexValidator
from django.db import models
from uuid6 import uuid7


class Agency(models.Model):
    """Partner organization contact directory entry."""

    class Status(models.TextChoices):
        ACTIVE = "Active", "Active"
        INACTIVE = "Inactive", "Inactive"

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    name = models.CharField(max_length=255, unique=True)
    email = models.EmailField(unique=True)
    domain = models.CharField(
        max_length=255,
        unique=True,
        blank=True,
        null=True,
        validators=[
            RegexValidator(
                r"^(?!-)(?:[a-zA-Z0-9-]{1,63}\.)+[a-zA-Z]{2,63}$",
                "Domain must be a valid hostname, such as agency.gov.vn.",
            )
        ],
    )
    location = models.CharField(max_length=255)
    logo_key = models.CharField(
        max_length=1024,
        blank=True,
        null=True,
        help_text="Logo Minio S3 key for agency",
    )
    contact_information = models.JSONField(default=dict, blank=True)
    is_verified = models.BooleanField(default=False, db_index=True)
    status = models.CharField(
        max_length=50,
        choices=Status.choices,
        default=Status.ACTIVE,
        db_index=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        app_label = "api"
        ordering = ["name"]
        indexes = [
            models.Index(fields=["status", "is_verified", "name"]),
            models.Index(fields=["domain"]),
        ]

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        if self.email:
            self.email = self.email.strip().lower()
        if self.domain:
            self.domain = self.domain.strip().lower()
        super().save(*args, **kwargs)


