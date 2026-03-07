# ml/predictor.py
import os
import torch
import torch.nn as nn
import torch.nn.functional as F
from torch_geometric.nn import GCNConv
import numpy as np
from sklearn.neighbors import kneighbors_graph
from sklearn.preprocessing import StandardScaler
import joblib
from pathlib import Path

# --------------------- Hằng số ---------------------
DEVICE = torch.device('cuda' if torch.cuda.is_available() else 'cpu')
SEQ_LEN = 24
NUM_PROVINCES = 63
NUM_RAIN_CLASSES = 3

MODEL_PATH = Path(__file__).parent.parent / 'deep_learning' / 'models' / 'lstm_incremental.pth'

# Nếu bạn có scaler/encoder riêng (từ incremental learning)
# SCALER_X_PATH = ...  # nếu cần
# SCALER_TEMP_PATH = ...
# ENCODER_PATH = ...

# --------------------- Định nghĩa model class ---------------------
# Copy nguyên class WeatherGNNLSTM từ code train của bạn
class WeatherGNNLSTM(nn.Module):
    def __init__(self, n_nodes=63, n_feat=18, num_rain_classes=3):
        super().__init__()
        self.n_nodes = n_nodes
        self.num_rain_classes = num_rain_classes
        
        self.node_emb = nn.Embedding(n_nodes, 16)
        self.gcn1 = GCNConv(n_feat + 16, 64)
        self.gcn2 = GCNConv(64, 48)

        self.lstm = nn.LSTM(48 * n_nodes, 128, num_layers=2, batch_first=True, dropout=0.3)
        self.dropout = nn.Dropout(0.4)
        
        self.head_temp = nn.Sequential(nn.Linear(128, 64), nn.ReLU(), nn.Linear(64, n_nodes))
        self.head_rain = nn.Sequential(nn.Linear(128, 64), nn.ReLU(), nn.Linear(64, n_nodes * num_rain_classes))
    
    def forward(self, x, edge_index):
        B, T, N, Fdim = x.shape
        emb = self.node_emb(torch.arange(N, device=x.device)).unsqueeze(0).unsqueeze(0).repeat(B, T, 1, 1)
        x = torch.cat([x, emb], dim=-1)
        out = []
        for t in range(T):
            h = F.relu(self.gcn1(x[:, t], edge_index))
            h = F.relu(self.gcn2(h, edge_index))
            out.append(h)
        out = torch.stack(out, dim=1).reshape(B, T, -1)
        lstm_out, _ = self.lstm(out)
        last = self.dropout(lstm_out[:, -1])
        temp_pred = self.head_temp(last)
        rain_pred = self.head_rain(last)
        rain_pred = rain_pred.view(B, N, self.num_rain_classes)
        return temp_pred, rain_pred


# --------------------- Class Predictor ---------------------
class WeatherPredictor:
    _instance = None  # singleton pattern

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._initialize()
        return cls._instance

    def _initialize(self):
        print(f"Loading model on {DEVICE} from: {MODEL_PATH}")
        
        if not MODEL_PATH.exists():
            raise FileNotFoundError(f"Model file not found: {MODEL_PATH}")
        
        self.model = WeatherGNNLSTM().to(DEVICE)
        state_dict = torch.load(MODEL_PATH, map_location=DEVICE, weights_only=True)
        self.model.load_state_dict(state_dict)
        self.model.eval()  # Chế độ inference (tắt dropout, batchnorm update)

        # Tính edge_index (graph KNN) - giống lúc train
        self.edge_index = self._build_knn_graph()

        # Nếu có scaler/encoder, load ở đây
        # self.scaler_x = joblib.load(SCALER_X_PATH)
        # self.scaler_temp = joblib.load(SCALER_TEMP_PATH)
        # self.le = joblib.load(ENCODER_PATH)

    def _build_knn_graph(self):
        coords = np.zeros((NUM_PROVINCES, 2))
        coords[:, 0] = np.linspace(8.4, 23.4, NUM_PROVINCES)  # lat
        coords[:, 1] = np.linspace(102.1, 109.5, NUM_PROVINCES) + np.random.randn(NUM_PROVINCES) * 0.5  # lon
        
        dist_matrix = np.zeros((NUM_PROVINCES, NUM_PROVINCES))
        for i in range(NUM_PROVINCES):
            for j in range(NUM_PROVINCES):
                dist_matrix[i, j] = self._haversine(coords[i,0], coords[i,1], coords[j,0], coords[j,1])
        
        k = min(8, NUM_PROVINCES - 1)
        knn_graph = kneighbors_graph(dist_matrix, n_neighbors=k, include_self=False)
        edge_index = torch.tensor(np.array(knn_graph.nonzero()), dtype=torch.long, device=DEVICE)
        return edge_index

    def _haversine(self, lat1, lon1, lat2, lon2):
        R = 6371.0
        lat1, lon1, lat2, lon2 = map(np.radians, [lat1, lon1, lat2, lon2])
        dlat = lat2 - lat1
        dlon = lon2 - lon1
        a = np.sin(dlat/2)**2 + np.cos(lat1) * np.cos(lat2) * np.sin(dlon/2)**2
        return 2 * R * np.arctan2(np.sqrt(a), np.sqrt(1 - a))

    def predict(self, input_sequence: np.ndarray):
        """
        input_sequence: shape (SEQ_LEN, NUM_PROVINCES, n_features)  # ví dụ (24, 63, 18)
        Trả về: dict {province_id: {'temp': float, 'rain_class': int, 'rain_probs': list}}
        """
        if input_sequence.shape != (SEQ_LEN, NUM_PROVINCES, 18):
            raise ValueError(f"Input shape phải là ({SEQ_LEN}, {NUM_PROVINCES}, 18), nhận {input_sequence.shape}")

        # Chuẩn bị tensor (thêm batch dim)
        x = torch.tensor(input_sequence, dtype=torch.float32).unsqueeze(0).to(DEVICE)  # (1, 24, 63, 18)

        with torch.no_grad():
            temp_scaled, rain_logits = self.model(x, self.edge_index)

        # Inverse transform nếu có scaler (bỏ comment nếu cần)
        # temp = self.scaler_temp.inverse_transform(temp_scaled.cpu().numpy())
        temp = temp_scaled.cpu().numpy().flatten()  # tạm thời dùng scaled nếu chưa có inverse

        rain_probs = torch.softmax(rain_logits, dim=-1).cpu().numpy()[0]  # (63, 3)
        rain_class = np.argmax(rain_probs, axis=1)  # (63,)

        results = {}
        for i in range(NUM_PROVINCES):
            results[i] = {  # hoặc dùng province name nếu có encoder
                'temp_pred': round(float(temp[i]), 2),
                'rain_class': int(rain_class[i]),
                'rain_probs': [round(float(p), 3) for p in rain_probs[i]]
            }
        return results

predictor = WeatherPredictor()