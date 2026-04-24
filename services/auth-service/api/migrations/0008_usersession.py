import uuid6
from django.db import migrations, models
from django.utils import timezone


class Migration(migrations.Migration):

    dependencies = [
        ("api", "0007_authanalyticssnapshot"),
    ]

    operations = [
        migrations.CreateModel(
            name="UserSession",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        default=uuid6.uuid7,
                        editable=False,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                (
                    "session_key",
                    models.UUIDField(
                        db_index=True,
                        default=uuid6.uuid7,
                        unique=True,
                    ),
                ),
                (
                    "refresh_jti",
                    models.CharField(
                        db_index=True,
                        max_length=255,
                        unique=True,
                    ),
                ),
                (
                    "user_agent",
                    models.TextField(blank=True, default=""),
                ),
                (
                    "ip_address",
                    models.GenericIPAddressField(blank=True, null=True),
                ),
                (
                    "is_revoked",
                    models.BooleanField(db_index=True, default=False),
                ),
                (
                    "revoked_at",
                    models.DateTimeField(blank=True, null=True),
                ),
                (
                    "last_seen_at",
                    models.DateTimeField(default=timezone.now),
                ),
                (
                    "created_at",
                    models.DateTimeField(auto_now_add=True),
                ),
                (
                    "updated_at",
                    models.DateTimeField(auto_now=True),
                ),
                (
                    "user",
                    models.ForeignKey(
                        on_delete=models.deletion.CASCADE,
                        related_name="sessions",
                        to="api.user",
                    ),
                ),
            ],
            options={
                "ordering": ["-created_at"],
                "indexes": [
                    models.Index(
                        fields=["user", "-created_at"],
                        name="api_userses_user_ct_idx",
                    ),
                    models.Index(
                        fields=["user", "is_revoked"],
                        name="api_userses_user_rev_idx",
                    ),
                ],
            },
        ),
    ]
