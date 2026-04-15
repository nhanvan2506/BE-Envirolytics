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
        max_length=30,
        unique=True,
        validators=[
            MinLengthValidator(6),
            MaxLengthValidator(30),
            RegexValidator(
                r"^[a-z._-]+$",
                "Username must contain only lowercase letters, dots, hyphens, and underscores.",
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
        max_length=30,
        validators=[
            RegexValidator(
                regex=r"^[a-zA-ZÀ-ỹ\s]+$", 
                message="First name must contain only letters, spaces, and Vietnamese characters."
            ),
        ],
    )

    last_name = models.CharField(
        max_length=100,
        validators=[
            RegexValidator(
                regex=r"^[a-zA-ZÀ-ỹ\s]+$",
                message="Last name must contain only letters, spaces, and Vietnamese characters.",
            ),
        ],
    )

    phone = models.CharField(
        max_length=13,  # +84 + space + 9 digits = 13
        validators=[
            RegexValidator(
                r"^(0\d{9}|\+84 ?\d{9})$",
                "Phone must be 0XXXXXXXXX (10 digits) or +84 XXXXXXXXX (9 digits, can have a space after +84).",
            )
        ],
    )

    # User Profile Fields
    region_id = models.IntegerField(validators=[MinValueValidator(1)])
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
