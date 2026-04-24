# Generated manually for user-facing auth validation alignment.

import django.core.validators
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("api", "0010_agency"),
    ]

    operations = [
        migrations.AlterField(
            model_name="user",
            name="first_name",
            field=models.CharField(
                max_length=50,
                validators=[
                    django.core.validators.RegexValidator(
                        regex="^[a-zA-ZÀ-ỹ\\s]+$",
                        message="First name must contain only letters, spaces, and Vietnamese characters.",
                    )
                ],
            ),
        ),
        migrations.AlterField(
            model_name="user",
            name="last_name",
            field=models.CharField(
                max_length=50,
                validators=[
                    django.core.validators.RegexValidator(
                        regex="^[a-zA-ZÀ-ỹ\\s]+$",
                        message="Last name must contain only letters, spaces, and Vietnamese characters.",
                    )
                ],
            ),
        ),
        migrations.AlterField(
            model_name="user",
            name="phone",
            field=models.CharField(
                max_length=16,
                validators=[
                    django.core.validators.RegexValidator(
                        "^(0\\d{9,14}|\\+84\\d{8,12})$",
                        "Phone must use digits only, start with 0 or +84, and contain 10-15 digits.",
                    )
                ],
            ),
        ),
        migrations.AlterField(
            model_name="user",
            name="region_id",
            field=models.IntegerField(validators=[django.core.validators.MinValueValidator(0)]),
        ),
        migrations.AlterField(
            model_name="user",
            name="username",
            field=models.CharField(
                max_length=20,
                unique=True,
                validators=[
                    django.core.validators.MinLengthValidator(3),
                    django.core.validators.MaxLengthValidator(20),
                    django.core.validators.RegexValidator(
                        "^[a-z][a-z0-9_]{2,19}$",
                        "Username must be 3-20 characters, use lowercase letters, digits, and underscores only, and start with a lowercase letter.",
                    ),
                ],
            ),
        ),
    ]
