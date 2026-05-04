"""
Internal what-if endpoints for the forecast service.

These endpoints are intended to be called only by the what-if service. They
apply perturbations to the model input context, run inference, and return raw
prediction data.
"""

from __future__ import annotations

import json
import re
import uuid
import warnings
from datetime import date
from functools import lru_cache
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
import torch
from django.http import JsonResponse
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.csrf import csrf_exempt

from incremental_learning.weather_incremental.incremental_learning import GCN_ST_LSTM

BASE_DIR = Path(__file__).resolve().parent

provinces = {
    "AnGiang": (10.5149, 105.1132), "BaRiaVungTau": (10.5438, 107.1887), "BacLieu": (9.2858, 105.7244),
    "BacGiang": (21.2951, 106.2008), "BacKan": (22.5844, 105.8333), "BacNinh": (21.1883, 106.0667),
    "BenTre": (10.2375, 106.3750), "BinhDuong": (11.1667, 106.6667), "BinhDinh": (13.7829, 109.2196),
    "BinhPhuoc": (11.7516, 106.7231), "BinhThuan": (11.0904, 108.0978), "CaMau": (9.1768, 105.1524),
    "CaoBang": (22.6657, 106.2579), "CanTho": (10.0452, 105.7469), "DaNang": (16.0471, 108.2062),
    "DakLak": (12.7100, 108.2377), "DakNong": (12.0041, 107.6941), "DienBien": (21.3870, 103.0159),
    "DongNai": (10.9500, 106.8167), "DongThap": (10.4938, 105.6889), "GiaLai": (13.8098, 108.1094),
    "HaGiang": (22.8233, 104.9836), "HaNam": (20.5416, 105.9633), "HaNoi": (21.0285, 105.8542),
    "HaTinh": (18.3428, 105.9057), "HaiDuong": (20.9399, 106.3307), "HaiPhong": (20.8651, 106.6838),
    "HauGiang": (9.7795, 105.4616), "HoaBinh": (20.8270, 105.3400), "HoChiMinh": (10.8231, 106.6297),
    "HungYen": (20.6464, 106.0511), "KhanhHoa": (12.2490, 109.1909), "KienGiang": (10.0128, 105.0809),
    "KonTum": (14.6612, 107.9947), "LaiChau": (22.3970, 103.4580), "LamDong": (11.9465, 108.4419),
    "LangSon": (21.8537, 106.7610), "LaoCai": (22.4856, 103.9707), "LongAn": (10.6956, 106.2431),
    "NamDinh": (20.4339, 106.1773), "NgheAn": (18.7994, 105.6870), "NinhBinh": (20.2500, 105.9750),
    "NinhThuan": (11.7617, 108.8622), "PhuTho": (21.3264, 105.1340), "PhuYen": (13.1026, 109.0919),
    "QuangBinh": (17.5000, 106.3333), "QuangNam": (15.5763, 108.0186), "QuangNgai": (15.1211, 108.8049),
    "QuangNinh": (21.0064, 107.2922), "QuangTri": (16.7500, 107.0833), "SocTrang": (9.5999, 105.9719),
    "SonLa": (21.3270, 103.9180), "TayNinh": (11.3670, 106.1190), "ThaiBinh": (20.4500, 106.3400),
    "ThaiNguyen": (21.5943, 105.8480), "ThanhHoa": (19.8075, 105.7764), "ThuaThienHue": (16.4637, 107.5905),
    "TienGiang": (10.4492, 106.3451), "TraVinh": (9.9472, 106.3422), "TuyenQuang": (21.8143, 105.2143),
    "VinhLong": (10.2537, 105.9722), "VinhPhuc": (21.3609, 105.5470), "YenBai": (21.7168, 104.8985),
}

_PROVINCE_COORDS: dict[int, tuple[float, float]] = {
    89: (10.5149, 105.1132),  # An Giang
    77: (10.5438, 107.1887),  # Ba Ria - Vung Tau
    95: (9.2858,  105.7244),  # Bac Lieu
    24: (21.2951, 106.2008),  # Bac Giang
    6:  (22.5844, 105.8333),  # Bac Kan
    27: (21.1883, 106.0667),  # Bac Ninh
    83: (10.2375, 106.3750),  # Ben Tre
    74: (11.1667, 106.6667),  # Binh Duong
    52: (13.7829, 109.2196),  # Binh Dinh
    70: (11.7516, 106.7231),  # Binh Phuoc
    60: (11.0904, 108.0978),  # Binh Thuan
    96: (9.1768,  105.1524),  # Ca Mau
    4:  (22.6657, 106.2579),  # Cao Bang
    92: (10.0452, 105.7469),  # Can Tho
    48: (16.0471, 108.2062),  # Da Nang
    66: (12.7100, 108.2377),  # Dak Lak
    67: (12.0041, 107.6941),  # Dak Nong
    11: (21.3870, 103.0159),  # Dien Bien
    75: (10.9500, 106.8167),  # Dong Nai
    87: (10.4938, 105.6889),  # Dong Thap
    81: (13.8098, 108.1094),  # Gia Lai
    2:  (22.8233, 104.9836),  # Ha Giang
    35: (20.5416, 105.9633),  # Ha Nam
    1:  (21.0285, 105.8542),  # Ha Noi
    42: (18.3428, 105.9057),  # Ha Tinh
    30: (20.9399, 106.3307),  # Hai Duong
    31: (20.8651, 106.6838),  # Hai Phong
    93: (9.7795,  105.4616),  # Hau Giang
    17: (20.8270, 105.3400),  # Hoa Binh
    79: (10.8231, 106.6297),  # Ho Chi Minh City
    33: (20.6464, 106.0511),  # Hung Yen
    56: (12.2490, 109.1909),  # Khanh Hoa
    91: (10.0128, 105.0809),  # Kien Giang
    62: (14.6612, 107.9947),  # Kon Tum
    12: (22.3970, 103.4580),  # Lai Chau
    68: (11.9465, 108.4419),  # Lam Dong
    20: (21.8537, 106.7610),  # Lang Son
    10: (22.4856, 103.9707),  # Lao Cai
    80: (10.6956, 106.2431),  # Long An
    36: (20.4339, 106.1773),  # Nam Dinh
    40: (18.7994, 105.6870),  # Nghe An
    37: (20.2500, 105.9750),  # Ninh Binh
    58: (11.7617, 108.8622),  # Ninh Thuan
    25: (21.3264, 105.1340),  # Phu Tho
    54: (13.1026, 109.0919),  # Phu Yen
    44: (17.5000, 106.3333),  # Quang Binh
    49: (15.5763, 108.0186),  # Quang Nam
    51: (15.1211, 108.8049),  # Quang Ngai
    22: (21.0064, 107.2922),  # Quang Ninh
    45: (16.7500, 107.0833),  # Quang Tri
    94: (9.5999,  105.9719),  # Soc Trang
    14: (21.3270, 103.9180),  # Son La
    72: (11.3670, 106.1190),  # Tay Ninh
    34: (20.4500, 106.3400),  # Thai Binh
    19: (21.5943, 105.8480),  # Thai Nguyen
    38: (19.8075, 105.7764),  # Thanh Hoa
    46: (16.4637, 107.5905),  # Thua Thien Hue
    82: (10.4492, 106.3451),  # Tien Giang
    84: (9.9472,  106.3422),  # Tra Vinh
    8:  (21.8143, 105.2143),  # Tuyen Quang
    86: (10.2537, 105.9722),  # Vinh Long
    26: (21.3609, 105.5470),  # Vinh Phuc
    15: (21.7168, 104.8985),  # Yen Bai
}


def _assign_province_codes(context: pd.DataFrame) -> pd.DataFrame:
    """Assign GSO province codes to each row based on nearest lat/lon."""
    print("[DEBUG] _assign_province_codes called", flush=True)
    coords = np.array(list(_PROVINCE_COORDS.values()))
    codes = np.array(list(_PROVINCE_COORDS.keys()))

    lats = context["latitude"].values
    lons = context["longitude"].values

    # Vectorized nearest-neighbour lookup
    diffs = coords[:, None, :] - np.stack([lats, lons], axis=1)[None, :, :]
    nearest_idx = np.argmin((diffs ** 2).sum(axis=2), axis=0)
    context = context.copy()
    context["province_code"] = codes[nearest_idx]
    return context

def _latest_model(directory: Path, glob_pattern: str) -> Path:
    candidates = sorted(
        directory.glob(glob_pattern),
        key=lambda path: (
            date.fromisoformat(match.group())
            if (match := re.search(r"\d{4}-\d{2}-\d{2}", path.name))
            else date.min
        ),
        reverse=True,
    )
    if not candidates:
        raise FileNotFoundError(f"No files matching '{glob_pattern}' in {directory}")
    return candidates[0]


_AIR_MODEL_DIR = BASE_DIR / "incremental_learning" / "air_incremental" / "models"
_WEATHER_MODEL_DIR = BASE_DIR / "incremental_learning" / "weather_incremental" / "models"


@lru_cache(maxsize=1)
def _aqi_ckpt():
    model_path = _latest_model(_AIR_MODEL_DIR, "new_incremental_lightgbm_aqi_models_*.joblib")
    return joblib.load(model_path)


@lru_cache(maxsize=1)
def _weather_ckpt():
    model_path = _latest_model(_WEATHER_MODEL_DIR, "new_incremental_gcn_st_lstm_rolling_*.pt")
    return torch.load(model_path, map_location="cpu", weights_only=False)


def _normalize_name(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(name).lower())


def _resolve_column(df: pd.DataFrame, aliases: tuple[str, ...]) -> str | None:
    normalized_columns = {_normalize_name(column): column for column in df.columns}
    for alias in aliases:
        if alias in normalized_columns:
            return normalized_columns[alias]
    for normalized, original in normalized_columns.items():
        if any(alias in normalized for alias in aliases):
            return original
    return None


def _find_province_col(df: pd.DataFrame) -> str | None:
    print("DEBUG _find_province_col columns:", df.columns.tolist(), flush=True)
    return _resolve_column(df, ("province_code", "province", "provinceid", "provincecode", "regioncode", "region"))


def _find_timestamp_col(df: pd.DataFrame) -> str | None:
    return _resolve_column(df, ("timestamp", "datetime", "time"))


def _aqi_category(value: float) -> str:
    if value <= 50:
        return "Good"
    if value <= 100:
        return "Moderate"
    if value <= 150:
        return "Unhealthy for Sensitive Groups"
    if value <= 200:
        return "Unhealthy"
    if value <= 300:
        return "Very Unhealthy"
    return "Hazardous"


def _hourly_timestamps(from_ts: pd.Timestamp, count: int) -> list[str]:
    return [(from_ts + pd.Timedelta(hours=index + 1)).isoformat() for index in range(count)]


AQI_COLUMN_ALIASES = {
    "pm25_factor": ("pm25", "pm2_5", "pm2.5", "pm25value"),
    "pm10_factor": ("pm10", "pm10value"),
}

AQI_LAGS = 72
AQI_ROLLING_WINDOWS = (3, 6, 12, 24, 48, 72)


def _engineer_aqi_features(context: pd.DataFrame) -> pd.DataFrame:
    engineered = context.copy(deep=True)
    timestamp_col = _find_timestamp_col(engineered)
    province_col = _find_province_col(engineered)

    if not timestamp_col:
        raise ValueError("Timestamp column not found in AQI context.")
    if not province_col:
        raise ValueError("Province column not found in AQI context.")
    if "us_aqi" not in engineered.columns:
        raise ValueError("'us_aqi' column not found in AQI context.")

    engineered[timestamp_col] = pd.to_datetime(engineered[timestamp_col])
    engineered = engineered.sort_values([province_col, timestamp_col]).reset_index(drop=True)
    province_values = engineered[province_col].values

    def _fill_numeric(group: pd.DataFrame) -> pd.DataFrame:
        numeric_cols = group.select_dtypes(include="number").columns
        group = group.copy()
        if len(numeric_cols) > 0:
            group.loc[:, numeric_cols] = group.loc[:, numeric_cols].interpolate(method="linear").ffill().bfill()
        return group

    engineered = (
        engineered.groupby(province_col, group_keys=False, sort=False)
        .apply(_fill_numeric)
        .reset_index(drop=True)
    )

    if province_col not in engineered.columns: 
        engineered[province_col] = province_values

    engineered["hour"] = engineered[timestamp_col].dt.hour
    engineered["dayofyear"] = engineered[timestamp_col].dt.dayofyear
    engineered["dayofweek"] = engineered[timestamp_col].dt.dayofweek
    engineered["is_weekend"] = (engineered["dayofweek"] >= 5).astype(int)
    engineered["sin_hour"] = np.sin(2 * np.pi * engineered["hour"] / 24)
    engineered["cos_hour"] = np.cos(2 * np.pi * engineered["hour"] / 24)
    engineered["sin_doy"] = np.sin(2 * np.pi * engineered["dayofyear"] / 365.25)
    engineered["cos_doy"] = np.cos(2 * np.pi * engineered["dayofyear"] / 365.25)
    engineered["sin_dow"] = np.sin(2 * np.pi * engineered["dayofweek"] / 7)
    engineered["cos_dow"] = np.cos(2 * np.pi * engineered["dayofweek"] / 7)

    grouped_aqi = engineered.groupby(province_col)["us_aqi"]
    for lag in range(1, AQI_LAGS + 1):
        engineered[f"aqi_lag_{lag}"] = grouped_aqi.shift(lag)

    for window in AQI_ROLLING_WINDOWS:
        engineered[f"aqi_roll_mean_{window}"] = grouped_aqi.transform(
            lambda series: series.shift(1).rolling(window, min_periods=1).mean()
        )
        engineered[f"aqi_roll_std_{window}"] = grouped_aqi.transform(
            lambda series: series.shift(1).rolling(window, min_periods=1).std().fillna(0)
        )
        engineered[f"aqi_roll_max_{window}"] = grouped_aqi.transform(
            lambda series: series.shift(1).rolling(window, min_periods=1).max()
        )
        engineered[f"aqi_roll_min_{window}"] = grouped_aqi.transform(
            lambda series: series.shift(1).rolling(window, min_periods=1).min()
        )

    engineered["aqi_diff_1"] = grouped_aqi.diff(1)
    engineered["aqi_diff_3"] = grouped_aqi.diff(3)
    engineered["aqi_diff_6"] = grouped_aqi.diff(6)
    engineered["aqi_diff_24"] = grouped_aqi.diff(24)

    return engineered.reset_index(drop=True)


def _perturb_aqi_context(
    context: pd.DataFrame,
    province_code: str,
    pm25_factor: float,
    pm10_factor: float,
) -> pd.DataFrame:
    perturbed = context.copy(deep=True)
    province_col = _find_province_col(perturbed)
    mask = (
        perturbed[province_col].astype(str) == str(province_code)
        if province_col
        else slice(None)
    )

    for factor, aliases in (
        (pm25_factor, AQI_COLUMN_ALIASES["pm25_factor"]),
        (pm10_factor, AQI_COLUMN_ALIASES["pm10_factor"]),
    ):
        if factor == 1.0:
            continue
        column_name = _resolve_column(perturbed, aliases)
        if column_name:
            perturbed.loc[mask, column_name] = (
                perturbed.loc[mask, column_name] * factor
            ).clip(lower=0)
        else:
            warnings.warn(f"Could not resolve AQI feature aliases {aliases}; skipping perturbation.")

    return perturbed


def _run_lightgbm(
    checkpoint: dict,
    context: pd.DataFrame,
    province_code: str,
    horizon_hours: int,
) -> list[float]:
    models = checkpoint["models"]
    scaler = checkpoint["scaler"]
    features = checkpoint["features"]
    seq_len = checkpoint["seq_len"]
    pred_len = checkpoint["pred_len"]

    context = _engineer_aqi_features(context)
    province_col = _find_province_col(context)
    province_context = (
        context[context[province_col].astype(str) == str(province_code)]
        if province_col
        else context
    )
    if province_context.empty:
        raise ValueError(f"No context rows found for province_code={province_code}.")

    window = province_context.tail(seq_len).copy()
    if len(window) < seq_len:
        raise ValueError(
            f"Not enough context rows for province_code={province_code}; expected {seq_len}, got {len(window)}."
        )

    missing_features = [feature for feature in features if feature not in window.columns]
    if missing_features:
        raise ValueError(f"Missing feature columns in AQI context: {missing_features}")

    window[features] = scaler.transform(window[features])
    model_input = window[features].values.flatten().reshape(1, -1)

    if isinstance(models, list) and len(models) == pred_len:
        predictions = [float(model.predict(model_input)[0]) for model in models]
    else:
        model = models[0] if isinstance(models, list) else models
        raw_output = model.predict(model_input)[0]
        predictions = raw_output.tolist() if hasattr(raw_output, "tolist") else [float(raw_output)]

    return predictions[:horizon_hours]


WEATHER_COLUMN_ALIASES = {
    "temperature_factor": ("temperature", "temp"),
    "rain_factor": ("rainprobability", "rainprob", "rain"),
    "wind_speed_factor": ("windspeed", "wind"),
}


def _perturb_weather_context(
    context: pd.DataFrame,
    province_code: str,
    perturbations: dict,
) -> pd.DataFrame:
    perturbed = context.copy(deep=True)
    province_col = _find_province_col(perturbed)
    mask = (
        perturbed[province_col].astype(str) == str(province_code)
        if province_col
        else slice(None)
    )

    for factor_key, aliases in WEATHER_COLUMN_ALIASES.items():
        factor = float(perturbations.get(factor_key, 1.0))
        if factor == 1.0:
            continue
        column_name = _resolve_column(perturbed, aliases)
        if column_name:
            perturbed.loc[mask, column_name] = (
                perturbed.loc[mask, column_name] * factor
            ).clip(lower=0)
        else:
            warnings.warn(
                f"Could not resolve weather feature aliases {aliases}; skipping perturbation."
            )

    return perturbed


def _run_gcn_st_lstm(
    checkpoint: dict,
    context: pd.DataFrame,
    province_code: str,
    horizon_hours: int,
) -> dict:
    adjacency = checkpoint["A_norm"]
    model = GCN_ST_LSTM(
        input_dim=len(checkpoint["features"]),
        hidden_dim=checkpoint["hidden_dim"],
        num_provinces=checkpoint["num_provinces"],
        pred_len=checkpoint["pred_len"],
        A_norm=adjacency,
    )
    model.load_state_dict(checkpoint["model_state"])
    model.eval()

    features = checkpoint["features"]
    scalers = checkpoint["scalers"]
    seq_len = checkpoint.get("seq_len", 24)
    pred_len = checkpoint["pred_len"]

    province_col = _find_province_col(context)
    province_context = (
        context[context[province_col].astype(str) == str(province_code)]
        if province_col
        else context
    )
    if province_context.empty:
        raise ValueError(f"No context rows found for province_code={province_code}.")

    window = province_context.tail(seq_len)
    if len(window) < seq_len:
        raise ValueError(
            f"Not enough context rows for province_code={province_code}; expected {seq_len}, got {len(window)}."
        )

    missing_features = [feature for feature in features if feature not in window.columns]
    if missing_features:
        raise ValueError(f"Missing feature columns in weather context: {missing_features}")

    feature_scaler = scalers.get("features") or scalers.get("X") or scalers
    window_scaled = feature_scaler.transform(window[features].values)

    model_input = torch.tensor(window_scaled, dtype=torch.float32).unsqueeze(0)
    province_tensor = torch.tensor([int(province_code)], dtype=torch.long)

    with torch.no_grad():
        pred_temp, pred_rain_prob, pred_rain_class, _ = model(model_input, province_tensor)

    temp_scaler = scalers.get("temperature") or scalers.get("target")
    temperature = (
        temp_scaler.inverse_transform(pred_temp.numpy().reshape(-1, 1)).flatten()
        if temp_scaler
        else pred_temp.squeeze().numpy()
    )
    rain_probability = torch.sigmoid(pred_rain_prob).squeeze().numpy()
    rain_class = torch.argmax(pred_rain_class, dim=-1).squeeze().numpy().astype(int)

    count = min(pred_len, horizon_hours)
    return {
        "temperature": temperature[:count].tolist(),
        "rain_probability": rain_probability[:count].tolist(),
        "rain_class": rain_class[:count].tolist(),
    }


@method_decorator(csrf_exempt, name="dispatch")
class InternalAQIWhatIfView(View):
    def post(self, request):
        try:
            body = json.loads(request.body)
        except json.JSONDecodeError:
            return JsonResponse({"error": "Invalid JSON."}, status=400)

        province_code = str(body.get("province_code", ""))
        horizon_hours = int(body.get("horizon_hours", 24))
        perturbations = body.get("perturbations", {})
        pm25_factor = float(perturbations.get("pm25_factor", 1.0))
        pm10_factor = float(perturbations.get("pm10_factor", 1.0))

        try:
            checkpoint = _aqi_ckpt()
        except Exception as exc:
            return JsonResponse({"error": f"Failed to load AQI model: {exc}"}, status=500)

        context_key = next(
            (key for key in checkpoint if "context" in key.lower() or "rolling" in key.lower()),
            None,
        )
        if not context_key:
            return JsonResponse({"error": "Context not found in AQI checkpoint."}, status=500)

        context = pd.DataFrame(checkpoint[context_key])
        context = _assign_province_codes(context)
        print("DEBUG hay context columns:", context.columns.tolist(), flush=True) 
        timestamp_col = _find_timestamp_col(context)
        if not timestamp_col:
            return JsonResponse({"error": "Timestamp column not found in AQI context."}, status=500)
        latest_ts = pd.to_datetime(context[timestamp_col].max())

        try:
            baseline = _run_lightgbm(checkpoint, context, province_code, horizon_hours)
            projected = _run_lightgbm(
                checkpoint,
                _perturb_aqi_context(context, province_code, pm25_factor, pm10_factor),
                province_code,
                horizon_hours,
            )
        except Exception as exc:
            print(f"AQI inference error is : {exc}", flush=True)
            import traceback
            traceback.print_exc() 
            return JsonResponse({"error": f"AQI inference failed: {exc}"}, status=500)

        count = min(len(baseline), len(projected))
        timestamps = _hourly_timestamps(latest_ts, count)

        return JsonResponse(
            {
                "forecast_id": str(uuid.uuid4()),
                "province": province_code,
                "forecast_horizon_hours": count,
                "forecast_horizon_days": round(count / 24, 2),
                "latest_observation_timestamp": latest_ts.isoformat(),
                "baseline_aqi": [round(value, 2) for value in baseline[:count]],
                "aqi": [round(value, 2) for value in projected[:count]],
                "predictions": [
                    {
                        "timestamp": timestamps[index],
                        "aqi": round(projected[index], 2),
                        "baseline_aqi": round(baseline[index], 2),
                        "category": _aqi_category(projected[index]),
                    }
                    for index in range(count)
                ],
            }
        )


@method_decorator(csrf_exempt, name="dispatch")
class InternalWeatherWhatIfView(View):
    def post(self, request):
        try:
            body = json.loads(request.body)
        except json.JSONDecodeError:
            return JsonResponse({"error": "Invalid JSON."}, status=400)

        province_code = str(body.get("province_code", ""))
        horizon_hours = int(body.get("horizon_hours", 24))
        perturbations = body.get("perturbations", {})

        try:
            checkpoint = _weather_ckpt()
        except Exception as exc:
            return JsonResponse({"error": f"Failed to load weather model: {exc}"}, status=500)

        context_key = next(
            (key for key in checkpoint if "context" in key.lower() or "rolling" in key.lower()),
            None,
        )
        if not context_key:
            return JsonResponse({"error": "Context not found in weather checkpoint."}, status=500)

        context = pd.DataFrame(checkpoint[context_key])
        timestamp_col = _find_timestamp_col(context)
        if not timestamp_col:
            return JsonResponse(
                {"error": "Timestamp column not found in weather context."},
                status=500,
            )
        latest_ts = pd.to_datetime(context[timestamp_col].max())

        try:
            baseline = _run_gcn_st_lstm(checkpoint, context, province_code, horizon_hours)
            projected = _run_gcn_st_lstm(
                checkpoint,
                _perturb_weather_context(context, province_code, perturbations),
                province_code,
                horizon_hours,
            )
        except Exception as exc:
            return JsonResponse({"error": f"Weather inference failed: {exc}"}, status=500)

        count = min(len(baseline["temperature"]), len(projected["temperature"]))
        timestamps = _hourly_timestamps(latest_ts, count)

        return JsonResponse(
            {
                "province": province_code,
                "forecast_horizon_hours": count,
                "forecast_horizon_days": round(count / 24, 2),
                "latest_observation_timestamp": latest_ts.isoformat(),
                "baseline_temperature": [
                    round(value, 2) for value in baseline["temperature"][:count]
                ],
                "baseline_rain_probability": [
                    round(value, 4) for value in baseline["rain_probability"][:count]
                ],
                "temperature": [round(value, 2) for value in projected["temperature"][:count]],
                "rain_probability": [
                    round(value, 4) for value in projected["rain_probability"][:count]
                ],
                "rain_class": [int(value) for value in projected["rain_class"][:count]],
                "predictions": [
                    {
                        "timestamp": timestamps[index],
                        "temperature": round(projected["temperature"][index], 2),
                        "baseline_temperature": round(baseline["temperature"][index], 2),
                        "rain_probability": round(projected["rain_probability"][index], 4),
                        "baseline_rain_probability": round(
                            baseline["rain_probability"][index], 4
                        ),
                        "rain_class": int(projected["rain_class"][index]),
                    }
                    for index in range(count)
                ],
            }
        )
