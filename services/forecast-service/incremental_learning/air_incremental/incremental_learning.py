import pandas as pd
import numpy as np
from sklearn.preprocessing import StandardScaler, LabelEncoder
from tqdm import tqdm
import lightgbm as lgb
import joblib
import warnings
import os
warnings.filterwarnings("ignore")

SEQ_LEN    = 24
PRED_LEN   = 168
DATA_PATH  = "/kaggle/input/datasets/vvvann/aqi-data/vietnam_aqi_cleaned.csv"
NEW_DATA_PATH = "/kaggle/input/datasets/vvvann/real-new-aqi-data/vietnam_air_quality_2025_2026_cleaned.csv"  
MODEL_INPUT_PATH  = "/kaggle/input/datasets/vvvann/real-old-data/lightgbm_aqi_models.joblib"
MERGED_DATA_PATH ="/kaggle/input/datasets/vvvann/real-old-data/val_test_merged.csv"

MODEL_OUTPUT_PATH = "/kaggle/working/incremental_lightgbm_aqi_models.joblib"    
CANARY_N_SAMPLES = 200

def compute_and_save_canaries(models: dict, train_df,X_train_base: np.ndarray, n_canaries:  int = 200,) -> dict:
    # ── Select tail rows (same 80/20 cut as weather version) ─────────────────
    cutoff_idx  = int(len(train_df) * 0.8)
    tail_idx    = np.arange(cutoff_idx, len(train_df))
 
    # Cap at n_canaries  (take evenly-spaced rows so we cover the full tail)
    if len(tail_idx) > n_canaries:
        tail_idx = tail_idx[
            np.linspace(0, len(tail_idx) - 1, n_canaries, dtype=int)
        ]
 
    X_canary = X_train_base[tail_idx]                           # (n, F+1)

    y_canary = np.stack(
        [train_df[f"target_{h}"].iloc[tail_idx].values for h in range(1, PRED_LEN + 1)],
        axis=1,
    ).astype(np.float32)                                         # (n, PRED_LEN)
 
    # ── Predict with every horizon model ──────────────────────────────────────
    pred_mat = np.stack(
        [models[h].predict(X_canary) for h in range(1, PRED_LEN + 1)],
        axis=1,
    ).astype(np.float32)                                         # (n, PRED_LEN)
 
    # ── Compute MAE — ignore NaN targets (same as training masks) ─────────────
    valid_mask     = ~np.isnan(y_canary)
    avg_canary_loss = np.mean(np.abs(pred_mat[valid_mask] - y_canary[valid_mask]))
 
    n_actual = len(tail_idx)
    print(f"  Canary loss recorded : {avg_canary_loss:.6f}  ({n_actual} samples)")
 
    return {
        "samples": {
            "X": X_canary,     # raw scaled+province_id matrix — ready to .predict()
            "y": y_canary,     # true future AQI values across all horizons
        },
        "expected_loss":  float(avg_canary_loss),
        "loss_tolerance": float(avg_canary_loss * 0.5),   # same ratio as weather ver.
        "n_samples":      n_actual,
    }
 
 
def verify_training_cutoff(
    model_path: str,
    strict:     bool = True,
) -> bool:
    if not os.path.exists(model_path):
        raise FileNotFoundError(f"Checkpoint not found: {model_path}")
 
    ckpt = joblib.load(model_path)
 
    proof = ckpt.get("canary_proof")
    if proof is None:
        msg = "No canary_proof found in checkpoint. Cannot verify training cutoff."
        if strict:
            raise RuntimeError(msg)
        print(f"[WARN] {msg}")
        return False
 
    last_ts   = ckpt.get("last_day_trained_until", "unknown")
    expected  = proof["expected_loss"]
    tolerance = proof["loss_tolerance"]
    X_c       = proof["samples"]["X"]     # (n, F+1)
    y_c       = proof["samples"]["y"]     # (n, PRED_LEN)
    models    = ckpt["models"]            # {h: LGBMRegressor}
 
    pred_mat = np.stack(
        [models[h].predict(X_c) for h in range(1, PRED_LEN + 1)],
        axis=1,
    ).astype(np.float32)                  # (n, PRED_LEN)
 
    valid_mask   = ~np.isnan(y_c)
    actual_loss  = np.mean(np.abs(pred_mat[valid_mask] - y_c[valid_mask]))
 
    passed = actual_loss <= (expected + tolerance)
 
    print(f"\n[Canary Verification]  last_day_trained_until = {last_ts}")
    print(f"  Expected loss : {expected:.6f}  (±{tolerance:.6f})")
    print(f"  Actual loss   : {actual_loss:.6f}")
    print(f"  Result        : {'✅ PASS' if passed else '❌ FAIL'}")
 
    if not passed:
        msg = (
            f"Canary verification FAILED. "
            f"Model MAE {actual_loss:.4f} >> expected {expected:.4f}. "
            f"last_day_trained_until={last_ts} may be incorrect or the "
            f"checkpoint was overwritten by a mismatched model."
        )
        if strict:
            raise RuntimeError(msg)
        print(f"[WARN] {msg}")
 
    return passed

LAGS = 72

def engineer_features(df: pd.DataFrame) -> pd.DataFrame:
    """Full feature engineering pipeline. Input df must have 'province',
    'timestamp', 'us_aqi', and the raw pollutant columns."""

    def clean_part(part):
        part = part.sort_values(["province", "timestamp"])
        part = (part
            .groupby("province", group_keys=False)
            .apply(lambda g: g.interpolate(method="linear").ffill().bfill())
        )
        return part.reset_index(drop=True)

    df = clean_part(df)

    # Time features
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

    # Lags
    for lag in range(1, LAGS + 1):
        df[f"aqi_lag_{lag}"] = df.groupby("province")["us_aqi"].shift(lag)

    # Rolling stats
    for window in [3, 6, 12, 24, 48, 72]:
        grp = df.groupby("province")["us_aqi"]
        df[f"aqi_roll_mean_{window}"] = grp.transform(
            lambda x: x.shift(1).rolling(window, min_periods=1).mean())
        df[f"aqi_roll_std_{window}"]  = grp.transform(
            lambda x: x.shift(1).rolling(window, min_periods=1).std().fillna(0))
        df[f"aqi_roll_max_{window}"]  = grp.transform(
            lambda x: x.shift(1).rolling(window, min_periods=1).max())
        df[f"aqi_roll_min_{window}"]  = grp.transform(
            lambda x: x.shift(1).rolling(window, min_periods=1).min())

    # Diffs
    df["aqi_diff_1"]  = df.groupby("province")["us_aqi"].diff(1)
    df["aqi_diff_3"]  = df.groupby("province")["us_aqi"].diff(3)
    df["aqi_diff_6"]  = df.groupby("province")["us_aqi"].diff(6)
    df["aqi_diff_24"] = df.groupby("province")["us_aqi"].diff(24)

    # Future targets
    for h in range(1, PRED_LEN + 1):
        df[f"target_{h}"] = df.groupby("province")["us_aqi"].shift(-h)

    return df.dropna().reset_index(drop=True)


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

def save_checkpoint(models, scaler, le, train_df, X_train_base, last_day_trained_until, raw_train_df, output_path=MODEL_OUTPUT_PATH):
    canary = compute_and_save_canaries(models, train_df, X_train_base, n_canaries=CANARY_N_SAMPLES)

    # Save the last LAGS+PRED_LEN raw rows per province so the next incremental
    # run can compute lags without reloading the old CSV at all.
    context_tail = (
        raw_train_df
        .groupby("province", group_keys=False)
        .apply(lambda g: g.sort_values("timestamp").tail(LAGS + PRED_LEN))
    ).reset_index(drop=True)

    joblib.dump({
        "models":        models,
        "scaler":        scaler,
        "label_encoder": le,
        "features":      FEATURES,
        "target":        TARGET,
        "seq_len":       SEQ_LEN,
        "pred_len":      PRED_LEN,
        "last_day_trained_until": last_day_trained_until,
        "canary_proof":  canary,
        "context_tail":  context_tail,   # ← lag context for next incremental run
    }, output_path)

    print(f"✅ Checkpoint saved → {output_path}")
    print(f"   last_day_trained_until : {last_day_trained_until}")
    print(f"   canary rows            : {canary['n_samples']}")

def load_checkpoint(path=MODEL_INPUT_PATH, run_canary=True):
    """
    Loads the checkpoint and optionally verifies the canary proof.
    Returns the dict or raises on canary failure.
    """
    if not os.path.exists(path):
        return None                    # first run — no checkpoint yet

    ckpt = joblib.load(path)
    print(f"📦 Checkpoint loaded from {path}")
    print(f"   last_day_trained_until : {ckpt.get('last_day_trained_until')}")

    if run_canary and "canary_proof" in ckpt:
        verify_training_cutoff(path)

    return ckpt


# ── Horizon buckets for grouped reporting ──────────────────────────────────────
HORIZON_BUCKETS = [
    ("1–24h   (Day 1)",   1,   24),
    ("25–48h  (Day 2)",  25,   48),
    ("49–72h  (Day 3)",  49,   72),
    ("73–120h (Days 4–5)", 73, 120),
    ("121–168h (Days 6–7)", 121, 168),
]


def evaluate_predictions(
    models: dict,
    test_df: pd.DataFrame,
    X_test_base: np.ndarray,
    le: LabelEncoder,
    n_sample_rows: int = 10,
) -> dict:
    """
    Full evaluation of model predictions vs ground truth on the test set.

    Prints:
      1. Overall MAE
      2. Per-horizon-bucket MAE  (Day 1 / Day 2 / … / Days 6-7)
      3. Per-province MAE        (sorted worst → best)
      4. Sample prediction table (first n_sample_rows rows, horizon 1 & 24)

    Returns a dict with arrays:
      {
        "per_horizon_mae": np.ndarray (PRED_LEN,),
        "overall_mae":     float,
      }
    """
    print("\n" + "=" * 60)
    print("  EVALUATION — Predictions vs Ground Truth")
    print("=" * 60)

    # ── 1. Collect predictions for every horizon ───────────────────────────────
    per_horizon_preds = {}   # h -> 1-D array of predictions
    per_horizon_true  = {}   # h -> 1-D array of ground truth
    per_horizon_idx   = {}   # h -> row indices that were valid (not NaN)

    for h in tqdm(range(1, PRED_LEN + 1), desc="  Evaluating horizons"):
        y_h   = test_df[f"target_{h}"].values
        mask  = ~np.isnan(y_h)
        preds = models[h].predict(X_test_base[mask])
        per_horizon_preds[h] = preds
        per_horizon_true[h]  = y_h[mask]
        per_horizon_idx[h]   = np.where(mask)[0]

    # ── 2. Overall MAE ─────────────────────────────────────────────────────────
    all_preds = np.concatenate(list(per_horizon_preds.values()))
    all_true  = np.concatenate(list(per_horizon_true.values()))
    overall_mae = float(np.mean(np.abs(all_preds - all_true)))
    print(f"\n  Overall Test MAE : {overall_mae:.4f}")

    # ── 3. Per-horizon MAE array ───────────────────────────────────────────────
    per_horizon_mae = np.array([
        float(np.mean(np.abs(per_horizon_preds[h] - per_horizon_true[h])))
        for h in range(1, PRED_LEN + 1)
    ])

    # ── 4. Horizon-bucket summary ──────────────────────────────────────────────
    print("\n  MAE by Forecast Horizon:")
    print(f"  {'Bucket':<26}  {'MAE':>8}  {'vs Overall':>12}")
    print("  " + "-" * 50)
    for label, h_start, h_end in HORIZON_BUCKETS:
        bucket_mae = float(np.mean(per_horizon_mae[h_start - 1: h_end]))
        delta = bucket_mae - overall_mae
        sign  = "+" if delta >= 0 else ""
        print(f"  {label:<26}  {bucket_mae:>8.4f}  {sign}{delta:>+10.4f}")

    # ── 5. Per-province MAE ────────────────────────────────────────────────────
    province_col = test_df["province_id"].values
    province_names = le.classes_

    province_errors = {}   # province_name -> list of |pred - true|
    for h in range(1, PRED_LEN + 1):
        valid_idx = per_horizon_idx[h]
        abs_err   = np.abs(per_horizon_preds[h] - per_horizon_true[h])
        for i, err in zip(valid_idx, abs_err):
            pid   = province_col[i]
            pname = province_names[pid]
            province_errors.setdefault(pname, []).append(err)

    prov_mae = {p: float(np.mean(errs)) for p, errs in province_errors.items()}
    prov_sorted = sorted(prov_mae.items(), key=lambda x: x[1], reverse=True)

    print(f"\n  MAE by Province (worst → best):")
    print(f"  {'Province':<25}  {'MAE':>8}")
    print("  " + "-" * 36)
    for pname, pmae in prov_sorted:
        marker = " ⚠️" if pmae > overall_mae * 1.3 else ""
        print(f"  {pname:<25}  {pmae:>8.4f}{marker}")

    # ── 6. Sample prediction table (horizon 1 and horizon 24) ─────────────────
    print(f"\n  Sample predictions vs ground truth  (first {n_sample_rows} test rows):")
    print(f"  {'Row':>4}  {'Province':<20}  {'Timestamp':<20}  "
          f"{'Pred h+1':>9}  {'True h+1':>9}  {'Err h+1':>8}  "
          f"{'Pred h+24':>10}  {'True h+24':>10}  {'Err h+24':>9}")
    print("  " + "-" * 110)

    # Find rows that are valid for both h=1 and h=24
    mask_h1  = ~np.isnan(test_df["target_1"].values)
    mask_h24 = ~np.isnan(test_df["target_24"].values)
    valid_both = np.where(mask_h1 & mask_h24)[0]
    sample_idx = valid_both[:n_sample_rows]

    preds_h1  = models[1].predict(X_test_base[sample_idx])
    true_h1   = test_df["target_1"].values[sample_idx]
    preds_h24 = models[24].predict(X_test_base[sample_idx])
    true_h24  = test_df["target_24"].values[sample_idx]

    for i, row_i in enumerate(sample_idx):
        row    = test_df.iloc[row_i]
        pname  = province_names[int(row["province_id"])]
        ts     = str(row["timestamp"])[:19]
        p1, t1 = preds_h1[i],  true_h1[i]
        p24,t24= preds_h24[i], true_h24[i]
        print(f"  {i+1:>4}  {pname:<20}  {ts:<20}  "
              f"{p1:>9.2f}  {t1:>9.2f}  {abs(p1-t1):>8.2f}  "
              f"{p24:>10.2f}  {t24:>10.2f}  {abs(p24-t24):>9.2f}")

    # ── 7. Error distribution summary ─────────────────────────────────────────
    print("\n  Error Distribution (all horizons):")
    abs_all = np.abs(all_preds - all_true)
    for pct in [25, 50, 75, 90, 95]:
        print(f"    P{pct:2d} : {np.percentile(abs_all, pct):.4f}")
    print(f"    Mean : {overall_mae:.4f}")
    print(f"    Std  : {np.std(abs_all):.4f}")

    print("=" * 60)

    return {
        "overall_mae":     overall_mae,
        "per_horizon_mae": per_horizon_mae,
        "province_mae":    prov_mae,
    }


def incremental_train(data_path: str = DATA_PATH, new_data_path: str = NEW_DATA_PATH, model_path: str = MODEL_INPUT_PATH, 
                      output_path: str = MODEL_OUTPUT_PATH,final_fit: bool = False):
    ckpt = load_checkpoint(model_path)  
    is_first_run = ckpt is None

    if is_first_run:
        print("No checkpoint found — running full initial training on merged data.")
        last_cutoff = pd.Timestamp.min
    else:
        last_cutoff = ckpt["last_day_trained_until"]
        print(f"Incremental run — training on data after {last_cutoff}")

    # ── Load data ──────────────────────────────────────────────────────────────
    if is_first_run or new_data_path is None:
        print(f"Loading data from: {data_path}")
        raw = pd.read_csv(data_path)
        raw["timestamp"] = pd.to_datetime(raw["timestamp"])
        raw = raw.sort_values(["province", "timestamp"]).reset_index(drop=True)
        
        if not is_first_run:
            buffer_start = last_cutoff - pd.Timedelta(hours=LAGS + PRED_LEN)
            raw = raw[raw["timestamp"] >= buffer_start].copy()
            new_df = raw[raw["timestamp"] > last_cutoff].copy()
            context_df = raw[raw["timestamp"] <= last_cutoff].copy()
        else:
            new_df = raw.copy()
            context_df = pd.DataFrame()
    else:
        print(f"Loading NEW data from: {new_data_path}")
        new_df = pd.read_csv(new_data_path)
        new_df["timestamp"] = pd.to_datetime(new_df["timestamp"])
        new_df = new_df.sort_values(["province", "timestamp"]).reset_index(drop=True)
        
        if len(new_df) == 0:
            print("⚠️  No new data found. Skipping update.")
            return ckpt
        
        print(f"  New rows: {len(new_df):,} (from {new_df['timestamp'].min()} to {new_df['timestamp'].max()})")
        
        if "context_tail" in ckpt:
            print("Loading lag context from checkpoint (no old CSV needed).")
            context_df = ckpt["context_tail"].copy()
        else:
            print(f"[WARN] context_tail missing in checkpoint — falling back to: {data_path}")
            df_old = pd.read_csv(data_path)
            df_old["timestamp"] = pd.to_datetime(df_old["timestamp"])
            df_old = df_old.sort_values(["province", "timestamp"]).reset_index(drop=True)
            context_df = (
                df_old[df_old["timestamp"] <= last_cutoff]
                .groupby("province", group_keys=False)
                .apply(lambda g: g.sort_values("timestamp").tail(LAGS + PRED_LEN))
            ).copy()

    # Combine context + new data for feature engineering
    if len(context_df) > 0:
        combined_df = pd.concat([context_df, new_df], ignore_index=True)
        combined_df = combined_df.sort_values(["province", "timestamp"]).reset_index(drop=True)
    else:
        combined_df = new_df.copy()

    # ── Feature engineering ────────────────────────────────────────────────────
    df = engineer_features(combined_df)

    # Keep only truly new data for training (after feature engineering)
    if not is_first_run:
        df = df[df["timestamp"] > last_cutoff].copy()

    if is_first_run:
        le = LabelEncoder()
        scaler = StandardScaler()
    else:
        le = ckpt["label_encoder"]
        scaler = ckpt["scaler"]

    # Handle provinces
    if is_first_run:
        df["province_id"] = le.fit_transform(df["province"])
    else:
        unknown = set(df["province"].unique()) - set(le.classes_)
        if unknown:
            print(f"[WARN] Unknown provinces dropped: {unknown}")
            df = df[~df["province"].isin(unknown)]
        if len(df) == 0:
            print("⚠️  No valid provinces found. Skipping update.")
            return ckpt
        df["province_id"] = le.transform(df["province"])

    # ── Train/Val/Test split ───────────────────────────────────────────────────
    if is_first_run:
        split_val  = "2025-09-01"
        split_test = "2025-11-01"
        train_df = df[df["timestamp"] < split_val].copy()
        val_df   = df[(df["timestamp"] >= split_val) & (df["timestamp"] < split_test)].copy()
        test_df  = df[df["timestamp"] >= split_test].copy()
    else:
        train_parts, val_parts, test_parts = [], [], []
        for pid, sub in df.groupby("province_id"):
            sub = sub.sort_values("timestamp")
            n   = len(sub)
            cut_train = max(int(n * 0.70), 1)
            cut_val   = max(int(n * 0.85), cut_train + 1)

            train_sub = sub.iloc[:cut_train]
            val_sub   = sub.iloc[max(0, cut_train - LAGS): cut_val]   # context overlap for lags
            test_sub  = sub.iloc[max(0, cut_val - LAGS):]             # context overlap for lags

            train_parts.append(train_sub)
            if len(val_sub) > 0:
                val_parts.append(val_sub)
            if len(test_sub) > 0:
                test_parts.append(test_sub)

        train_df = pd.concat(train_parts).reset_index(drop=True) if train_parts else pd.DataFrame()
        val_df   = pd.concat(val_parts).reset_index(drop=True)   if val_parts  else pd.DataFrame()
        test_df  = pd.concat(test_parts).reset_index(drop=True)  if test_parts else pd.DataFrame()

    if final_fit:
        train_df = df.copy()       # train on everything
        val_df   = df.copy()       # early stopping still needs val — reuse train
        test_df  = pd.DataFrame()  # no test set
        print("  [final_fit] Training on 100% of new data (no test holdout).")

    if len(train_df) == 0:
        print("⚠️  No training rows found. Nothing to update.")
        return ckpt

    print(f"   Training rows : {len(train_df):,}")
    print(f"   Val rows      : {len(val_df):,}")
    print(f"   Test rows     : {len(test_df):,}")

    if is_first_run:
        X_train_scaled = scaler.fit_transform(train_df[FEATURES])
    else:
        X_train_scaled = scaler.transform(train_df[FEATURES])

    X_val_scaled  = scaler.transform(val_df[FEATURES])
    X_test_scaled = scaler.transform(test_df[FEATURES])

    X_train_base = np.column_stack([X_train_scaled, train_df["province_id"].values])
    X_val_base   = np.column_stack([X_val_scaled,   val_df["province_id"].values])
    X_test_base  = np.column_stack([X_test_scaled,  test_df["province_id"].values])
    CAT_FEATURE_IDX = X_train_base.shape[1] - 1

    existing_models = {} if is_first_run else ckpt["models"]
    models = {}

    print(f"\n{'Full training' if is_first_run else 'Incremental update'} "
          f"— {PRED_LEN} horizons...")

    for h in range(1, PRED_LEN + 1):
        y_tr = train_df[f"target_{h}"].values
        y_va = val_df[f"target_{h}"].values
        mask_tr = ~np.isnan(y_tr)
        mask_va = ~np.isnan(y_va)

        model_h = lgb.LGBMRegressor(
            objective       = "mae",
            n_estimators    = 3000 if is_first_run else 500,
            learning_rate   = 0.02,
            num_leaves      = 127,
            max_depth       = 8,
            min_child_samples=20,
            subsample       = 0.8,
            subsample_freq  = 1,
            colsample_bytree= 0.7,
            reg_alpha       = 0.1,
            reg_lambda      = 0.1,
            n_jobs          = -1,
            random_state    = 42,
            verbose         = -1,
        )

        fit_kwargs = dict(
            eval_set           = [(X_val_base[mask_va], y_va[mask_va])],
            categorical_feature= [CAT_FEATURE_IDX],
            callbacks          = [
                lgb.early_stopping(150, verbose=False),
                lgb.log_evaluation(0),
            ],
        )

        if not is_first_run and h in existing_models:
            fit_kwargs["init_model"] = existing_models[h]

        model_h.fit(X_train_base[mask_tr], y_tr[mask_tr], **fit_kwargs)
        models[h] = model_h

        if h % 10 == 0 or h == 1:
            print(f"  {'trained' if is_first_run else 'updated'} horizon "
                  f"{h:3d}/{PRED_LEN}")

    new_last_day = (
        new_df["timestamp"].max() if not is_first_run 
        else train_df["timestamp"].max()               
    )
    print(f"\n✅ All horizons done. New last_day_trained_until = {new_last_day}")

    save_checkpoint(
        models                 = models,
        scaler                 = scaler,
        le                     = le,
        train_df               = train_df,
        X_train_base           = X_train_base,
        last_day_trained_until = new_last_day,
        raw_train_df           = combined_df,
        output_path            = output_path,
    )

    # ── Full evaluation on the held-out test set ───────────────────────────────
    if len(test_df) > 0:
        eval_results = evaluate_predictions(
            models      = models,
            test_df     = test_df,
            X_test_base = X_test_base,
            le          = le,
            n_sample_rows = 10,
        )
    else:
        print("⚠️  Test set is empty — skipping evaluation.")

    return models

def forecast(province_name, latest_df, ckpt):
    le, scaler, models = ckpt["label_encoder"], ckpt["scaler"], ckpt["models"]
    pid  = le.transform([province_name])[0]
    hist = latest_df[latest_df["province"] == province_name].sort_values("timestamp").tail(1)
    if hist.empty:
        print(f"No data found for {province_name}")
        return None

    base_scaled = scaler.transform(hist[FEATURES].values)
    base_row    = np.column_stack([base_scaled, [[pid]]])
    preds = [models[h].predict(base_row)[0] for h in range(1, ckpt["pred_len"] + 1)]

    print(f"\n--- {province_name} Forecast (next {ckpt['pred_len']}h) ---")
    print(f"  First 6h : {[round(p,1) for p in preds[:6]]}")
    print(f"  24h      : {round(preds[23], 1)}")
    print(f"  48h      : {round(preds[47], 1)}")
    print(f"  72h      : {round(preds[71], 1)}")
    return preds

if __name__ == "__main__":

    models = incremental_train(data_path=DATA_PATH, new_data_path=MERGED_DATA_PATH, model_path=MODEL_INPUT_PATH, output_path=MODEL_OUTPUT_PATH,final_fit=False)
    
    models = incremental_train(data_path=DATA_PATH, new_data_path=NEW_DATA_PATH, model_path=MODEL_OUTPUT_PATH, output_path=MODEL_OUTPUT_PATH,final_fit=False)
    
    # After training, load the freshly saved checkpoint from working dir for verification/forecast
    saved_path = MODEL_OUTPUT_PATH if os.path.exists(MODEL_OUTPUT_PATH) else MODEL_INPUT_PATH
    ckpt = load_checkpoint(path=saved_path, run_canary=True)
    if ckpt is None:
        print("No checkpoint loaded.")
        exit(1)
    
    # For forecasting, use the new data if available, else use original data
    forecast_data_path = NEW_DATA_PATH if os.path.exists(NEW_DATA_PATH) else DATA_PATH
    raw = pd.read_csv(forecast_data_path)
    raw["timestamp"] = pd.to_datetime(raw["timestamp"])
    df_fe = engineer_features(raw)
    
    for p in ["HoChiMinh", "HaNoi", "DaNang"]:
        forecast(p, df_fe, ckpt)