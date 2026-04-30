import json
import logging
import os
import re
from uuid import uuid4

from . import boto3
from django.conf import settings
from django.utils import timezone
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import serializers
from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer

from ..models import Agency, AgencyReport, AuditLog, User, VerifyToken
from .common_validators import *

logger = logging.getLogger(__name__)

class PublicUserCreateSerializer(serializers.ModelSerializer):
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
    region_id = StrictRegionIDField(required=True, allow_null=False)
    class Meta:
        model = User
        fields = [
            "username",
            "password",
            "email",
            "first_name",
            "last_name",
            "phone",
            "region_id",
        ]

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
        validated_data["role"] = User.Role.CIVILIAN
        validated_data["status"] = User.Status.INACTIVE
        validated_data["email_verified_at"] = None

        password = validated_data.pop("password")
        user = User(**validated_data)
        user.set_password(password)
        user.save()
        return user


class UserCreateSerializer(PublicUserCreateSerializer):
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

    class Meta(PublicUserCreateSerializer.Meta):
        fields = [*PublicUserCreateSerializer.Meta.fields, "role", "status"]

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

        return super(PublicUserCreateSerializer, self).to_internal_value(mutable_data)

    def create(self, validated_data):
        validated_data.setdefault("role", User.Role.CIVILIAN)
        validated_data.setdefault("status", User.Status.ACTIVE)
        password = validated_data.pop("password")
        validated_data.pop("agency", None)
        user = User(**validated_data)
        user.set_password(password)
        user.save()
        return user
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
          MINIO_ACCESS_KEY, MINIO_SECRET_KEY, MINIO_ENDPOINT_INTERNAL, MINIO_BUCKET_IAM
        - Generated key format: <user_uuid>/<original_filename>
        - Internal endpoint (http://minio:9000) used for Django -> MinIO communication

    Configuration:
        Requires environment variables (or uses defaults):
        - MINIO_ACCESS_KEY: service-scoped MinIO access key
        - MINIO_SECRET_KEY: service-scoped MinIO secret key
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


    def validate_avatar(self, value):
        filename = os.path.basename(getattr(value, "name", "")).strip()
        _, extension = os.path.splitext(filename.lower())
        if extension not in AVATAR_ALLOWED_EXTENSIONS:
            raise serializers.ValidationError("Avatar must be PNG, JPG, JPEG, GIF, WEBP, BMP, or TIFF.")
        if getattr(value, "size", 0) > AVATAR_MAX_SIZE_BYTES:
            raise serializers.ValidationError("Avatar must be 2 MB or smaller.")
        content_type = getattr(value, "content_type", "")
        if content_type == "image/svg+xml":
            raise serializers.ValidationError("SVG avatars are not allowed.")
        return strip_uploaded_image_metadata(
            validate_uploaded_image_content(value, "Avatar"),
            "Avatar",
        )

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
                aws_access_key_id=MINIO_ACCESS_KEY,
                aws_secret_access_key=MINIO_SECRET_KEY,
                region_name="us-east-1",  # Default region for MinIO
            )

            # Delete old avatar if it exists
            if instance.avatar_key:
                old_avatar_key = instance.avatar_key
                try:
                    s3_client.delete_object(
                        Bucket=MINIO_BUCKET_IAM, Key=old_avatar_key
                    )
                except Exception as e:
                    logger.warning(f"Orphaned S3 object not deleted. Key: {old_avatar_key}, Error type: {type(e).__name__}")

            # Generate a user-scoped key for the new avatar
            _, extension = os.path.splitext(os.path.basename(avatar.name).lower())
            key = f"{instance.id}/{uuid4().hex}{extension}"

            # Upload the new avatar to MinIO
            s3_client.upload_fileobj(avatar, MINIO_BUCKET_IAM, key)

            # Update the instance with the new key
            instance.avatar_key = key

        instance.save()
        return instance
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
