from rest_framework import serializers
from .models import Feedback, Attachment, FeedbackLike, FeedbackComment
from .utils import generate_file_url

class AttachmentSerializer(serializers.ModelSerializer):
    """
    Read-only serializer for Attachment model.
    Returns attachment metadata with generated file URL.
    """    
    file_url = serializers.SerializerMethodField()
    class Meta:
        model = Attachment
        fields = [
            "id",
            "file_key",
            "file_name",
            "file_url",
            "file_size",
            "mime_type",
            "file_hash",
            "uploader_id",
            "uploader_name_snapshot",
            "created_at",
            "is_deleted",
            "deleted_at",
            "deleted_by_id",
            "updated_at"
            
        ]
        read_only_fields = fields
        
    def get_file_url(self, obj):
        return generate_file_url(obj.file_key, obj.is_deleted)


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
    
    class Meta:
        model = Feedback
        fields = [
            "id",
            "status",
            "moderation_reason",
            "moderation_by",
            "moderated_at",
        ]
        read_only_fields = ["id", "moderation_by", "moderated_at"]
    
    def update(self, instance, validated_data):
        from django.utils import timezone
        
        request = self.context.get("request")
        if request and request.user.is_authenticated:
            validated_data["moderation_by"] = getattr(request.user, "id", None)
        validated_data["moderated_at"] = timezone.now()
        return super().update(instance, validated_data)