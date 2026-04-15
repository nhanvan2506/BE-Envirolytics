from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("api", "0006_auditlog"),
    ]

    operations = [
        migrations.CreateModel(
            name="AuthAnalyticsSnapshot",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("snapshot_key", models.CharField(db_index=True, max_length=100)),
                (
                    "window_label",
                    models.CharField(db_index=True, default="default", max_length=32),
                ),
                (
                    "source",
                    models.CharField(default="audit_log_aggregation", max_length=100),
                ),
                ("payload_json", models.JSONField(blank=True, default=dict)),
                (
                    "coverage_started_at",
                    models.DateTimeField(blank=True, null=True),
                ),
                (
                    "coverage_ended_at",
                    models.DateTimeField(blank=True, null=True),
                ),
                ("generated_at", models.DateTimeField(auto_now=True, db_index=True)),
            ],
            options={
                "ordering": ["-generated_at"],
                "indexes": [
                    models.Index(
                        fields=["snapshot_key", "-generated_at"],
                        name="api_authana_snap_ct_idx",
                    ),
                    models.Index(
                        fields=["window_label", "-generated_at"],
                        name="api_authana_window_ct_idx",
                    ),
                ],
                "constraints": [
                    models.UniqueConstraint(
                        fields=("snapshot_key", "window_label"),
                        name="api_authanalyticssnapshot_unique_key_window",
                    ),
                ],
            },
        ),
    ]
