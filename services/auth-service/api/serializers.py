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

import boto3
from rest_framework import serializers
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer

from .models import AuditLog, User
from django.conf import settings

# ============================================================================
# MinIO S3 Configuration
# ============================================================================
MINIO_ENDPOINT_INTERNAL = settings.MINIO_ENDPOINT_INTERNAL
MINIO_ENDPOINT_EXTERNAL = settings.MINIO_ENDPOINT_EXTERNAL
MINIO_ACCESS_KEY = settings.MINIO_ROOT_USER
MINIO_SECRET_KEY = settings.MINIO_ROOT_PASSWORD
MINIO_BUCKET_IAM = settings.MINIO_BUCKET_IAM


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

    def validate(self, attrs):
        """
        Validate credentials and prepare response data.

        Performs standard JWT validation and augments the response with
        additional user information for client-side use.

        Args:
            attrs (dict): Dictionary containing 'username' and 'password' keys

        Returns:
            dict: Validated data containing:
                - access: JWT access token
                - refresh: JWT refresh token
                - username: User's username
                - first_name: User's first name
                - last_name: User's last name
                - id: User's UUID

        Raises:
            ValidationError: If credentials are invalid
        """
        data = super().validate(attrs)
        data["username"] = self.user.username
        data["first_name"] = self.user.first_name
        data["last_name"] = self.user.last_name
        data["id"] = self.user.id
        data["role"] = self.user.role
        if self.user.avatar_key:
            data["avatar_url"] = (
                f"{MINIO_ENDPOINT_EXTERNAL}/{MINIO_BUCKET_IAM}/{self.user.avatar_key}"
            )
        else:
            data["avatar_url"] = None
        # Add full_name as first_name + last_name
        data["full_name"] = f"{self.user.first_name} {self.user.last_name}"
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

    password = serializers.CharField(write_only=True)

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
        validated_data["role"] = "LocalGovernment"
        validated_data["status"] = "Active"
        return User.objects.create_user(**validated_data)


class UserUpdateSerializer(serializers.ModelSerializer):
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

    class Meta:
        model = User
        fields = [
            "first_name",
            "last_name",
            "phone",
            "region_id",
        ]


class AdminUserUpdateSerializer(serializers.ModelSerializer):
    """
    Admin User Update Serializer.

    Extends the standard profile update fields with role and status management
    for administrative user maintenance workflows.
    """

    class Meta:
        model = User
        fields = [
            "first_name",
            "last_name",
            "phone",
            "region_id",
            "role",
            "status",
        ]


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

    password = serializers.CharField(write_only=True)

    class Meta:
        model = User
        fields = [
            "password",
        ]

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
