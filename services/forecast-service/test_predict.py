# # test_predict.py
# import os
# import torch
# import torch.nn as nn
# import torch.nn.functional as F
# from torch_geometric.nn import GCNConv
# import numpy as np
# from pathlib import Path

# DEVICE = torch.device('cuda' if torch.cuda.is_available() else 'cpu')
# SEQ_LEN = 24
# NUM_PROVINCES = 63
# NUM_RAIN_CLASSES = 3

# MODEL_PATH = Path(__file__).parent / 'deep_learning' / 'models' / 'lstm_incremental.pth'

# class WeatherGNNLSTM(nn.Module):
#     def __init__(self, n_nodes=63, n_feat=18, num_rain_classes=3):
#         super().__init__()
#         self.n_nodes = n_nodes
#         self.num_rain_classes = num_rain_classes
        
#         self.node_emb = nn.Embedding(n_nodes, 16)
#         self.gcn1 = GCNConv(n_feat + 16, 64)
#         self.gcn2 = GCNConv(64, 48)

#         self.lstm = nn.LSTM(48 * n_nodes, 128, num_layers=2, batch_first=True, dropout=0.3)
#         self.dropout = nn.Dropout(0.4)
        
#         self.head_temp = nn.Sequential(nn.Linear(128, 64), nn.ReLU(), nn.Linear(64, n_nodes))
#         self.head_rain = nn.Sequential(nn.Linear(128, 64), nn.ReLU(), nn.Linear(64, n_nodes * num_rain_classes))
    
#     def forward(self, x, edge_index):
#         B, T, N, Fdim = x.shape
#         emb = self.node_emb(torch.arange(N, device=x.device)).unsqueeze(0).unsqueeze(0).repeat(B, T, 1, 1)
#         x = torch.cat([x, emb], dim=-1)
#         out = []
#         for t in range(T):
#             h = F.relu(self.gcn1(x[:, t], edge_index))
#             h = F.relu(self.gcn2(h, edge_index))
#             out.append(h)
#         out = torch.stack(out, dim=1).reshape(B, T, -1)
#         lstm_out, _ = self.lstm(out)
#         last = self.dropout(lstm_out[:, -1])
#         temp_pred = self.head_temp(last)
#         rain_pred = self.head_rain(last)
#         rain_pred = rain_pred.view(B, N, self.num_rain_classes)
#         return temp_pred, rain_pred

# # Load model
# print(f"Device: {DEVICE}")
# print(f"Model path: {MODEL_PATH.resolve()}")

# if not MODEL_PATH.exists():
#     print("LỖI: Không tìm thấy file model!")
#     exit(1)

# model = WeatherGNNLSTM().to(DEVICE)
# state_dict = torch.load(MODEL_PATH, map_location=DEVICE, weights_only=True)
# model.load_state_dict(state_dict)
# model.eval()

# print("Model loaded thành công!")

# # Tạo dữ liệu giả để test predict
# fake_input = np.random.randn(SEQ_LEN, NUM_PROVINCES, 18).astype(np.float32)  # shape (24, 63, 18)

# # Tạo edge_index giả (đơn giản hóa để test)
# edge_index = torch.tensor([[0, 1], [1, 0]], dtype=torch.long, device=DEVICE)  # graph nhỏ để test

# x_tensor = torch.tensor(fake_input).unsqueeze(0).to(DEVICE)  # (1, 24, 63, 18)

# with torch.no_grad():
#     temp_pred, rain_pred = model(x_tensor, edge_index)

# print("\nKết quả dự đoán mẫu:")
# print("Temperature predictions (cho 63 tỉnh):", temp_pred.cpu().numpy().flatten()[:5], "...")  # in 5 giá trị đầu
# print("Rain class probabilities shape:", rain_pred.shape)  # nên là (1, 63, 3)
# print("Test thành công!")

# test_data.py
import numpy as np
import pandas as pd
from deep_learning.predictor import predictor  # import đúng đường dẫn

# construct a fake history dataframe with timestamp column
SEQ_LEN = 24
features = predictor.features
timestamps = pd.date_range(end=pd.Timestamp.now(), periods=SEQ_LEN, freq='H')
history_df = pd.DataFrame(
    np.random.randn(SEQ_LEN, len(features)),
    columns=features,
)
history_df['timestamp'] = timestamps
province_name = predictor.le.classes_[0]  # pick a known province

# ask for only a few steps so output is manageable
result = predictor.predict(history_df, province_name, steps=6)
print("Dự đoán mẫu:")
print(result)