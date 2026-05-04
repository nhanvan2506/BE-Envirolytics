import numpy as np
import pandas as pd
import xarray as xr
import json
import cfgrib
import warnings
import os
warnings.filterwarnings("ignore")

# ============================================================
# PATHS — update dataset name to match your Kaggle input
# ============================================================
IBTRACS_PATH = "/kaggle/input/datasets/vvvann/convert-if-need/ibtracs.ALL.list.v04r01.csv"
ERA5_PATH    = "/kaggle/input/datasets/vvvann/convert-if-need/data.grib"

print(f"GRIB file size: {os.path.getsize(ERA5_PATH) / 1e9:.2f} GB")

PATCH_SIZE   = 25
PAST_STEPS   = 4    # 4 × 6h = 24h of history
FUTURE_STEPS = 4    # 4 × 6h = 24h forecast horizon
ERA5_VARS    = ['msl', 'sst', 'u10', 'v10']   # 4 channels

# ============================================================
# LAZY-LOAD ERA5 — no .load(), data is read on-demand
# ============================================================
ds_msl = xr.open_dataset(
    ERA5_PATH, engine='cfgrib',
    filter_by_keys={'shortName': 'msl'},
    indexpath=""
)

ds_sst = xr.open_dataset(
    ERA5_PATH, engine='cfgrib',
    filter_by_keys={'shortName': 'sst'},
    indexpath=""
)

ds_u10 = xr.open_dataset(
    ERA5_PATH, engine='cfgrib',
    filter_by_keys={'shortName': '10u'},
    indexpath=""
)

ds_v10 = xr.open_dataset(
    ERA5_PATH, engine='cfgrib',
    filter_by_keys={'shortName': '10v'},
    indexpath=""
)

ds = xr.merge([ds_msl, ds_sst, ds_u10, ds_v10])

# Read time range — only loads the tiny time coordinate, not the full data
era5_start = pd.Timestamp(ds.time.min().values)
era5_end   = pd.Timestamp(ds.time.max().values)
print("\nERA5 range:", era5_start, "→", era5_end)

# ============================================================
# STEP 1: LOAD IBTRACS
# ============================================================
print("Loading IBTrACS...")
df = pd.read_csv(IBTRACS_PATH, low_memory=False)
df = df[df['BASIN'] == 'WP']
df['ISO_TIME'] = pd.to_datetime(df['ISO_TIME'])
df = df[(df['ISO_TIME'] >= era5_start) & (df['ISO_TIME'] <= era5_end)]
df = df[df['ISO_TIME'].dt.month.between(4, 12)]
df['ISO_TIME'] = df['ISO_TIME'].dt.floor('6h')
df['LON'] = pd.to_numeric(df['LON'], errors='coerce')
df['LAT'] = pd.to_numeric(df['LAT'], errors='coerce')
df = df.dropna(subset=['LON', 'LAT'])
df = df[df['LON'].between(100, 140) & df['LAT'].between(5, 30)]

TRACK_COLS = ['SID', 'ISO_TIME', 'LAT', 'LON', 'USA_WIND', 'USA_PRES', 'STORM_SPEED', 'STORM_DIR']
df = df[TRACK_COLS]

for col in ['LAT', 'LON', 'USA_WIND', 'USA_PRES', 'STORM_SPEED', 'STORM_DIR']:
    df[col] = pd.to_numeric(df[col], errors='coerce')

df = df.dropna(subset=['LAT', 'LON', 'USA_WIND', 'USA_PRES'])
df = df.sort_values(['SID', 'ISO_TIME']).reset_index(drop=True)
df = df.drop_duplicates(subset=['SID', 'ISO_TIME'])
print(f"  {df['SID'].nunique()} storms, {len(df)} records")

# ============================================================
# STEP 2: PREP ERA5 COORDINATES
# ============================================================
print("\nLoading ERA5...")

print("\n=== TIME DEBUG ===")
print("ERA5 time sample:", ds.time.values[:5])
print("IBTrACS time sample:", df['ISO_TIME'].values[:5])
print("ERA5 dtype:", ds.time.dtype)
print("IBTrACS dtype:", df['ISO_TIME'].dtype)

# Rename variable names if needed
print("Variables in GRIB:", list(ds.data_vars))
rename_map = {}
if '10u' in ds.data_vars: rename_map['10u'] = 'u10'
if '10v' in ds.data_vars: rename_map['10v'] = 'v10'
if rename_map:
    ds = ds.rename(rename_map)
    print("Renamed vars:", rename_map)

# Rename dimension names if needed
rename_dims = {}
if 'lat' in ds.dims: rename_dims['lat'] = 'latitude'
if 'lon' in ds.dims: rename_dims['lon'] = 'longitude'
if rename_dims:
    ds = ds.rename(rename_dims)
    print("Renamed dims:", rename_dims)

# Fix longitude 0→360 to -180→180
if float(ds.longitude.max()) > 180:
    print("  Fixing longitude: 0–360 → -180–180")
    ds = ds.assign_coords(longitude=((ds['longitude'] + 180) % 360) - 180)
    ds = ds.sortby('longitude')

# Ensure latitude is ascending
if float(ds.latitude[0]) > float(ds.latitude[-1]):
    print("  Sorting latitude to ascending")
    ds = ds.sortby('latitude')

print(f"  ERA5 dims: {dict(ds.dims)}")
print(f"  Lat: {float(ds.latitude.min()):.1f} → {float(ds.latitude.max()):.1f}")
print(f"  Lon: {float(ds.longitude.min()):.1f} → {float(ds.longitude.max()):.1f}")

# Precompute lat/lon index arrays once — reused in every get_patch() call
LAT_VALS = ds.latitude.values   # (nlat,)
LON_VALS = ds.longitude.values  # (nlon,)
NLAT     = len(LAT_VALS)
NLON     = len(LON_VALS)
print(f"  Precomputed grid: {NLAT} lat × {NLON} lon points")

sample_time = df['ISO_TIME'].iloc[0]
nearest_time_raw = ds.sel(time=sample_time, method='nearest').time.values
nearest_time = pd.Timestamp(nearest_time_raw)

print("\n=== ALIGNMENT CHECK ===")
print("IBTrACS time :", sample_time)
print("ERA5 nearest :", nearest_time)
print("Difference   :", pd.Timestamp(nearest_time) - sample_time)

# ============================================================
# STEP 3: PATCH EXTRACTION
# Only .load() on the final small (25×25) slice — not full fields
# ============================================================
def get_patch(ds, lat, lon, time, time_cache, size=PATCH_SIZE):
    time = pd.Timestamp(time)

    # Prevent unbounded memory growth
    if len(time_cache) > 500:
        time_cache.clear()

    # Cache the lazy time slice (no data read yet)
    if time not in time_cache:
        try:
            time_cache[time] = ds.sel(
                time=time,
                method='nearest',
                tolerance=np.timedelta64(3, 'h')
            )
        except KeyError:
            return None
        except Exception as e:
            print(f"  [WARN] time sel failed at {time}: {e}")
            return None

    ds_t = time_cache[time]

    if ds_t is None:
        return None

    # Use precomputed global lat/lon arrays — no xarray coordinate access per call
    lat_idx = int(np.abs(LAT_VALS - lat).argmin())
    lon_idx = int(np.abs(LON_VALS - lon).argmin())

    half = size // 2  # 12 for size=25

    # Skip if too close to domain edge
    if (lat_idx < half or lon_idx < half or
        lat_idx + half + 1 > NLAT or
        lon_idx + half + 1 > NLON):
        return None

    lat_slice = slice(lat_idx - half, lat_idx + half + 1)
    lon_slice = slice(lon_idx - half, lon_idx + half + 1)

    channels = []
    for var in ERA5_VARS:
        if var not in ds_t:
            print(f"  [WARN] Missing var {var} at {time}")
            return None
        # .load() HERE on the tiny (25×25) patch only — not the full field
        data = ds_t[var].isel(latitude=lat_slice, longitude=lon_slice).load().to_numpy()
        if data.shape != (size, size):
            return None
        data = np.nan_to_num(data.astype(np.float32), nan=0.0)
        channels.append(data)

    return np.stack(channels, axis=0)  # (4, 25, 25)

# ============================================================
# STEP 4: BUILD WINDOWS
# ============================================================
FEATURE_COLS = ['LAT', 'LON', 'USA_WIND', 'USA_PRES', 'STORM_SPEED', 'STORM_DIR']

track_windows = []
patch_windows = []
targets       = []
meta          = []
wind_target_arr = []

print(f"\nBuilding windows (past={PAST_STEPS} steps, future={FUTURE_STEPS} steps)...")

for sid, storm in df.groupby('SID'):
    storm = storm.sort_values('ISO_TIME').reset_index(drop=True)
    n     = len(storm)

    if n < PAST_STEPS + FUTURE_STEPS:
        continue

    for anchor in range(PAST_STEPS - 1, n - FUTURE_STEPS):
        past_rows   = storm.iloc[anchor - PAST_STEPS + 1 : anchor + 1]
        future_rows = storm.iloc[anchor + 1 : anchor + FUTURE_STEPS + 1]

        tw = past_rows[FEATURE_COLS].values.astype(np.float32)  # (4, 6)

        pw = []
        all_valid  = True
        time_cache = {}
        for _, row in past_rows.iterrows():
            patch = get_patch(ds, row['LAT'], row['LON'], row['ISO_TIME'], time_cache)
            if patch is None:
                all_valid = False
                break
            pw.append(patch)

        if not all_valid:
            continue

        pw = np.stack(pw, axis=0)   # (4, 4, 25, 25)

        tgt = []
        prev_lat = storm.iloc[anchor]['LAT']
        prev_lon = storm.iloc[anchor]['LON']
        for _, row in future_rows.iterrows():
            dlat = row['LAT'] - prev_lat
            dlon = row['LON'] - prev_lon
            tgt.append([dlat, dlon])
            prev_lat = row['LAT']
            prev_lon = row['LON']

        wind_speeds = future_rows['USA_WIND'].values.astype(np.float32)  # shape (FUTURE_STEPS,) in knots
        wind_target_arr.append(wind_speeds)

        tgt = np.array(tgt, dtype=np.float32)   # (4, 2)

        track_windows.append(tw)
        patch_windows.append(pw)
        targets.append(tgt)
        meta.append({'SID': sid, 'ANCHOR_TIME': str(storm.iloc[anchor]['ISO_TIME'])})

    if len(track_windows) % 1000 == 0 and len(track_windows) > 0:
        print(f"  Samples so far: {len(track_windows)}")

track_windows = np.array(track_windows, dtype=np.float32)  # (N, 4, 6)
patch_windows = np.array(patch_windows, dtype=np.float32)  # (N, 4, 4, 25, 25)
targets       = np.array(targets,       dtype=np.float32)  # (N, 4, 2)
wind_target_arr = np.array(wind_target_arr, dtype=np.float32)
meta_df       = pd.DataFrame(meta)

print(f"\nRaw shapes:")
print(f"  track_windows : {track_windows.shape}   (samples, past_steps, features)")
print(f"  patch_windows : {patch_windows.shape}  (samples, past_steps, channels, H, W)")
print(f"  targets       : {targets.shape}      (samples, future_steps, 2)")

# ============================================================
# STEP 5: NORMALIZE
# ============================================================
print("\nNormalizing ERA5 patches per channel...")
era5_stats = {}

for c, var_name in enumerate(ERA5_VARS):
    ch_data = patch_windows[:, :, c, :, :]
    mean    = float(ch_data.mean())
    std     = float(ch_data.std())
    std     = std if std > 0 else 1.0

    patch_windows[:, :, c, :, :] = (ch_data - mean) / std
    era5_stats[var_name] = {'mean': mean, 'std': std}
    print(f"  {var_name:4s}  mean={mean:10.2f}  std={std:8.2f}")

with open("/kaggle/working/era5_norm_stats.json", "w") as f:
    json.dump(era5_stats, f, indent=2)
print("  Saved: era5_norm_stats.json")

print("\nNormalizing track features per column...")
track_stats = {}

for fi, col in enumerate(FEATURE_COLS):
    col_data = track_windows[:, :, fi]
    mean     = float(col_data.mean())
    std      = float(col_data.std())
    std      = std if std > 0 else 1.0

    track_windows[:, :, fi] = (col_data - mean) / std
    track_stats[col] = {'mean': mean, 'std': std}
    print(f"  {col:12s}  mean={mean:8.2f}  std={std:6.2f}")

with open("/kaggle/working/track_norm_stats.json", "w") as f:
    json.dump(track_stats, f, indent=2)
print("  Saved: track_norm_stats.json")

# ============================================================
# STEP 6: SAVE
# ============================================================
print("\nSaving final dataset...")
np.savez_compressed(
    "/kaggle/working/dataset.npz",
    track=track_windows,
    patch=patch_windows,
    target=targets,
    wind_target=wind_target_arr
)

meta_df.to_csv("/kaggle/working/meta.csv", index=False)

print("\n✅ Done. Saved files:")
print(f"   track_windows.npy   {track_windows.shape}   ← 24h track history")
print(f"   patch_windows.npy   {patch_windows.shape}  ← 24h ERA5 patches")
print(f"   targets.npy         {targets.shape}      ← 24h forecast targets")
print(f"   meta.csv            {meta_df.shape}          ← SID + anchor time")
print(f"   era5_norm_stats.json                          ← ERA5 norm params")
print(f"   track_norm_stats.json                         ← Track norm params")
print(f"\nTotal samples: {len(targets)}")

# ============================================================
# QUICK SANITY CHECK
# ============================================================
print("\nSanity check:")
print(f"  patch_windows min={patch_windows.min():.2f}  "
      f"max={patch_windows.max():.2f}  "
      f"mean={patch_windows.mean():.4f}  "
      f"← should be near 0 after normalization")
print(f"  track_windows min={track_windows.min():.2f}  "
      f"max={track_windows.max():.2f}  "
      f"mean={track_windows.mean():.4f}  "
      f"← should be near 0 after normalization")
print(f"  targets  Δlat mean={targets[:,:,0].mean():.4f}  "
      f"Δlon mean={targets[:,:,1].mean():.4f}")