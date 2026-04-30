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

class Agency(models.Model):
    """Organization responsible for environmental response or data provision."""

    class Status(models.TextChoices):
        ACTIVE = "Active", "Active"
        INACTIVE = "Inactive", "Inactive"

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    name = models.CharField(max_length=255, unique=True)
    email = models.EmailField(unique=True)
    domain = models.CharField(
        max_length=255,
        unique=True,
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
    report_recipient_email = models.EmailField(blank=True, default="")
    accepts_situational_reports = models.BooleanField(default=True)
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
        if self.report_recipient_email:
            self.report_recipient_email = self.report_recipient_email.strip().lower()
        super().save(*args, **kwargs)


class AgencyMembership(models.Model):
    """Verified user membership in an agency."""

    class Role(models.TextChoices):
        MEMBER = "member", "Member"
        MANAGER = "manager", "Manager"

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="agency_memberships",
    )
    agency = models.ForeignKey(
        Agency,
        on_delete=models.CASCADE,
        related_name="memberships",
    )
    role = models.CharField(
        max_length=32,
        choices=Role.choices,
        default=Role.MANAGER,
    )
    is_verified = models.BooleanField(default=False, db_index=True)
    verified_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        app_label = "api"
        constraints = [
            models.UniqueConstraint(
                fields=["user", "agency"],
                name="unique_agency_membership_user_agency",
            ),
        ]
        indexes = [
            models.Index(fields=["user", "agency", "is_verified"]),
            models.Index(fields=["agency", "is_verified"]),
        ]

    def __str__(self):
        return f"{self.user_id}:{self.agency_id}:{self.role}"

    def save(self, *args, **kwargs):
        if self.is_verified and self.verified_at is None:
            self.verified_at = timezone.now()
        if not self.is_verified:
            self.verified_at = None
        super().save(*args, **kwargs)


class AgencyReport(models.Model):
    """Situational report generated from raw data payloads."""

    class ReportFormat(models.TextChoices):
        PDF = "PDF", "PDF"
        EXCEL = "Excel", "Excel"

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    agency = models.ForeignKey(
        Agency,
        on_delete=models.CASCADE,
        related_name="reports",
        null=True,
        blank=True,
    )
    agencies = models.ManyToManyField(
        Agency,
        blank=True,
        related_name="linked_reports",
    )
    reporter = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="agency_reports",
    )
    title = models.CharField(max_length=255)
    summary = models.TextField()
    location = models.CharField(max_length=255)
    contact_email = models.EmailField(blank=True, default="")
    contact_information = models.JSONField(default=dict, blank=True)
    format = models.CharField(
        max_length=20,
        choices=ReportFormat.choices,
        default=ReportFormat.PDF,
    )
    scenario = models.TextField(blank=True, default="")
    action_plan = models.TextField(blank=True, default="")
    forecast_data = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        app_label = "api"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["agency", "-created_at"]),
            models.Index(fields=["reporter", "-created_at"]),
        ]

    def __str__(self):
        if self.agency is not None:
            return f"{self.agency.name}:{self.title}"
        return self.title

    def save(self, *args, **kwargs):
        if self.contact_email:
            self.contact_email = self.contact_email.strip().lower()
        super().save(*args, **kwargs)

