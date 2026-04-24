import pandas as pd
import numpy as np
from sklearn.preprocessing import StandardScaler, LabelEncoder
from tqdm import tqdm
import lightgbm as lgb
import joblib
import warnings
import os
from pathlib import Path
warnings.filterwarnings("ignore")

# ═════════════════════════════════════════════════════════════════════════════
# DATABASE CONFIGURATION
# Reads from the same env vars your docker-compose sets.
# ═════════════════════════════════════════════════════════════════════════════
DB_HOST     = os.environ.get("DB_HOST",     "forecast-db")
DB_PORT     = os.environ.get("DB_PORT",     "5432")
DB_NAME     = os.environ.get("DB_NAME",     "forecast_db")
DB_USER     = os.environ.get("DB_USER",     "forecast_user")
DB_PASSWORD = os.environ.get("DB_PASSWORD", "forecast_password")

# Table name — override with env var if needed
AQI_TABLE = os.environ.get("AQI_TABLE", "air_quality_data")

# ── File paths (model / checkpoint only — data now comes from DB) ─────────
AIR_INCREMENTAL_DIR = Path(__file__).resolve().parent
MODEL_DIR = Path(
    os.environ.get("AIR_MODEL_DIR", AIR_INCREMENTAL_DIR / "models")
).resolve()
LATEST_MODEL_ALIAS = MODEL_DIR / "latest.joblib"
MODEL_BASENAME = os.environ.get("AIR_MODEL_BASENAME", "incremental_lightgbm_aqi_models")
VERSIONED_MODEL_PREFIX = os.environ.get(
    "AIR_VERSIONED_MODEL_PREFIX",
    f"new_{MODEL_BASENAME}",
)
MODEL_INPUT_PATH = os.environ.get("MODEL_INPUT_PATH")
MODEL_OUTPUT_PATH = os.environ.get("MODEL_OUTPUT_PATH")

SEQ_LEN  = 24
PRED_LEN = 168
LAGS     = 72
CANARY_N_SAMPLES = 200
TRAIN_WINDOW_HOURS = 720

# Columns the pipeline needs from the DB.
# The air_quality_data table already uses "timestamp" and "province" so
# no column renaming is needed (unlike the weather table).
PIPELINE_COLUMNS = [
    "timestamp", "province", "latitude", "longitude",
    "us_aqi", "us_aqi_pm2_5", "us_aqi_pm10",
    "us_aqi_nitrogen_dioxide", "us_aqi_carbon_monoxide",
    "us_aqi_ozone", "us_aqi_sulphur_dioxide",
]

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


def ensure_model_dir() -> Path:
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    return MODEL_DIR


def _candidate_model_paths():
    model_dir = ensure_model_dir()
    versioned_models = sorted(
        model_dir.glob(f"{VERSIONED_MODEL_PREFIX}_*.joblib"),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )
    base_models = sorted(
        model_dir.glob(f"{MODEL_BASENAME}*.joblib"),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )

    return [
        LATEST_MODEL_ALIAS,
        *versioned_models,
        *base_models,
    ]


def get_latest_checkpoint_path(raise_if_missing: bool = True):
    explicit_path = MODEL_INPUT_PATH
    if explicit_path:
        candidate = Path(explicit_path).expanduser().resolve()
        if candidate.exists():
            return candidate
        if raise_if_missing:
            raise FileNotFoundError(f"MODEL_INPUT_PATH does not exist: {candidate}")
        return None

    for candidate in _candidate_model_paths():
        if candidate.exists():
            return candidate

    if raise_if_missing:
        raise FileNotFoundError(
            f"No AQI checkpoint found in {MODEL_DIR}. "
            f"Checked {LATEST_MODEL_ALIAS.name}, "
            f"{VERSIONED_MODEL_PREFIX}_*.joblib, and {MODEL_BASENAME}*.joblib."
        )
    return None


def build_versioned_output_path(training_day=None) -> Path:
    if MODEL_OUTPUT_PATH:
        return Path(MODEL_OUTPUT_PATH).expanduser().resolve()

    model_dir = ensure_model_dir()
    if training_day is None:
        training_day = pd.Timestamp.now(tz="UTC")

    training_day = pd.Timestamp(training_day)
    version = training_day.strftime("%Y-%m-%d")
    return model_dir / f"{VERSIONED_MODEL_PREFIX}_{version}.joblib"


# ═════════════════════════════════════════════════════════════════════════════
# DATABASE HELPERS
# ═════════════════════════════════════════════════════════════════════════════

def get_db_engine():
    """
    Build a SQLAlchemy engine from DB_* environment variables.
    Requires: pip install sqlalchemy psycopg2-binary
    """
    try:
        from sqlalchemy import create_engine
    except ImportError as e:
        raise ImportError(
            "sqlalchemy is required for DB access. "
            "Install with: pip install sqlalchemy psycopg2-binary"
        ) from e

    url = (
        f"postgresql+psycopg2://{DB_USER}:{DB_PASSWORD}"
        f"@{DB_HOST}:{DB_PORT}/{DB_NAME}"
    )
    return create_engine(url, pool_pre_ping=True)


def load_aqi_from_db(
    after_ts=None,
    up_to_ts=None,
    provinces=None,
    table: str = AQI_TABLE,
) -> pd.DataFrame:
    """
    Load AQI rows from PostgreSQL and return a DataFrame ready for the pipeline.

    The air_quality_data table already uses 'timestamp' and 'province' so no
    column renaming is needed.

    Parameters
    ----------
    after_ts  : timestamp-like, optional
        Return only rows with timestamp STRICTLY AFTER this value.
        Pass `last_day_trained_until` to fetch only new data.
    up_to_ts  : timestamp-like, optional
        Return only rows with timestamp <= this value.
    provinces : list[str], optional
        Restrict to these province names.
    table     : str
        Table name (default: AQI_TABLE env-var or "air_quality_data").
    """
    from sqlalchemy import text

    engine = get_db_engine()

    conditions = []
    params: dict = {}

    if after_ts is not None:
        conditions.append("timestamp > :after_ts")
        params["after_ts"] = pd.Timestamp(after_ts)

    if up_to_ts is not None:
        conditions.append("timestamp <= :up_to_ts")
        params["up_to_ts"] = pd.Timestamp(up_to_ts)

    if provinces is not None and len(provinces) > 0:
        conditions.append("province = ANY(:provinces)")
        params["provinces"] = list(provinces)

    where = f"WHERE {' AND '.join(conditions)}" if conditions else ""

    # Select only the columns the pipeline needs — future extra columns in
    # the table are ignored automatically.
    cols  = ", ".join(PIPELINE_COLUMNS)
    query = text(
        f"SELECT {cols} FROM {table} {where} ORDER BY province, timestamp"
    )

    with engine.connect() as conn:
        df = pd.read_sql(query, conn, params=params)

    if df.empty:
        return df

    df["timestamp"] = pd.to_datetime(df["timestamp"])
    df = df.sort_values(["province", "timestamp"]).reset_index(drop=True)
    return df


def load_context_from_db(
    last_ts,
    n_rows: int = LAGS + PRED_LEN,
    table: str = AQI_TABLE,
) -> pd.DataFrame:
    """
    Load the last `n_rows` rows per province that fall on or before `last_ts`.

    Used as the lag context prefix when `context_tail` is missing from the
    checkpoint.  A window function keeps the query efficient — only a small
    slice of the table is transferred.

    Parameters
    ----------
    last_ts : timestamp-like   Upper bound (inclusive).
    n_rows  : int              Rows per province (default: LAGS + PRED_LEN = 240).
    table   : str              Table name.
    """
    from sqlalchemy import text

    engine = get_db_engine()
    cols   = ", ".join(PIPELINE_COLUMNS)

    query = text(f"""
        SELECT {cols}
        FROM (
            SELECT *,
                   ROW_NUMBER() OVER (
                       PARTITION BY province
                       ORDER BY timestamp DESC
                   ) AS rn
            FROM {table}
            WHERE timestamp <= :last_ts
        ) ranked
        WHERE rn <= :n_rows
        ORDER BY province, timestamp
    """)

    with engine.connect() as conn:
        df = pd.read_sql(
            query, conn,
            params={"last_ts": pd.Timestamp(last_ts), "n_rows": n_rows}
        )

    if df.empty:
        return df

    df = df.drop(columns=["rn"], errors="ignore")
    df["timestamp"] = pd.to_datetime(df["timestamp"])
    df = df.sort_values(["province", "timestamp"]).reset_index(drop=True)
    return df


# ═════════════════════════════════════════════════════════════════════════════
# CANARY / VERIFICATION  (unchanged)
# ═════════════════════════════════════════════════════════════════════════════

def compute_and_save_canaries(
    models: dict,
    train_df,
    X_train_base: np.ndarray,
    n_canaries: int = 200,
) -> dict:
    cutoff_idx = int(len(train_df) * 0.8)
    tail_idx   = np.arange(cutoff_idx, len(train_df))

    if len(tail_idx) > n_canaries:
        tail_idx = tail_idx[
            np.linspace(0, len(tail_idx) - 1, n_canaries, dtype=int)
        ]

    X_canary = X_train_base[tail_idx]
    y_canary = np.stack(
        [train_df[f"target_{h}"].iloc[tail_idx].values for h in range(1, PRED_LEN + 1)],
        axis=1,
    ).astype(np.float32)

    pred_mat = np.stack(
        [models[h].predict(X_canary) for h in range(1, PRED_LEN + 1)],
        axis=1,
    ).astype(np.float32)

    valid_mask      = ~np.isnan(y_canary)
    avg_canary_loss = np.mean(np.abs(pred_mat[valid_mask] - y_canary[valid_mask]))
    n_actual        = len(tail_idx)

    print(f"  Canary loss recorded : {avg_canary_loss:.6f}  ({n_actual} samples)")

    return {
        "samples": {"X": X_canary, "y": y_canary},
        "expected_loss":  float(avg_canary_loss),
        "loss_tolerance": float(avg_canary_loss * 0.5),
        "n_samples":      n_actual,
    }


def verify_training_cutoff(model_path: str, strict: bool = True) -> bool:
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
    X_c       = proof["samples"]["X"]
    y_c       = proof["samples"]["y"]
    models    = ckpt["models"]

    pred_mat = np.stack(
        [models[h].predict(X_c) for h in range(1, PRED_LEN + 1)],
        axis=1,
    ).astype(np.float32)

    valid_mask  = ~np.isnan(y_c)
    actual_loss = np.mean(np.abs(pred_mat[valid_mask] - y_c[valid_mask]))
    passed      = actual_loss <= (expected + tolerance)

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


# ═════════════════════════════════════════════════════════════════════════════
# FEATURE ENGINEERING  (unchanged)
# ═════════════════════════════════════════════════════════════════════════════

def engineer_features(df: pd.DataFrame, is_training: bool = True) -> pd.DataFrame:
    """Full feature engineering pipeline. Input df must have 'province',
    'timestamp', 'us_aqi', and the raw pollutant columns."""
    def clean_part(part):
        part = part.sort_values(["province", "timestamp"]).reset_index(drop=True)
        chunks = []
        for _, g in part.groupby("province", sort=False):
            num_cols = g.select_dtypes(include="number").columns
            g[num_cols] = g[num_cols].interpolate(method="linear").ffill().bfill()
            chunks.append(g)
        return pd.concat(chunks).reset_index(drop=True)

    df = clean_part(df)

    assert "province" in df.columns, (
        "clean_part dropped 'province'. Columns present: "
        + str(df.columns.tolist())
    )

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

    for lag in range(1, LAGS + 1):
        df[f"aqi_lag_{lag}"] = df.groupby("province")["us_aqi"].shift(lag)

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

    df["aqi_diff_1"]  = df.groupby("province")["us_aqi"].diff(1)
    df["aqi_diff_3"]  = df.groupby("province")["us_aqi"].diff(3)
    df["aqi_diff_6"]  = df.groupby("province")["us_aqi"].diff(6)
    df["aqi_diff_24"] = df.groupby("province")["us_aqi"].diff(24)

    for h in range(1, PRED_LEN + 1):
        df[f"target_{h}"] = df.groupby("province")["us_aqi"].shift(-h)

    if is_training:
        return df.dropna(subset=FEATURES).reset_index(drop=True)
    else:
        return df.reset_index(drop=True)


# ═════════════════════════════════════════════════════════════════════════════
# CHECKPOINT HELPERS  (unchanged)
# ═════════════════════════════════════════════════════════════════════════════

def save_checkpoint(
    models, scaler, le, train_df, X_train_base,
    last_day_trained_until, raw_train_df,
    output_path=MODEL_OUTPUT_PATH,
):
    output_path = Path(output_path).resolve() if output_path else build_versioned_output_path()
    ensure_model_dir()

    canary = compute_and_save_canaries(
        models, train_df, X_train_base, n_canaries=CANARY_N_SAMPLES
    )

    # Save lag context so the next incremental run needs no extra DB query
    context_tail = (
        raw_train_df
        .groupby("province", group_keys=False)
        .apply(lambda g: g.sort_values("timestamp").tail(LAGS + PRED_LEN))
    ).reset_index(drop=True)

    training_window = (
        raw_train_df
        .groupby("province", group_keys=False)
        .apply(lambda g: g.sort_values("timestamp").tail(TRAIN_WINDOW_HOURS))
    ).reset_index(drop=True)

    payload = {
        "models":                 models,
        "scaler":                 scaler,
        "label_encoder":          le,
        "features":               FEATURES,
        "target":                 TARGET,
        "seq_len":                SEQ_LEN,
        "pred_len":               PRED_LEN,
        "last_day_trained_until": last_day_trained_until,
        "saved_at":               pd.Timestamp.now(tz="UTC").isoformat(),
        "model_version":          output_path.stem,
        "canary_proof":           canary,
        "context_tail":           context_tail,
        "training_window": training_window,
    }
    joblib.dump(payload, output_path)
    joblib.dump(payload, LATEST_MODEL_ALIAS)

    print(f"✅ Checkpoint saved → {output_path}")
    print(f"   latest alias            : {LATEST_MODEL_ALIAS}")
    print(f"   last_day_trained_until : {last_day_trained_until}")
    print(f"   canary rows            : {canary['n_samples']}")
    return output_path


def load_checkpoint(path=None, run_canary=True):
    """Loads the checkpoint and optionally verifies the canary proof."""
    if path is None:
        path = get_latest_checkpoint_path(raise_if_missing=False)
    else:
        path = Path(path).expanduser().resolve()

    if path is None or not path.exists():
        return None

    ckpt = joblib.load(path)
    print(f"📦 Checkpoint loaded from {path}")
    print(f"   last_day_trained_until : {ckpt.get('last_day_trained_until')}")

    if run_canary and "canary_proof" in ckpt:
        verify_training_cutoff(path)

    return ckpt


# ═════════════════════════════════════════════════════════════════════════════
# EVALUATION  (unchanged)
# ═════════════════════════════════════════════════════════════════════════════

HORIZON_BUCKETS = [
    ("1–24h   (Day 1)",      1,   24),
    ("25–48h  (Day 2)",     25,   48),
    ("49–72h  (Day 3)",     49,   72),
    ("73–120h (Days 4–5)",  73,  120),
    ("121–168h (Days 6–7)", 121, 168),
]


def evaluate_predictions(
    models: dict,
    test_df: pd.DataFrame,
    X_test_base: np.ndarray,
    le: LabelEncoder,
    n_sample_rows: int = 10,
) -> dict:
    print("\n" + "=" * 60)
    print("  EVALUATION — Predictions vs Ground Truth")
    print("=" * 60)

    per_horizon_preds = {}
    per_horizon_true  = {}
    per_horizon_idx   = {}

    for h in tqdm(range(1, PRED_LEN + 1), desc="  Evaluating horizons"):
        y_h   = test_df[f"target_{h}"].values
        mask  = ~np.isnan(y_h)
        preds = models[h].predict(X_test_base[mask])
        per_horizon_preds[h] = preds
        per_horizon_true[h]  = y_h[mask]
        per_horizon_idx[h]   = np.where(mask)[0]

    all_preds   = np.concatenate(list(per_horizon_preds.values()))
    all_true    = np.concatenate(list(per_horizon_true.values()))
    overall_mae = float(np.mean(np.abs(all_preds - all_true)))
    print(f"\n  Overall Test MAE : {overall_mae:.4f}")

    per_horizon_mae = np.array([
        float(np.mean(np.abs(per_horizon_preds[h] - per_horizon_true[h])))
        for h in range(1, PRED_LEN + 1)
    ])

    print("\n  MAE by Forecast Horizon:")
    print(f"  {'Bucket':<26}  {'MAE':>8}  {'vs Overall':>12}")
    print("  " + "-" * 50)
    for label, h_start, h_end in HORIZON_BUCKETS:
        bucket_mae = float(np.mean(per_horizon_mae[h_start - 1: h_end]))
        delta = bucket_mae - overall_mae
        sign  = "+" if delta >= 0 else ""
        print(f"  {label:<26}  {bucket_mae:>8.4f}  {sign}{delta:>+10.4f}")

    province_col    = test_df["province_id"].values
    province_names  = le.classes_
    province_errors = {}

    for h in range(1, PRED_LEN + 1):
        valid_idx = per_horizon_idx[h]
        abs_err   = np.abs(per_horizon_preds[h] - per_horizon_true[h])
        for i, err in zip(valid_idx, abs_err):
            pid   = province_col[i]
            pname = province_names[pid]
            province_errors.setdefault(pname, []).append(err)

    prov_mae    = {p: float(np.mean(errs)) for p, errs in province_errors.items()}
    prov_sorted = sorted(prov_mae.items(), key=lambda x: x[1], reverse=True)

    print(f"\n  MAE by Province (worst → best):")
    print(f"  {'Province':<25}  {'MAE':>8}")
    print("  " + "-" * 36)
    for pname, pmae in prov_sorted:
        marker = " ⚠️" if pmae > overall_mae * 1.3 else ""
        print(f"  {pname:<25}  {pmae:>8.4f}{marker}")

    print(f"\n  Sample predictions vs ground truth  (first {n_sample_rows} test rows):")
    print(f"  {'Row':>4}  {'Province':<20}  {'Timestamp':<20}  "
          f"{'Pred h+1':>9}  {'True h+1':>9}  {'Err h+1':>8}  "
          f"{'Pred h+24':>10}  {'True h+24':>10}  {'Err h+24':>9}")
    print("  " + "-" * 110)

    mask_h1    = ~np.isnan(test_df["target_1"].values)
    mask_h24   = ~np.isnan(test_df["target_24"].values)
    valid_both = np.where(mask_h1 & mask_h24)[0]
    sample_idx = valid_both[:n_sample_rows]

    preds_h1  = models[1].predict(X_test_base[sample_idx])
    true_h1   = test_df["target_1"].values[sample_idx]
    preds_h24 = models[24].predict(X_test_base[sample_idx])
    true_h24  = test_df["target_24"].values[sample_idx]

    for i, row_i in enumerate(sample_idx):
        row   = test_df.iloc[row_i]
        pname = province_names[int(row["province_id"])]
        ts    = str(row["timestamp"])[:19]
        p1, t1   = preds_h1[i],  true_h1[i]
        p24, t24 = preds_h24[i], true_h24[i]
        print(f"  {i+1:>4}  {pname:<20}  {ts:<20}  "
              f"{p1:>9.2f}  {t1:>9.2f}  {abs(p1-t1):>8.2f}  "
              f"{p24:>10.2f}  {t24:>10.2f}  {abs(p24-t24):>9.2f}")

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


# ═════════════════════════════════════════════════════════════════════════════
# INCREMENTAL TRAINING  — data now loaded from DB instead of CSV
# ═════════════════════════════════════════════════════════════════════════════

def incremental_train(
    model_path:  str | None = MODEL_INPUT_PATH,
    output_path: str | None = MODEL_OUTPUT_PATH,
    final_fit:   bool = False,
    table:       str  = AQI_TABLE,
):
    """
    Runs one incremental training cycle:
        load checkpoint → query new rows from DB → fine-tune → save.

    `last_day_trained_until` stored in the checkpoint determines automatically
    which rows are "new" — no CSV file paths needed.

    Parameters
    ----------
    model_path  : path to the existing checkpoint (.joblib); None = first run.
    output_path : where to save the updated checkpoint.
    final_fit   : if True, train on 100 % of new data (no test holdout).
    table       : DB table name (default: AQI_TABLE env-var).
    """
    resolved_model_path = (
        Path(model_path).expanduser().resolve()
        if model_path is not None
        else get_latest_checkpoint_path(raise_if_missing=False)
    )
    resolved_output_path = (
        Path(output_path).expanduser().resolve()
        if output_path is not None
        else build_versioned_output_path()
    )

    if resolved_model_path is not None:
        print(f"Loading AQI checkpoint from {resolved_model_path}")
    else:
        print(f"No existing AQI checkpoint found in {MODEL_DIR}.")
    print(f"New AQI checkpoint will be saved to {resolved_output_path}")

    ckpt         = load_checkpoint(resolved_model_path)
    is_first_run = ckpt is None

    if is_first_run:
        print("No checkpoint found — running full initial training.")
        last_cutoff = pd.Timestamp.min
    else:
        last_cutoff = ckpt["last_day_trained_until"]
        print(f"Incremental run — training on data after {last_cutoff}")

    # ── 1. Load new data from DB ───────────────────────────────────────────
    print(f"Querying new AQI data from DB ({DB_HOST}/{DB_NAME}) …")
    new_df = load_aqi_from_db(after_ts=last_cutoff, table=table)

    if new_df.empty:
        print("⚠️  No new data found in DB. Skipping update.")
        return ckpt

    print(f"  New rows: {len(new_df):,}  "
          f"({new_df['timestamp'].min()} → {new_df['timestamp'].max()})")

    # ── 2. Load lag context ────────────────────────────────────────────────
    # Priority: (a) context_tail saved in checkpoint — fastest, zero DB cost.
    #           (b) query DB for last LAGS+PRED_LEN rows per province.
    if is_first_run:
        context_df = pd.DataFrame()
    elif "context_tail" in ckpt:
        print("Using lag context from checkpoint (no extra DB query needed).")
        context_df = ckpt["context_tail"].copy()
    else:
        print("context_tail missing in checkpoint — querying DB for context rows …")
        context_df = load_context_from_db(
            last_ts=last_cutoff, n_rows=LAGS + PRED_LEN, table=table
        )
        print(f"  Context rows loaded: {len(context_df):,}")

    # ── 3. Combine, engineer features ─────────────────────────────────────
    # Use training_window instead of (or in addition to) context_df
    if is_first_run:
        # First run: use all fetched data directly — it already contains
        # enough rows per province to compute all lag features (LAGS=72).
        combined_df = new_df.copy()
    elif "training_window" in ckpt:
        # Incremental run with a saved training window — preferred path.
        window_df   = ckpt["training_window"].copy()
        combined_df = pd.concat([window_df, new_df], ignore_index=True)
        combined_df = (combined_df
                    .sort_values(["province", "timestamp"])
                    .drop_duplicates(subset=["province", "timestamp"])
                    .reset_index(drop=True))
    else:
        # Incremental run, older checkpoint without training_window.
        # Fall back to context_tail if it has enough rows for lags.
        min_ctx_rows = (
            context_df.groupby("province").size().min()
            if not context_df.empty else 0
        )
        if min_ctx_rows >= LAGS:
            print("training_window not in checkpoint — using context_tail as lag context.")
            combined_df = (pd.concat([context_df, new_df], ignore_index=True)
                        .sort_values(["province", "timestamp"])
                        .drop_duplicates(subset=["province", "timestamp"])
                        .reset_index(drop=True))
        else:
            print("Not enough context for lag features — skipping update")
            return ckpt
    
    print("combined_df columns 3:", combined_df.columns.tolist())
    df = engineer_features(combined_df)

    # ── Train on the FULL window, not just rows after last_cutoff ──
    # (last_cutoff filter was the main culprit for the "24 rows" problem)
    if not is_first_run:
        # Still exclude the very oldest rows that predate the window
        window_start = new_df["timestamp"].max() - pd.Timedelta(hours=TRAIN_WINDOW_HOURS)
        df = df[df["timestamp"] >= window_start].copy()

    # ── 4. Encode provinces ───────────────────────────────────────────────
    if is_first_run:
        le     = LabelEncoder()
        scaler = StandardScaler()
        df["province_id"] = le.fit_transform(df["province"])
    else:
        le     = ckpt["label_encoder"]
        scaler = ckpt["scaler"]

        unknown = set(df["province"].unique()) - set(le.classes_)
        if unknown:
            print(f"[WARN] Unknown provinces dropped: {unknown}")
            df = df[~df["province"].isin(unknown)]
        if len(df) == 0:
            print("⚠️  No valid provinces found. Skipping update.")
            return ckpt

        df["province_id"] = le.transform(df["province"])

    # ── 5. Train / Val / Test split ────────────────────────────────────────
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
            val_sub   = sub.iloc[max(0, cut_train - LAGS): cut_val]
            test_sub  = sub.iloc[max(0, cut_val - LAGS):]

            train_parts.append(train_sub)
            if len(val_sub) > 0:
                val_parts.append(val_sub)
            if len(test_sub) > 0:
                test_parts.append(test_sub)

        train_df = pd.concat(train_parts).reset_index(drop=True) if train_parts else pd.DataFrame()
        val_df   = pd.concat(val_parts).reset_index(drop=True)   if val_parts  else pd.DataFrame()
        test_df  = pd.concat(test_parts).reset_index(drop=True)  if test_parts else pd.DataFrame()

    if final_fit:
        train_df = df.copy()
        val_df   = df.copy()
        test_df  = None
        print("  [final_fit] Training on 100% of new data (no test holdout).")

    if len(train_df) == 0:
        print("⚠️  No training rows found. Nothing to update.")
        return ckpt

    print(f"   Training rows : {len(train_df):,}")
    print(f"   Val rows      : {len(val_df):,}")
    if test_df is not None:
        print(f"   Test rows     : {len(test_df):,}")

    # ── 6. Scale features ─────────────────────────────────────────────────
    if is_first_run:
        X_train_scaled = scaler.fit_transform(train_df[FEATURES])
    else:
        X_train_scaled = scaler.transform(train_df[FEATURES])

    X_val_scaled  = scaler.transform(val_df[FEATURES])
    X_test_scaled = scaler.transform(test_df[FEATURES]) if test_df is not None and len(test_df) > 0 else None
    X_train_base    = np.column_stack([X_train_scaled, train_df["province_id"].values])
    X_val_base      = np.column_stack([X_val_scaled,   val_df["province_id"].values])
    X_test_base = np.column_stack([X_test_scaled,  test_df["province_id"].values]) if X_test_scaled is not None else None
    CAT_FEATURE_IDX = X_train_base.shape[1] - 1

    # ── 7. Train all horizon models ────────────────────────────────────────
    existing_models = {} if is_first_run else ckpt["models"]
    models = {}

    print(f"\n{'Full training' if is_first_run else 'Incremental update'} "
          f"— {PRED_LEN} horizons...")

    for h in range(1, PRED_LEN + 1):
        y_tr    = train_df[f"target_{h}"].values
        y_va    = val_df[f"target_{h}"].values
        mask_tr = ~np.isnan(y_tr)
        mask_va = ~np.isnan(y_va)

        if mask_tr.sum() < 2:
            if not is_first_run and h in existing_models:
                models[h] = existing_models[h]  # keep the old model for this horizon
                if h % 10 == 0 or h == 1:
                    print(f"  kept old model  horizon {h:3d}/{PRED_LEN} (no new samples)")
            else:
                print(f"  ⚠️  horizon {h:3d} skipped — 0 training samples")
            continue

        model_h = lgb.LGBMRegressor(
            objective        = "mae",
            n_estimators     = 3000 if is_first_run else 500,
            learning_rate    = 0.02,
            num_leaves       = 127,
            max_depth        = 8,
            min_child_samples= 20,
            subsample        = 0.8,
            subsample_freq   = 1,
            colsample_bytree = 0.7,
            reg_alpha        = 0.1,
            reg_lambda       = 0.1,
            n_jobs           = -1,
            random_state     = 42,
            verbose          = -1,
        )

        # ── Initialize fit_kwargs with safe defaults (no early stopping) ──────
        fit_kwargs = dict(
            categorical_feature=[CAT_FEATURE_IDX],
            callbacks=[lgb.log_evaluation(0)],
        )

        # ── Override with early stopping only if validation data exists ───────
        if mask_va.sum() > 0:
            fit_kwargs["eval_set"] = [(X_val_base[mask_va], y_va[mask_va])]
            fit_kwargs["callbacks"] = [
                lgb.early_stopping(150, verbose=False),
                lgb.log_evaluation(0),
            ]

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

    saved_path = save_checkpoint(
        models                 = models,
        scaler                 = scaler,
        le                     = le,
        train_df               = train_df,
        X_train_base           = X_train_base,
        last_day_trained_until = new_last_day,
        raw_train_df           = combined_df,
        output_path            = resolved_output_path,
    )
    print(f"Saved versioned AQI checkpoint: {saved_path}")

    if test_df is not None and len(test_df) > 0:
        evaluate_predictions(
            models       = models,
            test_df      = test_df,
            X_test_base  = X_test_base,
            le           = le,
            n_sample_rows= 10,
        )
    else:
        print("⚠️  Test set is empty — skipping evaluation.")

    return models


# ═════════════════════════════════════════════════════════════════════════════
# FORECAST  — now loads latest rows from DB instead of CSV
# ═════════════════════════════════════════════════════════════════════════════

def forecast(province_name: str, ckpt: dict, table: str = AQI_TABLE):
    """
    Print a short AQI forecast for a given province using the latest DB rows.

    Parameters
    ----------
    province_name : str   e.g. "HoChiMinh"
    ckpt          : loaded checkpoint dict
    table         : DB table name
    """
    le, scaler, models = ckpt["label_encoder"], ckpt["scaler"], ckpt["models"]

    if province_name not in le.classes_:
        print(f"⚠️  Province '{province_name}' not in label encoder. Skipping.")
        return None

    pid = le.transform([province_name])[0]

    # Fetch enough rows to compute all lag features for this province
    print(f"  Querying latest rows for '{province_name}' from DB …")
    raw = load_aqi_from_db(provinces=[province_name], table=table)

    if raw.empty or len(raw) < LAGS + 1:
        print(f"  Not enough DB rows for '{province_name}' "
              f"(need {LAGS + 1}, got {len(raw)}). Skipping.")
        return None

    df_fe = engineer_features(raw, is_training=False)
    df_fe = df_fe[df_fe["province"] == province_name]
    df_fe = df_fe.sort_values("timestamp")

    if df_fe.empty:
        print(f"  No rows left after feature engineering for '{province_name}'.")
        return None

    # hist        = df_fe.sort_values("timestamp").tail(1)
    hist=df_fe.tail(1)
    if hist[FEATURES].isnull().any().any():
        print(f"⚠️ Latest row has NaN features. Not enough history yet.")
        return None
    base_scaled = scaler.transform(hist[FEATURES].values)
    base_row    = np.column_stack([base_scaled, [[pid]]])
    preds       = [models[h].predict(base_row)[0] for h in range(1, ckpt["pred_len"] + 1)]

    print(f"\n--- {province_name} Forecast (next {ckpt['pred_len']}h) ---")
    print(f"  First 6h : {[round(p, 1) for p in preds[:6]]}")
    print(f"  24h      : {round(preds[23], 1)}")
    print(f"  48h      : {round(preds[47], 1)}")
    print(f"  72h      : {round(preds[71], 1)}")
    return preds

if __name__ == "__main__":
    latest_input_path = get_latest_checkpoint_path(raise_if_missing=False)
    latest_output_path = build_versioned_output_path()

    models = incremental_train(
        model_path  = str(latest_input_path) if latest_input_path else None,
        output_path = str(latest_output_path),
        final_fit   = True,
    )

    # Load and verify checkpoint
    ckpt = load_checkpoint(path=latest_output_path, run_canary=True)
    if ckpt is None:
        print("No checkpoint loaded.")
        exit(1)

    # Forecast — latest data is loaded from DB inside forecast()
    for p in ["HoChiMinh", "HaNoi", "DaNang"]:
        forecast(p, ckpt)