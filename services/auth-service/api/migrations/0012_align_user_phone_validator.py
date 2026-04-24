import django.core.validators
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("api", "0011_align_user_validation_constraints"),
    ]

    operations = [
        migrations.AlterField(
            model_name="user",
            name="phone",
            field=models.CharField(
                max_length=16,
                validators=[
                    django.core.validators.RegexValidator(
                        r"^(0\d{9,14}|\+84\d{8,13})$",
                        "Phone must use digits only, start with 0 or +84, and contain 10-15 digits.",
                    )
                ],
            ),
        ),
    ]
