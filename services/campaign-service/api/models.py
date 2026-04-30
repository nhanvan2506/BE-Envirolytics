from django.core.validators import (
    MaxLengthValidator,
    MinLengthValidator,
    MinValueValidator,
    RegexValidator,
)
from django.db import models
from uuid6 import uuid7
from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.utils import timezone

class MasterDataItem(models.Model):
    TYPE_CHOICES = [
        ("region", "Administrative Region"),
        ("campaign_category", "Campaign Category"),
        ("activity_category", "Activity Category"),
        ("severity_level", "Severity Level"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    type = models.CharField(max_length=50, choices=TYPE_CHOICES, db_index=True)
    code = models.CharField(max_length=100)
    name = models.CharField(max_length=255)
    is_active = models.BooleanField(default=True, db_index=True)
    sort_order = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["type", "sort_order", "name"]
        constraints = [
            models.UniqueConstraint(fields=["type", "code"], name="unique_master_data_type_code"),
        ]
        indexes = [
            models.Index(fields=["type", "is_active", "sort_order"]),
        ]

    def __str__(self):
        return f"{self.type}:{self.code}"


class Campaign(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    creator_gov_id = models.UUIDField(default=uuid7, editable=False)
    creator_name = models.CharField(max_length=255, default="Unknown User")
    title = models.CharField(max_length=100)
    description = models.TextField()
    start_at = models.DateField()
    end_at = models.DateField()
    region_id = models.IntegerField()
    status = models.CharField(
        max_length=20,
        choices=[
            ("draft", "Draft"),
            ("published", "Published"),
            ("in_progress", "In Progress"),
            ("completed", "Completed"),
            ("cancelled", "Cancelled"),
            ("archived", "Archived"),
        ],
    )
    categories = models.CharField(max_length=50)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            # Single column indexes for individual filters
            models.Index(fields=["creator_gov_id"]),
            models.Index(fields=["region_id"]),
            models.Index(fields=["status"]),
            models.Index(fields=["categories"]),
            models.Index(fields=["start_at"]),
            models.Index(fields=["end_at"]),
            models.Index(fields=["-created_at"]),
            # Composite indexes for common multi-filter combinations
            models.Index(fields=["region_id", "-created_at"]),
            models.Index(fields=["categories", "-created_at"]),
            models.Index(fields=["creator_gov_id", "-created_at"]),
            models.Index(fields=["region_id", "categories", "-created_at"]),
            models.Index(fields=["region_id", "start_at", "end_at", "-created_at"]),
            models.Index(fields=["categories", "start_at", "end_at", "-created_at"]),
            models.Index(
                fields=["region_id", "categories", "start_at", "end_at", "-created_at"]
            ),
            models.Index(fields=["creator_gov_id", "region_id", "-created_at"]),
            models.Index(fields=["creator_gov_id", "categories", "-created_at"]),
            models.Index(
                fields=["creator_gov_id", "region_id", "categories", "-created_at"]
            ),
        ]

    def __str__(self):
        return self.title


class Activity(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    campaign = models.ForeignKey(
        Campaign, on_delete=models.CASCADE, related_name="activities"
    )
    title = models.CharField(max_length=100)
    description = models.TextField()
    max_participants = models.PositiveIntegerField()
    category = models.CharField(max_length=50)
    status = models.CharField(
        max_length=20,
        choices=[
            ("planned", "Planned"),
            ("open", "Open"),
            ("in_progress", "In Progress"),
            ("completed", "Completed"),
            ("cancelled", "Cancelled"),
        ],
    )
    start_at = models.DateField()
    end_at = models.DateField()
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["campaign", "-created_at"]),
        ]

    def __str__(self):
        return self.title


class Participant(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    activity = models.ForeignKey(
        Activity, on_delete=models.CASCADE, related_name="participants"
    )
    user_id = models.UUIDField(db_index=True)
    user_name = models.CharField(max_length=255, null=True, blank=True)
    user_email = models.EmailField(max_length=255, null=True, blank=True)
    status = models.CharField(
        max_length=20,
        choices=[
            ("pending", "Pending"),
            ("approved", "Approved"),
            ("rejected", "Rejected"),
            ("cancelled", "Cancelled"),
        ],
    )
    description = models.TextField()
    joined_at = models.DateTimeField(auto_now_add=True)
    left_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["user_id"]),
            models.Index(fields=["activity", "user_id"]),
            models.Index(fields=["user_id", "status"]),
        ]
        # Prevent duplicate participation
        unique_together = [("activity", "user_id")]

    def __str__(self):
        return self.description
        
class Attachment(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    
    owner_type = models.ForeignKey(ContentType, on_delete=models.CASCADE)
    owner_id = models.UUIDField()
    owner = GenericForeignKey('owner_type', 'owner_id')
    
    file_key = models.CharField(max_length=1024, help_text="File Minio S3 key for the attachment")
    
    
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
            models.Index(fields=["owner_type", "owner_id", "is_deleted"]),
            models.Index(fields=["owner_id", "-created_at"]),
            models.Index(fields=["uploader_id", "-created_at"]),
            models.Index(fields=["is_deleted", "deleted_at"]),
        ]
    def __str__(self):
            return f"{self.file_name} (By: {self.uploader_name_snapshot})"
    
    def soft_delete(self, user_id):
        self.is_deleted = True
        self.deleted_at = timezone.now()
        self.deleted_by_id = user_id
        self.save()


class AuditLog(models.Model):
    """Immutable audit log entry for sensitive campaign service events."""

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    service_name = models.CharField(
        max_length=100,
        default="campaign-service",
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