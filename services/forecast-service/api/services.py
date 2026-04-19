import os
from pathlib import Path

import torch

from incremental_learning.weather_incremental.incremental_learning import GCN_ST_LSTM

MODEL_CACHE = {
    "model": None,
    "path": None,
    "ckpt": None,
    "mtime": None,
}

BASE_DIR = Path(__file__).resolve().parents[1]
INCREMENTAL_BASE_DIR = BASE_DIR / "incremental_learning" / "weather_incremental"
MODEL_DIR = INCREMENTAL_BASE_DIR / "models"
BUFFER_DIR = INCREMENTAL_BASE_DIR / "buffers"


def _existing_model_candidates():
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    BUFFER_DIR.mkdir(parents=True, exist_ok=True)

    incremental_models = sorted(
        MODEL_DIR.glob("new_incremental_gcn_st_lstm_rolling_*.pt"),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )

    legacy_models = sorted(
        MODEL_DIR.glob("model_*.pt"),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )

    return [
        MODEL_DIR / "latest.pt",   # optional alias
        *incremental_models,       # 🔥 ưu tiên cái này
        *legacy_models,            # fallback
    ]


def get_latest_model_path():
    env_model_path = os.environ.get("MODEL_PATH")
    if env_model_path:
        candidate = Path(env_model_path)
        if candidate.exists():
            return candidate
        raise FileNotFoundError(f"MODEL_PATH does not exist: {candidate}")

    for candidate in _existing_model_candidates():
        if candidate.exists():
            return candidate
    raise FileNotFoundError(
        "No forecast checkpoint found. Checked "
        "incremental_learning/weather_incremental/models/latest.pt, "
        "incremental_learning/weather_incremental/models/new_incremental_gcn_st_lstm_rolling_*.pt, "
        "and incremental_learning/weather_incremental/models/model_*.pt"
    )


def load_model():
    latest_path = get_latest_model_path()
    latest_mtime = latest_path.stat().st_mtime

    if (
        MODEL_CACHE["model"] is not None
        and MODEL_CACHE["path"] == latest_path
        and MODEL_CACHE["mtime"] == latest_mtime
    ):
        return MODEL_CACHE["model"], MODEL_CACHE["ckpt"]

    ckpt = torch.load(latest_path, weights_only=False, map_location="cpu")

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
    MODEL_CACHE["mtime"] = latest_mtime

    return model, ckpt
