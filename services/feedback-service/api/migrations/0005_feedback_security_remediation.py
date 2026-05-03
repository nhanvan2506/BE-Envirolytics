# Generated manually for feedback-service security remediation.

import django.db.models.deletion
import uuid6
from django.db import migrations, models
from django.utils import timezone


def normalize_lifecycle_metadata(apps, schema_editor):
    Feedback = apps.get_model("api", "Feedback")
    Attachment = apps.get_model("api", "Attachment")

    Feedback.objects.filter(is_deleted=True, deleted_at__isnull=True).update(deleted_at=timezone.now())
    Feedback.objects.filter(is_deleted=False).update(deleted_at=None, deleted_by_id=None)

    Attachment.objects.filter(is_deleted=True, deleted_at__isnull=True).update(deleted_at=timezone.now())
    Attachment.objects.filter(is_deleted=False).update(deleted_at=None, deleted_by_id=None)


def trim_text_fields(apps, schema_editor):
    Feedback = apps.get_model("api", "Feedback")
    FeedbackComment = apps.get_model("api", "FeedbackComment")

    for feedback in Feedback.objects.only("id", "text", "moderation_reason").iterator():
        update_fields = []
        text = (feedback.text or "").strip()
        if not text:
            text = "[removed]"
        if len(text) > 2000:
            text = text[:2000]
        if feedback.text != text:
            feedback.text = text
            update_fields.append("text")

        if feedback.moderation_reason is not None:
            moderation_reason = feedback.moderation_reason.strip()[:500]
            if feedback.moderation_reason != moderation_reason:
                feedback.moderation_reason = moderation_reason
                update_fields.append("moderation_reason")

        if update_fields:
            Feedback.objects.filter(pk=feedback.pk).update(
                **{field_name: getattr(feedback, field_name) for field_name in update_fields}
            )

    for comment in FeedbackComment.objects.only("id", "text").iterator():
        text = (comment.text or "").strip()
        if not text:
            text = "[removed]"
        if len(text) > 500:
            text = text[:500]
        if comment.text != text:
            FeedbackComment.objects.filter(pk=comment.pk).update(text=text)


def add_length_constraints(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            "ALTER TABLE api_feedback ADD CONSTRAINT feedback_text_length_1_2000 CHECK (LENGTH(text) >= 1 AND LENGTH(text) <= 2000)"
        )
        cursor.execute(
            "ALTER TABLE api_feedback ADD CONSTRAINT feedback_moderation_reason_max_500 CHECK (moderation_reason IS NULL OR LENGTH(moderation_reason) <= 500)"
        )
        cursor.execute(
            "ALTER TABLE api_feedbackcomment ADD CONSTRAINT feedback_comment_text_length_1_500 CHECK (LENGTH(text) >= 1 AND LENGTH(text) <= 500)"
        )


def drop_length_constraints(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("ALTER TABLE api_feedback DROP CONSTRAINT IF EXISTS feedback_text_length_1_2000")
        cursor.execute("ALTER TABLE api_feedback DROP CONSTRAINT IF EXISTS feedback_moderation_reason_max_500")
        cursor.execute("ALTER TABLE api_feedbackcomment DROP CONSTRAINT IF EXISTS feedback_comment_text_length_1_500")


class Migration(migrations.Migration):

    dependencies = [
        ("api", "0004_feedback_hidden_soft_delete"),
    ]

    operations = [
        migrations.RunPython(normalize_lifecycle_metadata, migrations.RunPython.noop),
        migrations.RunPython(trim_text_fields, migrations.RunPython.noop),
        migrations.CreateModel(
            name="AuditEventOutbox",
            fields=[
                ("id", models.UUIDField(default=uuid6.uuid7, editable=False, primary_key=True, serialize=False)),
                ("service_name", models.CharField(default="feedback-service", editable=False, max_length=100)),
                ("payload_json", models.JSONField(default=dict)),
                (
                    "status",
                    models.CharField(
                        choices=[
                            ("pending", "Pending"),
                            ("published", "Published"),
                            ("failed", "Failed"),
                        ],
                        db_index=True,
                        default="pending",
                        max_length=20,
                    ),
                ),
                ("attempts", models.PositiveIntegerField(default=0)),
                ("last_error", models.CharField(blank=True, max_length=500, null=True)),
                ("created_at", models.DateTimeField(auto_now_add=True, db_index=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "audit_log",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="outbox_events",
                        to="api.auditlog",
                    ),
                ),
            ],
            options={
                "ordering": ["created_at"],
            },
        ),
        migrations.AddIndex(
            model_name="auditeventoutbox",
            index=models.Index(fields=["status", "created_at"], name="api_auditev_status_created_idx"),
        ),
        migrations.AddIndex(
            model_name="auditeventoutbox",
            index=models.Index(fields=["audit_log", "status"], name="api_auditev_audit_status_idx"),
        ),
        migrations.RunPython(add_length_constraints, drop_length_constraints),
        migrations.AddConstraint(
            model_name="feedback",
            constraint=models.CheckConstraint(
                name="feedback_soft_delete_metadata_consistent",
                check=(
                    models.Q(is_deleted=True, deleted_at__isnull=False)
                    | models.Q(is_deleted=False, deleted_at__isnull=True, deleted_by_id__isnull=True)
                ),
            ),
        ),
        migrations.AddConstraint(
            model_name="attachment",
            constraint=models.CheckConstraint(
                name="attachment_soft_delete_metadata_consistent",
                check=(
                    models.Q(is_deleted=True, deleted_at__isnull=False)
                    | models.Q(is_deleted=False, deleted_at__isnull=True, deleted_by_id__isnull=True)
                ),
            ),
        ),
    ]
