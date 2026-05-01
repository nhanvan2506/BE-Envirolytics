# Generated to remove the obsolete agency membership scope.

from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("api", "0020_remove_agency_reporting_scope"),
    ]

    operations = [
        migrations.RunSQL(
            sql="DROP TABLE IF EXISTS api_agencymembership CASCADE;",
            reverse_sql=migrations.RunSQL.noop,
        ),
    ]
