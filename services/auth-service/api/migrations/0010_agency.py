from django.conf import settings
from django.core.validators import RegexValidator
from django.db import migrations, models
import django.db.models.deletion
import uuid6


class Migration(migrations.Migration):

    dependencies = [
        ("api", "0009_user_deleted_at"),
    ]

    operations = [
        migrations.CreateModel(
            name="Agency",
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
                ("name", models.CharField(max_length=255, unique=True)),
                ("email", models.EmailField(max_length=254, unique=True)),
                (
                    "domain",
                    models.CharField(
                        max_length=255,
                        unique=True,
                        validators=[
                            RegexValidator(
                                "^(?!-)(?:[a-zA-Z0-9-]{1,63}\\.)+[a-zA-Z]{2,63}$",
                                "Domain must be a valid hostname, such as agency.gov.vn.",
                            )
                        ],
                    ),
                ),
                ("location", models.CharField(max_length=255)),
                ("contact_information", models.JSONField(blank=True, default=dict)),
                (
                    "report_recipient_email",
                    models.EmailField(blank=True, default="", max_length=254),
                ),
                ("accepts_situational_reports", models.BooleanField(default=True)),
                ("is_verified", models.BooleanField(db_index=True, default=False)),
                (
                    "status",
                    models.CharField(
                        choices=[("Active", "Active"), ("Inactive", "Inactive")],
                        db_index=True,
                        default="Active",
                        max_length=50,
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
            options={
                "ordering": ["name"],
                "indexes": [
                    models.Index(
                        fields=["status", "is_verified", "name"],
                        name="api_agency_status_b51cbc_idx",
                    ),
                    models.Index(fields=["domain"], name="api_agency_domain_4da60b_idx"),
                ],
            },
        ),
        migrations.CreateModel(
            name="AgencyReport",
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
                ("title", models.CharField(max_length=255)),
                ("summary", models.TextField()),
                ("location", models.CharField(max_length=255)),
                ("contact_email", models.EmailField(blank=True, default="", max_length=254)),
                ("contact_information", models.JSONField(blank=True, default=dict)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "agency",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="reports",
                        to="api.agency",
                    ),
                ),
                (
                    "reporter",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="agency_reports",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "ordering": ["-created_at"],
                "indexes": [
                    models.Index(
                        fields=["agency", "-created_at"],
                        name="api_agencyr_agency_1aca55_idx",
                    ),
                    models.Index(
                        fields=["reporter", "-created_at"],
                        name="api_agencyr_reporte_60caf7_idx",
                    ),
                ],
            },
        ),
    ]
