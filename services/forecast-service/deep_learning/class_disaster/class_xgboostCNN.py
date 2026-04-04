import numpy as np
import pandas as pd
import json
import torch
import torch.nn as nn
import torch.optim as optim
from torch.utils.data import Dataset, DataLoader
from xgboost import XGBRegressor, XGBClassifier
from sklearn.model_selection import train_test_split
import matplotlib.pyplot as plt
import warnings
warnings.filterwarnings("ignore")

# ============================================================
# 1. CONFIG
# ============================================================
# Must match what combine.py used
PAST_STEPS    = 4     # 4 × 6h = 24h of history
FUTURE_STEPS  = 4     # 4 × 6h = 24h forecast horizon
PATCH_SIZE    = 25
ERA5_CHANNELS = 4     # msl, sst, u10, v10
TRACK_FEATURES = 6    # LAT, LON, USA_WIND, USA_PRES, STORM_SPEED, STORM_DIR
CNN_FEATURES  = 32    # CNN encoder output size
BATCH_SIZE    = 64
CNN_EPOCHS    = 30
DEVICE        = "cuda" if torch.cuda.is_available() else "cpu"

# ============================================================
# 2. DATASET
# ============================================================
# Load the pre-built aligned arrays from combine.py
# No need to rebuild anything — combine.py already handled:
#   - IBTrACS loading + derived features
#   - ERA5 patch extraction
#   - Normalization
#   - 24h windowing

class StormDataset(Dataset):
    """
    Loads directly from .npy files produced by combine.py.

    Shapes:
      track_windows : (N, PAST_STEPS, TRACK_FEATURES)       = (N, 4, 6)  already normalized
      patch_windows : (N, PAST_STEPS, ERA5_CHANNELS, H, W)  = (N, 4, 4, 25, 25) already normalized
      targets       : (N, FUTURE_STEPS, 4)                  = (N, 4, 4)  [Δlat, Δlon, lat, lon] per step
    """
    def __init__(self, dataset_path: str = "dataset.npz"):

        data       = np.load(dataset_path)
        self.track = data['track'].astype(np.float32)   # (N, 4, 6)
        self.patch = data['patch'].astype(np.float32)   # (N, 4, 4, 25, 25)
        self.y     = data['target'].astype(np.float32)  # (N, 4, 4) [Δlat, Δlon, lat, lon]
        self.target = self.y                             # alias for convenience
        self.wind = data['wind_target'].astype(np.float32) 

        assert len(self.track) == len(self.patch) == len(self.y), \
            "Mismatch between track/patch/target lengths!"

        print(f"Dataset loaded:")
        print(f"  track : {self.track.shape}")
        print(f"  patch : {self.patch.shape}")
        print(f"  target: {self.y.shape}")

    def __len__(self):
        return len(self.y)

    def __getitem__(self, idx):
        return (
            torch.tensor(self.track[idx]),   # (4, 6)
            torch.tensor(self.patch[idx]),   # (4, 4, 25, 25)
            torch.tensor(self.y[idx])        # (4, 4)
        )


# ============================================================
# 3. CNN ENCODER
# ============================================================
class CNNEncoder(nn.Module):
    """
    Input : (B, PAST_STEPS, ERA5_CHANNELS, 25, 25) = (B, 4, 4, 25, 25)
    Output: (B, CNN_FEATURES) = (B, 32)

    Strategy: process each timestep independently through the same CNN,
    then average across timesteps → single feature vector per sample.
    """
    def __init__(self, in_channels: int = ERA5_CHANNELS,
                 out_features: int = CNN_FEATURES):
        super().__init__()
        self.encoder = nn.Sequential(
            nn.Conv2d(in_channels, 16, kernel_size=3, padding=1),
            nn.BatchNorm2d(16),
            nn.ReLU(),
            nn.Conv2d(16, 32, kernel_size=3, padding=1),
            nn.BatchNorm2d(32),
            nn.ReLU(),
            nn.MaxPool2d(2),                        # (32, 12, 12)
            nn.Conv2d(32, 64, kernel_size=3, padding=1),
            nn.BatchNorm2d(64),
            nn.ReLU(),
            nn.AdaptiveAvgPool2d(1),                # (64, 1, 1)
        )
        self.fc = nn.Linear(64, out_features)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        """
        x: (B, PAST_STEPS, 4, 25, 25)
        """
        B, T, C, H, W = x.shape

        # Merge batch and time dims → process all timesteps at once
        x = x.view(B * T, C, H, W)             # (B*4, 4, 25, 25)
        x = self.encoder(x)                     # (B*4, 64, 1, 1)
        x = x.view(B * T, -1)                  # (B*4, 64)
        x = self.fc(x)                          # (B*4, 32)

        # Reshape back and average over time
        x = x.view(B, T, -1)                   # (B, 4, 32)
        x = x.mean(dim=1)                       # (B, 32) — avg over past timesteps
        return x


# ============================================================
# 4. CNN WITH HEAD (for pretraining)
# ============================================================
class CNNWithHead(nn.Module):
    """
    CNN encoder + regression head for pretraining.
    Predicts all FUTURE_STEPS displacements at once.

    Input:
      track: (B, PAST_STEPS, TRACK_FEATURES) = (B, 4, 6)
      patch: (B, PAST_STEPS, 4, 25, 25)

    Output: (B, FUTURE_STEPS, 2) — Δlat/Δlon for each future step
    """
    def __init__(self):
        super().__init__()
        self.cnn = CNNEncoder()

        # Flatten track: (B, 4, 6) → (B, 24)
        track_flat_dim = PAST_STEPS * TRACK_FEATURES  # 4 × 6 = 24

        self.head = nn.Sequential(
            nn.Linear(CNN_FEATURES + track_flat_dim, 128),  # 32 + 24 = 56
            nn.ReLU(),
            nn.Dropout(0.2),
            nn.Linear(128, 64),
            nn.ReLU(),
            nn.Linear(64, FUTURE_STEPS * 2)     # 4 steps × 2 (Δlat, Δlon) = 8
        )

    def forward(self, track: torch.Tensor, patch: torch.Tensor) -> torch.Tensor:
        """
        track: (B, 4, 6)
        patch: (B, 4, 4, 25, 25)
        returns: (B, 4, 2)
        """
        B = track.size(0)

        cnn_feat  = self.cnn(patch)                         # (B, 32)
        track_flat = track.view(B, -1)                      # (B, 24)
        x = torch.cat([track_flat, cnn_feat], dim=1)        # (B, 56)
        x = self.head(x)                                    # (B, 8)
        return x.view(B, FUTURE_STEPS, 2)                   # (B, 4, 2)


# ============================================================
# 5. PRETRAIN CNN
# ============================================================
def pretrain_cnn(dataset: StormDataset, train_idx, val_idx) -> CNNEncoder:
    model     = CNNWithHead().to(DEVICE)
    optimizer = optim.Adam(model.parameters(), lr=1e-3, weight_decay=1e-4)
    scheduler = optim.lr_scheduler.ReduceLROnPlateau(optimizer, patience=5)
    criterion = nn.MSELoss()

    train_loader = DataLoader(
        torch.utils.data.Subset(dataset, train_idx),
        batch_size=BATCH_SIZE, shuffle=True)
    val_loader = DataLoader(
        torch.utils.data.Subset(dataset, val_idx),
        batch_size=BATCH_SIZE)

    best_val_loss = float('inf')
    best_state    = None
    train_losses, val_losses = [], []

    print(f"\n--- Pre-training CNN ({CNN_EPOCHS} epochs) ---")

    for epoch in range(CNN_EPOCHS):
        # --- train ---
        model.train()
        train_loss = 0
        for track, patch, y in train_loader:
            track = track.to(DEVICE)   # (B, 4, 6)
            patch = patch.to(DEVICE)   # (B, 4, 4, 25, 25)
            y     = y.to(DEVICE)       # (B, 4, 2)

            optimizer.zero_grad()
            pred = model(track, patch) # (B, 4, 2)
            loss = criterion(pred, y[:, :, :2])   # only Δlat/Δlon — ignore abs lat/lon cols
            loss.backward()
            optimizer.step()
            train_loss += loss.item()

        # --- validate ---
        model.eval()
        val_loss = 0
        with torch.no_grad():
            for track, patch, y in val_loader:
                track = track.to(DEVICE)
                patch = patch.to(DEVICE)
                y     = y.to(DEVICE)
                pred  = model(track, patch)
                val_loss += criterion(pred, y[:, :, :2]).item()

        train_loss /= len(train_loader)
        val_loss   /= len(val_loader)
        train_losses.append(train_loss)
        val_losses.append(val_loss)
        scheduler.step(val_loss)

        if val_loss < best_val_loss:
            best_val_loss = val_loss
            best_state = {k: v.clone() for k, v in model.state_dict().items()}

        if (epoch + 1) % 5 == 0:
            print(f"  Epoch {epoch+1:3d}/{CNN_EPOCHS} | "
                  f"train {train_loss:.5f} | val {val_loss:.5f}")

    model.load_state_dict(best_state)
    torch.save(model.cnn.state_dict(), "cnn_encoder.pth")
    print(f"Best val loss: {best_val_loss:.5f} | Saved: cnn_encoder.pth")

    plt.figure(figsize=(8, 4))
    plt.plot(train_losses, label='Train')
    plt.plot(val_losses,   label='Val')
    plt.xlabel('Epoch'); plt.ylabel('MSE Loss')
    plt.title('CNN Pre-training Loss')
    plt.legend(); plt.tight_layout()
    plt.savefig('cnn_training_curve.png')
    plt.close()
    print("Saved: cnn_training_curve.png")

    return model.cnn


# ============================================================
# 6. EXTRACT FEATURES FOR XGBOOST
# ============================================================
def extract_features(dataset: StormDataset,
                     indices,
                     cnn: CNNEncoder):
    """
    For each sample:
      - flatten track window : (4, 6) → (24,)
      - CNN encode patches   : (4, 4, 25, 25) → (32,)
      - concatenate          : (56,)

    Returns:
      X       : (N, 56)
      y       : (N, FUTURE_STEPS, 2)  [Δlat, Δlon] per step
      anchors : (N, 2)  normalized [LAT, LON] of the last known track step,
                used by evaluate() to reconstruct absolute positions
    """
    cnn.eval()
    X_all, y_all, anchor_all = [], [], []
    wind_all = []

    with torch.no_grad():
        for i in indices:
            track, patch, y = dataset[i]

            # CNN features
            patch_t  = patch.unsqueeze(0).to(DEVICE)      # (1, 4, 4, 25, 25)
            cnn_feat = cnn(patch_t).cpu().numpy()[0]       # (32,)

            # Track features — already normalized by combine.py
            track_np   = track.numpy()                     # (4, 6)
            track_flat = track_np.flatten()                # (24,)

            # Last-known position (normalized) — index 0 = LAT, 1 = LON
            anchor_all.append(track_np[-1, :2])            # (2,)

            X_all.append(np.concatenate([track_flat, cnn_feat]))   # (56,)
            y_all.append(y.numpy()[:, :2])                         # (4, 2) Δlat/Δlon only
            wind_all.append(dataset.wind[i])

    return (np.array(X_all,      dtype=np.float32),   # (N, 56)
            np.array(y_all,      dtype=np.float32),   # (N, 4, 2)
            np.array(anchor_all, dtype=np.float32),
            np.array(wind_all, dtype=np.float32))   # (N, 2)


# ============================================================
# 7. HAVERSINE ERROR
# ============================================================
def haversine(lat1, lon1, lat2, lon2):
    R = 6371.0
    lat1, lon1, lat2, lon2 = map(np.radians, [lat1, lon1, lat2, lon2])
    dlat = lat2 - lat1
    dlon = lon2 - lon1
    a = np.sin(dlat/2)**2 + np.cos(lat1) * np.cos(lat2) * np.sin(dlon/2)**2
    return 2 * R * np.arcsin(np.sqrt(np.clip(a, 0, 1)))


# ============================================================
# 8. TRAIN XGBOOST
# ============================================================
def train_xgboost(X_train, y_train, X_val, y_val):
    """
    Trains 2 XGBoost models per future step (one for Δlat, one for Δlon).
    Total: FUTURE_STEPS × 2 = 8 models.

    y shape: (N, FUTURE_STEPS, 2)
    Returns: list of (model_lat, model_lon) per step
    """
    print("\n--- Training XGBoost ---")

    params = dict(
        n_estimators          = 500,
        max_depth             = 6,
        learning_rate         = 0.05,
        subsample             = 0.8,
        colsample_bytree      = 0.8,
        early_stopping_rounds = 20,
        eval_metric           = 'rmse',
        random_state          = 42,
    )

    models = []   # list of (model_lat, model_lon) for each step

    for step in range(FUTURE_STEPS):
        hours = (step + 1) * 6
        print(f"  Training step +{hours}h ({step+1}/{FUTURE_STEPS})...")

        y_train_lat = y_train[:, step, 0]   # (N,) Δlat at this step
        y_train_lon = y_train[:, step, 1]   # (N,) Δlon at this step
        y_val_lat   = y_val[:,   step, 0]
        y_val_lon   = y_val[:,   step, 1]

        model_lat = XGBRegressor(**params)
        model_lon = XGBRegressor(**params)

        model_lat.fit(X_train, y_train_lat,
                      eval_set=[(X_val, y_val_lat)], verbose=False)
        model_lon.fit(X_train, y_train_lon,
                      eval_set=[(X_val, y_val_lon)], verbose=False)

        models.append((model_lat, model_lon))

    print("XGBoost training done.")
    return models   # list of 4 tuples

# ============================================================
# 9.5  TYPHOON ONSET PREDICTION
# ============================================================
TYPHOON_KT = 64   # knots — sustained wind threshold

def train_typhoon_classifiers(X_train, wind_train, X_val, wind_val):
    """
    One XGBClassifier per future step predicting P(wind >= 64 kt).
    wind_train/val : (N, FUTURE_STEPS) un-normalized knots.
    """
    classifiers = []
    print("\n--- Training Typhoon Onset Classifiers ---")
    for step in range(FUTURE_STEPS):
        hours  = (step + 1) * 6
        labels     = (wind_train[:, step] >= TYPHOON_KT).astype(int)
        val_labels = (wind_val[:,   step] >= TYPHOON_KT).astype(int)
        pos = labels.sum()
        print(f"  +{hours}h: {pos}/{len(labels)} typhoon samples "
              f"({100*pos/len(labels):.1f}%)")

        clf = XGBClassifier(
            n_estimators          = 300,
            max_depth             = 5,
            learning_rate         = 0.05,
            subsample             = 0.8,
            colsample_bytree      = 0.8,
            scale_pos_weight      = max(1, (len(labels) - pos) / max(pos, 1)),
            eval_metric           = 'logloss',
            early_stopping_rounds = 20,
            random_state          = 42,
        )
        clf.fit(X_train, labels,
                eval_set=[(X_val, val_labels)], verbose=False)
        classifiers.append(clf)

    print("Typhoon classifier training done.")
    return classifiers   # list of FUTURE_STEPS classifiers


def predict_typhoon_onset(X, classifiers):
    """
    Returns probs : (N, FUTURE_STEPS)  — P(typhoon onset) per horizon.
    """
    return np.stack(
        [clf.predict_proba(X)[:, 1] for clf in classifiers], axis=1
    )  # (N, FUTURE_STEPS)


def print_typhoon_forecast(probs_single, current_wind_kt=None):
    """
    Pretty-print onset probability for a single sample.
    probs_single : (FUTURE_STEPS,)
    """
    print("\n  ── Typhoon Onset Probability ──────────────────────")
    if current_wind_kt is not None:
        tag = "🌀 TYPHOON" if current_wind_kt >= TYPHOON_KT else f"{current_wind_kt:.0f} kt"
        print(f"  {'Now':<9}  {'—':>8}   Current: {tag}")
    print(f"  {'Horizon':<9}  {'Prob':>8}   Assessment")
    print("  " + "─" * 44)
    first_onset = None
    for step, prob in enumerate(probs_single):
        hours  = (step + 1) * 6
        assess = ("🌀 HIGH" if prob >= 0.60
                  else "⚠️  MOD" if prob >= 0.35
                  else "✅ LOW")
        bar = "█" * int(prob * 15)
        print(f"  +{hours}h     {prob:>8.1%}   {assess}  {bar}")
        if first_onset is None and prob >= 0.60:
            first_onset = hours
    if first_onset:
        print(f"\n  ⚡ First high-probability onset window: +{first_onset}h")
    else:
        print("\n  No high-probability onset window within forecast horizon.")

# ============================================================
# 9. EVALUATION
# ============================================================
def evaluate(models, X_test, y_test, anchors_test,
             lat_mean, lat_std, lon_mean, lon_std):
    """
    Evaluates per forecast step: +6h, +12h, +18h, +24h.

    Args:
      models        : list of (model_lat, model_lon) from train_xgboost
      X_test        : (N, 56)
      y_test        : (N, 4, 2)  [Δlat, Δlon] per step
      anchors_test  : (N, 2)     normalized [LAT, LON] of last known track position
      lat/lon mean/std           denormalization constants from track_norm_stats.json
    """
    print(f"\n{'='*50}")
    print(f"  Evaluation — per forecast horizon")
    print(f"{'='*50}")

    # Denormalize anchor positions to degrees once
    anchor_lat = anchors_test[:, 0] * lat_std + lat_mean   # (N,)
    anchor_lon = anchors_test[:, 1] * lon_std + lon_mean   # (N,)

    all_errors = []
    for step, (model_lat, model_lon) in enumerate(models):
        hours = (step + 1) * 1

        dlat_pred = model_lat.predict(X_test)   # (N,) predicted delta at this step
        dlon_pred = model_lon.predict(X_test)   # (N,)

        # Ground-truth absolute position: anchor + cumulative true deltas up to this step
        real_lat = anchor_lat + y_test[:, :step + 1, 0].sum(axis=1)   # (N,)
        real_lon = anchor_lon + y_test[:, :step + 1, 1].sum(axis=1)   # (N,)

        # Predicted position: anchor + true past deltas + predicted current delta
        # (open-loop: only the current step delta is predicted; prior steps use truth)
        pred_lat = anchor_lat + y_test[:, :step, 0].sum(axis=1) + dlat_pred  # (N,)
        pred_lon = anchor_lon + y_test[:, :step, 1].sum(axis=1) + dlon_pred  # (N,)

        errors = haversine(real_lat, real_lon, pred_lat, pred_lon)
        all_errors.append(errors)

        print(f"  +{hours:2d}h | mean {errors.mean():6.1f} km | "
              f"median {np.median(errors):6.1f} km | "
              f"std {errors.std():5.1f} km")

    print(f"{'='*50}")

    # Plot per-step error
    mean_errors = [e.mean() for e in all_errors]
    hours_list  = [(s+1)*6 for s in range(FUTURE_STEPS)]

    plt.figure(figsize=(8, 4))
    plt.plot(hours_list, mean_errors, marker='o')
    plt.xlabel('Forecast Horizon (hours)')
    plt.ylabel('Mean Error (km)')
    plt.title('XGBoost+CNN Forecast Error per Horizon')
    plt.xticks(hours_list)
    plt.grid(True)
    plt.tight_layout()
    plt.savefig('error_per_horizon.png')
    plt.close()
    print("Saved: error_per_horizon.png")

    return all_errors

# ============================================================
# 9.6  ROUTE COMPARISON PLOT
# ============================================================
def plot_route_comparison(models, X_test, y_test, anchors_test,
                          lat_mean, lat_std, lon_mean, lon_std,
                          typhoon_probs=None,
                          n_samples=6,
                          save_path="route_comparison.png"):
    """
    Plots n_samples panels, each with:
      ★  Last-known anchor position
      ─  Ground-truth future route  (blue solid)
      -- Predicted future route     (red dashed)
      :  Error line between matched steps (gray dotted)
      Annotations: horizon label + distance error (+ typhoon prob if provided)

    typhoon_probs : (N, FUTURE_STEPS) from predict_typhoon_onset(), optional.
    """
    anchor_lat = anchors_test[:, 0] * lat_std + lat_mean   # (N,)
    anchor_lon = anchors_test[:, 1] * lon_std + lon_mean   # (N,)

    sample_idx = np.linspace(0, len(X_test) - 1, n_samples, dtype=int)
    ncols = 3
    nrows = int(np.ceil(n_samples / ncols))

    fig, axes = plt.subplots(nrows, ncols,
                             figsize=(6 * ncols, 5 * nrows),
                             constrained_layout=True)
    axes = np.array(axes).flatten()

    for plot_i, si in enumerate(sample_idx):
        ax = axes[plot_i]
        alat, alon = anchor_lat[si], anchor_lon[si]

        # ── Build predicted route ─────────────────────────────────────
        pred_lats, pred_lons = [alat], [alon]
        cur_lat, cur_lon = alat, alon
        for m_lat, m_lon in models:
            dlat = m_lat.predict(X_test[[si]])[0]
            dlon = m_lon.predict(X_test[[si]])[0]
            cur_lat += dlat;  cur_lon += dlon
            pred_lats.append(cur_lat)
            pred_lons.append(cur_lon)

        # ── Build ground-truth route ──────────────────────────────────
        real_lats = [alat] + [alat + y_test[si, :s+1, 0].sum()
                               for s in range(FUTURE_STEPS)]
        real_lons = [alon] + [alon + y_test[si, :s+1, 1].sum()
                               for s in range(FUTURE_STEPS)]

        # ── Draw tracks ───────────────────────────────────────────────
        ax.plot(real_lons, real_lats, 'b-',  lw=2.0, label='Ground Truth', zorder=3)
        ax.plot(pred_lons, pred_lats, 'r--', lw=2.0, label='Predicted',    zorder=3)
        ax.scatter([alon], [alat], s=120, c='black', marker='*',
                   zorder=6, label='Last Known')

        # ── Step markers, error lines, annotations ────────────────────
        for step in range(FUTURE_STEPS):
            hours = (step + 1) * 6
            plat, plon = pred_lats[step+1], pred_lons[step+1]
            rlat, rlon = real_lats[step+1], real_lons[step+1]
            err_km = haversine(rlat, rlon, plat, plon)

            ax.scatter([plon], [plat], s=50, c='red',  edgecolors='darkred',  zorder=5)
            ax.scatter([rlon], [rlat], s=50, c='blue', edgecolors='darkblue', zorder=5)
            ax.plot([plon, rlon], [plat, rlat], color='gray', lw=0.9, ls=':', zorder=2)

            ann = f"+{hours}h\n{err_km:.0f} km"
            if typhoon_probs is not None:
                prob = typhoon_probs[si, step]
                icon = "🌀" if prob >= 0.60 else "⚠️" if prob >= 0.35 else "·"
                ann += f"\n{prob:.0%}{icon}"

            ax.annotate(ann, xy=(plon, plat), xytext=(5, 5),
                        textcoords='offset points', fontsize=6.5,
                        color='darkred', zorder=7)

        # ── Axis formatting ───────────────────────────────────────────
        pad = 1.5
        all_lats = pred_lats + real_lats
        all_lons = pred_lons + real_lons
        ax.set_xlim(min(all_lons) - pad, max(all_lons) + pad)
        ax.set_ylim(min(all_lats) - pad, max(all_lats) + pad)
        ax.grid(True, lw=0.4, alpha=0.5)
        ax.set_xlabel("Longitude °E", fontsize=8)
        ax.set_ylabel("Latitude °N",  fontsize=8)
        ax.set_title(f"Sample {si}  ({alat:.1f}°N, {alon:.1f}°E)", fontsize=9)
        if plot_i == 0:
            ax.legend(fontsize=7, loc='upper left')

    for ax in axes[n_samples:]:
        ax.set_visible(False)

    fig.suptitle(
        "Route Prediction vs Ground Truth\n"
        "Blue solid = Ground Truth  |  Red dashed = Predicted  |  Gray dotted = Error",
        fontsize=12)
    plt.savefig(save_path, dpi=150, bbox_inches='tight')
    plt.close()
    print(f"Saved: {save_path}")

# ============================================================
# 10. FORECAST (inference)
# ============================================================
def forecast(track_window: np.ndarray,
             patch_window: np.ndarray,
             cnn: CNNEncoder,
             models,
             norm_stats_path: str = "/kaggle/input/datasets/vvvann/real-disaster-data/track_norm_stats.json"):
    """
    Given the last 24h of data, predict the next 24h (4 positions).

    Args:
      track_window : (4, 6)      raw (un-normalized) track features
      patch_window : (4, 4, 25, 25) raw (un-normalized) ERA5 patches
      cnn          : trained CNNEncoder
      models       : list of (model_lat, model_lon) from train_xgboost
      norm_stats_path: path to track_norm_stats.json from combine.py

    Returns:
      predictions: list of (lat, lon) for +6h, +12h, +18h, +24h
    """
    # --- Normalize track using same stats as combine.py ---
    with open(norm_stats_path) as f:
        track_stats = json.load(f)

    FEATURE_COLS = ['LAT', 'LON', 'USA_WIND', 'USA_PRES', 'STORM_SPEED', 'STORM_DIR']
    track_norm = track_window.copy()
    for fi, col in enumerate(FEATURE_COLS):
        mean = track_stats[col]['mean']
        std  = track_stats[col]['std']
        track_norm[:, fi] = (track_norm[:, fi] - mean) / std

    # --- Normalize patches using era5_norm_stats.json ---
    with open("/kaggle/input/datasets/vvvann/real-disaster-data/era5_norm_stats.json") as f:
        era5_stats = json.load(f)

    ERA5_VARS = ['msl', 'sst', 'u10', 'v10']
    patch_norm = patch_window.copy()
    for c, var in enumerate(ERA5_VARS):
        mean = era5_stats[var]['mean']
        std  = era5_stats[var]['std']
        patch_norm[:, c, :, :] = (patch_norm[:, c, :, :] - mean) / std

    # --- Extract CNN features ---
    cnn.eval()
    patch_t  = torch.tensor(patch_norm).unsqueeze(0).to(DEVICE)  # (1, 4, 4, 25, 25)
    with torch.no_grad():
        cnn_feat = cnn(patch_t).cpu().numpy()[0]                  # (32,)

    track_flat = track_norm.flatten()                             # (24,)
    X = np.concatenate([track_flat, cnn_feat]).reshape(1, -1)    # (1, 56)

    # --- Predict 4 future displacements ---
    last_lat = track_window[-1, 0]   # un-normalized last LAT
    last_lon = track_window[-1, 1]   # un-normalized last LON

    predictions = []
    for step, (model_lat, model_lon) in enumerate(models):
        dlat = model_lat.predict(X)[0]
        dlon = model_lon.predict(X)[0]
        new_lat = last_lat + dlat
        new_lon = last_lon + dlon
        predictions.append((new_lat, new_lon))
        last_lat, last_lon = new_lat, new_lon

    return predictions   # [(lat+6h, lon+6h), ..., (lat+24h, lon+24h)]


# ============================================================
# 11. MAIN PIPELINE
# ============================================================
if __name__ == "__main__":

    # --- 11.1 Load pre-built dataset from combine.py ---
    print("Loading dataset from combine.py outputs...")
    dataset = StormDataset(dataset_path="/kaggle/input/datasets/vvvann/real-disaster-data/dataset.npz")
    N = len(dataset)

    # --- 11.2 Split: 70% train / 15% val / 15% test ---
    idx = np.arange(N)
    train_idx, temp_idx = train_test_split(idx, test_size=0.30, random_state=42)
    val_idx,   test_idx = train_test_split(temp_idx, test_size=0.50, random_state=42)
    print(f"Split → train {len(train_idx)} | val {len(val_idx)} | test {len(test_idx)}")

    # --- 11.3 Pretrain CNN ---
    cnn = pretrain_cnn(dataset, train_idx, val_idx)

    # --- 11.4 Extract combined features for XGBoost ---
    print("\nExtracting features for XGBoost...")
    X_train, y_train, anchors_train, wind_train = extract_features(dataset, train_idx, cnn)
    X_val,   y_val,   anchors_val,   wind_val   = extract_features(dataset, val_idx,   cnn)
    X_test,  y_test,  anchors_test,  wind_test  = extract_features(dataset, test_idx,  cnn)
    print(f"  X_train {X_train.shape} | y_train {y_train.shape}")

    # --- 11.5 Train XGBoost (8 models: 4 steps × lat/lon) ---
    models = train_xgboost(X_train, y_train, X_val, y_val)

    classifiers = train_typhoon_classifiers(X_train, wind_train, X_val, wind_val)

    # --- 11.6 Load norm stats needed for evaluate() and forecast display ---
    DATA_DIR = "/kaggle/input/datasets/vvvann/real-disaster-data"
    with open(f"{DATA_DIR}/track_norm_stats.json") as f:
        track_stats = json.load(f)

    lat_mean = track_stats['LAT']['mean']
    lat_std  = track_stats['LAT']['std']
    lon_mean = track_stats['LON']['mean']
    lon_std  = track_stats['LON']['std']

    typhoon_probs_test = predict_typhoon_onset(X_test, classifiers)

    # --- 11.7 Evaluate ---
    all_errors = evaluate(models, X_test, y_test, anchors_test,
                          lat_mean, lat_std, lon_mean, lon_std)
    
    plot_route_comparison(
        models, X_test, y_test, anchors_test,
        lat_mean, lat_std, lon_mean, lon_std,
        typhoon_probs = typhoon_probs_test,   # pass None to hide probability labels
        n_samples     = 6,
        save_path     = "route_comparison.png",
    )

    # --- 11.8 Example forecast ---
    print("\n--- Example forecast (24h ahead) ---")
    sample_track  = dataset.track[0]    # (4, 6) normalized
    sample_patch  = dataset.patch[0]    # (4, 4, 25, 25) normalized
    sample_target = dataset.target[0]   # (4, 2) [Δlat, Δlon]

    cnn.eval()
    patch_t = torch.tensor(sample_patch).unsqueeze(0).to(DEVICE)
    with torch.no_grad():
        cnn_feat = cnn(patch_t).cpu().numpy()[0]
    X_sample = np.concatenate([sample_track.flatten(), cnn_feat]).reshape(1, -1)

    # Denormalize anchor position for this sample
    last_lat = float(sample_track[-1, 0]) * lat_std + lat_mean
    last_lon = float(sample_track[-1, 1]) * lon_std + lon_mean

    print(f"\n  Starting position (last known): {last_lat:.3f}°N, {last_lon:.3f}°E")
    print(f"\n  {'Hour':<6} {'Δlat':>8} {'Δlon':>8} {'Latitude':>10} {'Longitude':>11}")
    print(f"  {'-'*46}")

    cur_lat, cur_lon = last_lat, last_lon
    forecast_positions = []

    for step, (model_lat, model_lon) in enumerate(models):
        dlat = model_lat.predict(X_sample)[0]
        dlon = model_lon.predict(X_sample)[0]
        cur_lat += dlat
        cur_lon += dlon
        hours = (step + 1) * 6
        forecast_positions.append((hours, cur_lat, cur_lon))
        print(f"  +{hours:<4}h  {dlat:>+7.3f}°  {dlon:>+7.3f}°  {cur_lat:>9.3f}°N  {cur_lon:>9.3f}°E")

    print(f"\n  Forecast track summary:")
    for hours, lat, lon in forecast_positions:
        print(f"    +{hours}h → ({lat:.3f}°N, {lon:.3f}°E)")

    # Compare predicted vs ground-truth positions for this sample
    print(f"\n  {'Hour':<6} {'Pred Lat':>10} {'Pred Lon':>11} {'Real Lat':>10} {'Real Lon':>11} {'Err(km)':>9}")
    print(f"  {'-'*60}")

    for step, (hours, pred_lat, pred_lon) in enumerate(forecast_positions):
        # Reconstruct ground-truth absolute position from anchor + cumulative true deltas
        real_lat = last_lat + float(sample_target[:step + 1, 0].sum())
        real_lon = last_lon + float(sample_target[:step + 1, 1].sum())

        dlat_km = (pred_lat - real_lat) * 111.0
        dlon_km = (pred_lon - real_lon) * 111.0 * np.cos(np.radians(real_lat))
        err_km  = np.sqrt(dlat_km**2 + dlon_km**2)

        print(f"  +{hours:<4}h  {pred_lat:>9.3f}°N  {pred_lon:>9.3f}°E  "
              f"{real_lat:>9.3f}°N  {real_lon:>9.3f}°E  {err_km:>8.1f}km")
        
    print_typhoon_forecast(
        probs_single    = typhoon_probs_test[0],
        current_wind_kt = float(sample_track[-1, 2]) * track_stats['USA_WIND']['std']
                          + track_stats['USA_WIND']['mean'],
    )