from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("api", "0015_agencyreport_reporting_payload"),
    ]

    operations = [
        migrations.AlterField(
            model_name="agencyreport",
            name="agency",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="reports",
                to="api.agency",
            ),
        ),
    ]
