# import pandas as pd

# # File input (raw chưa có header)
# input_path = r"D:\HK252\Capstone_project\BE-Envirolytics\services\forecast-service\incremental_learning\data\vietnam_weather_2025_2026_continue.csv"
# output_path = r"D:\HK252\Capstone_project\BE-Envirolytics\services\forecast-service\incremental_learning\data\processed.csv"

# # Define column names (features)
# columns = [
#     "timestamp", "province", "latitude", "longitude",
#     "temperature_2m", "relative_humidity_2m", "rain", "dew_point_2m",
#     "weather_code", "surface_pressure", "cloud_cover",
#     "cloud_cover_low", "cloud_cover_mid", "cloud_cover_high",
#     "wind_speed_10m", "wind_speed_100m",
#     "wind_direction_10m", "wind_direction_100m",
#     "wind_gusts_10m"
# ]

# # Load raw data (no header)
# df = pd.read_csv(input_path, header=None)

# # Assign column names
# df.columns = columns

# # Convert timestamp
# df["timestamp"] = pd.to_datetime(df["timestamp"])

# df["timestamp"] = df["timestamp"] - pd.Timedelta(hours=7)

# # Convert to desired format (remove timezone, keep local time)
# df["timestamp"] = df["timestamp"].dt.strftime("%Y-%m-%d %H:%M:%S")

# # Save output
# df.to_csv(output_path, index=False)

# print("Done! Saved to", output_path)

import pandas as pd

df = pd.read_csv("processed.csv")

# --- Check trước khi xử lý ---
df_ag = df[df["province"] == "AnGiang"]

dups = df_ag.duplicated(subset=["timestamp"]).sum()

print("Duplicate rows in AnGiang:", dups)
print("Total rows:", len(df_ag))
print("Unique timestamps:", df_ag["timestamp"].nunique())

# --- Drop duplicate ---
df = df.drop_duplicates(subset=["province", "timestamp"]).reset_index(drop=True)

# --- Verify lại sau khi clean ---
df_ag = df[df["province"] == "AnGiang"]

print("\nAfter cleaning:")
print("Total rows:", len(df_ag))
print("Unique timestamps:", df_ag["timestamp"].nunique())

# --- Save lại file sạch ---
df.to_csv("processed_clean.csv", index=False)