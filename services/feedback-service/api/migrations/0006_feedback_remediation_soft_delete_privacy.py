# Generated manually for feedback-service security remediation.

import uuid

from django.db import migrations, models
from django.utils import timezone


SYSTEM_DELETED_BY_ID = uuid.UUID("00000000-0000-0000-0000-000000000000")


def backfill_soft_delete_metadata(apps, schema_editor):
    Feedback = apps.get_model("api", "Feedback")

    Feedback.objects.filter(is_deleted=False).update(deletion_reason=None)
    Feedback.objects.filter(is_deleted=True, deleted_at__isnull=True).update(deleted_at=timezone.now())
    Feedback.objects.filter(is_deleted=True, deleted_by_id__isnull=True).update(deleted_by_id=SYSTEM_DELETED_BY_ID)


def normalize_author_roles(apps, schema_editor):
    Feedback = apps.get_model("api", "Feedback")

    role_map = {
        "admin": "admin",
        "civilian": "civilian",
        "citizen": "civilian",
        "localgovernment": "local_government",
        "local_government": "local_government",
    }

    for feedback in Feedback.objects.only("id", "author_role").iterator():
        raw_role = (feedback.author_role or "").strip().casefold()
        compact_role = raw_role.replace("_", "")
        normalized_role = role_map.get(raw_role) or role_map.get(compact_role) or "civilian"
        if feedback.author_role != normalized_role:
            Feedback.objects.filter(pk=feedback.pk).update(author_role=normalized_role)


def backfill_comment_like_soft_delete_fields(apps, schema_editor):
    FeedbackComment = apps.get_model("api", "FeedbackComment")
    FeedbackLike = apps.get_model("api", "FeedbackLike")

    FeedbackComment.objects.filter(is_deleted=False).update(deleted_at=None, deleted_by_id=None)
    FeedbackLike.objects.filter(is_deleted=False).update(deleted_at=None, deleted_by_id=None)


def drop_legacy_constraints(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("ALTER TABLE api_feedback DROP CONSTRAINT IF EXISTS feedback_soft_delete_metadata_consistent")
        cursor.execute("ALTER TABLE api_feedback DROP CONSTRAINT IF EXISTS feedback_text_length_1_2000")
        cursor.execute("ALTER TABLE api_feedback DROP CONSTRAINT IF EXISTS feedback_moderation_reason_max_500")
        cursor.execute("ALTER TABLE api_feedbackcomment DROP CONSTRAINT IF EXISTS feedback_comment_text_length_1_500")


class Migration(migrations.Migration):

    dependencies = [
        ("api", "0005_feedback_security_remediation"),
    ]

    operations = [
        migrations.AddField(
            model_name="feedback",
            name="deletion_reason",
            field=models.CharField(blank=True, max_length=500, null=True),
        ),
        migrations.AddField(
            model_name="feedbackcomment",
            name="is_deleted",
            field=models.BooleanField(db_index=True, default=False),
        ),
        migrations.AddField(
            model_name="feedbackcomment",
            name="deleted_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="feedbackcomment",
            name="deleted_by_id",
            field=models.UUIDField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="feedbacklike",
            name="is_deleted",
            field=models.BooleanField(db_index=True, default=False),
        ),
        migrations.AddField(
            model_name="feedbacklike",
            name="deleted_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="feedbacklike",
            name="deleted_by_id",
            field=models.UUIDField(blank=True, null=True),
        ),
        migrations.RunPython(backfill_soft_delete_metadata, migrations.RunPython.noop),
        migrations.RunPython(normalize_author_roles, migrations.RunPython.noop),
        migrations.RunPython(backfill_comment_like_soft_delete_fields, migrations.RunPython.noop),
        migrations.AlterUniqueTogether(
            name="feedbacklike",
            unique_together=set(),
        ),
        migrations.RunPython(
            drop_legacy_constraints,
            reverse_code=migrations.RunPython.noop,
            elidable=True,
        ),
        migrations.AddConstraint(
            model_name="feedback",
            constraint=models.CheckConstraint(
                name="feedback_soft_delete_metadata_consistent",
                check=(
                    models.Q(is_deleted=True, deleted_at__isnull=False, deleted_by_id__isnull=False)
                    | models.Q(
                        is_deleted=False,
                        deleted_at__isnull=True,
                        deleted_by_id__isnull=True,
                        deletion_reason__isnull=True,
                    )
                ),
            ),
        ),
        migrations.AddConstraint(
            model_name="feedback",
            constraint=models.CheckConstraint(
                name="feedback_text_length_1_2000",
                check=models.Q(text__length__gte=1, text__length__lte=2000),
            ),
        ),
        migrations.AddConstraint(
            model_name="feedback",
            constraint=models.CheckConstraint(
                name="feedback_moderation_reason_max_500",
                check=models.Q(moderation_reason__isnull=True) | models.Q(moderation_reason__length__lte=500),
            ),
        ),
        migrations.AddConstraint(
            model_name="feedbackcomment",
            constraint=models.CheckConstraint(
                name="feedback_comment_text_length_1_500",
                check=models.Q(text__length__gte=1, text__length__lte=500),
            ),
        ),
        migrations.AddConstraint(
            model_name="feedbackcomment",
            constraint=models.CheckConstraint(
                name="feedback_comment_soft_delete_metadata_consistent",
                check=(
                    models.Q(is_deleted=True, deleted_at__isnull=False, deleted_by_id__isnull=False)
                    | models.Q(is_deleted=False, deleted_at__isnull=True, deleted_by_id__isnull=True)
                ),
            ),
        ),
        migrations.AddConstraint(
            model_name="feedbacklike",
            constraint=models.UniqueConstraint(
                fields=["feedback", "user_id"],
                condition=models.Q(is_deleted=False),
                name="feedback_like_one_active_per_user",
            ),
        ),
        migrations.AddConstraint(
            model_name="feedbacklike",
            constraint=models.CheckConstraint(
                name="feedback_like_soft_delete_metadata_consistent",
                check=(
                    models.Q(is_deleted=True, deleted_at__isnull=False, deleted_by_id__isnull=False)
                    | models.Q(is_deleted=False, deleted_at__isnull=True, deleted_by_id__isnull=True)
                ),
            ),
        ),
    ]
