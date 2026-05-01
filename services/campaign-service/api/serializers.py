import logging
import mimetypes
from pathlib import Path

from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from rest_framework import serializers

from .access import can_manage_attachment_owner
from .categories import normalize_category_codes, split_category_codes
from .models import Activity, Attachment, AuditLog, Campaign, MasterDataItem, Participant
from .utils import (
    calculate_file_hash,
    delete_file_from_s3,
    generate_file_key,
    get_user_display_name,
    upload_file_to_s3,
)

logger = logging.getLogger(__name__)

ALLOWED_UPLOAD_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".pdf", ".txt", ".csv"}


def validate_active_master_data_code(item_type, code, field_name):
    if not MasterDataItem.objects.filter(
        type=item_type,
        code=code,
        is_active=True,
    ).exists():
        raise serializers.ValidationError(
            {field_name: f"Invalid or inactive {item_type} code."}
        )


class MasterDataItemSerializer(serializers.ModelSerializer):
    class Meta:
        model = MasterDataItem
        fields = [
            "id",
            "type",
            "code",
            "name",
            "is_active",
            "sort_order",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["id", "created_at", "updated_at"]


class CampaignSerializer(serializers.ModelSerializer):
    categories = serializers.JSONField()
    category_codes = serializers.SerializerMethodField()
    activities_count = serializers.SerializerMethodField()
    attachments_count = serializers.SerializerMethodField()
    created_by = serializers.SerializerMethodField()  # Add as SerializerMethodField

    class Meta:
        model = Campaign
        fields = [
            "id",
            "creator_gov_id",
            "created_by",
            "title",
            "description",
            "start_at",
            "end_at",
            "region_id",
            "status",
            "categories",
            "category_codes",
            "activities_count",
            "attachments_count",
        ]
        read_only_fields = [
            "id",
            "creator_gov_id",
            "status",
            "category_codes",
            "activities_count",
            "attachments_count",
            "created_by",
        ]

    def get_activities_count(self, obj):
        return obj.activities.count()

    def get_attachments_count(self, obj):
        """Return count of non-deleted attachments for this campaign."""
        content_type = ContentType.objects.get_for_model(Campaign)
        return Attachment.objects.filter(
            owner_type=content_type,
            owner_id=obj.id,
            is_deleted=False,
        ).count()

    def get_created_by(self, obj):
        """Return creator info as a nested object"""
        return {"id": str(obj.creator_gov_id), "name": obj.creator_name}

    def get_category_codes(self, obj):
        return split_category_codes(obj.categories)

    def validate_categories(self, value):
        return normalize_category_codes(value, "campaign_category", "categories")

    def validate_region_id(self, value):
        region_code = str(value)
        if not MasterDataItem.objects.filter(type="region", code=region_code, is_active=True).exists():
            raise serializers.ValidationError("Invalid or inactive region.")
        return value

    def validate(self, attrs):
        start_at = attrs.get("start_at", getattr(self.instance, "start_at", None))
        end_at = attrs.get("end_at", getattr(self.instance, "end_at", None))
        if start_at and end_at and start_at >= end_at:
            raise serializers.ValidationError({"end_at": "Campaign end date must be after start date."})
        return attrs

    def create(self, validated_data):
        request = self.context.get("request")
        user = getattr(request, "user", None) if request else None
        creator_gov_id = getattr(user, "id", None)
        if not creator_gov_id:
            raise serializers.ValidationError({"creator_gov_id": "Authenticated government identity is required."})
        validated_data["creator_gov_id"] = creator_gov_id
        validated_data["creator_name"] = get_user_display_name(user)
        validated_data["status"] = Campaign.Status.DRAFT
        return Campaign.objects.create(**validated_data)


class CampaignListSerializer(CampaignSerializer):
    description = serializers.SerializerMethodField()

    def get_description(self, obj):
        desc = obj.description or ""
        if len(desc) > 200:
            return desc[:200] + "..."
        return desc


class ActivitySerializer(serializers.ModelSerializer):
    participants_count = serializers.SerializerMethodField()
    attachments_count = serializers.SerializerMethodField()
    creator_name = serializers.SerializerMethodField()
    current_participants = serializers.SerializerMethodField()

    class Meta:
        model = Activity
        fields = [
            "id",
            "campaign",
            "title",
            "description",
            "max_participants",
            "category",
            "status",
            "start_at",
            "end_at",
            # 'region_id',
            "creator_name",
            "participants_count",
            "attachments_count",
            "current_participants",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [
            "id",
            "campaign",
            "status",
            "created_at",
            "updated_at",
            "participants_count",
            "attachments_count",
            "creator_name",
            "current_participants",
        ]

    def get_participants_count(self, obj):
        # Use annotated count if available (from queryset), otherwise count
        return getattr(obj, "participants_count", obj.participants.count())

    def get_attachments_count(self, obj):
        """Return count of non-deleted attachments for this activity."""
        content_type = ContentType.objects.get_for_model(Activity)
        return Attachment.objects.filter(
            owner_type=content_type,
            owner_id=obj.id,
            is_deleted=False,
        ).count()

    def get_current_participants(self, obj):
        # Alias for participants_count to match FE expectations
        return getattr(obj, "participants_count", obj.participants.count())

    def get_creator_name(self, obj):
        """Return creator name from campaign creator (assuming activity inherits from campaign)"""
        if hasattr(obj, "campaign") and obj.campaign:
            return obj.campaign.creator_name
        return "Unknown"

    def validate_category(self, value):
        validate_active_master_data_code("activity_category", value, "category")
        return value

    def validate(self, attrs):
        start_at = attrs.get("start_at", getattr(self.instance, "start_at", None))
        end_at = attrs.get("end_at", getattr(self.instance, "end_at", None))
        if start_at and end_at and start_at >= end_at:
            raise serializers.ValidationError({"end_at": "Activity end date must be after start date."})

        campaign = None
        campaign_id = self.context.get("campaign_id")
        if self.instance is not None:
            campaign = self.instance.campaign
        elif campaign_id:
            campaign = Campaign.objects.filter(id=campaign_id).first()
        if campaign and start_at and end_at:
            if start_at < campaign.start_at or end_at > campaign.end_at:
                raise serializers.ValidationError(
                    {"start_at": "Activity dates must be within the campaign date range."}
                )
        return attrs

    def create(self, validated_data):
        campaign_id = self.context.get("campaign_id")
        validated_data["status"] = Activity.Status.PLANNED
        if campaign_id:
            validated_data["campaign_id"] = campaign_id
        return Activity.objects.create(**validated_data)


class ActivityListSerializer(ActivitySerializer):
    description = serializers.SerializerMethodField()

    def get_description(self, obj):
        desc = obj.description or ""
        if len(desc) > 200:
            return desc[:200] + "..."
        return desc


class ParticipantSerializer(serializers.ModelSerializer):
    class Meta:
        model = Participant
        fields = [
            "id",
            "user_id",
            "user_name",
            "user_email",
            "status",
            "description",
            "joined_at",
            "left_at",
        ]
        read_only_fields = [
            "id",
            "joined_at",
            "user_id",
            "user_name",
            "user_email",
            "status",
        ]
        extra_kwargs = {
            "description": {"required": False, "allow_blank": True, "default": ""},
        }


    def to_representation(self, instance):
        data = super().to_representation(instance)
        show_full_pii = self.context.get("show_full_pii", False)
        full_pii_user_id = self.context.get("full_pii_user_id")
        if show_full_pii or (full_pii_user_id and str(instance.user_id) == str(full_pii_user_id)):
            return data
        return {
            "id": data.get("id"),
            "user_name": data.get("user_name"),
            "joined_at": data.get("joined_at"),
        }


# ============================================================================
# Attachment Serializers
# ============================================================================
class AttachmentReadSerializer(serializers.ModelSerializer):
    """
    Read-only serializer for Attachment model.
    Returns attachment metadata with generated file URL.
    """

    owner_type_name = serializers.SerializerMethodField()

    class Meta:
        model = Attachment
        fields = [
            "id",
            "owner_type_name",
            "owner_id",
            "file_name",
            "file_size",
            "mime_type",
            "uploader_name_snapshot",
            "is_deleted",
            "deleted_at",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields

    def get_owner_type_name(self, obj):
        """Return the model name of the owner."""
        return obj.owner_type.model if obj.owner_type else None


MAGIC_BYTES_BY_EXTENSION = {
    ".pdf": [b"%PDF-"],
    ".png": [b"\x89PNG\r\n\x1a\n"],
    ".jpg": [b"\xff\xd8\xff"],
    ".jpeg": [b"\xff\xd8\xff"],
    ".gif": [b"GIF87a", b"GIF89a"],
}


def _read_file_prefix(file, size=16):
    position = file.tell() if hasattr(file, "tell") else None
    prefix = file.read(size)
    if position is not None and hasattr(file, "seek"):
        file.seek(position)
    return prefix


def _matches_magic_bytes(file, extension):
    signatures = MAGIC_BYTES_BY_EXTENSION.get(extension)
    if not signatures:
        return True
    prefix = _read_file_prefix(file)
    return any(prefix.startswith(signature) for signature in signatures)


class AttachmentUploadSerializer(serializers.Serializer):
    """
    Serializer for uploading attachments to MinIO S3.
    Handles file upload, metadata extraction, and database record creation.
    """

    file = serializers.FileField(write_only=True)
    owner_type = serializers.ChoiceField(
        choices=["campaign", "activity", "participant"],
        write_only=True,
    )
    owner_id = serializers.UUIDField(write_only=True)

    def validate_file(self, file):
        max_size = getattr(settings, "ATTACHMENT_MAX_UPLOAD_SIZE_BYTES", 5 * 1024 * 1024)
        if file.size > max_size:
            raise serializers.ValidationError(f"File size exceeds the {max_size} byte limit.")

        extension = Path(file.name or "").suffix.lower()
        allowed_extensions = set(getattr(settings, "ATTACHMENT_ALLOWED_EXTENSIONS", ALLOWED_UPLOAD_EXTENSIONS))
        if extension not in allowed_extensions:
            raise serializers.ValidationError("File extension is not allowed.")

        allowed_mime_types = set(getattr(settings, "ATTACHMENT_ALLOWED_MIME_TYPES", []))
        client_mime_type = (getattr(file, "content_type", "") or "").lower()
        guessed_mime_type = (mimetypes.guess_type(file.name or "")[0] or "").lower()
        if allowed_mime_types and client_mime_type not in allowed_mime_types:
            raise serializers.ValidationError("File MIME type is not allowed.")
        if guessed_mime_type and client_mime_type and guessed_mime_type != client_mime_type:
            raise serializers.ValidationError("File extension does not match the MIME type.")
        if not _matches_magic_bytes(file, extension):
            raise serializers.ValidationError("File content does not match the declared file type.")

        return file

    def validate(self, attrs):
        """Validate owner exists and resolve campaign hierarchy for storage."""
        owner_type_str = attrs.get("owner_type")
        owner_id = attrs.get("owner_id")

        model_map = {
            "campaign": Campaign,
            "activity": Activity,
            "participant": Participant,
        }

        model_class = model_map.get(owner_type_str)
        if not model_class:
            raise serializers.ValidationError({"owner_type": "Invalid owner type."})

        owner_instance = None
        campaign_id = None
        activity_id = None

        if owner_type_str == "campaign":
            owner_instance = Campaign.objects.filter(id=owner_id).first()
            if owner_instance:
                campaign_id = owner_instance.id
        elif owner_type_str == "activity":
            owner_instance = Activity.objects.select_related("campaign").filter(id=owner_id).first()
            if owner_instance and owner_instance.campaign:
                campaign_id = owner_instance.campaign.id
        elif owner_type_str == "participant":
            owner_instance = (
                Participant.objects.select_related("activity__campaign")
                .filter(id=owner_id)
                .first()
            )
            if owner_instance and owner_instance.activity:
                activity_id = owner_instance.activity.id
                if owner_instance.activity.campaign:
                    campaign_id = owner_instance.activity.campaign.id

        if not owner_instance:
            raise serializers.ValidationError(
                {"owner_id": f"{owner_type_str.capitalize()} not found."}
            )

        request = self.context.get("request")
        user = getattr(request, "user", None) if request else None
        if not can_manage_attachment_owner(user, owner_instance):
            raise serializers.ValidationError(
                {"owner_id": "You do not have permission to upload attachments for this owner."}
            )

        content_type = ContentType.objects.get_for_model(model_class)
        max_files = getattr(settings, "CAMPAIGN_ATTACHMENT_MAX_FILES_PER_OWNER", 10)
        if Attachment.objects.filter(owner_type=content_type, owner_id=owner_id, is_deleted=False).count() >= max_files:
            raise serializers.ValidationError({"owner_id": "Attachment limit reached for this owner."})

        attrs["model_class"] = model_class
        attrs["owner_instance"] = owner_instance
        attrs["campaign_id"] = campaign_id
        attrs["activity_id"] = activity_id
        return attrs

    def create(self, validated_data):
        """Upload file to MinIO and create Attachment record."""
        file = validated_data["file"]
        owner_type_str = validated_data["owner_type"]
        owner_id = validated_data["owner_id"]
        model_class = validated_data["model_class"]
        campaign_id = validated_data.get("campaign_id")
        activity_id = validated_data.get("activity_id")

        request = self.context.get("request")
        user = request.user if request else None

        # Get uploader info
        uploader_id = getattr(user, "id", None)
        uploader_name = get_user_display_name(user)

        # Calculate file hash
        file_hash = calculate_file_hash(file)

        # Generate campaign-rooted file key
        file_key = generate_file_key(
            owner_type_str,
            owner_id,
            file.name,
            campaign_id=campaign_id,
            activity_id=activity_id,
        )

        # Get ContentType for the owner model (do this before upload to fail fast)
        content_type = ContentType.objects.get_for_model(model_class)

        # Step 1: Upload to MinIO
        try:
            upload_file_to_s3(file, file_key, file.content_type, filename=file.name)
        except Exception as e:
            logger.error("Attachment upload failed")
            raise serializers.ValidationError({"file": "Upload failed. Please try again later."})

        # Step 2: Save to DB (with rollback on failure)
        try:
            with transaction.atomic():
                attachment = Attachment.objects.create(
                    owner_type=content_type,
                    owner_id=owner_id,
                    file_key=file_key,
                    file_name=file.name,
                    file_size=file.size,
                    mime_type=file.content_type or "application/octet-stream",
                    file_hash=file_hash,
                    uploader_id=uploader_id,
                    uploader_name_snapshot=uploader_name,
                )
        except Exception as e:
            # DB save failed - clean up the uploaded file from MinIO
            logger.error("Failed to save attachment to DB. Cleaning up S3 file: %s", e)
            try:
                delete_file_from_s3(file_key)
            except Exception as cleanup_error:
                logger.critical(
                    "ORPHANED FILE WARNING: Failed to clean up uploaded attachment object after DB error: %s",
                    cleanup_error,
                )
            raise e

        return attachment

    def to_representation(self, instance):
        """Return read serializer representation after create."""
        return AttachmentReadSerializer(instance, context=self.context).data


class AuditLogReadSerializer(serializers.ModelSerializer):
    """Read-only serializer for campaign service audit log records."""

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
