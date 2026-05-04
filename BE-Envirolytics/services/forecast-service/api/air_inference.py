import numpy as np
import pandas as pd
from uuid import uuid4
import time 

from incremental_learning.air_incremental.incremental_learning import (
    FEATURES,
    engineer_features,
    load_aqi_from_db,
    load_context_from_db
)

from joblib import Parallel, delayed

def run_air_inference(ckpt, province_name):
    le = ckpt["label_encoder"]
    scaler = ckpt["scaler"]
    models = ckpt["models"]
    pred_len = ckpt["pred_len"]

    if province_name not in le.classes_:
        raise ValueError("Invalid province")

    t0 = time.time()
    # raw = load_aqi_from_db(provinces=[province_name])
    LAGS = 72
    raw = raw = load_context_from_db(
        last_ts=pd.Timestamp.now(tz="UTC"),
        n_rows=LAGS + 1,  # 73 rows is all you need
    )
    raw = raw[raw["province"] == province_name]
    print(f"load_context_from_db: {time.time() - t0:.2f}s")

    if raw.empty:
        raise ValueError("No air quality data found")

    t1 = time.time()
    df_fe = engineer_features(raw, is_training=False)
    print(f"engineer_features: {time.time() - t1:.2f}s")


    t2 = time.time()
    df_fe = df_fe[df_fe["province"] == province_name].sort_values("timestamp")
    print(f"filter_province: {time.time() - t2:.2f}s")

    if df_fe.empty:
        raise ValueError("No usable rows after feature engineering")

    latest_row = df_fe.tail(1)
    if latest_row[FEATURES].isnull().any().any():
        raise ValueError("Not enough history to build AQI features")

    province_id = int(le.transform([province_name])[0])
    base_scaled = scaler.transform(latest_row[FEATURES].values)

    t3= time.time()
    base_row = np.column_stack([base_scaled, [[province_id]]])
    print(f"prepare_base_row: {time.time() - t3:.2f}s")

    t4 = time.time()    
    # preds = [float(models[h].predict(base_row)[0]) for h in range(1, pred_len + 1)]
    preds = [
        float(models[h].predict(base_row)[0])
        for h in range(1, pred_len + 1)
    ]
    print(f"run_models: {time.time() - t4:.2f}s")

    latest_timestamp = pd.to_datetime(raw["timestamp"].iloc[-1])
    prediction_time = pd.Timestamp.now(tz="UTC")
    forecast_id = str(uuid4())
    forecast_times = pd.date_range(
        start=latest_timestamp + pd.Timedelta(hours=1),
        periods=pred_len,
        freq="h",
    )
    forecast_horizon_days = pred_len // 24

    t5= time.time()
    records = [
        {
            "forecast_id": forecast_id,
            "province": province_name,
            "created_at": prediction_time.isoformat(),
            "forecast_horizon_hours": pred_len,
            "forecast_horizon_days": forecast_horizon_days,
            "latest_observation_timestamp": latest_timestamp.isoformat(),
            "target_timestamp": ts.isoformat(),
            "horizon_hour": idx + 1,
            "aqi": round(pred, 2),
        }
        for idx, (ts, pred) in enumerate(zip(forecast_times, preds))
    ]
    print(f"build_records: {time.time() - t5:.2f}s")

    return {
        "forecast_id": forecast_id,
        "province": province_name,
        "created_at": prediction_time.isoformat(),
        "forecast_horizon_hours": pred_len,
        "forecast_horizon_days": forecast_horizon_days,
        "latest_observation_timestamp": latest_timestamp.isoformat(),
        "aqi": [round(pred, 2) for pred in preds],
        "predictions": records,
    }
