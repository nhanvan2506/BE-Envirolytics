from django.db import migrations, models
import django.core.validators


class Migration(migrations.Migration):

    dependencies = [
        ("api", "0021_drop_agency_membership_table"),
    ]

    operations = [
        migrations.AlterField(
            model_name="agency",
            name="domain",
            field=models.CharField(
                blank=True,
                max_length=255,
                null=True,
                unique=True,
                validators=[
                    django.core.validators.RegexValidator(
                        "^(?!-)(?:[a-zA-Z0-9-]{1,63}\\.)+[a-zA-Z]{2,63}$",
                        "Domain must be a valid hostname, such as agency.gov.vn.",
                    )
                ],
            ),
        ),
    ]
