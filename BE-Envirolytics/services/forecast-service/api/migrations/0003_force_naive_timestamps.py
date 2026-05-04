from django.db import migrations

class Migration(migrations.Migration):
    dependencies = [('api', '0002_alter_airqualitydata_unique_together_and_more')]

    operations = [
        migrations.RunSQL(
            sql="""
                ALTER TABLE weather_data ALTER COLUMN timestamp TYPE timestamp without time zone;
                ALTER TABLE air_quality_data ALTER COLUMN timestamp TYPE timestamp without time zone;
                ALTER TABLE air_prediction ALTER COLUMN created_at TYPE timestamp without time zone;
                ALTER TABLE air_prediction ALTER COLUMN latest_observation_timestamp TYPE timestamp without time zone;
                ALTER TABLE air_prediction ALTER COLUMN target_timestamp TYPE timestamp without time zone;
                ALTER TABLE hazard_alerts ALTER COLUMN timestamp TYPE timestamp without time zone;
                ALTER TABLE prediction ALTER COLUMN created_at TYPE timestamp without time zone;
                ALTER TABLE prediction ALTER COLUMN target_timestamp TYPE timestamp without time zone;
            """,
            reverse_sql=migrations.RunSQL.noop
        )
    ]