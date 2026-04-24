import pandas as pd
import numpy as np
import torch
import torch.nn as nn
from torch.utils.data import Dataset, DataLoader
from sklearn.preprocessing import StandardScaler, LabelEncoder
from tqdm import tqdm
import matplotlib.pyplot as plt

DEVICE = "cuda" if torch.cuda.is_available() else "cpu"

SEQ_LEN = 24
PRED_LEN = 48
BATCH_SIZE = 64
HIDDEN_DIM = 64
EPOCHS = 30
LR = 3e-4
DROPOUT_RATE = 0.2
PATIENCE = 15

DATA_PATH = "/kaggle/input/data-to-train-lstm/vietnam_weather_2024_2025_PERFECT.csv"
MODEL_PATH = "/kaggle/working/gcn_st_lstm_rolling.pt"

class WeatherDataset(Dataset):
    def __init__(self, df, stride=2):
        self.stride = stride
        self.seq_len = SEQ_LEN
        self.pred_len = PRED_LEN
        self.data = {}
        self.index_map = []
        self.timestamps = {}
        grouped = df.groupby("province_id")

        for pid, sub in grouped:
            sub = sub.sort_values("timestamp")
            self.timestamps[pid] = sub["timestamp"].values
            X = sub[FEATURES].values.astype(np.float32)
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
        last_ts = pd.to_datetime(self.timestamps[pid][i+self.seq_len-1])
        return (torch.from_numpy(x_seq), torch.from_numpy(yt_seq), torch.from_numpy(yr_seq), torch.from_numpy(yc_seq),
                torch.tensor(pid, dtype=torch.long), torch.tensor(last_ts.hour, dtype=torch.float32),
                torch.tensor(last_ts.dayofyear, dtype=torch.float32), torch.tensor(last_ts.year, dtype=torch.float32))

class GCNLayer(nn.Module):
    def __init__(self, in_dim, out_dim):
        super().__init__()
        self.lin = nn.Linear(in_dim, out_dim)
    def forward(self, x, A): return self.lin(A @ x)

class DecoderAttention(nn.Module):
    def __init__(self, hidden_dim):
        super().__init__()
        self.W = nn.Linear(hidden_dim, hidden_dim)
        self.v = nn.Linear(hidden_dim, 1, bias=False)
    def forward(self, enc_out, dec_h):
        dec_h = dec_h.unsqueeze(1)
        score = self.v(torch.tanh(self.W(enc_out) + dec_h))
        alpha = torch.softmax(score, dim=1)
        return (alpha * enc_out).sum(dim=1)

class GCN_ST_LSTM(nn.Module):
    def __init__(self, input_dim, hidden_dim, num_provinces, dropout_rate=0.4):
        super().__init__()
        self.gcn1 = GCNLayer(input_dim, input_dim)
        self.gcn2 = GCNLayer(input_dim, input_dim)

        self.encoder = nn.LSTM(
            input_dim + 16, hidden_dim,
            num_layers=2, batch_first=True, dropout=dropout_rate
        )

        # ĐÃ SỬA: Thêm 4 chiều cho time features (sin_hour, cos_hour, sin_doy, cos_doy)
        self.decoder = nn.LSTM(hidden_dim + 2 + 4, hidden_dim, batch_first=True)

        self.attn   = DecoderAttention(hidden_dim)
        self.enc_ln = nn.LayerNorm(hidden_dim)

        self.temp_head = nn.Linear(hidden_dim, 1)

        self.rain_shared = nn.Sequential(nn.Linear(hidden_dim, hidden_dim // 2), nn.ReLU())
        self.rain_prob   = nn.Linear(hidden_dim // 2, 1)
        self.rain_cls    = nn.Linear(hidden_dim // 2, 3)

        self.temp_idx     = FEATURES.index("temperature_2m")
        self.sin_hour_idx = FEATURES.index("sin_hour")
        self.cos_hour_idx = FEATURES.index("cos_hour")
        self.sin_doy_idx  = FEATURES.index("sin_doy")
        self.cos_doy_idx  = FEATURES.index("cos_doy")

        self.dropout  = nn.Dropout(dropout_rate)
        self.ln       = nn.LayerNorm(hidden_dim)
        self.prov_emb = nn.Embedding(num_provinces, 16)

    def forward(self, x, pid, initial_hours, initial_doys, initial_years, y_temp=None, teacher_forcing=0.0):
        B, T, F = x.shape
        emb = self.prov_emb(pid).unsqueeze(1).repeat(1, T, 1)
        curr_h, curr_doy, curr_yr = initial_hours, initial_doys, initial_years

        # --- GCN spatial mixing ---
        unique_pids, inverse = torch.unique(pid, return_inverse=True)
        sub_A = A_norm[unique_pids][:, unique_pids]
        node_feat = torch.zeros(len(unique_pids), F, device=x.device)
        node_feat.index_add_(0, inverse, x[:, -1, :])
        node_feat = node_feat / torch.bincount(inverse).clamp(min=1).unsqueeze(1)
        node_feat = torch.relu(self.gcn1(node_feat, sub_A))
        node_feat = torch.relu(self.gcn2(node_feat, sub_A))
        x = x + node_feat[inverse].unsqueeze(1)

        # --- Encoder ---
        x_enc = torch.cat([x, emb], dim=-1)
        enc_out, (h, c) = self.encoder(x_enc)

        enc_out = self.enc_ln(enc_out)
        enc_out = self.dropout(enc_out)

        h_dec = self.dropout(h[-1:])
        c_dec = self.dropout(c[-1:])

        preds_t, preds_rp, preds_rc = [], [], []

        prev_temp      = x[:, -1, self.temp_idx]
        prev_rain_prob = torch.zeros(B, device=x.device)
        prev_feat      = x[:, -1, :F].clone()

        for t in range(PRED_LEN):
            context = self.attn(enc_out, h_dec[-1])
            context = self.dropout(context)

            # ĐÃ SỬA: Trích xuất time features và nối vào input của Decoder
            time_feats = prev_feat[:, [self.sin_hour_idx, self.cos_hour_idx, self.sin_doy_idx, self.cos_doy_idx]]

            dec_in = torch.cat([
                context,
                prev_temp.unsqueeze(1),
                prev_rain_prob.unsqueeze(1),
                time_feats
            ], dim=1).unsqueeze(1)

            out, (h_dec, c_dec) = self.decoder(dec_in, (h_dec, c_dec))
            out = self.dropout(out.squeeze(1))
            out = self.ln(out)

            t_t = self.temp_head(out).squeeze(-1)

            rain_feat = self.rain_shared(out.detach())
            rp = self.rain_prob(rain_feat).squeeze(-1)
            rc = self.rain_cls(rain_feat)

            preds_t.append(t_t)
            preds_rp.append(rp)
            preds_rc.append(rc)

            if y_temp is not None:
                use_tf = (torch.rand(B, device=x.device) < teacher_forcing) & self.training
                t_used = torch.where(use_tf, y_temp[:, t], t_t)
            else:
                t_used = t_t

            # --- Advance time encoding ---
            next_h_raw   = curr_h + 1
            next_h       = next_h_raw % 24
            day_inc      = next_h_raw // 24
            next_doy_raw = curr_doy + day_inc
            is_leap  = ((curr_yr.int() % 4 == 0) & (curr_yr.int() % 100 != 0)) | (curr_yr.int() % 400 == 0)
            days_yr  = torch.where(is_leap, 366.0, 365.0)
            yr_inc   = (next_doy_raw > days_yr).float()
            next_doy = torch.where(yr_inc == 1.0, next_doy_raw - days_yr, next_doy_raw)
            next_doy = torch.where(next_doy <= 0, days_yr + next_doy, next_doy)
            next_yr  = curr_yr + yr_inc

            nf = prev_feat.clone()
            nf[:, self.sin_hour_idx], nf[:, self.cos_hour_idx] = torch.sin(2*np.pi*next_h/24),        torch.cos(2*np.pi*next_h/24)
            nf[:, self.sin_doy_idx],  nf[:, self.cos_doy_idx]  = torch.sin(2*np.pi*next_doy/days_yr), torch.cos(2*np.pi*next_doy/days_yr)
            prev_feat = nf

            prev_temp      = t_used
            prev_rain_prob = torch.sigmoid(rp).detach()

            curr_h, curr_doy, curr_yr = next_h, next_doy, next_yr

        return torch.stack(preds_t, 1), torch.stack(preds_rp, 1), torch.stack(preds_rc, 1)

df = pd.read_csv(DATA_PATH)
df["timestamp"] = pd.to_datetime(df["timestamp"])
df = df.sort_values(["province", "timestamp"]).reset_index(drop=True)

split_val, split_test = "2025-09-01", "2025-11-01"
train_df = df[df["timestamp"] < split_val].copy()
val_df = df[(df["timestamp"] >= split_val) & (df["timestamp"] < split_test)].copy()
test_df = df[df["timestamp"] >= split_test].copy()

FEATURES = ["temperature_2m", "relative_humidity_2m", "dew_point_2m",
            "surface_pressure", "cloud_cover_mid", "cloud_cover_high", "wind_speed_10m",
            "wind_gusts_10m", "sin_hour", "cos_hour", "sin_doy", "cos_doy"]

def prep(d):
    d = d.groupby("province", group_keys=False).apply(lambda g: g.interpolate().bfill().ffill())
    d["hour"] = d["timestamp"].dt.hour
    d["doy"] = d["timestamp"].dt.dayofyear
    d["sin_hour"], d["cos_hour"] = np.sin(2*np.pi*d["hour"]/24), np.cos(2*np.pi*d["hour"]/24)
    d["sin_doy"], d["cos_doy"] = np.sin(2*np.pi*d["doy"]/365.25), np.cos(2*np.pi*d["doy"]/365.25)
    d["rain_class"] = d["rain"].apply(lambda x: 0 if x==0 else (1 if x<5 else 2))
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

train_loader = DataLoader(WeatherDataset(train_df), batch_size=BATCH_SIZE, shuffle=True)
val_loader = DataLoader(WeatherDataset(val_df), batch_size=BATCH_SIZE, shuffle=False)

model = GCN_ST_LSTM(len(FEATURES), HIDDEN_DIM, num_provinces, DROPOUT_RATE).to(DEVICE)
opt = torch.optim.Adam(model.parameters(), lr=LR)

# ĐÃ SỬA: Đổi nn.MSELoss() thành nn.L1Loss() để giảm MAE
mae_loss = nn.L1Loss() 
bce, ce = nn.BCEWithLogitsLoss(), nn.CrossEntropyLoss()

best_val, patience_cnt, best_state = float("inf"), 0, None
for ep in range(EPOCHS):
    model.train(); total_loss = 0; tf = max(0.1, 1.0 - ep / (EPOCHS * 1.5))
    for x, yt, yr, yc, pid, ih, idoy, iyr in tqdm(train_loader):
        x, yt, yr, yc, pid, ih, idoy, iyr = x.to(DEVICE), yt.to(DEVICE), yr.to(DEVICE), yc.to(DEVICE), pid.to(DEVICE), ih.to(DEVICE), idoy.to(DEVICE), iyr.to(DEVICE)
        opt.zero_grad()
        pt, pr, pc = model(x, pid, ih, idoy, iyr, y_temp=yt, teacher_forcing=tf)
        
        # ĐÃ SỬA: Cập nhật loss
        loss = mae_loss(pt, yt) + 0.1 * bce(pr, (yc > 0).float()) + 0.3 * ce(pc.view(-1, 3), yc.view(-1))
        
        loss.backward(); torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0); opt.step(); total_loss += loss.item()

    model.eval(); v_loss = 0
    with torch.no_grad():
        for x, yt, yr, yc, pid, ih, idoy, iyr in val_loader:
            x, yt, yr, yc, pid, ih, idoy, iyr = x.to(DEVICE), yt.to(DEVICE), yr.to(DEVICE), yc.to(DEVICE), pid.to(DEVICE), ih.to(DEVICE), idoy.to(DEVICE), iyr.to(DEVICE)
            pt, pr, pc = model(x, pid, ih, idoy, iyr)
            
            # ĐÃ SỬA: Cập nhật loss cho tập validation
            v_loss += (mae_loss(pt, yt) + 0.1 * bce(pr, (yc > 0).float()) + 0.3 * ce(pc.view(-1, 3), yc.view(-1))).item()
            
    v_loss /= len(val_loader)
    print(f"Epoch {ep+1} | Train Loss: {total_loss/len(train_loader):.4f} | Val Loss: {v_loss:.4f}")
    
    # ĐÃ SỬA: Thay `epoch` bằng `ep`
    if ep >= 15:
        if v_loss < best_val:
            best_val, patience_cnt, best_state = v_loss, 0, model.state_dict()
        else:
            patience_cnt += 1
            if patience_cnt >= PATIENCE:
                break

if best_state: model.load_state_dict(best_state)

# Ghi chú: Lưu `scalers` dạng dictionary thay vì `scaler` đơn lẻ
torch.save({"model_state": model.state_dict(), "A_norm": A_norm.cpu(), "scalers": scalers, "label_encoder": le, "features": FEATURES, "num_provinces": num_provinces}, MODEL_PATH)
print("Model saved.")

import torch
import torch.nn as nn
import numpy as np
import pandas as pd
from torch.utils.data import DataLoader, Dataset
from sklearn.preprocessing import LabelEncoder
import matplotlib.pyplot as plt
from tqdm import tqdm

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

    for x, yt, yr, yc, pid, ih, idoy, iyr in tqdm(loader, desc="Evaluating"):
        x, yt, pid, ih, idoy, iyr = x.to(DEVICE), yt.to(DEVICE), pid.to(DEVICE), ih.to(DEVICE), idoy.to(DEVICE), iyr.to(DEVICE)
        
        pt, pr, pc = model(x, pid, ih, idoy, iyr)
        
        # Tính loss chung dùng MAE
        loss = mae_loss(pt, yt) + 0.1 * bce(pr, (yc.to(DEVICE) > 0).float()) + 0.3 * ce(pc.view(-1, 3), yc.to(DEVICE).view(-1))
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
# Nhớ khai báo class GCN_ST_LSTM giống với lúc train ở block trước
model = GCN_ST_LSTM(len(FEATURES), HIDDEN_DIM, num_provinces).to(DEVICE)
model.load_state_dict(checkpoint["model_state"])

# Chuẩn bị Test Loader và Đánh giá
test_loader = DataLoader(WeatherDataset(test_df), batch_size=BATCH_SIZE, shuffle=False)
loss, mae = evaluate(model, test_loader)
print(f"\nTest MAE (Thực tế - Độ C): {mae:.4f}")

# Hàm Forecast cho 1 tỉnh cụ thể
def forecast(province_name):
    model.eval()
    pid = le.transform([province_name])[0]
    
    # Lấy scaler đúng của tỉnh đó
    sc = scalers[pid] 
    
    hist = test_df[test_df["province"] == province_name].sort_values("timestamp").tail(SEQ_LEN)
    
    # Dùng scaler của tỉnh để transform input
    x = torch.tensor(sc.transform(hist[FEATURES].values), dtype=torch.float32).unsqueeze(0).to(DEVICE)
    last_ts = pd.to_datetime(hist["timestamp"].iloc[-1])
    
    with torch.no_grad():
        pt, pr, _ = model(x, torch.tensor([pid]).to(DEVICE), torch.tensor([float(last_ts.hour)]).to(DEVICE), torch.tensor([float(last_ts.dayofyear)]).to(DEVICE), torch.tensor([float(last_ts.year)]).to(DEVICE))
        
    t_idx = FEATURES.index("temperature_2m")
    
    # Dùng scaler của tỉnh để inverse transform output
    t_real = pt[0].cpu().numpy() * sc.scale_[t_idx] + sc.mean_[t_idx]
    p_real = torch.sigmoid(pr[0]).cpu().numpy()
    
    print(f"\n--- {province_name} Forecast ---")
    print(f"Temps (5h đầu): {t_real[:5]}")
    print(f"Rain Probs (5h đầu): {p_real[:5]}")

# Chạy thử
for p in ["HoChiMinh", "HaNoi", "DaNang", "NgheAn", "ThanhHoa", "QuangNgai"]: 
    forecast(p)