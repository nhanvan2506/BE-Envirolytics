import torch
import torch.nn as nn
import torch.nn.functional as F
import pandas as pd
import numpy as np
from torch_geometric.nn import GCNConv
from sklearn.preprocessing import StandardScaler, LabelEncoder, MinMaxScaler
from sklearn.neighbors import kneighbors_graph
from sklearn.metrics import mean_absolute_error, mean_absolute_percentage_error
import matplotlib.pyplot as plt
import joblib
import os
from datetime import datetime
import warnings
warnings.filterwarnings('ignore')

print("LSTM before incremental")
DATA_PATH = "/kaggle/input/vietnam-weather-2024-2025-perfect-csv/vietnam_weather_2024_2025_PERFECT.csv" 

MODEL_DIR = "/kaggle/working/models"
os.makedirs(MODEL_DIR, exist_ok=True)

MODEL_SAVE_PATH = os.path.join(MODEL_DIR, 'best_weather_model_v6_rain_cls_temp_lstm.pth')
SCALER_X_PATH = os.path.join(MODEL_DIR, 'scaler_features_lstm.pkl')
SCALER_TEMP_PATH = os.path.join(MODEL_DIR, 'scaler_temp_lstm.pkl')
ENCODER_SAVE_PATH = os.path.join(MODEL_DIR, 'province_encoder_lstm_v5.pkl')

# =======================

SEQ_LEN = 168
BATCH_SIZE = 64
DEVICE = torch.device('cuda' if torch.cuda.is_available() else 'cpu')
print(f"Device: {DEVICE}")

df = pd.read_csv(DATA_PATH)
df['timestamp'] = pd.to_datetime(df['timestamp'])
df = df.sort_values(['timestamp', 'province']).reset_index(drop=True)

feature_cols = [
    'temperature_2m', 'relative_humidity_2m', 'rain', 'dew_point_2m',
    'surface_pressure', 'cloud_cover', 'cloud_cover_low', 'cloud_cover_mid',
    'cloud_cover_high', 'wind_speed_10m', 'wind_speed_100m',
    'wind_direction_10m', 'wind_direction_100m', 'wind_gusts_10m'
]

target_cols = ['temperature_2m', 'rain']

df['hour'] = df['timestamp'].dt.hour
df['dayofyear'] = df['timestamp'].dt.dayofyear
df['sin_hour'] = np.sin(2 * np.pi * df['hour'] / 24)
df['cos_hour'] = np.cos(2 * np.pi * df['hour'] / 24)
df['sin_doy'] = np.sin(2 * np.pi * df['dayofyear'] / 365.25)
df['cos_doy'] = np.cos(2 * np.pi * df['dayofyear'] / 365.25)

feature_cols += ['sin_hour', 'cos_hour', 'sin_doy', 'cos_doy']
df = df.dropna(subset=['province', 'timestamp'] + feature_cols)

le = LabelEncoder()
df['province_id'] = le.fit_transform(df['province'])
num_provinces = len(le.classes_)
print(f"→ Có {num_provinces} tỉnh/thành duy nhất")
joblib.dump(le, ENCODER_SAVE_PATH)
if 'latitude' in df.columns and 'longitude' in df.columns:
    # coords_df = df.groupby('province')[['latitude', 'longitude']].mean()
    # coords = coords_df.reindex(le.classes_).fillna(method='ffill').values
    coords_df = df.groupby('province_id')[['latitude', 'longitude']].mean()
    coords = coords_df.sort_index().values

else:
    print("Không có tọa độ → dùng tọa độ mặc định ngẫu nhiên gần đúng VN")
    coords = np.array([[np.random.uniform(8.4, 23.4), np.random.uniform(102.1, 109.5)] for _ in range(num_provinces)])
    coords[:, 0] += np.linspace(-2, 2, num_provinces)

def haversine(lat1, lon1, lat2, lon2):
    R = 6371.0
    lat1, lon1, lat2, lon2 = map(np.radians, [lat1, lon1, lat2, lon2])
    dlat = lat2 - lat1
    dlon = lon2 - lon1
    a = np.sin(dlat/2)**2 + np.cos(lat1) * np.cos(lat2) * np.sin(dlon/2)**2
    return 2 * R * np.arctan2(np.sqrt(a), np.sqrt(1 - a))

dist_matrix = np.zeros((num_provinces, num_provinces))
for i in range(num_provinces):
    for j in range(num_provinces):
        dist_matrix[i, j] = haversine(coords[i,0], coords[i,1], coords[j,0], coords[j,1])

k = min(8, num_provinces - 1)
knn_graph = kneighbors_graph(dist_matrix, n_neighbors=k, include_self=False)
edge_index = torch.tensor(np.array(knn_graph.nonzero()), dtype=torch.long, device=DEVICE)
print(f"→ Đồ thị: {num_provinces} nodes, {edge_index.shape[1]//2} cạnh mỗi node")

dates = sorted(df['timestamp'].unique())
date_to_idx = {d: i for i, d in enumerate(dates)}
T = len(dates)

n_features = len(feature_cols)
X = np.zeros((T, num_provinces, n_features))
y_temp = np.zeros((T, num_provinces))
y_rain = np.zeros((T, num_provinces))

for _, row in df.iterrows():
    t_idx = date_to_idx[row['timestamp']]
    p_idx = row['province_id']
    X[t_idx, p_idx] = row[feature_cols].values
    y_temp[t_idx, p_idx] = row['temperature_2m']
    y_rain[t_idx, p_idx] = row['rain']

for i in range(num_provinces):
    for f in range(n_features):
        X[:, i, f] = pd.Series(X[:, i, f]).ffill().bfill().values
    y_temp[:, i] = pd.Series(y_temp[:, i]).ffill().bfill()
    y_rain[:, i] = pd.Series(y_rain[:, i]).ffill().bfill()

print("→ Dữ liệu hoàn chỉnh.")

scalers_X = {}
scalers_temp = {}  
X_scaled = np.zeros_like(X, dtype=float)  
y_temp_scaled = np.zeros_like(y_temp, dtype=float)

for p in range(num_provinces):
    scalers_X[p] = MinMaxScaler(feature_range=(0, 1)) 
    X_scaled[:, p, :] = scalers_X[p].fit_transform(X[:, p, :])  
    scalers_temp[p] = MinMaxScaler(feature_range=(0, 1)) 
    y_temp_scaled[:, p] = scalers_temp[p].fit_transform(y_temp[:, p].reshape(-1, 1)).flatten()
for p in range(num_provinces):
    joblib.dump(scalers_X[p], f'scaler_X_province_{p}.pkl')
    joblib.dump(scalers_temp[p], f'scaler_temp_province_{p}.pkl')

print("→ Đã scale per-province.")

def classify_rain(x):
    if x == 0:
        return 0
    elif x < 5:
        return 1
    return 2

y_rain_cls = np.vectorize(classify_rain)(y_rain)

lagged_features = []
for lag in [1, 2, 3]:
    lagged_temp = np.roll(y_temp_scaled, lag, axis=0)
    lagged_temp[:lag] = lagged_temp[lag]
    lagged_features.append(lagged_temp[..., None])

    lagged_rain = np.roll(y_rain_cls.astype(np.float32), lag, axis=0)
    lagged_rain[:lag] = lagged_rain[lag]
    lagged_features.append(lagged_rain[..., None])

if lagged_features:
    X_scaled = np.concatenate([X_scaled] + lagged_features, axis=-1)
n_features = X_scaled.shape[-1]
print(f"→ Tổng features sau lagged: {n_features}")

num_rain_classes = 3
Horizon = 72
stride=12
X_seq, y_temp_seq, y_rain_seq = [], [], []
for i in range(SEQ_LEN, T - Horizon, stride):
    X_seq.append(X_scaled[i - SEQ_LEN:i])
    y_temp_seq.append(y_temp_scaled[i:i + Horizon])  
    y_rain_seq.append(y_rain_cls[i : i + Horizon])

X_seq = torch.tensor(np.stack(X_seq), dtype=torch.float)
y_temp_seq = torch.tensor(np.stack(y_temp_seq), dtype=torch.float)
y_rain_seq = torch.tensor(np.stack(y_rain_seq), dtype=torch.long)   
split = int(0.9 * len(X_seq))
X_train, X_val = X_seq[:split], X_seq[split:]
y_temp_train, y_temp_val = y_temp_seq[:split], y_temp_seq[split:]
y_rain_train, y_rain_val = y_rain_seq[:split], y_rain_seq[split:]

class WeatherGCNLSTM(nn.Module):
    def __init__(self, n_nodes=num_provinces, n_feat=n_features, horizon=Horizon, num_rain_classes=3):
        super().__init__()
        self.node_emb = nn.Embedding(n_nodes, 16)
        self.gcn1 = GCNConv(64, 64)
        self.gcn2 = GCNConv(64, 48)
        self.lstm = nn.LSTM(48 * n_nodes, 128, num_layers=2, batch_first=True, dropout=0.3)
        self.decoder_lstm = nn.LSTM(input_size = 48 * n_nodes + 2 * n_nodes,hidden_size = 128,num_layers = 2,batch_first = True,dropout = 0.3)
        self.decoder_dropout = nn.Dropout(0.4)
        self.head_temp_dec = nn.Linear(128, n_nodes) 
        self.head_rain_dec = nn.Linear(128, n_nodes * num_rain_classes)  
        self.horizon = horizon
        self.n_nodes = n_nodes
        self.num_rain_classes = num_rain_classes
        self.temp_conv = nn.Conv1d(in_channels = n_features + 16, out_channels = 64, kernel_size = 3, padding = 1,)

    def forward(self, x, edge_index):
        B, T_in, N, Fdim = x.shape  
        assert N == self.n_nodes, f"N mismatch: data={N}, model={self.n_nodes}"
        node_ids = torch.arange(N, device=x.device)
        emb = self.node_emb(node_ids)                        
        emb = emb.unsqueeze(0).unsqueeze(0).repeat(B, T_in, 1, 1)  
        x = torch.cat([x, emb], dim=-1) 
        x = x.permute(0, 2, 3, 1) 
        x = x.reshape(B * N, Fdim + 16, T_in)
        x = self.temp_conv(x)            
        x = F.relu(x)
        x = x.reshape(B, N, 64, T_in)                    
        x = x.permute(0, 3, 1, 2)                       
        out = []
        for t in range(T_in):
            xt = x[:, t]                                 
            h = F.relu(self.gcn1(xt, edge_index))         
            h = F.relu(self.gcn2(h, edge_index))          
            out.append(h)
    
        encoder_out = torch.stack(out, dim=1)              
        encoder_out = encoder_out.reshape(B, T_in, -1)   
        lstm_out, (h_n, c_n) = self.lstm(encoder_out)
        temp_preds = torch.zeros(B, self.horizon, self.n_nodes, device=x.device)
        rain_logits = torch.zeros(B, self.horizon, self.n_nodes, self.num_rain_classes, device=x.device)
    
        decoder_input = encoder_out[:, -1, :].unsqueeze(1)  # [B, 1, N*48]
        prev_temp = torch.zeros(B, 1, self.n_nodes, device=x.device)
        prev_rain = torch.zeros(B, 1, self.n_nodes, device=x.device)
    
        for step in range(self.horizon):
            prev_temp_flat = prev_temp.view(B, 1, -1)      
            prev_rain_flat = prev_rain.view(B, 1, -1)
            decoder_input = torch.cat([decoder_input[:, -1:, :], prev_temp_flat, prev_rain_flat], dim=-1)
            dec_out, (h_n, c_n) = self.decoder_lstm(decoder_input, (h_n, c_n))
            dec_out = self.decoder_dropout(dec_out[:, -1, :])  
            temp_step = self.head_temp_dec(dec_out).view(B, self.n_nodes)
            rain_step = self.head_rain_dec(dec_out).view(B, self.n_nodes, self.num_rain_classes)
            temp_preds[:, step, :] = temp_step
            rain_logits[:, step, :, :] = rain_step
            prev_temp = temp_step.unsqueeze(1)
            prev_rain = rain_step.argmax(-1).float().unsqueeze(1)
    
        return temp_preds, rain_logits

model = WeatherGCNLSTM(n_nodes=num_provinces, n_feat=n_features, horizon=Horizon, num_rain_classes=3).to(DEVICE)
optimizer = torch.optim.Adam(model.parameters(), lr=0.001, weight_decay=1e-5)

scheduler = torch.optim.lr_scheduler.ReduceLROnPlateau(optimizer, mode='min', factor=0.5, patience=5, verbose=True, min_lr=1e-6)

criterion_temp = nn.MSELoss(reduction='mean')  
criterion_rain = nn.CrossEntropyLoss(reduction='mean')

patience = 20
counter = 0

best_val_loss = float('inf')

for epoch in range(1, 201):
    model.train()
    train_loss = 0

    for i in range(0, len(X_train), BATCH_SIZE):
        xb = X_train[i:i+BATCH_SIZE].to(DEVICE)
        yb_temp = y_temp_train[i:i+BATCH_SIZE].to(DEVICE)
        yb_rain = y_rain_train[i:i+BATCH_SIZE].to(DEVICE)
        
        optimizer.zero_grad()
        pred_temp, pred_rain = model(xb, edge_index)
        B, H, N = pred_temp.shape  
        weights = torch.linspace(1.0, 0.1, steps=H, device=DEVICE)   
        weights = weights.view(1, H, 1).expand(B, H, N) 
        squared_error = (pred_temp - yb_temp) ** 2                      
        weighted_se = weights * squared_error                            
        loss_temp = weighted_se.mean()                                 
        loss_rain = criterion_rain(pred_rain.view(-1, num_rain_classes), yb_rain.view(-1))
        loss = loss_temp + 1.5 * loss_rain
        loss.backward()
        torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
        optimizer.step()
        train_loss += loss.item()
        loss.backward()
        torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
        optimizer.step()
        train_loss += loss.item()

    model.eval()
    val_temp_mae, val_rain_acc = 0, 0
    with torch.no_grad():
        for i in range(0, len(X_val), BATCH_SIZE):
            xb = X_val[i:i+BATCH_SIZE].to(DEVICE)
            yt = y_temp_val[i:i+BATCH_SIZE].cpu().numpy()
            yr = y_rain_val[i:i+BATCH_SIZE].cpu().numpy()

            pt, pr = model(xb, edge_index)
            pt = pt.cpu().numpy()
            pr_cls = pr.cpu().numpy().argmax(axis=-1)   

            val_temp_mae += mean_absolute_error(yt.flatten(), pt.flatten())
            val_rain_acc += (pr_cls == yr).mean()      

    val_temp_mae /= (len(X_val) // BATCH_SIZE + 1)
    val_rain_acc /= (len(X_val) // BATCH_SIZE + 1)
    val_loss = val_temp_mae + (1 - val_rain_acc)

    print(f"Epoch {epoch:03d} | Train Loss: {train_loss:.4f} | Val Loss: {val_loss:.4f} | Val Temp MAE: {val_temp_mae:.3f} | Val Rain Acc: {val_rain_acc:.3f}")

    if val_loss < best_val_loss:
        best_val_loss = val_loss
        torch.save(model.state_dict(), MODEL_SAVE_PATH)
        counter = 0
        print("Save best model")
    else:
        counter += 1
        if counter >= patience:
            print("Early stopping")
            break

print("Done.")
