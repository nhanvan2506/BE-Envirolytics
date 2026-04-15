from random import choice
from django.db import models
from uuid6 import uuid7
from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.utils import timezone
# Create your models here.

class Feedback(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid7)
    author_id = models.UUIDField(default=uuid7, editable=False)
    author_role = models.CharField(max_length=20, choices=[
        ("civilian", "Civilian"),
        ("admin", "Admin"),
        ("local_government", "Local Government"),
    ])
    subject_type = models.CharField(
        max_length=20,
        choices=[
            # ("campaign", "Campaign"),
            # ("activity", "Activity"),
            # ("system", "System"),
            # ("other", "Other")
            ("hazard", "Hazard"),
            ("system", "UI/System"),
            ("forecast", "Forecast")
        ]
    )
    campaign_id = models.UUIDField(null=True, blank=True, editable=False)
    text = models.TextField()
    status = models.CharField(
        max_length=20,
        choices=[
            ("pending", "Pending"),
            ("approved", "Approved"),
            ("rejected", "Rejected"),
            ("canceled", "Canceled"),
            ("hidden", "Hidden"),
        ],
        default="pending"
    )
    location_code = models.IntegerField()
    moderation_reason = models.TextField(blank=True, null=True)
    moderation_by = models.UUIDField(blank=True, null=True)
    is_deleted = models.BooleanField(default=False, db_index=True)
    deleted_at = models.DateTimeField(null=True, blank=True)
    deleted_by_id = models.UUIDField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)
    moderated_at = models.DateTimeField(blank=True, null=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["status", "is_deleted"]),
            models.Index(fields=["author_id", "is_deleted"]),
        ]

    def soft_delete(self, user_id):
        self.is_deleted = True
        self.deleted_at = timezone.now()
        self.deleted_by_id = user_id
        self.save(update_fields=["is_deleted", "deleted_at", "deleted_by_id", "updated_at"])
    
class Attachment(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid7)
    feedback = models.ForeignKey(
        Feedback,
        on_delete=models.CASCADE,
        related_name="attachments",
    )
    file_key = models.CharField(max_length=1024,  help_text="File Minio S3 key for the attachment")
    
    # Metadata 
    file_name = models.CharField(max_length=255) 
    file_size = models.PositiveBigIntegerField() 
    mime_type = models.CharField(max_length=100)
    file_hash = models.CharField(max_length=64, db_index=True, null=True, blank=True) # MD5/SHA256   
    uploader_id = models.UUIDField(db_index=True)
    uploader_name_snapshot = models.CharField(max_length=255, help_text="Tên user tại thời điểm upload")
    # Soft Delete & Audit
    is_deleted = models.BooleanField(default=False, db_index=True)
    deleted_at = models.DateTimeField(null=True, blank=True)
    deleted_by_id = models.UUIDField(null=True, blank=True)
    # Timestampss
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    
    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["feedback", "is_deleted"]),
        ]
    
    def __str__(self):
            return f"{self.file_name} (By: {self.uploader_name_snapshot})"
    
    def soft_delete(self, user_id):
        self.is_deleted = True
        self.deleted_at = timezone.now()
        self.deleted_by_id = user_id
        self.save()
        
class FeedbackLike(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid7)
    feedback = models.ForeignKey(
        Feedback,
        on_delete=models.CASCADE,
        related_name="likes"
    )
    user_id = models.UUIDField(db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ["feedback", "user_id"]  # One like per user per feedback

class FeedbackComment(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid7)
    feedback = models.ForeignKey(
        Feedback,
        on_delete=models.CASCADE,
        related_name="comments"
    )
    author_id = models.UUIDField(db_index=True)
    text = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["created_at"]


class AuditLog(models.Model):
    """Immutable audit log entry for sensitive feedback service events."""

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    service_name = models.CharField(
        max_length=100,
        default="feedback-service",
        editable=False,
    )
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
