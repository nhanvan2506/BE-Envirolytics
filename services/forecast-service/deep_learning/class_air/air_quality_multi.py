import pandas as pd
import numpy as np
from sklearn.preprocessing import StandardScaler, LabelEncoder
from tqdm import tqdm
import lightgbm as lgb
import joblib
import warnings
from pathlib import Path
warnings.filterwarnings("ignore")

# ── Config ──────────────────────────────────────────────────────────────────
SEQ_LEN    = 24
PRED_LEN   = 168
DATA_PATH  = "/kaggle/input/datasets/vvvann/aqiiivn/vietnam_aqi_cleaned.csv"
MODEL_PATH = "/kaggle/working/lightgbm_aqi_models.joblib"

# ── Load & sort ──────────────────────────────────────────────────────────────
df = pd.read_csv(DATA_PATH)
df["timestamp"] = pd.to_datetime(df["timestamp"])
df = df.sort_values(["province", "timestamp"]).reset_index(drop=True)

def clean_part(part):
    part = part.sort_values(["province", "timestamp"])
    part = (part
        .groupby("province", group_keys=False)
        .apply(lambda g: g.interpolate(method="linear").ffill().bfill())
    )
    return part.reset_index(drop=True)

df = clean_part(df)

print("haha1")

# ── Label encode province ────────────────────────────────────────────────────
le = LabelEncoder()
df["province_id"] = le.fit_transform(df["province"])
NUM_PROVINCES = df["province_id"].nunique()

# ── Time features + day-of-week ──────────────────────────────────────────────
df["hour"]       = df["timestamp"].dt.hour
df["dayofyear"]  = df["timestamp"].dt.dayofyear
df["dayofweek"]  = df["timestamp"].dt.dayofweek
df["is_weekend"] = (df["dayofweek"] >= 5).astype(int)
df["sin_hour"]   = np.sin(2 * np.pi * df["hour"] / 24)
df["cos_hour"]   = np.cos(2 * np.pi * df["hour"] / 24)
df["sin_doy"]    = np.sin(2 * np.pi * df["dayofyear"] / 365.25)
df["cos_doy"]    = np.cos(2 * np.pi * df["dayofyear"] / 365.25)
df["sin_dow"]    = np.sin(2 * np.pi * df["dayofweek"] / 7)
df["cos_dow"]    = np.cos(2 * np.pi * df["dayofweek"] / 7)

print("haha2")

# ── Lags + rolling statistics ─────────────────────────────────────────────────
LAGS = 72
TRAIN_WINDOW_HOURS = 1440
for lag in range(1, LAGS + 1):
    df[f"aqi_lag_{lag}"] = df.groupby("province")["us_aqi"].shift(lag)

for window in [3, 6, 12, 24, 48, 72]:
    grp = df.groupby("province")["us_aqi"]
    df[f"aqi_roll_mean_{window}"] = grp.transform(lambda x: x.shift(1).rolling(window, min_periods=1).mean())
    df[f"aqi_roll_std_{window}"]  = grp.transform(lambda x: x.shift(1).rolling(window, min_periods=1).std().fillna(0))
    df[f"aqi_roll_max_{window}"]  = grp.transform(lambda x: x.shift(1).rolling(window, min_periods=1).max())
    df[f"aqi_roll_min_{window}"]  = grp.transform(lambda x: x.shift(1).rolling(window, min_periods=1).min())

print("haha3")

# ── First-order differences ───────────────────────────────────────────────────
df["aqi_diff_1"]  = df.groupby("province")["us_aqi"].diff(1)
df["aqi_diff_3"]  = df.groupby("province")["us_aqi"].diff(3)
df["aqi_diff_6"]  = df.groupby("province")["us_aqi"].diff(6)
df["aqi_diff_24"] = df.groupby("province")["us_aqi"].diff(24)

# ── Feature list ──────────────────────────────────────────────────────────────
# NOTE: province_id is kept separate (categorical) and NOT passed through StandardScaler
FEATURES = [
    "latitude", "longitude",
    "us_aqi_pm2_5", "us_aqi_pm10",
    "us_aqi_nitrogen_dioxide", "us_aqi_carbon_monoxide",
    "us_aqi_ozone", "us_aqi_sulphur_dioxide",
    "sin_hour", "cos_hour",
    "sin_doy",  "cos_doy",
    "sin_dow",  "cos_dow",
    "is_weekend",
    "aqi_diff_1", "aqi_diff_3", "aqi_diff_6", "aqi_diff_24",
] + [f"aqi_lag_{i}" for i in range(1, LAGS + 1)] \
  + [f"aqi_roll_mean_{w}" for w in [3, 6, 12, 24, 48, 72]] \
  + [f"aqi_roll_std_{w}"  for w in [3, 6, 12, 24, 48, 72]] \
  + [f"aqi_roll_max_{w}"  for w in [3, 6, 12, 24, 48, 72]] \
  + [f"aqi_roll_min_{w}"  for w in [3, 6, 12, 24, 48, 72]]

TARGET = "us_aqi"

print("haha4")

# ── Pre-compute all 72 future targets ─────────────────────────────────────────
for h in range(1, PRED_LEN + 1):
    df[f"target_{h}"] = df.groupby("province")["us_aqi"].shift(-h)

# df = df.dropna().reset_index(drop=True)
df = df.dropna(subset=FEATURES).reset_index(drop=True)

print("haha5")

# ── Train / val / test split ──────────────────────────────────────────────────
split_val  = "2025-09-01"
split_test = "2025-11-01"
train_df = df[df["timestamp"] < split_val].copy()
val_df   = df[(df["timestamp"] >= split_val) & (df["timestamp"] < split_test)].copy()
test_df  = df[df["timestamp"] >= split_test].copy()

# Free original df to save memory
del df

print("haha6")

# ── Scale continuous features only (province_id stays as-is for categorical) ──
scaler = StandardScaler()
X_train_scaled = scaler.fit_transform(train_df[FEATURES])
X_val_scaled   = scaler.transform(val_df[FEATURES])
X_test_scaled  = scaler.transform(test_df[FEATURES])

# Append province_id as the last column (unscaled integer)
X_train_base = np.column_stack([X_train_scaled, train_df["province_id"].values])
X_val_base   = np.column_stack([X_val_scaled,   val_df["province_id"].values])
X_test_base  = np.column_stack([X_test_scaled,  test_df["province_id"].values])

# province_id is the last column index
CAT_FEATURE_IDX = X_train_base.shape[1] - 1

print("haha7")

# ── Train one LightGBM model per horizon (memory-safe, no tiling) ─────────────
print(f"Training {PRED_LEN} LightGBM models (one per horizon)...")

models = {}
for h in range(1, PRED_LEN + 1):
    y_tr = train_df[f"target_{h}"].values
    y_va = val_df[f"target_{h}"].values

    # Masks for any remaining NaNs in targets
    mask_tr = ~np.isnan(y_tr)
    mask_va = ~np.isnan(y_va)

    model_h = lgb.LGBMRegressor(
        objective="mae",
        n_estimators=3000,
        learning_rate=0.02,
        num_leaves=127,
        max_depth=8,
        min_child_samples=20,
        subsample=0.8,
        subsample_freq=1,
        colsample_bytree=0.7,
        reg_alpha=0.1,
        reg_lambda=0.1,
        n_jobs=-1,
        random_state=42,
        verbose=-1,
    )

    model_h.fit(
        X_train_base[mask_tr], y_tr[mask_tr],
        eval_set=[(X_val_base[mask_va], y_va[mask_va])],
        categorical_feature=[CAT_FEATURE_IDX],
        callbacks=[
            lgb.early_stopping(150, verbose=False),
            lgb.log_evaluation(0),
        ],
    )
    models[h] = model_h

    if h % 10 == 0 or h == 1:
        print(f"  trained horizon {h:3d}/{PRED_LEN}")

print("haha8 - all models trained")

# ── Save all models ───────────────────────────────────────────────────────────
TRAIN_WINDOW_HOURS = 1440
last_day = train_df["timestamp"].max()

# Save context tail for lag features
context_tail = (
    train_df
    .groupby("province", group_keys=False)
    .apply(lambda g: g.sort_values("timestamp").tail(LAGS + PRED_LEN))
    .reset_index(drop=True)
)

# Save training window for next incremental run
training_window = (
    train_df
    .groupby("province", group_keys=False)
    .apply(lambda g: g.sort_values("timestamp").tail(TRAIN_WINDOW_HOURS))
    .reset_index(drop=True)
)

# Keep only raw columns in context_tail / training_window (no target_ columns)
RAW_COLS = ["timestamp", "province", "latitude", "longitude",
            "us_aqi", "us_aqi_pm2_5", "us_aqi_pm10",
            "us_aqi_nitrogen_dioxide", "us_aqi_carbon_monoxide",
            "us_aqi_ozone", "us_aqi_sulphur_dioxide"]
context_tail    = context_tail[[c for c in RAW_COLS if c in context_tail.columns]]
training_window = training_window[[c for c in RAW_COLS if c in training_window.columns]]

joblib.dump({
    "models":                 models,
    "scaler":                 scaler,
    "label_encoder":          le,
    "features":               FEATURES,
    "target":                 TARGET,
    "seq_len":                SEQ_LEN,
    "pred_len":               PRED_LEN,
    "last_day_trained_until": last_day,
    "saved_at":               pd.Timestamp.now(tz="UTC").isoformat(),
    "context_tail":           context_tail,
    "training_window":        training_window,
}, MODEL_PATH)
print(f"All models saved to {MODEL_PATH}")
print(f"last_day_trained_until: {last_day}")

# ── Evaluation on test set ────────────────────────────────────────────────────
print("\nEvaluating on test set...")
all_preds, all_true = [], []

for h in tqdm(range(1, PRED_LEN + 1), desc="Evaluating horizons"):
    y_test_h = test_df[f"target_{h}"].values
    mask = ~np.isnan(y_test_h)
    preds_h = models[h].predict(X_test_base[mask])
    all_preds.append(preds_h)
    all_true.append(y_test_h[mask])

all_preds = np.concatenate(all_preds)
all_true  = np.concatenate(all_true)
overall_mae = np.mean(np.abs(all_preds - all_true))
print(f"Overall Test MAE: {overall_mae:.4f}")

# Per-horizon MAE breakdown
print("\nPer-horizon MAE:")
horizon_maes = {}
for h in range(1, PRED_LEN + 1):
    y_h  = test_df[f"target_{h}"].values
    mask = ~np.isnan(y_h)
    p_h  = models[h].predict(X_test_base[mask])
    horizon_maes[h] = np.mean(np.abs(p_h - y_h[mask]))
    if h % 12 == 0 or h == 1:
        print(f"  h={h:3d}h  MAE={horizon_maes[h]:.4f}")

print("haha9")

# ── Visualisation ─────────────────────────────────────────────────────────────
import matplotlib.pyplot as plt
import matplotlib.gridspec as gridspec

PLOT_PATH  = "/kaggle/working/evaluation_plots.png"
N_SHOW     = 300   # max time-steps shown per province in the timeline plot

PLOT_PROVINCES = ["HoChiMinh", "HaNoi", "DaNang"]  

print(f"\nPlotting provinces: {PLOT_PROVINCES}")

# ── Helper: build flat true/pred arrays for one province ─────────────────────
def get_province_arrays(province, n_show=N_SHOW):
    mask     = test_df["province"] == province
    prov_X   = X_test_base[mask.values]
    n_samp   = prov_X.shape[0]
    pred_mat = np.zeros((n_samp, PRED_LEN))
    true_mat = np.zeros((n_samp, PRED_LEN))
    for h in range(1, PRED_LEN + 1):
        true_mat[:, h - 1] = test_df.loc[mask, f"target_{h}"].values
        pred_mat[:, h - 1] = models[h].predict(prov_X)
    flat_true = true_mat.flatten()[:n_show]
    flat_pred = pred_mat.flatten()[:n_show]
    return flat_true, flat_pred

# ── Build figure: 1 row per province × 3 columns ─────────────────────────────
#   col 0 — timeline (GT vs Pred)
#   col 1 — scatter
#   col 2 — residual histogram
N_PROV  = len(PLOT_PROVINCES)
fig, axes = plt.subplots(
    N_PROV, 3,
    figsize=(21, 5.5 * N_PROV),
    squeeze=False,
)
fig.suptitle("LightGBM AQI Forecast — Ground Truth vs Prediction",
             fontsize=16, fontweight="bold", y=1.01)

COLORS = ["#2196F3", "#4CAF50", "#FF9800", "#E91E63",
          "#9C27B0", "#00BCD4", "#FF5722", "#8BC34A"]

for row, province in enumerate(PLOT_PROVINCES):
    color = COLORS[row % len(COLORS)]
    flat_true, flat_pred = get_province_arrays(province)
    residuals = flat_pred - flat_true
    mae_prov  = np.mean(np.abs(residuals))

    # ── Timeline ──────────────────────────────────────────────────────────────
    ax_ts = axes[row, 0]
    ax_ts.plot(flat_true, label="Ground Truth", color="#444444",
               linewidth=1.3, alpha=0.9)
    ax_ts.plot(flat_pred, label="Prediction",   color=color,
               linewidth=1.3, alpha=0.85, linestyle="--")
    ax_ts.set_title(f"{province}  — Timeline  (MAE = {mae_prov:.2f})", fontsize=11)
    ax_ts.set_xlabel("Time step"); ax_ts.set_ylabel("AQI")
    ax_ts.legend(fontsize=8); ax_ts.grid(True, alpha=0.3)

    # ── Scatter ───────────────────────────────────────────────────────────────
    ax_sc = axes[row, 1]
    ax_sc.scatter(flat_true, flat_pred, alpha=0.3, s=9, color=color)
    lim = [min(flat_true.min(), flat_pred.min()) - 5,
           max(flat_true.max(), flat_pred.max()) + 5]
    ax_sc.plot(lim, lim, "r--", linewidth=1.4, label="Perfect fit")
    ax_sc.set_xlim(lim); ax_sc.set_ylim(lim)
    ax_sc.set_title(f"{province}  — Scatter", fontsize=11)
    ax_sc.set_xlabel("Actual AQI"); ax_sc.set_ylabel("Predicted AQI")
    ax_sc.legend(fontsize=8); ax_sc.grid(True, alpha=0.3)

    # ── Residual histogram ────────────────────────────────────────────────────
    ax_res = axes[row, 2]
    ax_res.hist(residuals, bins=50, color=color, edgecolor="white", linewidth=0.4,
                alpha=0.85)
    ax_res.axvline(0,               color="#F44336", linestyle="--",
                   linewidth=1.4,   label="Zero error")
    ax_res.axvline(residuals.mean(), color="#333333", linestyle="-",
                   linewidth=1.4,   label=f"Mean = {residuals.mean():.2f}")
    ax_res.set_title(f"{province}  — Residuals", fontsize=11)
    ax_res.set_xlabel("Residual (Pred − True)"); ax_res.set_ylabel("Count")
    ax_res.legend(fontsize=8); ax_res.grid(True, alpha=0.3)

plt.tight_layout()
plt.savefig(PLOT_PATH, dpi=150, bbox_inches="tight")
plt.show()
print(f"\nEvaluation plots saved to {PLOT_PATH}")

# ── Forecast function ─────────────────────────────────────────────────────────
def forecast(province_name, latest_df=None):
    """
    Predict 72 future AQI values for a given province.
    latest_df: optionally pass in recent rows (default: uses test_df)
    """
    src = latest_df if latest_df is not None else test_df
    pid = le.transform([province_name])[0]

    hist = src[src["province"] == province_name].sort_values("timestamp").tail(1)
    if hist.empty:
        print(f"No data found for {province_name}")
        return None

    # Scale features, then append province_id
    base_scaled = scaler.transform(hist[FEATURES].values)          # (1, F)
    base_row    = np.column_stack([base_scaled, [[pid]]])           # (1, F+1)

    preds = [models[h].predict(base_row)[0] for h in range(1, PRED_LEN + 1)]

    print(f"\n--- {province_name} Forecast (next 72h) ---")
    print(f"  First 6h : {[round(p, 1) for p in preds[:6]]}")
    print(f"  24h      : {round(preds[23], 1)}")
    print(f"  48h      : {round(preds[47], 1)}")
    print(f"  72h      : {round(preds[71], 1)}")
    return preds

for p in ["HoChiMinh", "HaNoi", "DaNang"]:
    forecast(p)

# ── Save merged validation and test data for incremental learning ─────────────
print("\nMerging validation and test data for incremental learning...")
merged_df = pd.concat([val_df, test_df], ignore_index=True)
merged_df = merged_df.sort_values(["province", "timestamp"]).reset_index(drop=True)

# Select only necessary columns for incremental learning (exclude target columns and engineered features)
cols_to_save = ["timestamp", "province", "latitude", "longitude",
                "us_aqi", "us_aqi_pm2_5", "us_aqi_pm10",
                "us_aqi_nitrogen_dioxide", "us_aqi_carbon_monoxide",
                "us_aqi_ozone", "us_aqi_sulphur_dioxide"]

# Only keep columns that exist in the dataframe
merged_df_clean = merged_df[[col for col in cols_to_save if col in merged_df.columns]]

MERGED_PATH = "/kaggle/working/val_test_merged.csv"
merged_df_clean.to_csv(MERGED_PATH, index=False)
print(f"Merged data saved to: {MERGED_PATH}")
print(f"Data range: {merged_df_clean['timestamp'].min()} to {merged_df_clean['timestamp'].max()}")
print(f"Total rows: {len(merged_df_clean)}")