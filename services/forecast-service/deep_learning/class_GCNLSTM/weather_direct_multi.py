import pandas as pd
import numpy as np
import torch
import torch.nn as nn
from torch.utils.data import Dataset, DataLoader
from sklearn.preprocessing import StandardScaler, LabelEncoder
from tqdm import tqdm
import matplotlib.pyplot as plt
import shutil
import copy
import warnings
warnings.filterwarnings("ignore")

DEVICE = "cuda" if torch.cuda.is_available() else "cpu"

SEQ_LEN = 24
PRED_LEN = 168
BATCH_SIZE = 64
HIDDEN_DIM = 96
EPOCHS = 77
LR = 3e-4
DROPOUT_RATE = 0.2
PATIENCE = 25

DATA_PATH = "/kaggle/input/datasets/vvvann/dataset-n/vietnam_weather_2024_2025_PERFECT.csv"
MODEL_PATH = "/kaggle/working/gcn_st_lstm_rolling.pt"

# FIX #1: Define FEATURES at the top level so WeatherDataset can safely reference it,
# regardless of where in the file instantiation happens.
FEATURES = ["temperature_2m", "relative_humidity_2m", "dew_point_2m",
            "surface_pressure", "cloud_cover_mid", "cloud_cover_high", "wind_speed_10m",
            "wind_gusts_10m", "sin_hour", "cos_hour", "sin_doy", "cos_doy"]

# FIX #5: Pass features as a constructor argument so WeatherDataset is self-contained
# and not tightly coupled to the global FEATURES variable.
class WeatherDataset(Dataset):
    def __init__(self, df, features, stride=1):
        self.stride = stride
        self.seq_len = SEQ_LEN
        self.pred_len = PRED_LEN
        self.features = features  # FIX #5: store locally instead of relying on global
        self.data = {}
        self.index_map = []
        grouped = df.groupby("province_id")

        for pid, sub in grouped:
            sub = sub.sort_values("timestamp")
            X = sub[self.features].values.astype(np.float32)
            yt = sub["temperature_2m"].values.astype(np.float32)
            yr = sub["rain"].values.astype(np.float32)
            yc = sub["rain_class"].values.astype(np.int64)
            total_len = len(sub)
            L = total_len - self.seq_len - self.pred_len + 1
            if L <= 0: continue
            self.data[pid] = (X, yt, yr, yc)
            for i in range(0, L, stride):
                self.index_map.append((pid, i))

    def __len__(self): return len(self.index_map)
    def __getitem__(self, idx):
        pid, i = self.index_map[idx]
        X, yt, yr, yc = self.data[pid]
        x_seq = X[i:i+self.seq_len]
        yt_seq = yt[i+self.seq_len:i+self.seq_len+self.pred_len]
        yr_seq = yr[i+self.seq_len:i+self.seq_len+self.pred_len]
        yc_seq = yc[i+self.seq_len:i+self.seq_len+self.pred_len]
        return (torch.from_numpy(x_seq), torch.from_numpy(yt_seq),
                torch.from_numpy(yr_seq), torch.from_numpy(yc_seq),
                torch.tensor(pid, dtype=torch.long))

class GCNLayer(nn.Module):
    def __init__(self, in_dim, out_dim):
        super().__init__()
        self.lin = nn.Linear(in_dim, out_dim)
    def forward(self, x, A): return self.lin(A @ x)

class EncoderAttentionPool(nn.Module):
    """Soft attention pooling over all encoder timesteps → single context vector."""
    def __init__(self, hidden_dim):
        super().__init__()
        self.v = nn.Linear(hidden_dim, 1, bias=False)
    def forward(self, enc_out):                          # enc_out: (B, T, H)
        alpha = torch.softmax(self.v(enc_out), dim=1)   # (B, T, 1)
        return (alpha * enc_out).sum(dim=1)              # (B, H)

class GCN_ST_LSTM(nn.Module):
    def __init__(self, input_dim, hidden_dim, num_provinces, pred_len, dropout_rate=0.2, A_norm=None):
        super().__init__()
        self.pred_len = pred_len  # stored so forward() doesn't rely on the global constant
        if A_norm is not None:
            self.register_buffer('A_norm', A_norm)
        self.gcn1 = GCNLayer(input_dim, input_dim)
        self.gcn2 = GCNLayer(input_dim, input_dim)

        self.encoder = nn.LSTM(
            input_dim + 16, hidden_dim,
            num_layers=2, batch_first=True, dropout=dropout_rate
        )

        # Direct multi-timestep: attention pool over encoder + future positional embeddings
        self.attn_pool      = EncoderAttentionPool(hidden_dim)
        self.future_pos_emb = nn.Embedding(pred_len, hidden_dim)
        # Combine pooled context (H) + positional embedding (H) → hidden (H)
        self.proj           = nn.Sequential(
            nn.Linear(hidden_dim * 2, hidden_dim),
            nn.ReLU()
        )

        self.enc_ln = nn.LayerNorm(hidden_dim)

        self.temp_head = nn.Sequential(
            nn.Linear(hidden_dim, hidden_dim // 2), nn.ReLU(),
            nn.Linear(hidden_dim // 2, 1)
        )

        self.rain_shared  = nn.Sequential(nn.Linear(hidden_dim, hidden_dim // 2), nn.ReLU())
        self.rain_prob    = nn.Linear(hidden_dim // 2, 1)
        self.rain_cls     = nn.Linear(hidden_dim // 2, 3)
        # Regression head for actual rain amount (mm), supervised by yr
        self.rain_amount  = nn.Linear(hidden_dim // 2, 1)

        self.dropout  = nn.Dropout(dropout_rate)
        self.ln       = nn.LayerNorm(hidden_dim)
        self.prov_emb = nn.Embedding(num_provinces, 16)

    # FIX #2: Removed unused parameters (initial_hours, initial_doys, initial_years,
    # y_temp, teacher_forcing) that were leftover from the old autoregressive design.
    def forward(self, x, pid):
        B, T, F = x.shape
        emb = self.prov_emb(pid).unsqueeze(1).repeat(1, T, 1)

        # --- GCN spatial mixing (full graph) ---
        # Build a (num_provinces, F) feature matrix for ALL nodes so that
        # every edge in A_norm is active during message-passing. Provinces
        # absent from this batch keep zero features but still relay
        # information from their present neighbours.
        num_nodes = self.A_norm.shape[0]
        node_feat = torch.zeros(num_nodes, F, device=x.device)
        counts    = torch.zeros(num_nodes, 1, device=x.device)
        node_feat.index_add_(0, pid, x[:, -1, :])
        counts.index_add_(0, pid, torch.ones(B, 1, device=x.device))
        node_feat = node_feat / counts.clamp(min=1)
        node_feat = torch.relu(self.gcn1(node_feat, self.A_norm))
        node_feat = torch.relu(self.gcn2(node_feat, self.A_norm))
        x = x + node_feat[pid].unsqueeze(1)

        # --- Encoder ---
        x_enc = torch.cat([x, emb], dim=-1)
        enc_out, _ = self.encoder(x_enc)
        enc_out = self.enc_ln(enc_out)
        enc_out = self.dropout(enc_out)

        # --- Attention pooling → single context vector ---
        context = self.attn_pool(enc_out)                          # (B, H)

        # --- Future positional embeddings ---
        pos_ids  = torch.arange(self.pred_len, device=x.device)           # (pred_len,)
        pos_emb  = self.future_pos_emb(pos_ids)                           # (pred_len, H)
        pos_emb  = pos_emb.unsqueeze(0).expand(B, -1, -1)                # (B, pred_len, H)

        # Broadcast context across all future steps and combine
        ctx_exp  = context.unsqueeze(1).expand(-1, self.pred_len, -1)    # (B, pred_len, H)
        combined = self.proj(torch.cat([ctx_exp, pos_emb], dim=-1))       # (B, pred_len, H)
        combined = self.dropout(combined)
        combined = self.ln(combined)

        # --- Direct multi-timestep prediction heads ---
        preds_t  = self.temp_head(combined).squeeze(-1)            # (B, PRED_LEN)

        rain_feat  = self.rain_shared(combined)                        # (B, PRED_LEN, H//2)
        preds_rp   = self.rain_prob(rain_feat).squeeze(-1)             # (B, PRED_LEN)
        preds_rc   = self.rain_cls(rain_feat)                          # (B, PRED_LEN, 3)
        preds_ra   = self.rain_amount(rain_feat).squeeze(-1).clamp(min=0)  # (B, PRED_LEN), non-negative

        return preds_t, preds_rp, preds_rc, preds_ra

df = pd.read_csv(DATA_PATH)
df["timestamp"] = pd.to_datetime(df["timestamp"])
df = df.sort_values(["province", "timestamp"]).reset_index(drop=True)

split_val, split_test = "2025-09-01", "2025-11-01"
train_df = df[df["timestamp"] < split_val].copy()
val_df = df[(df["timestamp"] >= split_val) & (df["timestamp"] < split_test)].copy()
test_df = df[df["timestamp"] >= split_test].copy()

def prep(d):
    d = d.groupby("province", group_keys=False).apply(lambda g: g.ffill().bfill())
    d["hour"] = d["timestamp"].dt.hour
    d["doy"] = d["timestamp"].dt.dayofyear
    d["sin_hour"], d["cos_hour"] = np.sin(2*np.pi*d["hour"]/24), np.cos(2*np.pi*d["hour"]/24)
    d["sin_doy"], d["cos_doy"] = np.sin(2*np.pi*d["doy"]/365.25), np.cos(2*np.pi*d["doy"]/365.25)
    # Use threshold instead of exact float == 0 to avoid floating-point false negatives
    d["rain_class"] = d["rain"].apply(lambda x: 0 if x < 1e-6 else (1 if x < 5 else 2))
    return d

train_df, val_df, test_df = prep(train_df), prep(val_df), prep(test_df)
le = LabelEncoder()
train_df["province_id"] = le.fit_transform(train_df["province"])
val_df["province_id"], test_df["province_id"] = le.transform(val_df["province"]), le.transform(test_df["province"])
num_provinces = len(le.classes_)

# ĐÃ SỬA: Local Scaling theo từng tỉnh thay vì Global Scaling
scalers = {}
for pid in train_df["province_id"].unique():
    sc = StandardScaler()
    # Mask cho train, val, test
    train_mask = train_df["province_id"] == pid
    val_mask = val_df["province_id"] == pid
    test_mask = test_df["province_id"] == pid
    
    # Fit & Transform trên Train
    train_df.loc[train_mask, FEATURES] = sc.fit_transform(train_df.loc[train_mask, FEATURES])
    scalers[pid] = sc
    
    # Transform trên Val & Test
    if val_mask.any():
        val_df.loc[val_mask, FEATURES] = sc.transform(val_df.loc[val_mask, FEATURES])
    if test_mask.any():
        test_df.loc[test_mask, FEATURES] = sc.transform(test_df.loc[test_mask, FEATURES])

# Tính toán ma trận Adjacency (vẫn dùng tọa độ gốc chưa scale)
coords = train_df.groupby("province_id")[["latitude", "longitude"]].mean().sort_index().values
dist = np.linalg.norm(coords[:, None, :] - coords[None, :, :], axis=2)
sigma = np.mean(dist[dist > 0]) + 1e-6
A = np.exp(-dist**2 / (2 * sigma**2)) + np.eye(len(coords))
D = np.diag(1.0 / np.sqrt(A.sum(axis=1)))
A_norm = torch.tensor(D @ A @ D, dtype=torch.float32).to(DEVICE)

# FIX #5: Pass FEATURES explicitly to WeatherDataset
train_loader = DataLoader(WeatherDataset(train_df, FEATURES), batch_size=BATCH_SIZE, shuffle=True)
val_loader = DataLoader(WeatherDataset(val_df, FEATURES), batch_size=BATCH_SIZE, shuffle=False)

model = GCN_ST_LSTM(len(FEATURES), HIDDEN_DIM, num_provinces, PRED_LEN, DROPOUT_RATE, A_norm=A_norm).to(DEVICE)
opt = torch.optim.Adam(model.parameters(), lr=LR)

# ĐÃ SỬA: Đổi nn.MSELoss() thành nn.L1Loss() để giảm MAE
mae_loss = nn.L1Loss() 
bce, ce = nn.BCEWithLogitsLoss(), nn.CrossEntropyLoss()

best_val, patience_cnt, best_state = float("inf"), 0, None
for ep in range(EPOCHS):
    model.train(); total_loss = 0
    for x, yt, yr, yc, pid in tqdm(train_loader):
        x, yt, yr, yc, pid = x.to(DEVICE), yt.to(DEVICE), yr.to(DEVICE), yc.to(DEVICE), pid.to(DEVICE)
        opt.zero_grad()
        pt, pr, pc, pa = model(x, pid)   # direct: no teacher forcing needed
        loss = (mae_loss(pt, yt)
                + 0.1 * bce(pr, (yc > 0).float())
                + 0.3 * ce(pc.reshape(-1, 3), yc.reshape(-1))
                + 0.1 * mae_loss(pa, yr))   # supervise rain amount with yr
        
        loss.backward(); torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0); opt.step(); total_loss += loss.item()

    model.eval(); v_loss = 0
    with torch.no_grad():
        for x, yt, yr, yc, pid in val_loader:
            x, yt, yr, yc, pid = x.to(DEVICE), yt.to(DEVICE), yr.to(DEVICE), yc.to(DEVICE), pid.to(DEVICE)
            pt, pr, pc, pa = model(x, pid)
            v_loss += (mae_loss(pt, yt)
                       + 0.1 * bce(pr, (yc > 0).float())
                       + 0.3 * ce(pc.reshape(-1, 3), yc.reshape(-1))
                       + 0.1 * mae_loss(pa, yr)).item()
            
    v_loss /= len(val_loader)
    print(f"Epoch {ep+1} | Train Loss: {total_loss/len(train_loader):.4f} | Val Loss: {v_loss:.4f}")
    
    if v_loss < best_val:
        best_val, patience_cnt, best_state = v_loss, 0, copy.deepcopy(model.state_dict())
    else:
        patience_cnt += 1
        if patience_cnt >= PATIENCE:
            break

if best_state: model.load_state_dict(best_state)

def compute_canary_proof(model, train_df, features, device, n_canaries=200):
    """
    Runs the FINAL trained model on samples from the tail of train_df and
    records the loss. This becomes the verifiable proof of training cutoff.
    Uses weighted averaging (by actual batch size) to avoid bias from the
    last partial batch.
    """
    model.eval()
    mae_fn = nn.L1Loss(reduction="sum")
    bce_fn = nn.BCEWithLogitsLoss(reduction="sum")
    ce_fn  = nn.CrossEntropyLoss(reduction="sum")

    # Pull samples from the last 20% of training data — closest to last_trained_until
    cutoff_idx = int(len(train_df) * 0.8)
    tail_df    = train_df.iloc[cutoff_idx:].copy()
    canary_ds  = WeatherDataset(tail_df, features)
    if len(canary_ds) == 0:
        print("[WARN] Not enough tail data for canary — skipping.")
        return None

    loader         = DataLoader(canary_ds, batch_size=BATCH_SIZE, shuffle=False)
    canary_samples = []
    total_loss     = 0.0
    total_samples  = 0

    with torch.no_grad():
        for x, yt, yr, yc, pid in loader:
            if len(canary_samples) >= n_canaries:
                break
            x, yt, yr, yc, pid = (
                x.to(device), yt.to(device), yr.to(device),
                yc.to(device), pid.to(device)
            )
            B = x.size(0)
            pt, pr, pc, pa = model(x, pid)

            # sum-reduced loss, then normalize to per-sample-per-step
            loss = (
                mae_fn(pt, yt)
                + 0.1 * bce_fn(pr, (yc > 0).float())
                + 0.3 * ce_fn(pc.reshape(-1, 3), yc.reshape(-1))
                + 0.1 * mae_fn(pa, yr)
            ) / (B * PRED_LEN)

            total_loss    += loss.item() * B   # weight by real batch size
            total_samples += B

            for i in range(B):
                canary_samples.append(
                    (x[i].cpu(), yt[i].cpu(), yr[i].cpu(),
                     yc[i].cpu(), pid[i].cpu())
                )

    avg_loss = total_loss / total_samples
    canary_samples = canary_samples[:n_canaries]
    print(f"Canary proof computed: loss={avg_loss:.6f}  ({len(canary_samples)} samples)")

    return {
        "samples":        canary_samples,
        "expected_loss":  avg_loss,
        "loss_tolerance": avg_loss * 0.5,
        "n_samples":      len(canary_samples),
    }

last_trained_until = str(train_df["timestamp"].max())
canary_proof       = compute_canary_proof(model, train_df, FEATURES, DEVICE)

print

# Ghi chú: Lưu `scalers` dạng dictionary thay vì `scaler` đơn lẻ
torch.save({
    "model_state":        model.state_dict(),
    "A_norm":             A_norm.cpu(),
    "scalers":            scalers,
    "label_encoder":      le,
    "features":           FEATURES,
    "num_provinces":      num_provinces,
    "hidden_dim":         HIDDEN_DIM,          # good to save so incremental never mismatches
    "last_trained_until": last_trained_until,  # ← provable: derived from actual train_df
    "canary_proof":       canary_proof,        # ← verifiable: computed from final model weights
}, MODEL_PATH)
print("Model saved.")

@torch.no_grad()
def evaluate(model, loader, plot_samples=5):
    model.eval()
    total_loss, total_mae, count, plotted_count = 0, 0, 0, 0
    t_idx = FEATURES.index("temperature_2m")
    plotted_pids = set()
    
    # Đồng bộ loss: Đổi mse thành l1_loss (MAE)
    mae_loss = nn.L1Loss()
    bce = nn.BCEWithLogitsLoss()
    ce = nn.CrossEntropyLoss()

    for x, yt, yr, yc, pid in tqdm(loader, desc="Evaluating"):
        x, yt, yr, yc, pid = x.to(DEVICE), yt.to(DEVICE), yr.to(DEVICE), yc.to(DEVICE), pid.to(DEVICE)
        
        pt, pr, pc, pa = model(x, pid)
        
        loss = (mae_loss(pt, yt)
                + 0.1 * bce(pr, (yc > 0).float())
                + 0.3 * ce(pc.reshape(-1, 3), yc.reshape(-1))
                + 0.1 * mae_loss(pa, yr))
        total_loss += loss.item()
        
        # Lấy mean và std của nhiệt độ TƯƠNG ỨNG VỚI TỪNG TỈNH trong batch
        t_means = torch.tensor([scalers[p.item()].mean_[t_idx] for p in pid], device=DEVICE).unsqueeze(1)
        t_stds  = torch.tensor([scalers[p.item()].scale_[t_idx] for p in pid], device=DEVICE).unsqueeze(1)
        
        # Inverse Transform (Vector hóa)
        pt_real = pt * t_stds + t_means
        yt_real = yt * t_stds + t_means
        
        total_mae += torch.sum(torch.abs(pt_real - yt_real)).item()
        count += pt_real.numel()

        # Vẽ biểu đồ mẫu
        if plotted_count < plot_samples:
            for i in range(len(pid)):
                p_id = pid[i].item()
                if p_id not in plotted_pids and plotted_count < plot_samples:
                    plotted_pids.add(p_id)
                    p_name = le.inverse_transform([p_id])[0]
                    plt.figure(figsize=(10, 4))
                    plt.plot(pt_real[i].cpu().numpy(), label="Pred")
                    plt.plot(yt_real[i].cpu().numpy(), label="GT", linestyle="--")
                    plt.title(f"Province: {p_name} (ID: {p_id})")
                    plt.legend(); plt.show()
                    plotted_count += 1
                    
    return total_loss / len(loader), total_mae / count

# Load mô hình
checkpoint = torch.load(MODEL_PATH, map_location=DEVICE, weights_only=False)
A_norm = checkpoint["A_norm"].to(DEVICE)
# SỬA: Đổi từ "scaler" thành "scalers" để nhận nguyên cụm dictionary
scalers = checkpoint["scalers"] 
le = checkpoint["label_encoder"]
FEATURES = checkpoint["features"]

num_provinces = checkpoint.get("num_provinces", len(le.classes_))
model = GCN_ST_LSTM(len(FEATURES), HIDDEN_DIM, num_provinces, PRED_LEN, DROPOUT_RATE, A_norm=A_norm).to(DEVICE)
model.load_state_dict(checkpoint["model_state"])

# Chuẩn bị Test Loader và Đánh giá
# FIX #5: Pass FEATURES explicitly to WeatherDataset
test_loader = DataLoader(WeatherDataset(test_df, FEATURES), batch_size=BATCH_SIZE, shuffle=False)
loss, mae = evaluate(model, test_loader)
print(f"\nTest MAE (Thực tế - Độ C): {mae:.4f}")

# Hàm Forecast cho 1 tỉnh cụ thể
def forecast(province_name):
    model.eval()
    pid = le.transform([province_name])[0]
    
    # Lấy scaler đúng của tỉnh đó
    sc = scalers[pid] 
    
    hist = test_df[test_df["province"] == province_name].sort_values("timestamp").tail(SEQ_LEN)
    
    # FIX #4: Corrected misleading comment. test_df is already scaled (done during
    # preprocessing above), so we use the values directly without re-transforming.
    x = torch.tensor(hist[FEATURES].values, dtype=torch.float32).unsqueeze(0).to(DEVICE)
    last_ts = pd.to_datetime(hist["timestamp"].iloc[-1])
    
    with torch.no_grad():
        pt, pr, _, _ra = model(x, torch.tensor([pid]).to(DEVICE))
        
    t_idx = FEATURES.index("temperature_2m")
    
    # Dùng scaler của tỉnh để inverse transform output
    t_real = pt[0].cpu().numpy() * sc.scale_[t_idx] + sc.mean_[t_idx]
    p_real = torch.sigmoid(pr[0]).cpu().numpy()
    
    print(f"\n--- {province_name} Forecast ---")
    print(f"Temps (5h đầu): {t_real[:5]}")
    print(f"Rain Probs (5h đầu): {p_real[:5]}")

# Chạy thử
for p in ["AnGiang", "BaRiaVungTau", "BacGiang","BacKan","BacLieu"]: 
    forecast(p)

# BUFFER FOR TRAINING

REPLAY_BUFFER_PATH = "/kaggle/working/replay_buffer.pt"
REPLAY_BUFFER_SIZE = 200000

print("Saving replay buffer ...")
buffer = []
# FIX #6: Removed the redundant outer size check. The inner check already
# breaks out of the batch item loop when the buffer is full, so we only
# need to check once (after each batch) whether to stop iterating batches.
for batch in train_loader:
    x, yt, yr, yc, pid = [b.cpu() for b in batch[:5]]
    for i in range(len(pid)):
        buffer.append((x[i], yt[i], yr[i], yc[i], pid[i]))
        if len(buffer) >= REPLAY_BUFFER_SIZE:
            break
    if len(buffer) >= REPLAY_BUFFER_SIZE:
        break

torch.save(buffer, REPLAY_BUFFER_PATH)
print(f"Replay buffer saved → {REPLAY_BUFFER_PATH} ({len(buffer)} samples)")

# ── ONE-TIME BRIDGE: save val+test in original scale for incremental ──
bridge_df = pd.concat([val_df, test_df]).sort_values(
    ["province", "timestamp"]
).reset_index(drop=True)

# Inverse-transform back to original scale per province
for pid in bridge_df["province_id"].unique():
    mask = bridge_df["province_id"] == pid
    bridge_df.loc[mask, FEATURES] = scalers[pid].inverse_transform(
        bridge_df.loc[mask, FEATURES]
    )

# Drop province_id — incremental will re-assign it using the saved label encoder
bridge_df = bridge_df.drop(columns=["province_id"])

BRIDGE_PATH = "/kaggle/working/bridge.csv"
bridge_df.to_csv(BRIDGE_PATH, index=False)

print(f"Bridge saved → {BRIDGE_PATH}")
print(f"  {bridge_df['timestamp'].min()} → {bridge_df['timestamp'].max()}")
print(f"  {len(bridge_df):,} rows")

print("\n=== First 10 rows ===")
print(bridge_df.head(10))

print("\n=== Last 10 rows ===")
print(bridge_df.tail(10))

df_check = pd.read_csv(BRIDGE_PATH, parse_dates=["timestamp"])

print("\nTimestamp range:")
print(df_check['timestamp'].min(), "→", df_check['timestamp'].max())
      
print("\nCheck sorted:")
print(df_check[['province', 'timestamp']].head(5))

for province in df_check['province'].unique():
    print(f"\nProvince {province} - first 3 rows:")
    print(df_check[df_check['province'] == province].head(3))

    print(f"Province {province} - last 3 rows:")
    print(df_check[df_check['province'] == province].tail(3))