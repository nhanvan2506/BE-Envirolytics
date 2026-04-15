import torch
import os

from incremental_learning.weather_incremental.incremental_learning import GCN_ST_LSTM

MODEL_CACHE = {
    "model": None,
    "path": None,
    "ckpt": None
}

MODEL_DIR = "models"


def get_latest_model_path():
    return os.path.join(MODEL_DIR, "latest.pt")


def load_model():
    latest_path = get_latest_model_path()

    if MODEL_CACHE["model"] and MODEL_CACHE["path"] == latest_path:
        return MODEL_CACHE["model"], MODEL_CACHE["ckpt"]

    ckpt = torch.load(latest_path, map_location="cpu")

    model = GCN_ST_LSTM(
        input_dim=len(ckpt["features"]),
        hidden_dim=ckpt["hidden_dim"],
        num_provinces=ckpt["num_provinces"],
        pred_len=168,
        A_norm=ckpt["A_norm"]
    )

    model.load_state_dict(ckpt["model_state"])
    model.eval()

    MODEL_CACHE["model"] = model
    MODEL_CACHE["path"] = latest_path
    MODEL_CACHE["ckpt"] = ckpt

    return model, ckpt
