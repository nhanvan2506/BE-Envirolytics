"""
User Authentication Models Module

This module defines the core user authentication models for the Envirolytics
authentication service. It includes:
- CustomUserManager: Custom manager for user creation with email validation
- User: Custom user model extending Django's AbstractBaseUser with role-based
  access control, status management, and account security features

The User model supports three roles (Civilian, Local Government, Admin) and
three status states (Active, Inactive, Suspended), with additional security
features like login attempt tracking and account locking.
"""

from django.contrib.auth.models import AbstractBaseUser, BaseUserManager
from django.core.validators import (
    MaxLengthValidator,
    MinLengthValidator,
    MinValueValidator,
    RegexValidator,
)
from django.db import models
from django.utils import timezone
from uuid6 import uuid7


class CustomUserManager(BaseUserManager):
    """
    Custom manager for the User model.

    Handles user creation with email validation and password hashing.
    Provides an interface for creating standard users with required fields.

    Methods:
        create_user: Creates a new user with username, email, and password
    """

    def create_user(self, username, email, password=None, **extra_fields):
        """
        Create and save a new user instance.

        Args:
            username (str): Unique username for the user
            email (str): User's email address (required, must be unique)
            password (str, optional): User's password (will be hashed automatically)
            **extra_fields: Additional fields to set on the user instance

        Returns:
            User: The created user instance

        Raises:
            ValueError: If email is not provided

        Note:
            Password is automatically hashed using Django's set_password() method.
            Email is normalized using Django's normalize_email() method.
        """
        if not email:
            raise ValueError("Email is required")
        email = self.normalize_email(email)
        user = self.model(username=username, email=email, **extra_fields)
        user.set_password(password)  # Hash password tự động
        user.save(using=self._db)
        return user

    # def create_superuser(self, username, email, password=None, **extra_fields):
    #     extra_fields.setdefault('is_staff', True)
    #     return self.create_user(username, email, password, **extra_fields)


class User(AbstractBaseUser):
    """
    Custom User model for the Envirolytics authentication system.

    Extends Django's AbstractBaseUser to provide a custom authentication model
    with role-based access control, account status management, and security
    features including login attempt tracking and temporary account locking.

    Attributes:
        Role: TextChoices enum defining user roles
            - CIVILIAN: Regular user role
            - LOCAL_GOV: Local government representative role
            - ADMIN: System administrator role

        Status: TextChoices enum defining user account statuses
            - ACTIVE: Account is active and usable
            - INACTIVE: Account is inactive (user-initiated)
            - SUSPENDED: Account is suspended (admin-initiated)

    Fields:
        id (UUIDField): Primary key using UUIDv7 for distributed generation
        username (str): Unique username (6-30 chars, lowercase with ._- only)
        password (str): Hashed password (min 8 characters)
        email (str): User's email address (unique, required)
        first_name (str): User's first name (max 30 chars, letters only)
        last_name (str): User's last name (max 100 chars, letters only)
        phone (str): User's phone number (Vietnamese format: 0XXXXXXXXX or +84 XXXXXXXXX)
        region_id (int): Geographic region identifier (minimum value: 1)
        avatar_key (str): Key/path for user's avatar image (optional)
        role (str): User's role (default: CIVILIAN)
        status (str): User's account status (default: ACTIVE)
        email_verified_at (DateTime): Timestamp of email verification (nullable)
        last_login (DateTime): Timestamp of user's last login (nullable)
        failed_login_count (int): Counter for failed login attempts (default: 0)
        locked_until (DateTime): Timestamp until account is locked (nullable)
        created_at (DateTime): Account creation timestamp (auto-set)
        updated_at (DateTime): Last update timestamp (auto-updated)
    """

    class Role(models.TextChoices):
        """Role choices for user access control."""

        CIVILIAN = "Civilian", "Civilian"
        LOCAL_GOV = "LocalGovernment", "Local Government"
        ADMIN = "Admin", "Admin"

    class Status(models.TextChoices):
        """Status choices for user account state."""

        ACTIVE = "Active", "Active"
        INACTIVE = "Inactive", "Inactive"
        SUSPENDED = "Suspended", "Suspended"

    # Primary Key and Identification Fields
    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)

    username = models.CharField(
        max_length=20,
        unique=True,
        validators=[
            MinLengthValidator(3),
            MaxLengthValidator(20),
            RegexValidator(
                r"^[a-z][a-z0-9_]{2,19}$",
                "Username must be 3-20 characters, use lowercase letters, digits, and underscores only, and start with a lowercase letter.",
            ),
        ],
    )

    # Security Fields
    password = models.CharField(
        validators=[
            MinLengthValidator(8),
        ],
    )

    # Contact Information
    email = models.EmailField(unique=True)

    first_name = models.CharField(
        max_length=50,
        validators=[
            RegexValidator(
                regex=r"^[a-zA-ZÀ-ỹ\s]+$", 
                message="First name must contain only letters, spaces, and Vietnamese characters."
            ),
        ],
    )

    last_name = models.CharField(
        max_length=50,
        validators=[
            RegexValidator(
                regex=r"^[a-zA-ZÀ-ỹ\s]+$",
                message="Last name must contain only letters, spaces, and Vietnamese characters.",
            ),
        ],
    )

    phone = models.CharField(
        max_length=16,
        validators=[
            RegexValidator(
                r"^(0\d{9,14}|\+84\d{8,13})$",
                "Phone must use digits only, start with 0 or +84, and contain 10-15 digits.",
            )
        ],
    )

    # User Profile Fields
    region_id = models.IntegerField(validators=[MinValueValidator(0)])
    avatar_key = models.CharField(max_length=1024, blank=True, null=True, help_text="Avatar Minio S3 key for the user")

    # Role and Status Fields
    role = models.CharField(
        max_length=50,
        choices=Role.choices,
        default=Role.CIVILIAN,
    )

    status = models.CharField(
        max_length=50,
        choices=Status.choices,
        default=Status.ACTIVE,
    )

    # Account Security and Verification Fields
    email_verified_at = models.DateTimeField(null=True)
    last_login = models.DateTimeField(null=True)
    failed_login_count = models.IntegerField(default=0)
    locked_until = models.DateTimeField(null=True)
    deleted_at = models.DateTimeField(null=True, blank=True, db_index=True)

    # Timestamp Fields
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    # Django Authentication Configuration
    objects = CustomUserManager()
    USERNAME_FIELD = "username"
    REQUIRED_FIELDS = ["email", "first_name", "last_name", "phone", "region_id", "role"]

    def __str__(self):
        """Return the username as the string representation of the user."""
        return self.username

    # Status Check Methods
    def is_active(self):
        """
        Check if the user account is in active status.

        Returns:
            bool: True if status is ACTIVE, False otherwise
        """
        return self.status == User.Status.ACTIVE

    def is_inactive(self):
        """
        Check if the user account is in inactive status.

        Returns:
            bool: True if status is INACTIVE, False otherwise
        """
        return self.status == User.Status.INACTIVE

    def is_suspended(self):
        """
        Check if the user account is suspended.

        Returns:
            bool: True if status is SUSPENDED, False otherwise
        """
        return self.status == User.Status.SUSPENDED

    def get_status(self):
        """
        Retrieve the current account status.

        Returns:
            str: The current status value (ACTIVE, INACTIVE, or SUSPENDED)
        """
        return self.status

    def set_status(self, status):
        """
        Update the user's account status and persist to database.

        Args:
            status (str): New status value (should be one of User.Status choices)

        Note:
            This method automatically saves the user instance to the database.
        """
        self.status = status
        self.save()

    def update(self, **kwargs):
        """
        Update multiple user fields and persist to database.

        Args:
            **kwargs: Arbitrary keyword arguments where keys are field names
                     and values are the new values to set

        Example:
            user.update(first_name='John', last_name='Doe', role='Admin')

        Note:
            This method automatically saves the user instance to the database.
            No validation is performed; use standard model save() for validation.
        """
        for key, value in kwargs.items():
            setattr(self, key, value)
        self.save()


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
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["user", "type", "used", "expires_at"]),
            models.Index(fields=["token_hash", "type"]),
        ]

    def __str__(self):
        state = "used" if self.used else "active"
        return f"{self.user.id}:{self.type}:{state}"


class AuditLog(models.Model):
    """Immutable audit log entry for sensitive authentication events."""

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    service_name = models.CharField(max_length=100, default="auth-service", editable=False)
    actor_id = models.UUIDField(null=True, blank=True, db_index=True)
    action_code = models.CharField(max_length=100, db_index=True)
    target_entity = models.CharField(max_length=100, db_index=True)
    target_id = models.CharField(max_length=255, null=True, blank=True, db_index=True)
    changes_json = models.JSONField(default=dict, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["service_name", "-created_at"]),
            models.Index(fields=["actor_id", "-created_at"]),
            models.Index(fields=["action_code", "-created_at"]),
            models.Index(fields=["target_entity", "target_id"]),
        ]

    def __str__(self):
        return f"{self.service_name}:{self.action_code}:{self.target_entity}:{self.target_id}"


class AuthAnalyticsSnapshot(models.Model):
    """Persist a reusable auth dashboard analytics snapshot for admin summary views."""

    id = models.BigAutoField(primary_key=True)
    snapshot_key = models.CharField(max_length=100, db_index=True)
    window_label = models.CharField(max_length=32, default="default", db_index=True)
    source = models.CharField(max_length=100, default="audit_log_aggregation")
    payload_json = models.JSONField(default=dict, blank=True)
    coverage_started_at = models.DateTimeField(null=True, blank=True)
    coverage_ended_at = models.DateTimeField(null=True, blank=True)
    generated_at = models.DateTimeField(auto_now=True, db_index=True)

    class Meta:
        ordering = ["-generated_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["snapshot_key", "window_label"],
                name="api_authanalyticssnapshot_unique_key_window",
            )
        ]
        indexes = [
            models.Index(fields=["snapshot_key", "-generated_at"]),
            models.Index(fields=["window_label", "-generated_at"]),
        ]

    def __str__(self):
        return f"{self.snapshot_key}:{self.window_label}@{self.generated_at.isoformat()}"
