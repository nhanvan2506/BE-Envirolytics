import logging
import os
from uuid import uuid4

from . import boto3
from rest_framework import serializers

from ..models import Agency
from .common_validators import *

logger = logging.getLogger(__name__)


class AgencyCreateSerializer(serializers.ModelSerializer):
    """Serializer for creating agency contact directory entries."""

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
            "is_verified",
            "status",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["id", "is_verified", "created_at", "updated_at"]

    def to_internal_value(self, data):
        normalized_data = data.copy() if hasattr(data, "copy") else dict(data)

        for field_name in ["name", "location", "email", "domain"]:
            value = normalized_data.get(field_name)
            if isinstance(value, str):
                normalized_data[field_name] = value.strip()

        if isinstance(normalized_data.get("email"), str):
            normalized_data["email"] = normalized_data["email"].lower()
        if isinstance(normalized_data.get("domain"), str):
            normalized_domain = normalized_data["domain"].lower()
            normalized_data["domain"] = normalized_domain or None

        return super().to_internal_value(normalized_data)

    def validate_name(self, value):
        if not value:
            raise serializers.ValidationError("Agency name is required.")

        queryset = Agency.objects.filter(name__iexact=value)
        if self.instance is not None:
            queryset = queryset.exclude(pk=self.instance.pk)
        if queryset.exists():
            raise serializers.ValidationError("Agency with this name already exists.")
        return value

    def validate_location(self, value):
        if not value:
            raise serializers.ValidationError("Location is required.")
        return value

    def validate_contact_information(self, value):
        return validate_bounded_json_payload(
            value,
            "contact_information",
            allowed_keys=AGENCY_CONTACT_ALLOWED_KEYS,
        )


class AgencyUpdateSerializer(AgencyCreateSerializer):
    """Serializer for updating agency contact directory entries."""


class AgencyReadSerializer(serializers.ModelSerializer):
    """Read-only serializer for agency contact directory responses."""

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
            "is_verified",
            "status",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields

    def get_logo_url(self, obj):
        if not obj.logo_key:
            return None

        request = self.context.get("request")
        logo_path = f"/api/auth/agencies/{obj.id}/logo/"
        if request is not None:
            return request.build_absolute_uri(logo_path)
        return logo_path


class AgencyUpdateLogoSerializer(serializers.ModelSerializer):
    """Upload or replace agency logo using MinIO storage."""

    logo = serializers.ImageField(write_only=True)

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
                "Logo must be PNG, JPG, JPEG, GIF, WEBP, BMP, or TIFF."
            )

        if getattr(value, "size", 0) > AGENCY_LOGO_MAX_SIZE_BYTES:
            raise serializers.ValidationError("Logo must be 2 MB or smaller.")

        content_type = getattr(value, "content_type", "")
        if content_type == "image/svg+xml":
            raise serializers.ValidationError("SVG logos are not allowed.")

        if content_type and not content_type.startswith("image/"):
            raise serializers.ValidationError("Logo must be an image file.")

        return strip_uploaded_image_metadata(
            validate_uploaded_image_content(value, "Logo"),
            "Logo",
        )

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
                old_logo_key = instance.logo_key
                try:
                    s3_client.delete_object(
                        Bucket=MINIO_BUCKET_IAM,
                        Key=old_logo_key,
                    )
                except Exception as e:
                    logger.warning(
                        "Orphaned S3 object not deleted. Key: %s, Error type: %s",
                        old_logo_key,
                        type(e).__name__,
                    )

            _, extension = os.path.splitext(os.path.basename(logo.name).lower())
            key = f"agencies/{instance.id}/{uuid4().hex}{extension}"
            upload_kwargs = {}
            if getattr(logo, "content_type", ""):
                upload_kwargs["ExtraArgs"] = {"ContentType": logo.content_type}

            s3_client.upload_fileobj(logo, MINIO_BUCKET_IAM, key, **upload_kwargs)
            instance.logo_key = key

        instance.save()
        return instance
