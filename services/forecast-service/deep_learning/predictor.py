import torch
import torch.nn as nn
import numpy as np
import pandas as pd
from pathlib import Path

DEVICE = "cuda" if torch.cuda.is_available() else "cpu"

SEQ_LEN = 24
PRED_LEN = 72
HIDDEN_DIM = 96
NUM_PROVINCES=63

FEATURES = [
    "latitude","longitude",
    "temperature_2m","relative_humidity_2m",
    "dew_point_2m","surface_pressure",
    "cloud_cover","cloud_cover_low","cloud_cover_mid","cloud_cover_high",
    "wind_speed_10m","wind_speed_100m",
    "wind_direction_10m","wind_direction_100m",
    "wind_gusts_10m","weather_code"
]

BASE_PATH = Path(__file__).resolve().parent
MODEL_PATH = BASE_PATH / "models" / "gcn_st_lstm_rolling_cuoi.pt"

class GCNLayer(nn.Module):
    def __init__(self, in_dim, out_dim):
        super().__init__()
        self.lin = nn.Linear(in_dim, out_dim)

    def forward(self, x, A):
        return self.lin(A @ x)

class DecoderAttention(nn.Module):
    def __init__(self, hidden_dim):
        super().__init__()
        self.W = nn.Linear(hidden_dim, hidden_dim)
        self.v = nn.Linear(hidden_dim, 1, bias=False)

    def forward(self, enc_out, dec_h):
        dec_h = dec_h.unsqueeze(1)  # (B,1,H)
        score = self.v(torch.tanh(self.W(enc_out) + dec_h))  # (B,T,1)
        alpha = torch.softmax(score, dim=1)
        context = (alpha * enc_out).sum(dim=1)  # (B,H)
        return context


class GCN_ST_LSTM(nn.Module):
    def __init__(self, input_dim, hidden_dim):
        super().__init__()
        self.gcn1 = GCNLayer(input_dim, input_dim)
        self.gcn2 = GCNLayer(input_dim, input_dim)
        self.encoder = nn.LSTM(input_dim, hidden_dim, batch_first=True)
        self.decoder = nn.LSTM(hidden_dim + 1, hidden_dim, batch_first=True)
        self.attn = DecoderAttention(hidden_dim)
        self.temp_head = nn.Linear(hidden_dim, 1)
        self.rain_prob = nn.Linear(hidden_dim, 1)
        self.rain_cls  = nn.Linear(hidden_dim, 3)
        self.temp_idx = FEATURES.index("temperature_2m")

    def forward(self, x, pid, y_temp=None, teacher_forcing=0.0):
        B, T, F = x.shape
        node_feat = torch.zeros(NUM_PROVINCES, F, device=x.device)
        node_feat.index_add_(0, pid, x[:, -1, :])
        counts = torch.bincount(pid, minlength=NUM_PROVINCES).clamp(min=1)
        node_feat = node_feat / counts.unsqueeze(1)
        node_feat = torch.relu(self.gcn1(node_feat, A_norm))
        node_feat = torch.relu(self.gcn2(node_feat, A_norm))
        x = x + node_feat[pid].unsqueeze(1)
        enc_out, (h, c) = self.encoder(x)
        preds_temp, preds_rain_p, preds_rain_c = [], [], []
        prev_temp = x[:, -1, self.temp_idx]
        for t in range(PRED_LEN):
            h_t = h[-1]  
            context_t = self.attn(enc_out, h_t) 
            dec_input = torch.cat(
                [context_t, prev_temp.unsqueeze(1)],
                dim=1
            ).unsqueeze(1)  
            dec_out, (h, c) = self.decoder(dec_input, (h, c))
            dec_out = dec_out.squeeze(1)

            temp_t = self.temp_head(dec_out).squeeze(-1)
            rain_logit = self.rain_prob(dec_out)   
            rain_c = self.rain_cls(dec_out)
            preds_temp.append(temp_t)
            preds_rain_p.append(rain_logit.squeeze(-1))
            preds_rain_c.append(rain_c)

            if self.training and y_temp is not None:
                use_gt = torch.rand(1).item() < teacher_forcing
                prev_temp = y_temp[:, t] if use_gt else temp_t
            else:
                prev_temp = temp_t
        return (
            torch.stack(preds_temp, dim=1),
            torch.stack(preds_rain_p, dim=1),
            torch.stack(preds_rain_c, dim=1)
        )

class WeatherPredictor:
    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._init()
        return cls._instance

    def _init(self):
        ckpt = torch.load(
            MODEL_PATH,
            map_location=DEVICE,
            weights_only=False
        )

        self.scaler = ckpt["scaler"]
        self.le = ckpt["label_encoder"]
        self.A_norm = ckpt["A_norm"].to(DEVICE)
        self.features = ckpt["features"]

        global A_norm
        global NUM_PROVINCES

        A_norm = self.A_norm
        NUM_PROVINCES = len(self.le.classes_)

        self.model = GCN_ST_LSTM(
            input_dim=len(self.features),
            hidden_dim=HIDDEN_DIM
        ).to(DEVICE)

        self.model.load_state_dict(ckpt["model_state"])
        self.model.eval()

    @torch.no_grad()
    def predict(self, history_df, province_name, steps=48):

        pid = self.le.transform([province_name])[0]

        hist = history_df.sort_values("timestamp")[self.features].values
        hist = self.scaler.transform(hist)

        hist = torch.tensor(
            hist[-SEQ_LEN:], dtype=torch.float32
        ).unsqueeze(0).to(DEVICE)

        temps, rain_probs, rain_classes = self.model(
            hist,
            torch.tensor([pid]).to(DEVICE),
            teacher_forcing=0.0
        )

        temps_scaled = temps[0, :steps].cpu().numpy()

        dummy = np.zeros((steps, len(self.features)))

        temp_idx = self.features.index("temperature_2m")
        dummy[:, temp_idx] = temps_scaled

        # Inverse scale
        dummy = self.scaler.inverse_transform(dummy)

        # Lấy lại cột nhiệt độ
        temps_real = dummy[:, temp_idx].tolist()

        rain_probs = torch.sigmoid(
            rain_probs[0, :steps]
        ).cpu().tolist()

        rain_classes = torch.argmax(
            rain_classes[0, :steps],
            dim=-1
        ).cpu().tolist()

        # generate future timestamps based on last history entry
        # assume hourly spacing
        last_ts = history_df["timestamp"].max()
        if not pd.api.types.is_datetime64_any_dtype(history_df["timestamp"]):
            last_ts = pd.to_datetime(last_ts)
        future_times = [
            (last_ts + pd.Timedelta(hours=i + 1)).isoformat()
            for i in range(steps)
        ]

        return {
            "province": province_name,
            "timestamps": future_times,
            "temperature": temps_real,
            "rain_prob": rain_probs,
            "rain_class": rain_classes,
        }

    
predictor = WeatherPredictor()
