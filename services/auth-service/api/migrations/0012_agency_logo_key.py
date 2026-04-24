from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("api", "0011_align_user_validation_constraints"),
    ]

    operations = [
        migrations.AddField(
            model_name="agency",
            name="logo_key",
            field=models.CharField(
                blank=True,
                help_text="Logo Minio S3 key for agency",
                max_length=1024,
                null=True,
            ),
        ),
    ]
