import pandas as pd
from sqlalchemy import create_engine, text

# ── CONFIG ─────────────────────────────────────────────
CSV_PATH = r"D:\HK252\Capstone_project\BE-Envirolytics\services\forecast-service\incremental_learning\data\vietnam_weather_2026_final_fixed_time.csv"
# CSV_PATH = r"D:\HK252\Capstone_project\BE-Envirolytics\services\forecast-service\incremental_learning\data\processed_clean.csv"

DB_HOST = "localhost"
DB_PORT = "5434"
DB_NAME = "forecast_db"
DB_USER = "forecast_user"
DB_PASSWORD = "forecast_password"

TABLE_NAME = "weather_data"

# ── 1. CONNECT DB ─────────────────────────────────────
engine = create_engine(
    f"postgresql+psycopg2://{DB_USER}:{DB_PASSWORD}@{DB_HOST}:{DB_PORT}/{DB_NAME}"
)

# ── 2. LOAD CSV ───────────────────────────────────────
print("Loading CSV...")
df = pd.read_csv(CSV_PATH)

# ── 3. CLEAN & CONVERT ───────────────────────────────
print("Processing timestamp...")
df["timestamp"] = pd.to_datetime(df["timestamp"], errors="coerce")
df = df.dropna(subset=["timestamp"])

# ── 4. FILTER (Feb + Mar 2026) ───────────────────────
# print("Filtering data (02 & 03 - 2026)...")
# df_filtered = df[
#     (df["timestamp"].dt.year == 2026) &
#     (df["timestamp"].dt.month.isin([2, 3]))
# ].copy()

REQUIRED_COLUMNS = [
    "timestamp", "province", "latitude", "longitude", "temperature_2m", "relative_humidity_2m", "rain", "dew_point_2m", "weather_code", "surface_pressure", "cloud_cover", "cloud_cover_low", "cloud_cover_mid", "cloud_cover_high", "wind_speed_10m", "wind_speed_100m", "wind_direction_10m", "wind_direction_100m", "wind_gusts_10m"
]

df_filtered = df[REQUIRED_COLUMNS].copy()

print(f"Filtered rows: {len(df_filtered):,}")

if df_filtered.empty:
    print("No data to insert. Exiting.")
    exit()

# ── 5. REMOVE DUPLICATES (LOCAL) ─────────────────────
print("Dropping duplicates in CSV...")
df_filtered = df_filtered.drop_duplicates(subset=["province", "timestamp"])

# ── 6. ENSURE UNIQUE CONSTRAINT IN DB ────────────────
print("Ensuring unique constraint...")
with engine.connect() as conn:
    conn.execute(text(f"""
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint
                WHERE conname = 'unique_province_time'
            ) THEN
                ALTER TABLE {TABLE_NAME}
                ADD CONSTRAINT unique_province_time
                UNIQUE (province, timestamp);
            END IF;
        END$$;
    """))
    conn.commit()

# ── 7. INSERT DATA (SAFE) ────────────────────────────
print("Inserting data into DB...")

# dùng temp table để insert an toàn
temp_table = "temp_weather_upload"

df_filtered.to_sql(temp_table, engine, if_exists="replace", index=False)

with engine.connect() as conn:
    conn.execute(text(f"""
        INSERT INTO {TABLE_NAME} (
            timestamp, province, latitude, longitude, temperature_2m, relative_humidity_2m, rain, dew_point_2m, weather_code, surface_pressure, cloud_cover, cloud_cover_low, cloud_cover_mid, cloud_cover_high, wind_speed_10m, wind_speed_100m, wind_direction_10m, wind_direction_100m, wind_gusts_10m
        )
        SELECT
            timestamp, province, latitude, longitude, temperature_2m, relative_humidity_2m, rain, dew_point_2m, weather_code, surface_pressure, cloud_cover, cloud_cover_low, cloud_cover_mid, cloud_cover_high, wind_speed_10m, wind_speed_100m, wind_direction_10m, wind_direction_100m, wind_gusts_10m
        FROM {temp_table}
        ON CONFLICT (province, timestamp) DO NOTHING;
    """))

    conn.execute(text(f"DROP TABLE {temp_table};"))
    conn.commit()

print("✅ Done inserting data!")