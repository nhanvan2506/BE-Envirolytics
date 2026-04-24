from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("api", "0014_merge_0012_agency_logo_key_0013_verifytoken"),
    ]

    operations = [
        migrations.AddField(
            model_name="agencyreport",
            name="action_plan",
            field=models.TextField(blank=True, default=""),
        ),
        migrations.AddField(
            model_name="agencyreport",
            name="agencies",
            field=models.ManyToManyField(blank=True, related_name="linked_reports", to="api.agency"),
        ),
        migrations.AddField(
            model_name="agencyreport",
            name="format",
            field=models.CharField(
                choices=[("PDF", "PDF"), ("Excel", "Excel")],
                default="PDF",
                max_length=20,
            ),
        ),
        migrations.AddField(
            model_name="agencyreport",
            name="forecast_data",
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.AddField(
            model_name="agencyreport",
            name="scenario",
            field=models.TextField(blank=True, default=""),
        ),
    ]
