import xarray as xr
import numpy as np

ERA5_PATH = "data.grib"

VARS = ["msl", "sst", "10u", "10v"]

for var in VARS:
    print(f"\n=== Processing {var} ===")

    ds = xr.open_dataset(
        ERA5_PATH,
        engine="cfgrib",
        filter_by_keys={'shortName': var},
        indexpath=""
    ).load()   # 🔥 load 1 lần duy nhất

    print("Loaded into RAM")

    data = ds[var].values.astype(np.float32)   # (time, lat, lon)

    np.save(f"{var}.npy", data)

    # save coordinate (chỉ cần lưu 1 lần là đủ)
    if var == "msl":
        np.save("lat.npy", ds.latitude.values)
        np.save("lon.npy", ds.longitude.values)
        np.save("time.npy", ds.time.values)

    ds.close()

    print(f"Saved {var}.npy")

print("\n✅ DONE CONVERTING")