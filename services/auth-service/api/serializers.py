"""
Authentication Service Serializers Module

This module contains Django REST Framework serializers for handling user
authentication, registration, profile updates, and avatar management.

Serializers:
    - CustomTokenObtainPairSerializer: Enhanced JWT token generation with user metadata
    - UserCreateSerializer: Handles user registration with validation
    - UserUpdateSerializer: Handles user profile updates (name, phone, region)
    - UserUpdatePasswordSerializer: Dedicated serializer for password changes
    - UserUpdateAvatarSerializer: Handles avatar uploads to MinIO S3 storage
    - UserReadSerializer: Read-only serializer for user profile representation

The module integrates with MinIO for avatar storage management using boto3 S3 client.
"""

import os
import re

import boto3
from django.conf import settings
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import serializers
from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer

from .models import Agency, AgencyReport, AuditLog, User, VerifyToken

# ============================================================================
# MinIO S3 Configuration
# ============================================================================
MINIO_ENDPOINT_INTERNAL = settings.MINIO_ENDPOINT_INTERNAL
MINIO_ENDPOINT_EXTERNAL = settings.MINIO_ENDPOINT_EXTERNAL
MINIO_ACCESS_KEY = settings.MINIO_ROOT_USER
MINIO_SECRET_KEY = settings.MINIO_ROOT_PASSWORD
MINIO_BUCKET_IAM = settings.MINIO_BUCKET_IAM
AGENCY_LOGO_ALLOWED_EXTENSIONS = {
    ".svg",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".bmp",
    ".tiff",
}
AGENCY_LOGO_MAX_SIZE_BYTES = 2 * 1024 * 1024

USERNAME_FORMAT_ERROR = (
    "Username must be 3-20 characters, use lowercase letters, digits, and "
    "underscores only, and start with a lowercase letter."
)
PASSWORD_FORMAT_ERROR = (
    "Password must be 8-128 characters and include uppercase, lowercase, digit, "
    "and special character with no spaces."
)

EMAIL_LOCAL_RE = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+$")
EMAIL_DOMAIN_LABEL_RE = re.compile(r"^[A-Za-z0-9-]+$")
USERNAME_RE = re.compile(r"^[a-z][a-z0-9_]{2,19}$")
AGENCY_PHONE_KEYS = ("phone", "phoneNumber", "phone_number")

VIETNAM_REGION_IDS = {
    1,
    2,
    4,
    6,
    8,
    10,
    11,
    12,
    14,
    15,
    17,
    19,
    20,
    22,
    24,
    25,
    26,
    27,
    30,
    31,
    33,
    34,
    35,
    36,
    37,
    38,
    40,
    42,
    44,
    45,
    46,
    48,
    49,
    51,
    52,
    54,
    56,
    58,
    60,
    62,
    64,
    66,
    67,
    68,
    70,
    72,
    74,
    75,
    77,
    79,
    80,
    82,
    83,
    84,
    86,
    87,
    89,
    91,
    92,
    93,
    94,
    95,
    96,
}


def validate_username_value(value, *, check_unique=False, instance=None):
    if not isinstance(value, str) or not value:
        raise serializers.ValidationError("Username is required.")
    if not USERNAME_RE.fullmatch(value):
        raise serializers.ValidationError(USERNAME_FORMAT_ERROR)

    if check_unique:
        queryset = User.objects.filter(username=value)
        if instance is not None:
            queryset = queryset.exclude(pk=instance.pk)
        if queryset.exists():
            raise serializers.ValidationError("Username is already in use.")

    return value


def validate_login_password_value(value):
    if not isinstance(value, str) or not value:
        raise serializers.ValidationError("Password is required.")
    if any(char.isspace() for char in value):
        raise serializers.ValidationError("Password must not contain spaces.")
    if len(value) < 8 or len(value) > 128:
        raise serializers.ValidationError("Password must be 8-128 characters.")
    return value


def validate_password_value(value):
    validate_login_password_value(value)
    if not re.search(r"[A-Z]", value):
        raise serializers.ValidationError(PASSWORD_FORMAT_ERROR)
    if not re.search(r"[a-z]", value):
        raise serializers.ValidationError(PASSWORD_FORMAT_ERROR)
    if not re.search(r"\d", value):
        raise serializers.ValidationError(PASSWORD_FORMAT_ERROR)
    if not re.search(r"[^A-Za-z0-9]", value):
        raise serializers.ValidationError(PASSWORD_FORMAT_ERROR)
    return value


def validate_email_value(value, *, check_unique=False, instance=None):
    if not isinstance(value, str) or not value:
        raise serializers.ValidationError("Email is required.")
    if value != value.strip() or any(char.isspace() for char in value):
        raise serializers.ValidationError("Email must not contain spaces.")
    if len(value) > 254:
        raise serializers.ValidationError("Email must be 254 characters or fewer.")
    if value.count("@") == 0:
        raise serializers.ValidationError("Email must contain a single @ symbol.")
    if value.count("@") > 1:
        raise serializers.ValidationError("Email must contain only one @ symbol.")

    local_part, domain = value.rsplit("@", 1)
    if not local_part:
        raise serializers.ValidationError("Email must include a local part before @.")
    if not domain:
        raise serializers.ValidationError("Email must include a domain after @.")
    if ".." in local_part or ".." in domain:
        raise serializers.ValidationError("Email must not contain consecutive dots.")
    if local_part.startswith(".") or local_part.endswith("."):
        raise serializers.ValidationError("Email local part must not start or end with a dot.")
    if domain.startswith(".") or domain.endswith("."):
        raise serializers.ValidationError("Email domain must not start or end with a dot.")
    if not EMAIL_LOCAL_RE.fullmatch(local_part):
        raise serializers.ValidationError("Email local part contains invalid characters.")
    if "." not in domain:
        raise serializers.ValidationError("Email domain must include a top-level domain.")

    domain_labels = domain.split(".")
    for label in domain_labels:
        if not label:
            raise serializers.ValidationError("Email domain contains an empty section.")
        if not EMAIL_DOMAIN_LABEL_RE.fullmatch(label):
            raise serializers.ValidationError("Email domain contains invalid characters.")
        if label.startswith("-") or label.endswith("-"):
            raise serializers.ValidationError("Email domain sections must not start or end with hyphens.")

    top_level_domain = domain_labels[-1]
    if not re.fullmatch(r"[A-Za-z]{2,63}", top_level_domain):
        raise serializers.ValidationError("Email top-level domain is invalid.")

    normalized_value = value.lower()
    if check_unique:
        queryset = User.objects.filter(email__iexact=normalized_value)
        if instance is not None:
            queryset = queryset.exclude(pk=instance.pk)
        if queryset.exists():
            raise serializers.ValidationError("Email is already in use.")

    return normalized_value


def validate_name_value(value, field_label):
    if not isinstance(value, str) or not value:
        raise serializers.ValidationError(f"{field_label} is required.")
    if value != value.strip():
        raise serializers.ValidationError(f"{field_label} must not start or end with spaces.")
    if "  " in value:
        raise serializers.ValidationError(f"{field_label} must not contain multiple consecutive spaces.")
    if len(value) < 2:
        raise serializers.ValidationError(f"{field_label} must be at least 2 characters.")
    if len(value) > 50:
        raise serializers.ValidationError(f"{field_label} must be 50 characters or fewer.")

    for char in value:
        if char == " ":
            continue
        if char.isdigit():
            raise serializers.ValidationError(f"{field_label} must not contain digits.")
        if not char.isalpha():
            raise serializers.ValidationError(
                f"{field_label} must contain only letters and single spaces."
            )

    return value


def validate_phone_value(value):
    if not isinstance(value, str) or not value:
        raise serializers.ValidationError("Phone is required.")
    if any(char.isspace() for char in value):
        raise serializers.ValidationError("Phone must not contain spaces.")
    if value.count("+") > 1 or ("+" in value and not value.startswith("+")):
        raise serializers.ValidationError("Phone can include + only at the start.")

    digits = value[1:] if value.startswith("+") else value
    if not digits.isdigit():
        raise serializers.ValidationError(
            "Phone must contain digits only, with an optional + at the start."
        )
    if len(digits) < 10 or len(digits) > 15:
        raise serializers.ValidationError("Phone must contain 10-15 digits.")
    if not (value.startswith("0") or value.startswith("+84")):
        raise serializers.ValidationError("Phone must start with 0 or +84.")

    return value


def normalize_agency_phone_value(value):
    if not isinstance(value, str) or not value.strip():
        return ""

    normalized_value = re.sub(r"[\s().-]+", "", value.strip())
    if normalized_value.startswith("84") and not normalized_value.startswith("+84"):
        normalized_value = f"+{normalized_value}"
    return normalized_value


def get_agency_contact_phone_value(agency):
    contact_information = getattr(agency, "contact_information", {})
    if not isinstance(contact_information, dict):
        return ""

    for key in AGENCY_PHONE_KEYS:
        normalized_value = normalize_agency_phone_value(contact_information.get(key))
        if normalized_value:
            return normalized_value

    return ""


def hydrate_user_phone_from_agency(data):
    normalized_data = data.copy() if hasattr(data, "copy") else dict(data)
    agency_id = normalized_data.get("agency")
    phone = normalized_data.get("phone")

    if not agency_id:
        return normalized_data

    if isinstance(phone, str) and phone.strip():
        return normalized_data

    try:
        agency = Agency.objects.filter(pk=agency_id).only("contact_information").first()
    except (DjangoValidationError, TypeError, ValueError):
        return normalized_data

    if agency is None:
        return normalized_data

    agency_phone = get_agency_contact_phone_value(agency)
    if agency_phone:
        normalized_data["phone"] = agency_phone

    return normalized_data


class StrictRegionIDField(serializers.Field):
    default_error_messages = {
        "required": "Region is required.",
        "null": "Region is required.",
        "empty": "Region is required.",
        "integer": "Region must be an integer.",
        "range": "Region must be between 0 and 99.",
        "missing_region": "Selected region does not exist.",
    }

    def to_internal_value(self, data):
        if data == "":
            self.fail("empty")
        if isinstance(data, bool) or not isinstance(data, int):
            self.fail("integer")
        if data < 0 or data > 99:
            self.fail("range")
        if data not in VIETNAM_REGION_IDS:
            self.fail("missing_region")
        return data

    def to_representation(self, value):
        return value


class UserProfileValidationMixin:
    def validate_first_name(self, value):
        return validate_name_value(value, "First name")

    def validate_last_name(self, value):
        return validate_name_value(value, "Last name")

    def validate_phone(self, value):
        return validate_phone_value(value)

    def validate_region_id(self, value):
        return value


class CustomTokenObtainPairSerializer(TokenObtainPairSerializer):
    """
    Extended JWT Token Obtain Pair Serializer.

    Enhances the default JWT token generation by including additional user
    information in the JWT payload (role and name fields) and in the response
    data for easier client-side access without additional API calls.

    Attributes:
        Inherits from TokenObtainPairSerializer

    Methods:
        get_token: Class method to customize JWT token claims
        validate: Override to add user data to the response
    """

    @classmethod
    def get_token(cls, user):
        """
        Generate JWT token with additional user claims.

        Extends the default token generation to include user role and name
        information in the JWT payload, allowing client applications to
        access this data without additional requests.

        Args:
            user (User): The user instance for which to generate the token

        Returns:
            Token: JWT token with custom claims added
                - role: User's role (Civilian, LocalGovernment, Admin)
                - first_name: User's first name
                - last_name: User's last name
        """
        token = super().get_token(user)
        token["role"] = user.role
        token["first_name"] = user.first_name
        token["last_name"] = user.last_name
        if user.avatar_key:
            token["avatar_url"] = (
                f"{MINIO_ENDPOINT_EXTERNAL}/{MINIO_BUCKET_IAM}/{user.avatar_key}"
            )
        else:
            token["avatar_url"] = None
        token["full_name"] = f"{user.first_name} {user.last_name}"
        return token

    username = serializers.CharField(
        required=True,
        allow_blank=True,
        error_messages={
            "required": "Username is required.",
            "null": "Username is required.",
        },
    )
    password = serializers.CharField(
        required=True,
        allow_blank=True,
        write_only=True,
        error_messages={
            "required": "Password is required.",
            "null": "Password is required.",
        },
    )

    def validate_username(self, value):
        return validate_username_value(value)

    def validate_password(self, value):
        return validate_login_password_value(value)

    def validate(self, attrs):
        """Validate credentials and return login payload with user metadata."""
        existing_user = (
            User.objects.filter(
                username=attrs.get("username"),
                deleted_at__isnull=True,
            )
            .only("id", "email", "status", "email_verified_at")
            .first()
        )
        if (
            existing_user is not None
            and existing_user.status == User.Status.INACTIVE
            and existing_user.email_verified_at is None
        ):
            raise serializers.ValidationError(
                {
                    "detail": "Email activation is required before login.",
                    "code": "email_activation_required",
                    "email": existing_user.email,
                }
            )

        try:
            data: dict[str, object] = dict(super().validate(attrs))
        except AuthenticationFailed:
            raise serializers.ValidationError(
                {"detail": "Unable to log in with the provided username and password."}
            )

        user = self.user
        if not isinstance(user, User):
            raise serializers.ValidationError(
                {"detail": "Unable to log in with the provided username and password."}
            )

        data["username"] = user.username
        data["first_name"] = user.first_name
        data["last_name"] = user.last_name
        data["id"] = str(user.id)
        data["role"] = user.role
        if user.avatar_key:
            data["avatar_url"] = (
                f"{MINIO_ENDPOINT_EXTERNAL}/{MINIO_BUCKET_IAM}/{user.avatar_key}"
            )
        else:
            data["avatar_url"] = None
        data["full_name"] = f"{user.first_name} {user.last_name}"
        return data


class UserCreateSerializer(serializers.ModelSerializer):
    """
    User Registration Serializer.

    Handles user account creation with validation. By default, new users
    are created with "LocalGovernment" role and "Active" status.

    Attributes:
        password (CharField): Write-only field for user password (min 8 chars)

    Fields:
        username: Unique identifier (6-30 chars, lowercase with ._-)
        password: User password (write-only, min 8 characters)
        email: User's email address (unique, required)
        first_name: User's first name (letters only, max 30 chars)
        last_name: User's last name (letters only, max 50 chars)
        phone: User's phone number (Vietnamese format)
        region_id: Geographic region identifier (minimum value: 1)

    Notes:
        - Password is never returned in responses (write_only=True)
        - New users default to "LocalGovernment" role
        - New users default to "Active" status
        - Password is automatically hashed during creation
    """

    username = serializers.CharField(
        required=True,
        allow_blank=True,
        error_messages={
            "required": "Username is required.",
            "null": "Username is required.",
        },
    )
    password = serializers.CharField(
        required=True,
        allow_blank=True,
        write_only=True,
        error_messages={
            "required": "Password is required.",
            "null": "Password is required.",
        },
    )
    email = serializers.CharField(
        required=True,
        allow_blank=True,
        error_messages={
            "required": "Email is required.",
            "null": "Email is required.",
        },
    )
    first_name = serializers.CharField(
        required=True,
        allow_blank=True,
        error_messages={
            "required": "First name is required.",
            "null": "First name is required.",
        },
    )
    last_name = serializers.CharField(
        required=True,
        allow_blank=True,
        error_messages={
            "required": "Last name is required.",
            "null": "Last name is required.",
        },
    )
    phone = serializers.CharField(
        required=True,
        allow_blank=True,
        error_messages={
            "required": "Phone is required.",
            "null": "Phone is required.",
        },
    )
    agency = serializers.PrimaryKeyRelatedField(
        queryset=Agency.objects.all(),
        required=False,
        allow_null=True,
        write_only=True,
    )
    region_id = StrictRegionIDField(required=True, allow_null=False)
    role = serializers.ChoiceField(
        choices=User.Role.choices,
        required=False,
        error_messages={"invalid_choice": "Role is invalid."},
    )
    status = serializers.ChoiceField(
        choices=User.Status.choices,
        required=False,
        error_messages={"invalid_choice": "Status is invalid."},
    )

    ROLE_ALIASES = {
        "admin": User.Role.ADMIN,
        "local_government": User.Role.LOCAL_GOV,
        "localgovernment": User.Role.LOCAL_GOV,
        "citizen": User.Role.CIVILIAN,
        "civilian": User.Role.CIVILIAN,
    }
    STATUS_ALIASES = {
        "active": User.Status.ACTIVE,
        "inactive": User.Status.INACTIVE,
        "suspended": User.Status.SUSPENDED,
    }

    class Meta:
        model = User
        fields = [
            "username",
            "password",
            "email",
            "first_name",
            "last_name",
            "phone",
            "agency",
            "region_id",
            "role",
            "status",
        ]

    def to_internal_value(self, data):
        mutable_data = hydrate_user_phone_from_agency(data)
        role = mutable_data.get("role")
        status = mutable_data.get("status")

        if isinstance(role, str):
            normalized_role = role.strip().lower()
            mutable_data["role"] = self.ROLE_ALIASES.get(normalized_role, role)

        if isinstance(status, str):
            normalized_status = status.strip().lower()
            mutable_data["status"] = self.STATUS_ALIASES.get(normalized_status, status)

        return super().to_internal_value(mutable_data)

    def validate_username(self, value):
        return validate_username_value(value, check_unique=True, instance=self.instance)

    def validate_password(self, value):
        return validate_password_value(value)

    def validate_email(self, value):
        return validate_email_value(value, check_unique=True, instance=self.instance)

    def validate_first_name(self, value):
        return validate_name_value(value, "First name")

    def validate_last_name(self, value):
        return validate_name_value(value, "Last name")

    def validate_phone(self, value):
        return validate_phone_value(value)

    def validate_region_id(self, value):
        return value

    def create(self, validated_data):
        """
        Create a new user instance.

        Sets default role and status for new users before creation.
        Password is automatically hashed using the custom user manager.

        Args:
            validated_data (dict): Validated user data from the serializer

        Returns:
            User: The newly created user instance

        Notes:
            Password hashing is handled by User.objects.create_user()
        """
        validated_data.setdefault("role", User.Role.CIVILIAN)
        request = self.context.get("request")
        is_admin_request = getattr(getattr(request, "user", None), "role", None) == User.Role.ADMIN

        if is_admin_request:
            validated_data.setdefault("status", User.Status.ACTIVE)
        else:
            validated_data["status"] = User.Status.INACTIVE
            validated_data["email_verified_at"] = None

        password = validated_data.pop("password")
        validated_data.pop("agency", None)
        user = User(**validated_data)
        user.set_password(password)
        user.save()
        return user


class ActivationConfirmSerializer(serializers.Serializer):
    email = serializers.CharField(
        required=True,
        allow_blank=True,
        error_messages={
            "required": "Email is required.",
            "null": "Email is required.",
        },
    )
    otp_code = serializers.CharField(
        required=True,
        allow_blank=True,
        error_messages={
            "required": "OTP code is required.",
            "null": "OTP code is required.",
        },
    )

    def validate_email(self, value):
        return validate_email_value(value)

    def validate_otp_code(self, value):
        otp_code = value.strip()
        if len(otp_code) != 6 or not otp_code.isdigit():
            raise serializers.ValidationError("OTP code must be a 6-digit number.")
        return otp_code


class ActivationResendSerializer(serializers.Serializer):
    email = serializers.CharField(
        required=True,
        allow_blank=True,
        error_messages={
            "required": "Email is required.",
            "null": "Email is required.",
        },
    )

    def validate_email(self, value):
        return validate_email_value(value)


class ForgotPasswordSerializer(serializers.Serializer):
    email = serializers.CharField(
        required=True,
        allow_blank=True,
        error_messages={
            "required": "Email is required.",
            "null": "Email is required.",
        },
    )

    def validate_email(self, value):
        return validate_email_value(value)


class ResetPasswordConfirmSerializer(serializers.Serializer):
    email = serializers.CharField(
        required=True,
        allow_blank=True,
        error_messages={
            "required": "Email is required.",
            "null": "Email is required.",
        },
    )
    token = serializers.CharField(
        required=True,
        allow_blank=True,
        error_messages={
            "required": "Reset token is required.",
            "null": "Reset token is required.",
        },
    )
    password = serializers.CharField(
        required=True,
        allow_blank=True,
        write_only=True,
        error_messages={
            "required": "Password is required.",
            "null": "Password is required.",
        },
    )
    confirm_password = serializers.CharField(
        required=True,
        allow_blank=True,
        write_only=True,
        error_messages={
            "required": "Confirm password is required.",
            "null": "Confirm password is required.",
        },
    )

    def validate_email(self, value):
        return validate_email_value(value)

    def validate_token(self, value):
        token = value.strip()
        if not token:
            raise serializers.ValidationError("Reset token is required.")
        return token

    def validate_password(self, value):
        return validate_password_value(value)

    def validate(self, attrs):
        if attrs["password"] != attrs["confirm_password"]:
            raise serializers.ValidationError(
                {"confirm_password": "Passwords do not match."}
            )
        return attrs


class VerifyTokenReadSerializer(serializers.ModelSerializer):
    class Meta:
        model = VerifyToken
        fields = [
            "id",
            "type",
            "expires_at",
            "used",
            "consumed_at",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields


class UserUpdateSerializer(UserProfileValidationMixin, serializers.ModelSerializer):
    """
    User Profile Update Serializer.

    Handles updates to user profile information (name, phone, region).
    Does not allow updates to authentication credentials or account status.

    Fields:
        first_name: User's first name (letters only, max 30 chars)
        last_name: User's last name (letters only, max 50 chars)
        phone: User's phone number (Vietnamese format)
        region_id: Geographic region identifier (minimum value: 1)

    Notes:
        - This serializer only updates non-sensitive profile fields
        - Use UserUpdatePasswordSerializer for password changes
        - Use UserUpdateAvatarSerializer for avatar updates
    """

    first_name = serializers.CharField(
        required=True,
        allow_blank=True,
        error_messages={
            "required": "First name is required.",
            "null": "First name is required.",
        },
    )
    last_name = serializers.CharField(
        required=True,
        allow_blank=True,
        error_messages={
            "required": "Last name is required.",
            "null": "Last name is required.",
        },
    )
    phone = serializers.CharField(
        required=True,
        allow_blank=True,
        error_messages={
            "required": "Phone is required.",
            "null": "Phone is required.",
        },
    )
    agency = serializers.PrimaryKeyRelatedField(
        queryset=Agency.objects.all(),
        required=False,
        allow_null=True,
        write_only=True,
    )
    region_id = StrictRegionIDField(required=True, allow_null=False)

    class Meta:
        model = User
        fields = [
            "first_name",
            "last_name",
            "phone",
            "agency",
            "region_id",
        ]


    def to_internal_value(self, data):
        mutable_data = hydrate_user_phone_from_agency(data)
        return super().to_internal_value(mutable_data)

    def update(self, instance, validated_data):
        validated_data.pop("agency", None)
        return super().update(instance, validated_data)


class AdminUserUpdateSerializer(UserProfileValidationMixin, serializers.ModelSerializer):
    """
    Admin User Update Serializer.

    Extends the standard profile update fields with role and status management
    for administrative user maintenance workflows.
    """

    first_name = serializers.CharField(
        required=False,
        allow_blank=True,
        error_messages={"null": "First name is required."},
    )
    last_name = serializers.CharField(
        required=False,
        allow_blank=True,
        error_messages={"null": "Last name is required."},
    )
    phone = serializers.CharField(
        required=False,
        allow_blank=True,
        error_messages={"null": "Phone is required."},
    )
    agency = serializers.PrimaryKeyRelatedField(
        queryset=Agency.objects.all(),
        required=False,
        allow_null=True,
        write_only=True,
    )
    region_id = StrictRegionIDField(required=False, allow_null=False)
    role = serializers.ChoiceField(
        choices=User.Role.choices,
        required=False,
        error_messages={"invalid_choice": "Role is invalid."},
    )
    status = serializers.ChoiceField(
        choices=User.Status.choices,
        required=False,
        error_messages={"invalid_choice": "Status is invalid."},
    )

    ROLE_ALIASES = {
        "admin": User.Role.ADMIN,
        "local_government": User.Role.LOCAL_GOV,
        "localgovernment": User.Role.LOCAL_GOV,
        "citizen": User.Role.CIVILIAN,
        "civilian": User.Role.CIVILIAN,
    }
    STATUS_ALIASES = {
        "active": User.Status.ACTIVE,
        "inactive": User.Status.INACTIVE,
        "suspended": User.Status.SUSPENDED,
    }

    class Meta:
        model = User
        fields = [
            "first_name",
            "last_name",
            "phone",
            "agency",
            "region_id",
            "role",
            "status",
        ]

    def to_internal_value(self, data):
        mutable_data = hydrate_user_phone_from_agency(data)
        role = mutable_data.get("role")
        status = mutable_data.get("status")

        if isinstance(role, str):
            normalized_role = role.strip().lower()
            mutable_data["role"] = self.ROLE_ALIASES.get(normalized_role, role)

        if isinstance(status, str):
            normalized_status = status.strip().lower()
            mutable_data["status"] = self.STATUS_ALIASES.get(normalized_status, status)

        return super().to_internal_value(mutable_data)

    def update(self, instance, validated_data):
        validated_data.pop("agency", None)
        return super().update(instance, validated_data)


class UserUpdatePasswordSerializer(serializers.ModelSerializer):
    """
    User Password Update Serializer.

    Dedicated serializer for securely updating user passwords.
    Ensures password fields are write-only and properly validated.

    Attributes:
        password (CharField): Write-only field for new password (min 8 chars)

    Fields:
        password: New password (write-only, min 8 characters)

    Notes:
        - Password is never returned in responses (write_only=True)
        - Password is automatically hashed during update
        - Old password validation should be handled at the view level
    """

    password = serializers.CharField(
        required=True,
        allow_blank=True,
        write_only=True,
        error_messages={
            "required": "Password is required.",
            "null": "Password is required.",
        },
    )

    class Meta:
        model = User
        fields = [
            "password",
        ]

    def validate_password(self, value):
        return validate_password_value(value)

    def update(self, instance, validated_data):
        """
        Update user password.

        Securely updates the user's password using Django's set_password()
        method which automatically hashes the password.

        Args:
            instance (User): The user instance to update
            validated_data (dict): Validated data containing new 'password'

        Returns:
            User: The updated user instance with new password saved
        """
        instance.set_password(validated_data["password"])
        instance.save()
        return instance


class UserUpdateAvatarSerializer(serializers.ModelSerializer):
    """
    User Avatar Update Serializer.

    Handles user avatar uploads to MinIO S3 storage. Manages the upload,
    deletion of old avatars, and storage of the file reference.

    Attributes:
        avatar (ImageField): Write-only field for avatar image upload

    Fields:
        avatar_key: Reference to the stored avatar file in MinIO

    Notes:
        - Avatar image is uploaded to MinIO S3 bucket specified by MINIO_BUCKET_IAM
        - Old avatars are automatically deleted from storage before new upload
        - Credentials and endpoints are loaded from environment variables:
          MINIO_ROOT_USER, MINIO_ROOT_PASSWORD, MINIO_ENDPOINT_INTERNAL, MINIO_BUCKET_IAM
        - Generated key format: <user_uuid>/<original_filename>
        - Internal endpoint (http://minio:9000) used for Django -> MinIO communication

    Configuration:
        Requires environment variables (or uses defaults):
        - MINIO_ROOT_USER: MinIO root username (default: minioadmin)
        - MINIO_ROOT_PASSWORD: MinIO root password (default: minioadminpassword)
        - MINIO_ENDPOINT_INTERNAL: Internal MinIO endpoint (default: http://minio:9000)
        - MINIO_BUCKET_IAM: S3 bucket name for avatars (default: iam)
    """

    avatar = serializers.ImageField(write_only=True)

    class Meta:
        model = User
        fields = [
            "avatar",
            "avatar_key",
        ]

    def update(self, instance, validated_data):
        """
        Update user avatar and upload to MinIO S3.

        Handles the complete avatar update process:
        1. Initializes S3 client with MinIO credentials from environment variables
        2. Deletes the old avatar from S3 if it exists
        3. Generates a unique key for the new avatar
        4. Uploads the new avatar to MinIO S3
        5. Stores the S3 key reference in the user model
        6. Persists changes to the database

        Args:
            instance (User): The user instance to update
            validated_data (dict): Validated data containing 'avatar' image file

        Returns:
            User: The updated user instance with new avatar_key saved

        Raises:
            ClientError: From boto3 if S3 upload fails (not caught, propagates)
            Exception: Various boto3 exceptions (caught silently for deletion)

        Implementation Notes:
            - Uses MINIO_ENDPOINT_INTERNAL for Docker -> MinIO communication
            - Credentials loaded from MINIO_ACCESS_KEY and MINIO_SECRET_KEY
            - Old avatar deletion errors are silently ignored (file may not exist)
            - Should implement proper logging for production debugging
        """
        avatar = validated_data.get("avatar")
        if avatar:
            # Initialize S3 client for MinIO using environment-based configuration
            s3_client = boto3.client(
                "s3",
                endpoint_url=MINIO_ENDPOINT_INTERNAL,  # Internal Docker network endpoint
                aws_access_key_id=MINIO_ACCESS_KEY,  # From MINIO_ROOT_USER env var
                aws_secret_access_key=MINIO_SECRET_KEY,  # From MINIO_ROOT_PASSWORD env var
                region_name="us-east-1",  # Default region for MinIO
            )

            # Delete old avatar if it exists
            if instance.avatar_key:
                try:
                    s3_client.delete_object(
                        Bucket=MINIO_BUCKET_IAM, Key=instance.avatar_key
                    )
                except Exception as e:
                    # Silently ignore deletion errors (file may not exist in storage)
                    # In production, implement proper logging here
                    pass

            # Generate a user-scoped key for the new avatar
            sanitized_filename = os.path.basename(avatar.name)
            key = f"{instance.id}/{sanitized_filename}"

            # Upload the new avatar to MinIO
            s3_client.upload_fileobj(avatar, MINIO_BUCKET_IAM, key)

            # Update the instance with the new key
            instance.avatar_key = key

        instance.save()
        return instance


class AgencyCreateSerializer(serializers.ModelSerializer):
    """Serializer for creating agencies used by directory and report flows."""

    name = serializers.CharField(validators=[])

    class Meta:
        model = Agency
        fields = [
            "id",
            "name",
            "email",
            "domain",
            "location",
            "contact_information",
            "report_recipient_email",
            "accepts_situational_reports",
            "is_verified",
            "status",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["id", "is_verified", "created_at", "updated_at"]

    def to_internal_value(self, data):
        normalized_data = data.copy() if hasattr(data, "copy") else dict(data)

        for field_name in [
            "name",
            "location",
            "email",
            "domain",
            "report_recipient_email",
        ]:
            value = normalized_data.get(field_name)
            if isinstance(value, str):
                normalized_data[field_name] = value.strip()

        if isinstance(normalized_data.get("email"), str):
            normalized_data["email"] = normalized_data["email"].lower()
        if isinstance(normalized_data.get("domain"), str):
            normalized_data["domain"] = normalized_data["domain"].lower()
        if isinstance(normalized_data.get("report_recipient_email"), str):
            normalized_data["report_recipient_email"] = normalized_data[
                "report_recipient_email"
            ].lower()

        return super().to_internal_value(normalized_data)

    def validate_name(self, value):
        if not value:
            raise serializers.ValidationError("Agency name is required.")
        if Agency.objects.filter(name__iexact=value).exists():
            raise serializers.ValidationError("Agency with this name already exists.")
        return value

    def validate_location(self, value):
        if not value:
            raise serializers.ValidationError("Location is required.")
        return value


class AgencyReadSerializer(serializers.ModelSerializer):
    """Read-only serializer for agency directory responses."""

    logo_url = serializers.SerializerMethodField()

    class Meta:
        model = Agency
        fields = [
            "id",
            "name",
            "email",
            "domain",
            "location",
            "logo_url",
            "contact_information",
            "report_recipient_email",
            "accepts_situational_reports",
            "is_verified",
            "status",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields

    def get_logo_url(self, obj):
        if obj.logo_key:
            return f"{MINIO_ENDPOINT_EXTERNAL}/{MINIO_BUCKET_IAM}/{obj.logo_key}"
        return None


class AgencyUpdateLogoSerializer(serializers.ModelSerializer):
    """Upload or replace agency logo using MinIO storage."""

    logo = serializers.FileField(write_only=True)

    class Meta:
        model = Agency
        fields = ["logo", "logo_key"]

    def validate_logo(self, value):
        filename = os.path.basename(getattr(value, "name", "")).strip()
        if not filename:
            raise serializers.ValidationError("Logo file is required.")

        _, extension = os.path.splitext(filename.lower())
        if extension not in AGENCY_LOGO_ALLOWED_EXTENSIONS:
            raise serializers.ValidationError(
                "Logo must be SVG, PNG, JPG, JPEG, GIF, WEBP, BMP, or TIFF."
            )

        if getattr(value, "size", 0) > AGENCY_LOGO_MAX_SIZE_BYTES:
            raise serializers.ValidationError("Logo must be 2 MB or smaller.")

        content_type = getattr(value, "content_type", "")
        if content_type and not content_type.startswith("image/"):
            raise serializers.ValidationError("Logo must be an image file.")

        return value

    def update(self, instance, validated_data):
        logo = validated_data.get("logo")
        if logo:
            s3_client = boto3.client(
                "s3",
                endpoint_url=MINIO_ENDPOINT_INTERNAL,
                aws_access_key_id=MINIO_ACCESS_KEY,
                aws_secret_access_key=MINIO_SECRET_KEY,
                region_name="us-east-1",
            )

            if instance.logo_key:
                try:
                    s3_client.delete_object(
                        Bucket=MINIO_BUCKET_IAM,
                        Key=instance.logo_key,
                    )
                except Exception:
                    pass

            sanitized_filename = os.path.basename(logo.name)
            key = f"agencies/{instance.id}/{sanitized_filename}"
            upload_kwargs = {}
            if getattr(logo, "content_type", ""):
                upload_kwargs["ExtraArgs"] = {"ContentType": logo.content_type}

            s3_client.upload_fileobj(logo, MINIO_BUCKET_IAM, key, **upload_kwargs)
            instance.logo_key = key

        instance.save()
        return instance


class AgencyReportCreateSerializer(serializers.ModelSerializer):
    """Serializer for creating agency situational reports."""

    agency = serializers.PrimaryKeyRelatedField(
        queryset=Agency.objects.all(),
        required=False,
    )
    agencies = serializers.PrimaryKeyRelatedField(
        queryset=Agency.objects.all(),
        many=True,
        required=False,
        allow_empty=True,
    )
    title = serializers.CharField(required=False, allow_blank=True, max_length=255)
    summary = serializers.CharField(required=False, allow_blank=True)
    location = serializers.CharField(required=False, allow_blank=True, max_length=255)
    contact_email = serializers.EmailField(required=False, allow_blank=True)
    contact_information = serializers.JSONField(required=False)
    author = serializers.JSONField(required=False, write_only=True)
    format = serializers.CharField(required=False, default=AgencyReport.ReportFormat.PDF)
    scenario = serializers.CharField(required=False, allow_blank=True, default="")
    action_plan = serializers.CharField(required=False, allow_blank=True, default="")
    forecast_data = serializers.JSONField(required=False, default=dict)

    class Meta:
        model = AgencyReport
        fields = [
            "id",
            "agency",
            "agencies",
            "reporter",
            "title",
            "summary",
            "location",
            "contact_email",
            "contact_information",
            "author",
            "format",
            "scenario",
            "action_plan",
            "forecast_data",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["id", "reporter", "created_at", "updated_at"]

    def _validate_reporting_agency(self, agency):
        if agency.status != Agency.Status.ACTIVE or not agency.is_verified:
            raise serializers.ValidationError("Agency is not available for reporting.")
        if not agency.accepts_situational_reports:
            raise serializers.ValidationError("Agency does not accept situational reports.")
        return agency

    def _deduplicate_agencies(self, agencies):
        deduplicated_agencies = []
        seen_agency_ids = set()
        for agency in agencies:
            if agency.id in seen_agency_ids:
                continue
            seen_agency_ids.add(agency.id)
            deduplicated_agencies.append(agency)
        return deduplicated_agencies

    def _build_default_title(self, primary_agency, report_format, scenario):
        if isinstance(scenario, str) and scenario.strip():
            return scenario.strip()[:255]
        if primary_agency is not None:
            return f"{primary_agency.name} {report_format} report"[:255]
        return f"Generated {report_format} report"[:255]

    def validate_agency(self, agency):
        return self._validate_reporting_agency(agency)

    def validate_agencies(self, agencies):
        validated_agencies = []
        for agency in agencies:
            validated_agencies.append(self._validate_reporting_agency(agency))
        return self._deduplicate_agencies(validated_agencies)

    def validate_format(self, value):
        if not isinstance(value, str) or not value.strip():
            raise serializers.ValidationError("Format is required.")

        normalized_value = value.strip().lower()
        if normalized_value == "pdf":
            return AgencyReport.ReportFormat.PDF
        if normalized_value == "excel":
            return AgencyReport.ReportFormat.EXCEL
        raise serializers.ValidationError("Format must be PDF or Excel.")

    def validate_author(self, value):
        if isinstance(value, dict):
            value = value.get("name") or value.get("email") or ""
        elif value is None:
            value = ""

        if not isinstance(value, str):
            raise serializers.ValidationError("Not a valid string.")

        normalized_value = value.strip()
        if len(normalized_value) > 255:
            raise serializers.ValidationError(
                "Ensure this field has no more than 255 characters."
            )
        return normalized_value

    def validate(self, attrs):
        primary_agency = attrs.get("agency")
        selected_agencies = list(attrs.get("agencies") or [])
        if primary_agency is not None:
            selected_agencies = [primary_agency, *selected_agencies]

        selected_agencies = self._deduplicate_agencies(selected_agencies)
        primary_agency = primary_agency or (selected_agencies[0] if selected_agencies else None)
        attrs["agency"] = primary_agency
        attrs["agencies"] = selected_agencies

        if attrs.get("contact_information") is None:
            attrs["contact_information"] = {}
        if attrs.get("forecast_data") is None:
            attrs["forecast_data"] = {}

        attrs["scenario"] = attrs.get("scenario", "")
        attrs["action_plan"] = attrs.get("action_plan", "")
        attrs["contact_email"] = attrs.get("contact_email", "")
        attrs["author"] = attrs.get("author", "")

        title = (attrs.get("title") or "").strip()
        summary = (attrs.get("summary") or "").strip()
        location = (attrs.get("location") or "").strip()

        attrs["title"] = title or self._build_default_title(
            primary_agency,
            attrs.get("format", AgencyReport.ReportFormat.PDF),
            attrs["scenario"],
        )
        attrs["summary"] = (
            summary
            or attrs["action_plan"]
            or attrs["scenario"]
            or "Generated environmental report."
        )
        attrs["location"] = location or (
            primary_agency.location if primary_agency is not None else ""
        )

        return attrs

    def create(self, validated_data):
        agencies = validated_data.pop("agencies", [])
        validated_data.pop("author", None)
        report = super().create(validated_data)
        if agencies:
            report.agencies.set(agencies)
        return report


class UserReadSerializer(serializers.ModelSerializer):
    """
    User Profile Read Serializer.

    Read-only serializer for retrieving user profile information.
    Includes avatar URL generation and timestamp information.

    Attributes:
        avatar_url (SerializerMethodField): Dynamically generated S3 URL for avatar

    Fields:
        id: User's unique identifier (UUID)
        username: User's unique username
        email: User's email address
        first_name: User's first name
        last_name: User's last name
        phone: User's phone number
        region_id: Geographic region identifier
        avatar_url: Full URL to user's avatar image (or None if not set)
        created_at: User account creation timestamp
        updated_at: User profile last update timestamp

    Notes:
        - This serializer does not include sensitive fields like password or status
        - Avatar URLs are dynamically generated using MINIO_ENDPOINT_EXTERNAL
        - Bucket access is configured publicly via MinIO permissions in docker-compose
        - Suitable for user profile API endpoints and user list endpoints

    Configuration:
        Uses environment variables for avatar URL generation:
        - MINIO_ENDPOINT_EXTERNAL: External URL for avatar access (default: http://localhost:9000)
        - MINIO_BUCKET_IAM: Bucket name for avatars (default: iam)
    """

    avatar_url = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = [
            "id",
            "username",
            "email",
            "first_name",
            "last_name",
            "phone",
            "region_id",
            "role",
            "status",
            "avatar_url",
            "created_at",
            "updated_at",
        ]

    def get_avatar_url(self, obj):
        """
        Generate the full S3 URL for the user's avatar.

        Constructs the publicly accessible URL for the avatar image stored
        in MinIO S3. Uses external endpoint forclient/browser access.
        Returns None if no avatar has been uploaded.

        Args:
            obj (User): The user instance

        Returns:
            str: Full S3 URL to the avatar image
                Example: http://localhost:9000/iam/<user_uuid>/<filename>
            None: If user has no avatar (avatar_key is empty or None)

        Configuration:
            Uses MINIO_ENDPOINT_EXTERNAL and MINIO_BUCKET_IAM from environment variables
            - MINIO_ENDPOINT_EXTERNAL: http://localhost:9000 (default for local development)
              For production, set to your public MinIO domain
            - MINIO_BUCKET_IAM: iam (default bucket name)

        Notes:
            - Assumes MinIO bucket is publicly accessible (set via MinIO permissions)
            - In docker-compose.yaml, the 'iam' bucket is set to public download access
            - URL format: {MINIO_ENDPOINT_EXTERNAL}/{MINIO_BUCKET_IAM}/{avatar_key}
        """
        if obj.avatar_key:
            return f"{MINIO_ENDPOINT_EXTERNAL}/{MINIO_BUCKET_IAM}/{obj.avatar_key}"
        return None


class AuditLogReadSerializer(serializers.ModelSerializer):
    """Read-only serializer for audit log records."""

    class Meta:
        model = AuditLog
        fields = [
            "id",
            "service_name",
            "actor_id",
            "action_code",
            "target_entity",
            "target_id",
            "changes_json",
            "ip_address",
            "created_at",
        ]
        read_only_fields = fields
