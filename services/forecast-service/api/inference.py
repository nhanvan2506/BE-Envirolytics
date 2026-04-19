import torch
import numpy as np
import pandas as pd

from incremental_learning.weather_incremental.incremental_learning import (
    load_weather_from_db,
    add_time_features,
    SEQ_LEN,
    PRED_LEN
)


def run_inference(model, ckpt, province_name):
    scalers = ckpt["scalers"]
    le = ckpt["label_encoder"]
    features = ckpt["features"]

    prediction_time = pd.Timestamp.now(tz="UTC")
    prediction_time_str = prediction_time.strftime("%Y-%m-%d %H:%M:%S")

    if province_name not in le.classes_:
        raise ValueError("Invalid province")

    pid = int(le.transform([province_name])[0])

    df = load_weather_from_db(provinces=[province_name])

    if len(df) < SEQ_LEN:
        raise ValueError("Not enough data")

    latest_timestamp = pd.to_datetime(df["timestamp"].iloc[-1])
    df = add_time_features(df)
    df["province_id"] = pid

    df[features] = scalers[pid].transform(df[features])

    x_np = df[features].values[-SEQ_LEN:].astype(np.float32)

    x_tensor = torch.from_numpy(x_np).unsqueeze(0)
    pid_tensor = torch.tensor([pid])

    with torch.no_grad():
        pt, pr, pc, pa = model(x_tensor, pid_tensor)

    pred_t = pt.squeeze(0).cpu().numpy()
    pred_rp = torch.sigmoid(pr).squeeze(0).cpu().numpy()
    pred_rc = pc.argmax(dim=-1).squeeze(0).cpu().numpy()

    temp_idx = features.index("temperature_2m")
    dummy_pred = np.zeros((PRED_LEN, len(features)), dtype=np.float32)
    dummy_pred[:, temp_idx] = pred_t
    pred_t_orig = scalers[pid].inverse_transform(dummy_pred)[:, temp_idx]

    forecast_times = pd.date_range(
        start=latest_timestamp + pd.Timedelta(hours=1),
        periods=PRED_LEN,
        freq="h",
    )
    records = [
        {
            "province": province_name,
            "created_at": prediction_time_str,
            "target_timestamp": ts.strftime("%Y-%m-%d %H:%M:%S"),
            "horizon_hour": idx + 1,
            "temperature": float(temp),
            "rain_probability": float(rain_prob),
            "rain_class": int(rain_class),
        }
        for idx, (ts, temp, rain_prob, rain_class) in enumerate(
            zip(forecast_times, pred_t_orig, pred_rp, pred_rc)
        )
    ]

    return {
        "province": province_name,
        "created_at": prediction_time_str,
        "forecast_horizon_hours": PRED_LEN,
        "forecast_horizon_days": PRED_LEN / 24,
        "latest_observation_timestamp": latest_timestamp.isoformat(),
        "temperature": pred_t_orig.tolist(),
        "rain_probability": pred_rp.tolist(),
        "rain_class": pred_rc.tolist(),
        "predictions": records,
    }
