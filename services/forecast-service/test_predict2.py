import pandas as pd
import io
from sqlalchemy import create_engine, text

# ── CONFIG ─────────────────────────────────────────────
CSV_PATH = r"D:\HK252\Capstone_project\BE-Envirolytics\services\forecast-service\incremental_learning\data\vietnam_air_quality_2026_cleaned.csv"

DB_HOST = "localhost"
DB_PORT = "5434"
DB_NAME = "forecast_db"
DB_USER = "forecast_user"
DB_PASSWORD = "forecast_password"

TABLE_NAME = "air_quality_data"
TEMP_TABLE = "temp_air_quality_upload"

# ── 1. CONNECT DB ─────────────────────────────────────
engine = create_engine(
    f"postgresql+psycopg2://{DB_USER}:{DB_PASSWORD}@{DB_HOST}:{DB_PORT}/{DB_NAME}"
)

# ── 2. LOAD CSV ───────────────────────────────────────
print("📥 Loading CSV...")
df = pd.read_csv(CSV_PATH)

df = df.rename(columns={
    "lat": "latitude",
    "lon": "longitude"
})

# ── 3. CLEAN TIME ─────────────────────────────────────
print("🕒 Processing timestamp...")
df["timestamp"] = pd.to_datetime(df["timestamp"], errors="coerce")
df = df.dropna(subset=["timestamp"])

# ── 4. REQUIRED COLUMNS ───────────────────────────────
REQUIRED_COLUMNS = [
    "timestamp", "province", "latitude", "longitude",
    "us_aqi", "us_aqi_pm2_5", "us_aqi_pm10",
    "us_aqi_nitrogen_dioxide", "us_aqi_carbon_monoxide",
    "us_aqi_ozone", "us_aqi_sulphur_dioxide"
]

df = df[REQUIRED_COLUMNS].copy()
print(f"✅ Loaded rows: {len(df):,}")

if df.empty:
    print("❌ No data to insert.")
    exit()

# ── 5. DROP DUPLICATES ────────────────────────────────
print("🧹 Dropping duplicates...")
df = df.drop_duplicates(subset=["province", "timestamp"])

# ── 6. CREATE TEMP TABLE ──────────────────────────────
print("⚙️ Creating temp table...")

with engine.begin() as conn:
    conn.execute(text(f"DROP TABLE IF EXISTS {TEMP_TABLE};"))
    conn.execute(text(f"""
        CREATE TABLE {TEMP_TABLE} AS
        SELECT * FROM {TABLE_NAME} LIMIT 0;
    """))

# ── 7. COPY DATA (FASTEST) ────────────────────────────
print("⚡ Copying data to temp table...")

buffer = io.StringIO()
df.to_csv(buffer, index=False, header=False)
buffer.seek(0)

with engine.raw_connection() as conn:
    cursor = conn.cursor()

    cursor.copy_expert(
        f"""
        COPY {TEMP_TABLE} (
            timestamp, province, latitude, longitude,
            us_aqi, us_aqi_pm2_5, us_aqi_pm10,
            us_aqi_nitrogen_dioxide, us_aqi_carbon_monoxide,
            us_aqi_ozone, us_aqi_sulphur_dioxide
        )
        FROM STDIN WITH CSV
        """,
        buffer
    )

    conn.commit()

# ── 8. UPSERT ─────────────────────────────────────────
print("📥 Inserting into main table...")

with engine.begin() as conn:
    conn.execute(text(f"""
        INSERT INTO {TABLE_NAME} (
            timestamp, province, latitude, longitude,
            us_aqi, us_aqi_pm2_5, us_aqi_pm10,
            us_aqi_nitrogen_dioxide, us_aqi_carbon_monoxide,
            us_aqi_ozone, us_aqi_sulphur_dioxide
        )
        SELECT
            timestamp, province, latitude, longitude,
            us_aqi, us_aqi_pm2_5, us_aqi_pm10,
            us_aqi_nitrogen_dioxide, us_aqi_carbon_monoxide,
            us_aqi_ozone, us_aqi_sulphur_dioxide
        FROM {TEMP_TABLE}
        ON CONFLICT (province, timestamp) DO NOTHING;
    """))

# ── 9. CLEANUP ────────────────────────────────────────
print("🧹 Cleaning temp table...")

with engine.begin() as conn:
    conn.execute(text(f"DROP TABLE IF EXISTS {TEMP_TABLE};"))

print("🚀 DONE — FAST INSERT")