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

from django.conf import settings

from ..models import Agency, AgencyMembership, AgencyReport, AuditLog, User, VerifyToken
from .common_validators import *

logger = logging.getLogger(__name__)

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


class AgencyPublicReadSerializer(serializers.ModelSerializer):
    """Read-only serializer for public agency directory responses."""

    logo_url = serializers.SerializerMethodField()

    class Meta:
        model = Agency
        fields = [
            "id",
            "name",
            "domain",
            "location",
            "logo_url",
            "accepts_situational_reports",
            "is_verified",
            "status",
        ]
        read_only_fields = fields

    def get_logo_url(self, obj):
        if obj.logo_key:
            return f"{MINIO_ENDPOINT_EXTERNAL}/{MINIO_BUCKET_IAM}/{obj.logo_key}"
        return None


class AgencyReadSerializer(serializers.ModelSerializer):
    """Read-only serializer for internal agency directory responses."""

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
                    logger.warning(f"Orphaned S3 object not deleted. Key: {old_logo_key}, Error type: {type(e).__name__}")

            _, extension = os.path.splitext(os.path.basename(logo.name).lower())
            key = f"agencies/{instance.id}/{uuid4().hex}{extension}"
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

    def _validate_user_agency_scope(self, attrs):
        request = self.context.get("request")
        user = getattr(request, "user", None)
        if getattr(user, "role", None) == User.Role.ADMIN:
            return

        selected_agencies = list(attrs.get("agencies") or [])
        primary_agency = attrs.get("agency")
        if primary_agency is not None:
            selected_agencies = [primary_agency, *selected_agencies]

        selected_agencies = self._deduplicate_agencies(selected_agencies)
        if not selected_agencies:
            raise serializers.ValidationError(
                "At least one agency is required for non-admin reports."
            )

        verified_membership_agency_ids = set(
            AgencyMembership.objects.filter(
                user=user,
                agency__in=selected_agencies,
                agency__status=Agency.Status.ACTIVE,
                agency__is_verified=True,
                is_verified=True,
            ).values_list("agency_id", flat=True)
        )
        unauthorized_agencies = [
            agency
            for agency in selected_agencies
            if agency.id not in verified_membership_agency_ids
        ]
        if not unauthorized_agencies:
            return

        raise serializers.ValidationError(
            "You do not have permission to report for this agency."
        )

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

    def validate_contact_information(self, value):
        return validate_bounded_json_payload(value, "contact_information", allowed_keys=AGENCY_CONTACT_ALLOWED_KEYS)

    def validate_forecast_data(self, value):
        return validate_bounded_json_payload(value, "forecast_data")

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
        self._validate_user_agency_scope(attrs)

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
