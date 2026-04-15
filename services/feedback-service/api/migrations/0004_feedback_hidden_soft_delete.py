from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("api", "0003_auditlog"),
    ]

    operations = [
        migrations.AddField(
            model_name="feedback",
            name="deleted_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="feedback",
            name="deleted_by_id",
            field=models.UUIDField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="feedback",
            name="is_deleted",
            field=models.BooleanField(db_index=True, default=False),
        ),
        migrations.AlterField(
            model_name="feedback",
            name="status",
            field=models.CharField(
                choices=[
                    ("pending", "Pending"),
                    ("approved", "Approved"),
                    ("rejected", "Rejected"),
                    ("canceled", "Canceled"),
                    ("hidden", "Hidden"),
                ],
                default="pending",
                max_length=20,
            ),
        ),
        migrations.AlterModelOptions(
            name="feedback",
            options={"ordering": ["-created_at"]},
        ),
        migrations.AddIndex(
            model_name="feedback",
            index=models.Index(
                fields=["status", "is_deleted"],
                name="api_feedbac_status_deleted_idx",
            ),
        ),
        migrations.AddIndex(
            model_name="feedback",
            index=models.Index(
                fields=["author_id", "is_deleted"],
                name="api_feedbac_author_deleted_idx",
            ),
        ),
    ]
