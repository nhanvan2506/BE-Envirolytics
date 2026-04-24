import os
import pandas as pd
import numpy as np
import torch
import torch.nn as nn
from torch.utils.data import Dataset, DataLoader
from sklearn.preprocessing import StandardScaler, LabelEncoder
from tqdm import tqdm
import copy
import random
import matplotlib.pyplot as plt
import matplotlib.gridspec as gridspec
import warnings
from datetime import datetime
import glob

warnings.filterwarnings("ignore")

# ── Database configuration (read from environment variables) ─────────────────
# These match the values in your docker-compose:
#   DB_HOST=forecast-db, DB_PORT=5432, DB_NAME=forecast_db,
#   DB_USER=forecast_user, DB_PASSWORD=forecast_password
DB_HOST     = os.environ.get("DB_HOST",     "forecast-db")
DB_PORT     = os.environ.get("DB_PORT",     "5432")
DB_NAME     = os.environ.get("DB_NAME",     "forecast_db")
DB_USER     = os.environ.get("DB_USER",     "forecast_user")
DB_PASSWORD = os.environ.get("DB_PASSWORD", "forecast_password")

# Table that holds the weather observations.
# Override with WEATHER_TABLE env-var if your table is named differently.
WEATHER_TABLE = os.environ.get("WEATHER_TABLE", "weather_data")

# Maps actual DB column names → internal names used throughout the pipeline.
# Only columns that differ from the internal names need to be listed here.
DB_COLUMN_MAP = {
    "province": "province",  
    "timestamp": "timestamp",  
}

# The exact set of columns the model pipeline needs after renaming.
# All other DB columns (wind_direction_*, wind_speed_100m, etc.) are dropped.
PIPELINE_COLUMNS = [
    "timestamp", "province",
    "temperature_2m", "relative_humidity_2m", "dew_point_2m",
    "surface_pressure", "cloud_cover_mid", "cloud_cover_high",
    "wind_speed_10m", "wind_gusts_10m", "rain",
]

# ── File paths (only for model / replay buffer; data now comes from DB) ──────
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

MODELS_DIR = os.path.join(BASE_DIR, "models")
BUFFERS_DIR = os.path.join(BASE_DIR, "buffers")

os.makedirs(MODELS_DIR, exist_ok=True)
os.makedirs(BUFFERS_DIR, exist_ok=True)

def get_latest_model_path():
    files = glob.glob(os.path.join(MODELS_DIR, "new_incremental_gcn_st_lstm_rolling_*.pt"))
    files += glob.glob(os.path.join(MODELS_DIR, "model_*.pt"))
    latest_alias = os.path.join(MODELS_DIR, "latest.pt")
    if os.path.exists(latest_alias):
        files.append(latest_alias)
    print("[DEBUG] Model files:", files)
    return max(files, key=os.path.getmtime) if files else None

def get_latest_replay_buffer():
    files = glob.glob(os.path.join(BUFFERS_DIR, "replay_buffer_*.pt"))
    legacy_buffer = os.path.join(BUFFERS_DIR, "replay_buffer.pt")
    if os.path.exists(legacy_buffer):
        files.append(legacy_buffer)
    print("[DEBUG] Buffer files:", files)
    return max(files, key=os.path.getmtime) if files else None

MODEL_PATH = os.environ.get("MODEL_PATH") or get_latest_model_path()
REPLAY_BUFFER_PATH = os.environ.get("REPLAY_BUFFER_PATH") or get_latest_replay_buffer()

model_date_version = datetime.now().strftime("%Y-%m-%d")
NEW_MODEL_PATH = os.environ.get("NEW_MODEL_PATH",os.path.join(MODELS_DIR, f"new_incremental_gcn_st_lstm_rolling_{model_date_version}.pt"))
RESULT_REPLAY_BUFFER_PATH = os.environ.get("RESULT_REPLAY_BUFFER_PATH", os.path.join(BUFFERS_DIR, f"replay_buffer_{model_date_version}.pt"))

DEVICE       = "cuda" if torch.cuda.is_available() else "cpu"
SEQ_LEN      = 24
PRED_LEN     = 168
BATCH_SIZE   = 64
HIDDEN_DIM   = 96
DROPOUT_RATE = 0.2
ROLLING_BUFFER_ROWS = 720  

FEATURES = ["temperature_2m", "relative_humidity_2m", "dew_point_2m",
            "surface_pressure", "cloud_cover_mid", "cloud_cover_high", "wind_speed_10m",
            "wind_gusts_10m", "sin_hour", "cos_hour", "sin_doy", "cos_doy"]


# ═════════════════════════════════════════════════════════════════════════════
# DATABASE HELPERS
# ═════════════════════════════════════════════════════════════════════════════

def normalize_db_df(df: pd.DataFrame) -> pd.DataFrame:
    df = df.rename(columns=DB_COLUMN_MAP)
    keep = [c for c in PIPELINE_COLUMNS if c in df.columns]
    missing = [c for c in PIPELINE_COLUMNS if c not in df.columns]
    if missing:
        raise RuntimeError(
            f"DB result is missing required columns after renaming: {missing}\n"
            f"Available columns: {df.columns.tolist()}"
        )
    return df[keep]


def get_db_engine():
    """
    Build a SQLAlchemy engine from the DB_* environment variables.
    Requires: pip install sqlalchemy psycopg2-binary
    """
    try:
        from sqlalchemy import create_engine
    except ImportError as e:
        raise ImportError(
            "sqlalchemy is required for DB access. "
            "Install it with: pip install sqlalchemy psycopg2-binary"
        ) from e

    url = (
        f"postgresql+psycopg2://{DB_USER}:{DB_PASSWORD}"
        f"@{DB_HOST}:{DB_PORT}/{DB_NAME}"
    )
    return create_engine(url, pool_pre_ping=True)


def load_weather_from_db(
    after_ts=None,
    up_to_ts=None,
    provinces=None,
    table: str = WEATHER_TABLE,
) -> pd.DataFrame:
    """
    Load weather rows from PostgreSQL and return a DataFrame that mirrors
    the original CSV schema (columns: timestamp, province, temperature_2m,
    relative_humidity_2m, dew_point_2m, surface_pressure, cloud_cover_mid,
    cloud_cover_high, wind_speed_10m, wind_gusts_10m, rain).

    Parameters
    ----------
    after_ts   : timestamp-like, optional
        Return only rows with timestamp STRICTLY AFTER this value.
        Used to fetch "new" data since the last training run.
    up_to_ts   : timestamp-like, optional
        Return only rows with timestamp <= this value.
        Used to load context / old data.
    provinces  : list[str], optional
        If given, restrict to these province names.
    table      : str
        Table name to query (default: WEATHER_TABLE).
    """
    from sqlalchemy import text

    engine = get_db_engine()

    conditions = []
    params: dict = {}

    if after_ts is not None:
        conditions.append("timestamp > :after_ts")          # DB column is "time"
        params["after_ts"] = pd.Timestamp(after_ts)

    if up_to_ts is not None:
        conditions.append("timestamp <= :up_to_ts")         # DB column is "time"
        params["up_to_ts"] = pd.Timestamp(up_to_ts)

    if provinces is not None and len(provinces) > 0:
        conditions.append("province = ANY(:provinces)")    # DB column is "province"
        params["provinces"] = list(provinces)

    where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    query = text(f"SELECT * FROM {table} {where} ORDER BY province, timestamp")

    with engine.connect() as conn:
        df = pd.read_sql(query, conn, params=params)

    if df.empty:
        return pd.DataFrame(columns=PIPELINE_COLUMNS)

    df = normalize_db_df(df)                           
    df["timestamp"] = pd.to_datetime(df["timestamp"])
    df = df.sort_values(["province", "timestamp"]).reset_index(drop=True)
    return df


def load_context_from_db(last_ts, seq_len: int = SEQ_LEN, table: str = WEATHER_TABLE) -> pd.DataFrame:
    """
    Load the last `seq_len` rows per province that fall on or before `last_ts`.
    These rows are used as the context prefix when the new data starts exactly
    at last_ts + 1 step.
    """
    from sqlalchemy import text

    engine = get_db_engine()

    query = text(f"""
        SELECT *
        FROM (
            SELECT *,
                   ROW_NUMBER() OVER (
                       PARTITION BY province          -- DB column is "province"
                       ORDER BY timestamp DESC         -- DB column is "timestamp"
                   ) AS rn
            FROM {table}
            WHERE timestamp <= :last_ts               -- DB column is "timestamp"
        ) ranked
        WHERE rn <= :seq_len
        ORDER BY province, timestamp                      -- DB columns
    """)

    with engine.connect() as conn:
        df = pd.read_sql(query, conn, params={"last_ts": pd.Timestamp(last_ts), "seq_len": seq_len})

    # if df.empty:
    #     return df

    if df.empty:
        return pd.DataFrame(columns=PIPELINE_COLUMNS)

    df = df.drop(columns=["rn"], errors="ignore")
    df = normalize_db_df(df)                          
    df["timestamp"] = pd.to_datetime(df["timestamp"])
    df = df.sort_values(["province", "timestamp"]).reset_index(drop=True)
    return df


# ═════════════════════════════════════════════════════════════════════════════
# CANARY / VERIFICATION
# ═════════════════════════════════════════════════════════════════════════════

def verify_training_cutoff(model_path: str, device: str = DEVICE,
                            strict: bool = True) -> bool:
    ckpt = torch.load(model_path, map_location=device, weights_only=False)

    proof = ckpt.get("canary_proof")
    if proof is None:
        msg = "No canary_proof found in checkpoint. Cannot verify training cutoff."
        if strict:
            raise RuntimeError(msg)
        print(f"[WARN] {msg}")
        return False

    last_ts    = ckpt.get("last_trained_until", "unknown")
    expected   = proof["expected_loss"]
    tolerance  = proof["loss_tolerance"]
    samples    = proof["samples"]

    features   = ckpt["features"]
    A_norm     = ckpt["A_norm"].to(device)
    num_provs  = ckpt.get("num_provinces")
    hidden_dim = ckpt.get("hidden_dim")
    model = GCN_ST_LSTM(len(features), hidden_dim, num_provs,
                        PRED_LEN, DROPOUT_RATE, A_norm=A_norm).to(device)
    model.load_state_dict(ckpt["model_state"])
    model.eval()

    mae_fn = nn.L1Loss(reduction="sum")
    bce_fn = nn.BCEWithLogitsLoss(reduction="sum")
    ce_fn  = nn.CrossEntropyLoss(reduction="sum")

    loader = DataLoader(ReplayDataset(samples), batch_size=64, shuffle=False)
    actual_loss   = 0.0
    total_samples = 0

    with torch.no_grad():
        for x, yt, yr, yc, pid in loader:
            x, yt, yr, yc, pid = (
                x.to(device), yt.to(device), yr.to(device),
                yc.to(device), pid.to(device)
            )
            B = x.size(0)
            pt, pr, pc, pa = model(x, pid)
            loss = (
                mae_fn(pt, yt)
                + 0.1 * bce_fn(pr, (yc > 0).float())
                + 0.3 * ce_fn(pc.reshape(-1, 3), yc.reshape(-1))
                + 0.1 * mae_fn(pa, yr)
            ) / (B * PRED_LEN)
            actual_loss   += loss.item() * B
            total_samples += B

    actual_loss /= total_samples
    passed = actual_loss <= (expected + tolerance)

    print(f"\n[Canary Verification] last_trained_until = {last_ts}")
    print(f"  Expected loss : {expected:.6f}  (±{tolerance:.6f})")
    print(f"  Actual loss   : {actual_loss:.6f}")
    print(f"  Result        : {'✅ PASS' if passed else '❌ FAIL'}")

    if not passed:
        msg = (f"Canary verification FAILED. "
               f"Model loss {actual_loss:.4f} >> expected {expected:.4f}. "
               f"last_trained_until={last_ts} may be incorrect.")
        if strict:
            raise RuntimeError(msg)
        print(f"[WARN] {msg}")

    return passed


def compute_and_save_canaries(model, train_df, features, device, n_canaries=200):
    model.eval()
    mae_fn = nn.L1Loss(reduction="sum")
    bce_fn = nn.BCEWithLogitsLoss(reduction="sum")
    ce_fn  = nn.CrossEntropyLoss(reduction="sum")

    cutoff_idx = int(len(train_df) * 0.8)
    tail_df    = train_df.iloc[cutoff_idx:].copy()
    canary_ds  = WeatherDataset(tail_df, features)
    if len(canary_ds) == 0:
        return None

    canary_loader = DataLoader(canary_ds, batch_size=64, shuffle=False)

    canary_samples = []
    total_loss     = 0.0
    total_samples  = 0

    with torch.no_grad():
        for x, yt, yr, yc, pid in canary_loader:
            if len(canary_samples) >= n_canaries:
                break
            x, yt, yr, yc, pid = (
                x.to(device), yt.to(device), yr.to(device),
                yc.to(device), pid.to(device)
            )
            B = x.size(0)
            pt, pr, pc, pa = model(x, pid)
            loss = (
                mae_fn(pt, yt)
                + 0.1 * bce_fn(pr, (yc > 0).float())
                + 0.3 * ce_fn(pc.reshape(-1, 3), yc.reshape(-1))
                + 0.1 * mae_fn(pa, yr)
            ) / (B * PRED_LEN)
            total_loss    += loss.item() * B
            total_samples += B
            for i in range(B):
                canary_samples.append(
                    (x[i].cpu(), yt[i].cpu(), yr[i].cpu(),
                     yc[i].cpu(), pid[i].cpu())
                )

    avg_canary_loss = total_loss / total_samples

    print(f"  Canary loss recorded: {avg_canary_loss:.6f}  "
          f"({min(len(canary_samples), n_canaries)} samples)")

    return {
        "samples":        canary_samples[:n_canaries],
        "expected_loss":  avg_canary_loss,
        "loss_tolerance": avg_canary_loss * 0.5,
        "n_samples":      min(len(canary_samples), n_canaries),
    }


# ═════════════════════════════════════════════════════════════════════════════
# HYPERPARAMETERS
# ═════════════════════════════════════════════════════════════════════════════

INC_LR           = 1e-5
INC_EPOCHS       = 15
INC_PATIENCE     = 5
EWC_LAMBDA       = 200
REPLAY_MIX_RATIO = 0.5
REPLAY_BUDGET    = 10_000
REPLAY_BUFFER_SIZE = 200_000
MIN_NEW_SAMPLES  = 63


# ═════════════════════════════════════════════════════════════════════════════
# DATASET / MODEL CLASSES  (unchanged from original)
# ═════════════════════════════════════════════════════════════════════════════

class WeatherDataset(Dataset):
    def __init__(self, df, features, stride=1):
        self.stride   = stride
        self.seq_len  = SEQ_LEN
        self.pred_len = PRED_LEN
        self.features = features
        self.data     = {}
        self.index_map = []
        grouped = df.groupby("province_id")

        for pid, sub in grouped:
            sub = sub.sort_values("timestamp")
            X  = sub[self.features].values.astype(np.float32)
            yt = sub["temperature_2m"].values.astype(np.float32)
            yr = sub["rain"].values.astype(np.float32)
            yc = sub["rain_class"].values.astype(np.int64)
            L  = len(sub) - self.seq_len - self.pred_len + 1
            if L <= 0:
                continue
            self.data[pid] = (X, yt, yr, yc)
            for i in range(0, L, stride):
                self.index_map.append((pid, i))

    def __len__(self):
        return len(self.index_map)

    def __getitem__(self, idx):
        pid, i = self.index_map[idx]
        X, yt, yr, yc = self.data[pid]
        x_seq  = X [i : i + self.seq_len]
        yt_seq = yt[i + self.seq_len : i + self.seq_len + self.pred_len]
        yr_seq = yr[i + self.seq_len : i + self.seq_len + self.pred_len]
        yc_seq = yc[i + self.seq_len : i + self.seq_len + self.pred_len]
        return (torch.from_numpy(x_seq), torch.from_numpy(yt_seq),
                torch.from_numpy(yr_seq), torch.from_numpy(yc_seq),
                torch.tensor(pid, dtype=torch.long))


class GCNLayer(nn.Module):
    def __init__(self, in_dim, out_dim):
        super().__init__()
        self.lin = nn.Linear(in_dim, out_dim)

    def forward(self, x, A):
        return self.lin(A @ x)


class EncoderAttentionPool(nn.Module):
    def __init__(self, hidden_dim):
        super().__init__()
        self.v = nn.Linear(hidden_dim, 1, bias=False)

    def forward(self, enc_out):
        alpha = torch.softmax(self.v(enc_out), dim=1)
        return (alpha * enc_out).sum(dim=1)


class GCN_ST_LSTM(nn.Module):
    def __init__(self, input_dim, hidden_dim, num_provinces, pred_len,
                 dropout_rate=0.2, A_norm=None):
        super().__init__()
        self.pred_len = pred_len
        if A_norm is not None:
            self.register_buffer("A_norm", A_norm)

        self.gcn1 = GCNLayer(input_dim, input_dim)
        self.gcn2 = GCNLayer(input_dim, input_dim)

        self.encoder = nn.LSTM(
            input_dim + 16, hidden_dim,
            num_layers=2, batch_first=True, dropout=dropout_rate
        )

        self.attn_pool      = EncoderAttentionPool(hidden_dim)
        self.future_pos_emb = nn.Embedding(pred_len, hidden_dim)
        self.proj           = nn.Sequential(
            nn.Linear(hidden_dim * 2, hidden_dim), nn.ReLU()
        )
        self.enc_ln   = nn.LayerNorm(hidden_dim)
        self.temp_head = nn.Sequential(
            nn.Linear(hidden_dim, hidden_dim // 2), nn.ReLU(),
            nn.Linear(hidden_dim // 2, 1)
        )
        self.rain_shared = nn.Sequential(
            nn.Linear(hidden_dim, hidden_dim // 2), nn.ReLU()
        )
        self.rain_prob   = nn.Linear(hidden_dim // 2, 1)
        self.rain_cls    = nn.Linear(hidden_dim // 2, 3)
        self.rain_amount = nn.Linear(hidden_dim // 2, 1)
        self.dropout  = nn.Dropout(dropout_rate)
        self.ln       = nn.LayerNorm(hidden_dim)
        self.prov_emb = nn.Embedding(num_provinces, 16)
        if A_norm is not None:
            self.register_buffer("A_norm", A_norm)
            self.num_nodes = A_norm.shape[0]

    def forward(self, x, pid):
        B, T, F = x.shape
        emb = self.prov_emb(pid).unsqueeze(1).repeat(1, T, 1)

        if not hasattr(self, "A_norm"):
            raise RuntimeError("A_norm not registered. Pass A_norm to __init__.")
        node_feat = torch.zeros(self.num_nodes, F, device=x.device)
        counts    = torch.zeros(self.num_nodes, 1, device=x.device)
        node_feat.index_add_(0, pid, x[:, -1, :])
        counts.index_add_(0, pid, torch.ones(B, 1, device=x.device))
        node_feat = node_feat / counts.clamp(min=1)
        node_feat = torch.relu(self.gcn1(node_feat, self.A_norm))
        node_feat = torch.relu(self.gcn2(node_feat, self.A_norm))
        x = x + node_feat[pid].unsqueeze(1)

        x_enc   = torch.cat([x, emb], dim=-1)
        enc_out, _ = self.encoder(x_enc)
        enc_out = self.enc_ln(enc_out)
        enc_out = self.dropout(enc_out)

        context  = self.attn_pool(enc_out)
        pos_ids  = torch.arange(self.pred_len, device=x.device)
        pos_emb  = self.future_pos_emb(pos_ids).unsqueeze(0).expand(B, -1, -1)
        ctx_exp  = context.unsqueeze(1).expand(-1, self.pred_len, -1)
        combined = self.proj(torch.cat([ctx_exp, pos_emb], dim=-1))
        combined = self.dropout(combined)
        combined = self.ln(combined)

        preds_t  = self.temp_head(combined).squeeze(-1)
        rain_feat = self.rain_shared(combined)
        preds_rp  = self.rain_prob(rain_feat).squeeze(-1)
        preds_rc  = self.rain_cls(rain_feat)
        preds_ra  = self.rain_amount(rain_feat).squeeze(-1).clamp(min=0)

        return preds_t, preds_rp, preds_rc, preds_ra


class ReplayDataset(Dataset):
    def __init__(self, samples):
        self.samples = samples

    def __len__(self):
        return len(self.samples)

    def __getitem__(self, idx):
        return self.samples[idx]


class EWC:
    def __init__(self, model: nn.Module, dataloader: DataLoader,
                 device: str, n_batches: int = 50):
        self.device = device
        self.old_params = {
            n: p.clone().detach()
            for n, p in model.named_parameters() if p.requires_grad
        }
        self.fisher = self._estimate_fisher(model, dataloader, n_batches)

    def _estimate_fisher(self, model, dataloader, n_batches):
        fisher = {
            n: torch.zeros_like(p)
            for n, p in model.named_parameters() if p.requires_grad
        }
        mae_loss = nn.L1Loss()
        was_training = model.training
        model.eval()
        count = 0
        for x, yt, yr, yc, pid in dataloader:
            if count >= n_batches:
                break
            x, yt, yr, yc, pid = (
                x.to(self.device), yt.to(self.device), yr.to(self.device),
                yc.to(self.device), pid.to(self.device)
            )
            model.zero_grad()
            pt, pr, pc, pa = model(x, pid)
            loss = (mae_loss(pt, yt)
                    + 0.1 * nn.BCEWithLogitsLoss()(pr, (yc > 0).float())
                    + 0.3 * nn.CrossEntropyLoss()(pc.reshape(-1, 3), yc.reshape(-1))
                    + 0.1 * mae_loss(pa, yr))
            loss.backward()
            for n, p in model.named_parameters():
                if p.requires_grad and p.grad is not None:
                    fisher[n] += p.grad.detach().pow(2)
            count += 1

        for n in fisher:
            fisher[n] /= max(count, 1)

        model.train(was_training)
        return fisher

    def penalty(self, model: nn.Module) -> torch.Tensor:
        loss = torch.tensor(0.0, device=self.device)
        for n, p in model.named_parameters():
            if p.requires_grad and n in self.fisher:
                loss = loss + (self.fisher[n] * (p - self.old_params[n]).pow(2)).sum()
        return loss


# ═════════════════════════════════════════════════════════════════════════════
# FEATURE ENGINEERING / SCALING  (unchanged from original)
# ═════════════════════════════════════════════════════════════════════════════

def add_time_features(d: pd.DataFrame) -> pd.DataFrame:
    """Adds cyclic hour/doy features and rain_class — same logic as full training."""
    d = d.copy()

    # Preserve identifier columns while filling missing weather values
    # within each province.
    fill_cols = [c for c in d.columns if c not in ("province", "timestamp")]
    if fill_cols:
        d[fill_cols] = d.groupby("province")[fill_cols].transform(
            lambda g: g.ffill().bfill()
        )
    d["timestamp"] = pd.to_datetime(d["timestamp"])
    d["hour"]     = d["timestamp"].dt.hour
    d["doy"]      = d["timestamp"].dt.dayofyear
    d["sin_hour"] = np.sin(2 * np.pi * d["hour"] / 24)
    d["cos_hour"] = np.cos(2 * np.pi * d["hour"] / 24)
    d["sin_doy"]  = np.sin(2 * np.pi * d["doy"] / 365.25)
    d["cos_doy"]  = np.cos(2 * np.pi * d["doy"] / 365.25)
    d["rain_class"] = d["rain"].apply(
        lambda x: 0 if x < 1e-6 else (1 if x < 5 else 2)
    )
    return d


def scale_new_data(df: pd.DataFrame, scalers: dict, features: list) -> pd.DataFrame:
    scaled_parts = []
    skipped = []
    for pid, sub in df.groupby("province_id"):
        if pid not in scalers:
            skipped.append(pid)
            continue
        sub = sub.copy()
        sub[features] = scalers[pid].transform(sub[features])
        scaled_parts.append(sub)

    if skipped:
        print(f"[WARN] Skipping {len(skipped)} province(s) not in saved scalers: {skipped}")
    if not scaled_parts:
        raise RuntimeError("No provinces could be scaled — check that province IDs match.")

    return pd.concat(scaled_parts).sort_values(["province_id", "timestamp"]).reset_index(drop=True)


def make_mixed_loader(new_dataset: WeatherDataset,
                      replay_samples: list,
                      batch_size: int,
                      replay_mix_ratio: float) -> DataLoader:
    n_new    = len(new_dataset)
    n_replay = int(n_new * replay_mix_ratio / (1 - replay_mix_ratio + 1e-9))
    n_replay = min(n_replay, len(replay_samples))

    if n_replay > 0:
        sampled  = random.sample(replay_samples, n_replay)
        combined = torch.utils.data.ConcatDataset(
            [new_dataset, ReplayDataset(sampled)]
        )
    else:
        combined = new_dataset

    return DataLoader(combined, batch_size=batch_size, shuffle=True, drop_last=False)


def task_loss(pt, pr, pc, pa, yt, yr, yc,
              mae_fn, bce_fn, ce_fn) -> torch.Tensor:
    return (mae_fn(pt, yt)
            + 0.1 * bce_fn(pr, (yc > 0).float())
            + 0.3 * ce_fn(pc.reshape(-1, 3), yc.reshape(-1))
            + 0.1 * mae_fn(pa, yr))


RAIN_CLASS_LABELS = ["No Rain", "Light Rain", "Heavy Rain"]


# ═════════════════════════════════════════════════════════════════════════════
# EVALUATION  — now loads from DB instead of CSV
# ═════════════════════════════════════════════════════════════════════════════

def evaluation(province_name: str,
               model_path: str = NEW_MODEL_PATH,
               table: str = WEATHER_TABLE):
    # ── 1. Load checkpoint ────────────────────────────────────────────────
    print(f"\n[Evaluation] Province: {province_name}")
    ckpt       = torch.load(model_path, map_location=DEVICE, weights_only=False)
    scalers    = ckpt["scalers"]
    le         = ckpt["label_encoder"]
    features   = ckpt["features"]
    A_norm     = ckpt["A_norm"].to(DEVICE)
    num_provs  = ckpt.get("num_provinces", len(le.classes_))
    hidden_dim = ckpt.get(
        "hidden_dim",
        ckpt["model_state"]["enc_ln.weight"].shape[0]
    )

    model = GCN_ST_LSTM(len(features), hidden_dim, num_provs,
                        PRED_LEN, DROPOUT_RATE, A_norm=A_norm).to(DEVICE)
    model.load_state_dict(ckpt["model_state"])
    model.eval()

    # ── 2. Validate province ──────────────────────────────────────────────
    if province_name not in le.classes_:
        raise ValueError(
            f"Province '{province_name}' not found in label encoder.\n"
            f"Available provinces: {sorted(le.classes_.tolist())}"
        )
    pid_int = int(le.transform([province_name])[0])

    # ── 3. Load & prepare data from DB ───────────────────────────────────
    # Only fetch rows for this single province to keep the query lightweight.
    print(f"  Loading data for '{province_name}' from DB ({DB_HOST}/{DB_NAME}) …")
    df = load_weather_from_db(provinces=[province_name], table=table)

    if df.empty:
        raise ValueError(f"No rows returned from DB for province '{province_name}'.")

    prov_df = df[df["province"] == province_name].copy()
    if len(prov_df) < SEQ_LEN + PRED_LEN:
        raise ValueError(
            f"Not enough rows for '{province_name}': "
            f"need {SEQ_LEN + PRED_LEN}, got {len(prov_df)}."
        )

    prov_df = add_time_features(prov_df)
    prov_df["province_id"] = pid_int

    if pid_int not in scalers:
        raise KeyError(f"No scaler found for province_id={pid_int} ({province_name}).")
    prov_df[features] = scalers[pid_int].transform(prov_df[features])

    start_idx = len(prov_df) - SEQ_LEN - PRED_LEN
    x_np  = prov_df[features].values[start_idx : start_idx + SEQ_LEN].astype(np.float32)
    gt_t  = prov_df["temperature_2m"].values[start_idx + SEQ_LEN : start_idx + SEQ_LEN + PRED_LEN]
    gt_r  = prov_df["rain"].values[start_idx + SEQ_LEN : start_idx + SEQ_LEN + PRED_LEN]
    gt_rc = prov_df["rain_class"].values[start_idx + SEQ_LEN : start_idx + SEQ_LEN + PRED_LEN]

    pred_timestamps = prov_df["timestamp"].values[
        start_idx + SEQ_LEN : start_idx + SEQ_LEN + PRED_LEN
    ]

    # ── 4. Inference ──────────────────────────────────────────────────────
    x_tensor   = torch.from_numpy(x_np).unsqueeze(0).to(DEVICE)
    pid_tensor = torch.tensor([pid_int], dtype=torch.long).to(DEVICE)

    with torch.no_grad():
        pt, pr, pc, pa = model(x_tensor, pid_tensor)

    pred_t  = pt.squeeze(0).cpu().numpy()
    pred_rp = torch.sigmoid(pr).squeeze(0).cpu().numpy()
    pred_rc = pc.squeeze(0).argmax(dim=-1).cpu().numpy()

    temp_idx = features.index("temperature_2m")
    scaler   = scalers[pid_int]

    dummy_gt = np.zeros((PRED_LEN, len(features)), dtype=np.float32)
    dummy_pr = np.zeros((PRED_LEN, len(features)), dtype=np.float32)
    dummy_gt[:, temp_idx] = gt_t
    dummy_pr[:, temp_idx] = pred_t

    gt_t_orig   = scaler.inverse_transform(dummy_gt)[:, temp_idx]
    pred_t_orig = scaler.inverse_transform(dummy_pr)[:, temp_idx]

    # ── 5. Metrics ────────────────────────────────────────────────────────
    mae_t  = np.mean(np.abs(pred_t_orig - gt_t_orig))
    gt_rain_binary = (gt_rc > 0).astype(np.float32)
    brier  = np.mean((pred_rp - gt_rain_binary) ** 2)
    acc_rc = np.mean(pred_rc == gt_rc) * 100

    print(f"  Temperature MAE    : {mae_t:.3f} °C")
    print(f"  Rain Prob Brier    : {brier:.4f}")
    print(f"  Rain Class Acc     : {acc_rc:.1f} %")

    # ── 6. Plot ───────────────────────────────────────────────────────────
    hours = np.arange(PRED_LEN)

    fig = plt.figure(figsize=(16, 12))
    fig.suptitle(
        f"Ground Truth vs Prediction  —  {province_name}\n"
        f"Prediction window: {str(pred_timestamps[0])[:16]}  →  "
        f"{str(pred_timestamps[-1])[:16]}",
        fontsize=13, fontweight="bold"
    )
    gs = gridspec.GridSpec(3, 1, hspace=0.45)

    ax1 = fig.add_subplot(gs[0])
    ax1.plot(hours, gt_t_orig,   label="Ground Truth", color="steelblue",  linewidth=1.8)
    ax1.plot(hours, pred_t_orig, label="Prediction",   color="tomato",     linewidth=1.8, linestyle="--")
    ax1.fill_between(hours, gt_t_orig, pred_t_orig, alpha=0.12, color="orange")
    ax1.set_title(f"Temperature  (MAE = {mae_t:.2f} °C)", fontsize=11)
    ax1.set_ylabel("°C")
    ax1.legend(loc="upper right", fontsize=9)
    ax1.grid(True, linestyle=":", alpha=0.6)

    ax2 = fig.add_subplot(gs[1])
    ax2.plot(hours, pred_rp,        label="Predicted Probability", color="tomato",    linewidth=1.8, linestyle="--")
    ax2.fill_between(hours, 0, pred_rp, alpha=0.15, color="tomato")
    ax2.step(hours, gt_rain_binary, label="Ground Truth (Rain=1)", color="steelblue", linewidth=1.8, where="mid")
    ax2.axhline(0.5, color="gray", linestyle=":", linewidth=1.2, label="0.5 threshold")
    ax2.set_ylim(-0.05, 1.05)
    ax2.set_title(f"Rain Probability  (Brier Score = {brier:.4f})", fontsize=11)
    ax2.set_ylabel("Probability")
    ax2.legend(loc="upper right", fontsize=9)
    ax2.grid(True, linestyle=":", alpha=0.6)

    ax3 = fig.add_subplot(gs[2])
    ax3.step(hours, gt_rc,    label="Ground Truth", color="steelblue",  linewidth=1.8, where="mid")
    ax3.step(hours, pred_rc,  label="Prediction",   color="tomato",     linewidth=1.8, linestyle="--", where="mid")
    ax3.set_yticks([0, 1, 2])
    ax3.set_yticklabels(RAIN_CLASS_LABELS, fontsize=9)
    ax3.set_title(f"Rain Class  (Accuracy = {acc_rc:.1f} %)", fontsize=11)
    ax3.set_ylabel("Class")
    ax3.set_xlabel("Forecast Horizon (hours)")
    ax3.legend(loc="upper right", fontsize=9)
    ax3.grid(True, linestyle=":", alpha=0.6)

    BASE_DIR = os.path.dirname(os.path.abspath(__file__))
    IMAGES_DIR = os.path.join(BASE_DIR, "images")

    os.makedirs(IMAGES_DIR, exist_ok=True)

    save_path = os.path.join(IMAGES_DIR, f"evaluation_{province_name}.png")

    plt.savefig(save_path, dpi=150, bbox_inches="tight")
    print(f"  Plot saved → {save_path}")
    plt.show()


# ═════════════════════════════════════════════════════════════════════════════
# INCREMENTAL UPDATE  — now loads from DB instead of CSV
# ═════════════════════════════════════════════════════════════════════════════

def incremental_update(
    model_path: str = MODEL_PATH,
    save_model_path: str = NEW_MODEL_PATH,
    replay_path: str = REPLAY_BUFFER_PATH,
    replay_save_path: str = RESULT_REPLAY_BUFFER_PATH,
    table: str = WEATHER_TABLE,
):
    """
    Runs one incremental update cycle:
        load checkpoint → query new rows from DB → fine-tune → save.

    The function uses `last_trained_until` from the checkpoint to automatically
    determine which rows are "new".  No file paths for data are needed anymore —
    everything is read from the PostgreSQL database configured via environment
    variables (DB_HOST, DB_PORT, DB_NAME, DB_USER, DB_PASSWORD).

    Parameters
    ----------
    model_path        : path to the existing model checkpoint (.pt)
    save_model_path   : where to write the updated checkpoint
    replay_path       : path to load the existing replay buffer from
    replay_save_path  : path to write the updated replay buffer to
    table             : DB table name (default: WEATHER_TABLE env-var)
    """
    # ── 1. Load checkpoint ──────────────────────────────────────────────
    print("Loading checkpoint …")
    ckpt      = torch.load(model_path, map_location=DEVICE, weights_only=False)
    scalers   = ckpt["scalers"]
    le        = ckpt["label_encoder"]
    features  = ckpt["features"]
    A_norm    = ckpt["A_norm"].to(DEVICE)
    num_provs = ckpt.get("num_provinces", len(le.classes_))
    last_ts   = pd.Timestamp(ckpt.get("last_trained_until", "1970-01-01"))

    hidden_dim = ckpt.get(
        "hidden_dim",
        ckpt["model_state"]["enc_ln.weight"].shape[0]
    )
    if hidden_dim != HIDDEN_DIM:
        print(f"  [INFO] Checkpoint hidden_dim={hidden_dim} differs from "
              f"global HIDDEN_DIM={HIDDEN_DIM}. Using checkpoint value.")

    model = GCN_ST_LSTM(len(features), hidden_dim, num_provs,
                        PRED_LEN, DROPOUT_RATE, A_norm=A_norm).to(DEVICE)
    model.load_state_dict(ckpt["model_state"])
    print(f"  Model loaded. Last trained until: {last_ts}")

    # ── 2. Query new data from DB ────────────────────────────────────────
    print(f"Querying new data from DB ({DB_HOST}/{DB_NAME}) …")
    new_df = load_weather_from_db(after_ts=last_ts, table=table)
    new_df = new_df[new_df["province"].notna()] 

    if new_df.empty:
        print("No new data found in DB. Skipping update.")
        return None

    new_end_ts = new_df["timestamp"].max()
    print(f"  New rows: {len(new_df):,}  ({last_ts} → {new_end_ts})")

    # ── 3. Load context rows (last SEQ_LEN per province up to last_ts) ──
    print("Loading rolling context …")
    context_dict = ckpt.get("rolling_context")

    if context_dict is not None:
        context_df = pd.DataFrame(context_dict)
        context_df["timestamp"] = pd.to_datetime(context_df["timestamp"])
        if "province" not in context_df.columns:  
            print("  [WARN] Rolling context missing 'province' column (pandas 2.0 bug) → falling back to DB")
            context_df = load_context_from_db(
                last_ts=last_ts,
                seq_len=ROLLING_BUFFER_ROWS,
                table=table
            )
            print(f"  Context rows (from DB): {len(context_df):,}")
        else:
            print(f"  Rolling context rows (from checkpoint): {len(context_df):,}")
        print(f"  Rolling context rows (from checkpoint): {len(context_df):,}")
        print("context_df columns 3:", context_df.columns.tolist())
    else:
        print("  No rolling context found → fallback to DB")
        context_df = load_context_from_db(
            last_ts=last_ts,
            seq_len=ROLLING_BUFFER_ROWS,
            table=table
        )
        print(f"  Context rows (from DB): {len(context_df):,}")
        print("context_df columns 1:", context_df.columns.tolist())
        if context_df.empty:
            print(
                f"  [ERROR] No context available. The DB needs at least "
                f"{ROLLING_BUFFER_ROWS} rows per province before {last_ts}."
            )
            return None
    
    print("context_df columns 2:", context_df.columns.tolist())

    # ── 4. Combine, engineer features, encode, scale ─────────────────────
    raw_combined = pd.concat([context_df, new_df]).sort_values(
        ["province", "timestamp"]
    ).reset_index(drop=True)
    combined_df = pd.concat([context_df, new_df]).sort_values(
        ["province", "timestamp"]
    ).reset_index(drop=True)
    print("context_df columns:", context_df.columns.tolist())
    print(f"  [DEBUG] After concat: {len(combined_df):,} rows | "
      f"context provinces: {context_df['province'].nunique()} | "
      f"context sample provinces: {list(context_df['province'].unique()[:3])}")
    print(f"  [DEBUG] le.classes_ sample: {list(le.classes_[:3])}")

    combined_df = add_time_features(combined_df)
    print(f"  [DEBUG] After add_time_features: {len(combined_df):,} rows")
    combined_df = combined_df[combined_df["province"].notna()]
    print(f"  [DEBUG] After notna filter: {len(combined_df):,} rows")
    unknown = set(combined_df["province"].unique()) - set(le.classes_)
    if unknown:
        print(f"[WARN] Unknown provinces dropped: {unknown}")
        combined_df = combined_df[~combined_df["province"].isin(unknown)]    
    print(f"  [DEBUG] After unknown filter: {len(combined_df):,} rows")

    combined_df["province_id"] = le.transform(combined_df["province"])
    print(f"  [DEBUG] After le.transform: {len(combined_df):,} rows")

    combined_df = scale_new_data(combined_df, scalers, features)
    print(f"  [DEBUG] After scaling: {len(combined_df):,} rows, "
      f"rows/province: {len(combined_df)/combined_df['province_id'].nunique():.0f}")
    # Build train/val split per province while retaining enough historical
    # context to form boundary windows across `last_ts`.
    cutoff_frac = 0.8
    train_parts, val_parts = [], []
    min_history = SEQ_LEN + PRED_LEN - 1
    for pid, sub in combined_df.groupby("province_id"):
        sub = sub.sort_values("timestamp")
        new_mask = sub["timestamp"] > last_ts
        if not new_mask.any():
            continue

        first_new_pos = int(np.flatnonzero(new_mask.to_numpy())[0])
        sub_recent = sub.iloc[max(0, first_new_pos - min_history):].copy()

        n = len(sub_recent)
        cut = max(int(n * cutoff_frac), SEQ_LEN + PRED_LEN)
        if cut >= n:
            train_parts.append(sub_recent)
        else:
            train_parts.append(sub_recent.iloc[:cut])
            val_parts.append(sub_recent.iloc[max(0, cut - SEQ_LEN):])

    train_new = pd.concat(train_parts).reset_index(drop=True) if train_parts else pd.DataFrame()
    val_new   = pd.concat(val_parts).reset_index(drop=True)   if val_parts   else pd.DataFrame()
    print("train_new rows:", len(train_new))
    print("val_new rows:", len(val_new))
    print("province_id unique:", train_new["province_id"].nunique())

    new_train_ds = WeatherDataset(train_new, features)
    print(f"  Total new training samples: {len(new_train_ds):,}")
    if len(new_train_ds) < MIN_NEW_SAMPLES:
        print(f"Only {len(new_train_ds)} new training samples — below threshold "
              f"({MIN_NEW_SAMPLES}). Skipping update.")
        return None

    print(f"  New train samples: {len(new_train_ds):,} | "
          f"New val samples: {len(WeatherDataset(val_new, features)) if len(val_new) else 0:,}")

    # ── 5. Load replay buffer ────────────────────────────────────────────
    print("Loading replay buffer …")
    try:
        replay_buffer = torch.load(replay_path, map_location="cpu", weights_only=False)
        print(f"  Replay buffer: {len(replay_buffer):,} samples")
    except FileNotFoundError:
        print("  No replay buffer found — training on new data only (no EWC).")
        replay_buffer = []

    # ── 6. Compute EWC Fisher on replay samples ──────────────────────────
    ewc = None
    fisher_samples = []

    if replay_buffer:
        print("Computing EWC Fisher information …")
        fisher_samples = random.sample(replay_buffer, min(2000, len(replay_buffer)))
        fisher_loader = DataLoader(
            ReplayDataset(fisher_samples), batch_size=BATCH_SIZE, shuffle=True
        )
        ewc = EWC(model, fisher_loader, DEVICE, n_batches=50)
        print("  EWC ready.")

    # ── 7. Build loaders ─────────────────────────────────────────────────
    if replay_buffer:
        fisher_ids = set(map(id, fisher_samples))
        remaining  = [s for s in replay_buffer if id(s) not in fisher_ids]
        replay_budget = random.sample(remaining, min(REPLAY_BUDGET, len(remaining)))
    else:
        replay_budget = []

    train_loader = make_mixed_loader(new_train_ds, replay_budget, BATCH_SIZE, REPLAY_MIX_RATIO)

    val_loader = None
    if len(val_new) > 0:
        val_ds = WeatherDataset(val_new, features)
        if len(val_ds) > 0:
            val_loader = DataLoader(val_ds, batch_size=BATCH_SIZE, shuffle=False)

    # ── 8. Fine-tune ─────────────────────────────────────────────────────
    print(f"\nFine-tuning for up to {INC_EPOCHS} epochs  (LR={INC_LR}, "
          f"EWC λ={EWC_LAMBDA if ewc else 'N/A'}) …")

    opt      = torch.optim.Adam(model.parameters(), lr=INC_LR)
    mae_fn   = nn.L1Loss()
    bce_fn   = nn.BCEWithLogitsLoss()
    ce_fn    = nn.CrossEntropyLoss()

    best_val_loss = float("inf")
    patience_cnt  = 0
    best_state    = copy.deepcopy(model.state_dict())

    for ep in range(INC_EPOCHS):
        model.train()
        total_loss = 0.0
        for x, yt, yr, yc, pid in tqdm(train_loader, desc=f"Epoch {ep+1}/{INC_EPOCHS} train"):
            x, yt, yr, yc, pid = (
                x.to(DEVICE), yt.to(DEVICE), yr.to(DEVICE),
                yc.to(DEVICE), pid.to(DEVICE)
            )
            opt.zero_grad()
            pt, pr, pc, pa = model(x, pid)
            loss = task_loss(pt, pr, pc, pa, yt, yr, yc, mae_fn, bce_fn, ce_fn)
            if ewc is not None:
                loss = loss + EWC_LAMBDA * ewc.penalty(model)
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            opt.step()
            total_loss += loss.item()

        avg_train = total_loss / len(train_loader)

        if val_loader is not None:
            model.eval()
            v_loss = 0.0
            with torch.no_grad():
                for x, yt, yr, yc, pid in val_loader:
                    x, yt, yr, yc, pid = (
                        x.to(DEVICE), yt.to(DEVICE), yr.to(DEVICE),
                        yc.to(DEVICE), pid.to(DEVICE)
                    )
                    pt, pr, pc, pa = model(x, pid)
                    v_loss += task_loss(
                        pt, pr, pc, pa, yt, yr, yc, mae_fn, bce_fn, ce_fn
                    ).item()
            v_loss /= len(val_loader)
            print(f"  Epoch {ep+1:>2} | train: {avg_train:.4f} | val: {v_loss:.4f}")

            if v_loss < best_val_loss:
                best_val_loss = v_loss
                patience_cnt  = 0
                best_state    = copy.deepcopy(model.state_dict())
            else:
                patience_cnt += 1
                if patience_cnt >= INC_PATIENCE:
                    print(f"  Early stopping at epoch {ep+1}.")
                    break
        else:
            print(f"  Epoch {ep+1:>2} | train: {avg_train:.4f}  (no val split)")
            best_state = copy.deepcopy(model.state_dict())

    model.load_state_dict(best_state)

    # ── 9. Update replay buffer (FIFO) ───────────────────────────────────
    print("\nUpdating replay buffer …")
    new_buffer_samples = []
    for batch in DataLoader(new_train_ds, batch_size=BATCH_SIZE):
        x_b, yt_b, yr_b, yc_b, pid_b = [t.cpu() for t in batch]
        for i in range(len(pid_b)):
            new_buffer_samples.append(
                (x_b[i], yt_b[i], yr_b[i], yc_b[i], pid_b[i])
            )

    updated_buffer = replay_buffer + new_buffer_samples
    if len(updated_buffer) > REPLAY_BUFFER_SIZE:
        updated_buffer = updated_buffer[-REPLAY_BUFFER_SIZE:]

    torch.save(updated_buffer, replay_save_path)
    print(f"  Buffer updated: {len(replay_buffer):,} → {len(updated_buffer):,} samples")

    # ── 10. Save updated checkpoint ──────────────────────────────────────
    print("Computing training canary proof …")
    canary_proof = compute_and_save_canaries(model, train_new, features, DEVICE)
    if canary_proof is None:
        raise RuntimeError(
            "Canary proof could not be computed — train_new has too few samples "
            "to build a single window. The checkpoint will NOT be saved to avoid "
            "creating an unverifiable model."
        )
    
    print("Saving rolling context …")

    rolling_context = (
        raw_combined
        .sort_values(["province", "timestamp"])
        .groupby("province", group_keys=False)
        .tail(ROLLING_BUFFER_ROWS)
        .reset_index(drop=True)
    )

    print(f"  Rolling context saved: {len(rolling_context):,} rows")

    torch.save({
        "model_state":        model.state_dict(),
        "A_norm":             A_norm.cpu(),
        "scalers":            scalers,
        "label_encoder":      le,
        "features":           features,
        "num_provinces":      num_provs,
        "hidden_dim":         hidden_dim,
        "last_trained_until": str(new_end_ts),
        "canary_proof":       canary_proof,
        "rolling_context": rolling_context.to_dict(orient="records"), 
    }, save_model_path)

    print(f"\nDone. Model updated through {new_end_ts}.")
    return True


# ═════════════════════════════════════════════════════════════════════════════
# ENTRY POINT
# ═════════════════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    print("\n===== PATH INFO =====")
    print("[INFO] MODEL_PATH:", MODEL_PATH)
    print("[INFO] NEW_MODEL_PATH:", NEW_MODEL_PATH)
    print("[INFO] REPLAY_BUFFER_PATH:", REPLAY_BUFFER_PATH)
    print("[INFO] RESULT_REPLAY_BUFFER_PATH:", RESULT_REPLAY_BUFFER_PATH)
    print("=====================\n")

    if MODEL_PATH:
        print(f"[INFO] Loading model: {MODEL_PATH}")
        verify_training_cutoff(MODEL_PATH, strict=True)
    else:
        print("[INFO] No existing model → training from scratch")

    updated = incremental_update(
        model_path=MODEL_PATH,
        save_model_path=NEW_MODEL_PATH,
        replay_path=REPLAY_BUFFER_PATH,
        replay_save_path=RESULT_REPLAY_BUFFER_PATH,
    )

    if updated:
        evaluation("DaNang",    model_path=NEW_MODEL_PATH)
        evaluation("HoChiMinh", model_path=NEW_MODEL_PATH)
        evaluation("HaNoi",     model_path=NEW_MODEL_PATH)
