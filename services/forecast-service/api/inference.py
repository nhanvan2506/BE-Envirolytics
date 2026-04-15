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

    if province_name not in le.classes_:
        raise ValueError("Invalid province")

    pid = int(le.transform([province_name])[0])

    df = load_weather_from_db(provinces=[province_name])

    if len(df) < SEQ_LEN:
        raise ValueError("Not enough data")

    df = add_time_features(df)
    df["province_id"] = pid

    df[features] = scalers[pid].transform(df[features])

    x_np = df[features].values[-SEQ_LEN:].astype(np.float32)

    x_tensor = torch.from_numpy(x_np).unsqueeze(0)
    pid_tensor = torch.tensor([pid])

    with torch.no_grad():
        pt, pr, pc, pa = model(x_tensor, pid_tensor)

    return {
        "temperature": pt.squeeze(0).tolist(),
        "rain_probability": torch.sigmoid(pr).squeeze(0).tolist(),
        "rain_class": pc.argmax(dim=-1).squeeze(0).tolist(),
    }
