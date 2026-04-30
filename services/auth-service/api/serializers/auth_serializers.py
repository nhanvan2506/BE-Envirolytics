import json
import os
import re
from uuid import uuid4

import boto3
from django.conf import settings
from django.utils import timezone
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import serializers
from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer

from ..models import Agency, AgencyReport, AuditLog, User, VerifyToken
from .common_validators import *

class CustomTokenObtainPairSerializer(TokenObtainPairSerializer):
    """
    Extended JWT Token Obtain Pair Serializer.

    Enhances the default JWT token generation by keeping JWT claims minimal
    while returning profile metadata in the login response.

    Attributes:
        Inherits from TokenObtainPairSerializer

    Methods:
        get_token: Class method to customize JWT token claims
        validate: Override to add user data to the response
    """

    @classmethod
    def get_token(cls, user):
        """
        Generate JWT token with minimal identity claims.

        Args:
            user (User): The user instance for which to generate the token

        Returns:
            Token: JWT token with custom claims added
                - user_id: User identifier from SimpleJWT
                - role: User's role (Civilian, LocalGovernment, Admin)
        """
        token = super().get_token(user)
        token["role"] = user.role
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
            .only("id", "email", "status", "email_verified_at", "locked_until")
            .first()
        )
        if existing_user is not None and existing_user.locked_until and existing_user.locked_until > timezone.now():
            raise serializers.ValidationError(
                {"detail": "Account is temporarily locked. Please try again later."}
            )

        if (
            existing_user is not None
            and existing_user.status == User.Status.INACTIVE
            and existing_user.email_verified_at is None
        ):
            raise serializers.ValidationError(
                {"detail": "Unable to log in with the provided username and password."}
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

