import numpy as np
import pandas as pd
from uuid import uuid4

from incremental_learning.air_incremental.incremental_learning import (
    FEATURES,
    engineer_features,
    load_aqi_from_db,
)


def run_air_inference(ckpt, province_name):
    le = ckpt["label_encoder"]
    scaler = ckpt["scaler"]
    models = ckpt["models"]
    pred_len = ckpt["pred_len"]

    if province_name not in le.classes_:
        raise ValueError("Invalid province")

    raw = load_aqi_from_db(provinces=[province_name])
    if raw.empty:
        raise ValueError("No air quality data found")

    df_fe = engineer_features(raw, is_training=False)
    df_fe = df_fe[df_fe["province"] == province_name].sort_values("timestamp")

    if df_fe.empty:
        raise ValueError("No usable rows after feature engineering")

    latest_row = df_fe.tail(1)
    if latest_row[FEATURES].isnull().any().any():
        raise ValueError("Not enough history to build AQI features")

    province_id = int(le.transform([province_name])[0])
    base_scaled = scaler.transform(latest_row[FEATURES].values)
    base_row = np.column_stack([base_scaled, [[province_id]]])
    preds = [float(models[h].predict(base_row)[0]) for h in range(1, pred_len + 1)]

    latest_timestamp = pd.to_datetime(raw["timestamp"].iloc[-1])
    prediction_time = pd.Timestamp.now(tz="UTC")
    forecast_id = str(uuid4())
    forecast_times = pd.date_range(
        start=latest_timestamp + pd.Timedelta(hours=1),
        periods=pred_len,
        freq="h",
    )
    forecast_horizon_days = pred_len // 24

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
