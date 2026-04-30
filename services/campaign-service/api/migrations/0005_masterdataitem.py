# Generated manually for campaign-service master data

import uuid6
from django.db import migrations, models


MASTER_DATA_ITEMS = [
    ("campaign_category", "community", "Community", 10),
    ("campaign_category", "charity", "Charity", 20),
    ("campaign_category", "environment", "Environment", 30),
    ("activity_category", "community_support", "Community Support", 10),
    ("activity_category", "charity", "Charity", 20),
    ("activity_category", "environment", "Environment", 30),
    ("activity_category", "education", "Education", 40),
    ("activity_category", "healthcare", "Healthcare", 50),
    ("region", "1", "Region 1", 10),
    ("region", "2", "Region 2", 20),
    ("severity_level", "low", "Low", 10),
    ("severity_level", "medium", "Medium", 20),
    ("severity_level", "high", "High", 30),
]


def seed_master_data(apps, schema_editor):
    MasterDataItem = apps.get_model("api", "MasterDataItem")
    for item_type, code, name, sort_order in MASTER_DATA_ITEMS:
        MasterDataItem.objects.get_or_create(
            type=item_type,
            code=code,
            defaults={
                "name": name,
                "is_active": True,
                "sort_order": sort_order,
            },
        )


def unseed_master_data(apps, schema_editor):
    MasterDataItem = apps.get_model("api", "MasterDataItem")
    for item_type, code, _name, _sort_order in MASTER_DATA_ITEMS:
        MasterDataItem.objects.filter(type=item_type, code=code).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("api", "0004_auditlog"),
    ]

    operations = [
        migrations.CreateModel(
            name="MasterDataItem",
            fields=[
                ("id", models.UUIDField(default=uuid6.uuid7, editable=False, primary_key=True, serialize=False)),
                ("type", models.CharField(choices=[("region", "Administrative Region"), ("campaign_category", "Campaign Category"), ("activity_category", "Activity Category"), ("severity_level", "Severity Level")], db_index=True, max_length=50)),
                ("code", models.CharField(max_length=100)),
                ("name", models.CharField(max_length=255)),
                ("is_active", models.BooleanField(db_index=True, default=True)),
                ("sort_order", models.PositiveIntegerField(default=0)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
            options={
                "ordering": ["type", "sort_order", "name"],
            },
        ),
        migrations.AddIndex(
            model_name="masterdataitem",
            index=models.Index(fields=["type", "is_active", "sort_order"], name="api_masterd_type_2b4fa0_idx"),
        ),
        migrations.AddConstraint(
            model_name="masterdataitem",
            constraint=models.UniqueConstraint(fields=("type", "code"), name="unique_master_data_type_code"),
        ),
        migrations.AlterField(
            model_name="campaign",
            name="categories",
            field=models.CharField(max_length=50),
        ),
        migrations.AlterField(
            model_name="activity",
            name="category",
            field=models.CharField(max_length=50),
        ),
        migrations.RunPython(seed_master_data, unseed_master_data),
    ]
