from django.db import models
from django.db.models.functions import Length
from django.utils import timezone
from uuid6 import uuid7

models.CharField.register_lookup(Length)
models.TextField.register_lookup(Length)

# Create your models here.

class ImmutableQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise TypeError(f"{self.model.__name__} records are immutable and cannot be bulk updated.")

    def delete(self):
        raise TypeError(f"{self.model.__name__} records are immutable and cannot be bulk deleted.")


class ImmutableManager(models.Manager.from_queryset(ImmutableQuerySet)):
    pass


class ImmutableModelMixin(models.Model):
    immutable_error_message = "This record is immutable after creation."

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        if not self._state.adding and self.__class__.objects.filter(pk=self.pk).exists():
            raise TypeError(self.immutable_error_message)
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise TypeError(self.immutable_error_message)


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
    deletion_reason = models.CharField(max_length=500, blank=True, null=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)
    moderated_at = models.DateTimeField(blank=True, null=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["status", "is_deleted"]),
            models.Index(fields=["author_id", "is_deleted"]),
        ]
        constraints = [
            models.CheckConstraint(
                name="feedback_soft_delete_metadata_consistent",
                check=(
                    models.Q(
                        is_deleted=True,
                        deleted_at__isnull=False,
                        deleted_by_id__isnull=False,
                    )
                    | models.Q(
                        is_deleted=False,
                        deleted_at__isnull=True,
                        deleted_by_id__isnull=True,
                        deletion_reason__isnull=True,
                    )
                ),
            ),
            models.CheckConstraint(
                name="feedback_text_length_1_2000",
                check=models.Q(text__length__gte=1, text__length__lte=2000),
            ),
            models.CheckConstraint(
                name="feedback_moderation_reason_max_500",
                check=models.Q(moderation_reason__isnull=True) | models.Q(moderation_reason__length__lte=500),
            ),
        ]

    def soft_delete(self, user_id, deletion_reason=None):
        if user_id is None:
            raise ValueError("A deleting user id is required for feedback soft deletion.")
        self.is_deleted = True
        self.deleted_at = timezone.now()
        self.deleted_by_id = user_id
        self.deletion_reason = deletion_reason or None
        self.save(update_fields=["is_deleted", "deleted_at", "deleted_by_id", "deletion_reason", "updated_at"])
    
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
        constraints = [
            models.CheckConstraint(
                name="attachment_soft_delete_metadata_consistent",
                check=(
                    models.Q(is_deleted=True, deleted_at__isnull=False)
                    | models.Q(
                        is_deleted=False,
                        deleted_at__isnull=True,
                        deleted_by_id__isnull=True,
                    )
                ),
            ),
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
    is_deleted = models.BooleanField(default=False, db_index=True)
    deleted_at = models.DateTimeField(null=True, blank=True)
    deleted_by_id = models.UUIDField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["feedback", "user_id"],
                condition=models.Q(is_deleted=False),
                name="feedback_like_one_active_per_user",
            ),
            models.CheckConstraint(
                name="feedback_like_soft_delete_metadata_consistent",
                check=(
                    models.Q(
                        is_deleted=True,
                        deleted_at__isnull=False,
                        deleted_by_id__isnull=False,
                    )
                    | models.Q(
                        is_deleted=False,
                        deleted_at__isnull=True,
                        deleted_by_id__isnull=True,
                    )
                ),
            ),
        ]

    def soft_delete(self, user_id):
        if user_id is None:
            raise ValueError("A deleting user id is required for like soft deletion.")
        self.is_deleted = True
        self.deleted_at = timezone.now()
        self.deleted_by_id = user_id
        self.save(update_fields=["is_deleted", "deleted_at", "deleted_by_id"])

class FeedbackComment(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid7)
    feedback = models.ForeignKey(
        Feedback,
        on_delete=models.CASCADE,
        related_name="comments"
    )
    author_id = models.UUIDField(db_index=True)
    text = models.TextField()
    is_deleted = models.BooleanField(default=False, db_index=True)
    deleted_at = models.DateTimeField(null=True, blank=True)
    deleted_by_id = models.UUIDField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["created_at"]
        constraints = [
            models.CheckConstraint(
                name="feedback_comment_text_length_1_500",
                check=models.Q(text__length__gte=1, text__length__lte=500),
            ),
            models.CheckConstraint(
                name="feedback_comment_soft_delete_metadata_consistent",
                check=(
                    models.Q(
                        is_deleted=True,
                        deleted_at__isnull=False,
                        deleted_by_id__isnull=False,
                    )
                    | models.Q(
                        is_deleted=False,
                        deleted_at__isnull=True,
                        deleted_by_id__isnull=True,
                    )
                ),
            ),
        ]

    def soft_delete(self, user_id):
        if user_id is None:
            raise ValueError("A deleting user id is required for comment soft deletion.")
        self.is_deleted = True
        self.deleted_at = timezone.now()
        self.deleted_by_id = user_id
        self.save(update_fields=["is_deleted", "deleted_at", "deleted_by_id", "updated_at"])


class AuditLog(ImmutableModelMixin):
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

    objects = ImmutableManager()

    immutable_error_message = "AuditLog records are immutable after creation."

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


class AuditEventOutboxQuerySet(models.QuerySet):
    def delete(self):
        raise TypeError("AuditEventOutbox records are append-only; update status instead of deleting.")


class AuditEventOutbox(models.Model):
    """Durable publish intent for audit events that could not be delivered to Kafka."""

    STATUS_PENDING = "pending"
    STATUS_PUBLISHED = "published"
    STATUS_FAILED = "failed"
    STATUS_CHOICES = [
        (STATUS_PENDING, "Pending"),
        (STATUS_PUBLISHED, "Published"),
        (STATUS_FAILED, "Failed"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    audit_log = models.ForeignKey(
        AuditLog,
        on_delete=models.PROTECT,
        related_name="outbox_events",
    )
    service_name = models.CharField(max_length=100, default="feedback-service", editable=False)
    payload_json = models.JSONField(default=dict)
    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default=STATUS_PENDING,
        db_index=True,
    )
    attempts = models.PositiveIntegerField(default=0)
    last_error = models.CharField(max_length=500, blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = models.Manager.from_queryset(AuditEventOutboxQuerySet)()

    class Meta:
        ordering = ["created_at"]
        indexes = [
            models.Index(fields=["status", "created_at"]),
            models.Index(fields=["audit_log", "status"]),
        ]

    def delete(self, *args, **kwargs):
        raise TypeError("AuditEventOutbox records are append-only; update status instead of deleting.")

    def mark_published(self):
        self.status = self.STATUS_PUBLISHED
        self.last_error = None
        self.save(update_fields=["status", "last_error", "updated_at"])

    def mark_failed(self, error_message):
        self.status = self.STATUS_FAILED
        self.attempts += 1
        self.last_error = str(error_message)[:500]
        self.save(update_fields=["status", "attempts", "last_error", "updated_at"])
