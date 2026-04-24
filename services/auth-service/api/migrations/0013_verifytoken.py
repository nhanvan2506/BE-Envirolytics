import uuid6
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("api", "0012_align_user_phone_validator"),
    ]

    operations = [
        migrations.CreateModel(
            name="VerifyToken",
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
                ("token_hash", models.CharField(db_index=True, max_length=64)),
                (
                    "type",
                    models.CharField(
                        choices=[
                            ("EMAIL_VERIFY", "Email verification"),
                            ("PASSWORD_RESET", "Password reset"),
                        ],
                        db_index=True,
                        max_length=32,
                    ),
                ),
                ("expires_at", models.DateTimeField(db_index=True)),
                ("used", models.BooleanField(db_index=True, default=False)),
                ("consumed_at", models.DateTimeField(blank=True, null=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "user",
                    models.ForeignKey(
                        on_delete=models.deletion.CASCADE,
                        related_name="verify_tokens",
                        to="api.user",
                    ),
                ),
            ],
            options={
                "ordering": ["-created_at"],
                "indexes": [
                    models.Index(
                        fields=["user", "type", "used", "expires_at"],
                        name="api_verify_user_type_exp_idx",
                    ),
                    models.Index(
                        fields=["token_hash", "type"],
                        name="api_verify_hash_type_idx",
                    ),
                ],
            },
        ),
    ]
