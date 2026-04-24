from rest_framework import serializers
from .models import AuditLog, Feedback, Attachment, FeedbackLike, FeedbackComment
from .utils import generate_file_url

class AttachmentSerializer(serializers.ModelSerializer):
    """
    Read-only serializer for Attachment model.
    Returns attachment metadata with generated file URL.
    """

    file_url = serializers.SerializerMethodField()
    file = serializers.SerializerMethodField()
    owner_type = serializers.SerializerMethodField()
    owner_id = serializers.UUIDField(source="feedback_id", read_only=True)
    uploaded_by = serializers.UUIDField(source="uploader_id", read_only=True)
    uploaded_by_name = serializers.CharField(
        source="uploader_name_snapshot",
        read_only=True,
    )

    class Meta:
        model = Attachment
        fields = [
            "id",
            "owner_type",
            "owner_id",
            "file_key",
            "file_name",
            "file_url",
            "file",
            "file_size",
            "mime_type",
            "file_hash",
            "uploader_id",
            "uploader_name_snapshot",
            "uploaded_by",
            "uploaded_by_name",
            "created_at",
            "is_deleted",
            "deleted_at",
            "deleted_by_id",
            "updated_at",
        ]
        read_only_fields = fields

    def get_file_url(self, obj):
        return generate_file_url(obj.file_key, obj.is_deleted)

    def get_file(self, obj):
        return self.get_file_url(obj)

    def get_owner_type(self, obj):
        return "feedback"


class FeedbackCommentSerializer(serializers.ModelSerializer):
    """Serializer for comments on feedback posts."""
    
    class Meta:
        model = FeedbackComment
        fields = [
            "id",
            "feedback",
            "author_id",
            "text",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [
            "id",
            "author_id",
            "created_at",
            "updated_at",
        ]
    
    def create(self, validated_data):
        request = self.context.get("request")
        if request and request.user.is_authenticated:
            validated_data["author_id"] = getattr(request.user, "id", None)
        return super().create(validated_data)


class FeedbackLikeSerializer(serializers.ModelSerializer):
    """Serializer for likes on feedback posts."""
    
    class Meta:
        model = FeedbackLike
        fields = [
            "id",
            "feedback",
            "user_id",
            "created_at",
        ]
        read_only_fields = ["id", "user_id", "created_at"]
    
    def create(self, validated_data):
        request = self.context.get("request")
        if request and request.user.is_authenticated:
            validated_data["user_id"] = getattr(request.user, "id", None)
        return super().create(validated_data)


class FeedbackSerializer(serializers.ModelSerializer):
    """Main serializer for feedback posts."""
    
    # Nested read-only fields
    attachments = AttachmentSerializer(many=True, read_only=True)
    comments = FeedbackCommentSerializer(many=True, read_only=True)
    
    # Computed fields
    likes_count = serializers.SerializerMethodField()
    comments_count = serializers.SerializerMethodField()
    is_liked_by_user = serializers.SerializerMethodField()
    
    class Meta:
        model = Feedback
        fields = [
            "id",
            "author_id",
            "author_role",
            "subject_type",
            "campaign_id",
            "location_code",
            "text",
            "status",
            "moderation_reason",
            "moderation_by",
            "is_deleted",
            "deleted_at",
            "deleted_by_id",
            "created_at",
            "updated_at",
            "moderated_at",
            # Nested
            "attachments",
            "comments",
            # Computed
            "likes_count",
            "comments_count",
            "is_liked_by_user",
        ]
        read_only_fields = [
            "id",
            "author_id",
            "author_role",
            "status",
            "moderation_reason",
            "moderation_by",
            "is_deleted",
            "deleted_at",
            "deleted_by_id",
            "created_at",
            "updated_at",
            "moderated_at",
            "attachments",
            "comments",
            "likes_count",
            "comments_count",
            "is_liked_by_user",
        ]
    
    def get_likes_count(self, obj):
        return obj.likes.count()
    
    def get_comments_count(self, obj):
        return obj.comments.count()
    
    def get_is_liked_by_user(self, obj):
        request = self.context.get("request")
        if request and request.user.is_authenticated:
            user_id = getattr(request.user, "id", None)
            if user_id:
                return obj.likes.filter(user_id=user_id).exists()
        return False
    
    def create(self, validated_data):
        request = self.context.get("request")
        if request and request.user.is_authenticated:
            validated_data["author_id"] = getattr(request.user, "id", None)
            # Lấy role từ user model, nếu không có thì mặc định 'civilian' (viết thường theo DB)
            validated_data["author_role"] = getattr(request.user, "role", "civilian")
        return super().create(validated_data)


class FeedbackModerationSerializer(serializers.ModelSerializer):
    """Serializer for moderating feedback (admin/local gov only)."""

    ALLOWED_STATUS_TRANSITIONS = {
        "pending": {"approved", "rejected"},
        "approved": {"hidden"},
        "hidden": {"approved"},
    }

    class Meta:
        model = Feedback
        fields = [
            "id",
            "status",
            "moderation_reason",
            "moderation_by",
            "moderated_at",
            "is_deleted",
            "deleted_at",
            "deleted_by_id",
        ]
        read_only_fields = [
            "id",
            "moderation_by",
            "moderated_at",
            "is_deleted",
            "deleted_at",
            "deleted_by_id",
        ]

    def validate(self, attrs):
        instance = getattr(self, "instance", None)
        next_status = attrs.get("status")

        if instance is None:
            return attrs

        if instance.is_deleted:
            raise serializers.ValidationError(
                {"detail": "Soft-deleted feedback cannot be moderated."}
            )

        if not next_status:
            raise serializers.ValidationError({"status": "This field is required."})

        allowed_statuses = self.ALLOWED_STATUS_TRANSITIONS.get(instance.status, set())
        if next_status not in allowed_statuses:
            raise serializers.ValidationError(
                {
                    "status": (
                        f"Transition from '{instance.status}' to '{next_status}' is not allowed."
                    )
                }
            )

        if next_status in {"rejected", "hidden"}:
            moderation_reason = attrs.get("moderation_reason")
            existing_reason = instance.moderation_reason
            if not moderation_reason and not existing_reason:
                raise serializers.ValidationError(
                    {
                        "moderation_reason": (
                            "A moderation reason is required when rejecting or hiding feedback."
                        )
                    }
                )

        return attrs

    def update(self, instance, validated_data):
        from django.utils import timezone

        request = self.context.get("request")
        if request and request.user.is_authenticated:
            validated_data["moderation_by"] = getattr(request.user, "id", None)
        validated_data["moderated_at"] = timezone.now()
        return super().update(instance, validated_data)


class FeedbackSoftDeleteSerializer(serializers.ModelSerializer):
    """Serializer for soft-deleting feedback records."""

    deletion_reason = serializers.CharField(write_only=True, required=False, allow_blank=True)

    class Meta:
        model = Feedback
        fields = [
            "id",
            "deletion_reason",
            "is_deleted",
            "deleted_at",
            "deleted_by_id",
        ]
        read_only_fields = ["id", "is_deleted", "deleted_at", "deleted_by_id"]

    def validate(self, attrs):
        instance = getattr(self, "instance", None)
        if instance is not None and instance.is_deleted:
            raise serializers.ValidationError(
                {"detail": "Feedback has already been soft-deleted."}
            )
        return attrs


class AuditLogReadSerializer(serializers.ModelSerializer):
    """Read-only serializer for feedback service audit log records."""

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