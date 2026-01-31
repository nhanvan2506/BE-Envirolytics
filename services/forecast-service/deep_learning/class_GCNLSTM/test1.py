class WeatherGCNLSTM(nn.Module):
    def __init__(
        self,
        n_nodes,
        n_feat,
        horizon,
        num_rain_classes=3,
        node_emb_dim=16,
        gcn_hidden=64,
        gcn_out=48,
        lstm_hidden=128,
        lstm_layers=2,
        dropout=0.3
    ):
        super().__init__()
        self.n_nodes = n_nodes
        self.horizon = horizon
        self.num_rain_classes = num_rain_classes
        self.node_emb = nn.Embedding(n_nodes, node_emb_dim)
        self.temp_conv = nn.Conv1d(
            in_channels=n_feat + node_emb_dim,
            out_channels=gcn_hidden,
            kernel_size=3,
            padding=1
        )
        self.gcn1 = GCNConv(gcn_hidden, gcn_hidden)
        self.gcn2 = GCNConv(gcn_hidden, gcn_out)
        self.encoder_lstm = nn.LSTM(
            input_size=gcn_out * n_nodes,
            hidden_size=lstm_hidden,
            num_layers=lstm_layers,
            batch_first=True,
            dropout=dropout
        )
        self.decoder_input_dim = gcn_out * n_nodes + 2 * n_nodes
        self.decoder_lstm = nn.LSTM(
            input_size=self.decoder_input_dim,
            hidden_size=lstm_hidden,
            num_layers=lstm_layers,
            batch_first=True,
            dropout=dropout
        )
        self.decoder_dropout = nn.Dropout(dropout)
        self.head_temp = nn.Linear(lstm_hidden, n_nodes)
        self.head_rain = nn.Linear(lstm_hidden, n_nodes * num_rain_classes)
        
    def _batch_edge_index(self, edge_index, batch_size):
        """
        Repeat edge_index for batched GCN
        """
        device = edge_index.device
        E = edge_index.size(1)
        edge_index_batch = edge_index.repeat(1, batch_size)
        offset = torch.arange(batch_size, device=device).repeat_interleave(E) * self.n_nodes
        edge_index_batch = edge_index_batch + offset
        return edge_index_batch
        
    def forward(self, x, edge_index):
        """
        x: [B, T, N, F]
        edge_index: [2, E]
        """
        B, T_in, N, Fdim = x.shape
        assert N == self.n_nodes, "Mismatch number of nodes"
        device = x.device
        node_ids = torch.arange(N, device=device)
        node_emb = self.node_emb(node_ids)                
        node_emb = node_emb.unsqueeze(0).unsqueeze(0)     
        node_emb = node_emb.repeat(B, T_in, 1, 1)          
        x = torch.cat([x, node_emb], dim=-1)              
        x = x.permute(0, 2, 3, 1)                           
        x = x.reshape(B * N, Fdim + node_emb.size(-1), T_in)
        x = self.temp_conv(x)                               
        x = F.relu(x)
        x = x.permute(0, 2, 1)                              
        x = x.reshape(B, N, T_in, -1).permute(0, 2, 1, 3)   
        edge_index_batch = self._batch_edge_index(edge_index, B)
        gcn_out_seq = []
        for t in range(T_in):
            xt = x[:, t]                                  
            xt = xt.reshape(B * N, -1)
            h = F.relu(self.gcn1(xt, edge_index_batch))
            h = F.relu(self.gcn2(h, edge_index_batch))
            h = h.view(B, N, -1)
            gcn_out_seq.append(h)

        gcn_out = torch.stack(gcn_out_seq, dim=1)         
        gcn_out = gcn_out.reshape(B, T_in, -1)            
        _, (h_n, c_n) = self.encoder_lstm(gcn_out)
        temp_preds = torch.zeros(B, self.horizon, N, device=device)
        rain_logits = torch.zeros(B, self.horizon, N, self.num_rain_classes, device=device)
        prev_temp = torch.zeros(B, 1, N, device=device)
        prev_rain = torch.zeros(B, 1, N, device=device)
        decoder_input = gcn_out[:, -1:, :] 
        for t in range(self.horizon):
            decoder_step_input = torch.cat([
                decoder_input,
                prev_temp.reshape(B, 1, -1),
                prev_rain.reshape(B, 1, -1)
            ], dim=-1)
            dec_out, (h_n, c_n) = self.decoder_lstm(decoder_step_input, (h_n, c_n))
            dec_out = self.decoder_dropout(dec_out[:, -1])
            temp_step = self.head_temp(dec_out)
            rain_step = self.head_rain(dec_out).view(B, N, self.num_rain_classes)
            temp_preds[:, t] = temp_step
            rain_logits[:, t] = rain_step
            prev_temp = temp_step.unsqueeze(1)
            prev_rain = F.softmax(rain_step, dim=-1) @ torch.arange(
                self.num_rain_classes, device=device, dtype=torch.float
            )
            prev_rain = prev_rain.unsqueeze(1)

        return temp_preds, rain_logits



class WeatherGCNLSTM(nn.Module):
    def __init__(
        self,
        n_nodes,
        n_feat,
        horizon,
        num_rain_classes=3,
        node_emb_dim=16,
        gcn_hidden=64,
        gcn_out=48,
        lstm_hidden=128,
        lstm_layers=2,
        dropout=0.3
    ):
        super().__init__()
        self.n_nodes = n_nodes
        self.horizon = horizon
        self.num_rain_classes = num_rain_classes
        self.node_emb = nn.Embedding(n_nodes, node_emb_dim)

        self.temp_conv = nn.Conv1d(
            in_channels=n_feat + node_emb_dim,
            out_channels=gcn_hidden,
            kernel_size=3,
            padding=1
        )

        self.gcn1 = GCNConv(gcn_hidden, gcn_hidden)
        self.gcn2 = GCNConv(gcn_hidden, gcn_out)
        self.encoder_lstm = nn.LSTM(
            input_size=gcn_out * n_nodes,
            hidden_size=lstm_hidden,
            num_layers=lstm_layers,
            batch_first=True,
            dropout=dropout
        )
        self.attn_proj_query = nn.Linear(lstm_hidden, lstm_hidden)
        self.attn_proj_key   = nn.Linear(gcn_out * n_nodes, lstm_hidden)
        self.attn_proj_value = nn.Linear(gcn_out * n_nodes, lstm_hidden)
        # self.decoder_input_dim = 2 * n_nodes + self.lstm_hidden
        self.decoder_input_dim = (
            lstm_hidden +        # context
            n_nodes + 
            n_nodes +
            lstm_hidden          # timestep emb
        )

        self.decoder_lstm = nn.LSTM(
            input_size=self.decoder_input_dim,
            hidden_size=lstm_hidden,
            num_layers=lstm_layers,
            batch_first=True,
            dropout=dropout
        )
        self.decoder_dropout = nn.Dropout(dropout)
        self.head_temp = nn.Linear(lstm_hidden, n_nodes)
        self.head_rain = nn.Linear(lstm_hidden, n_nodes * num_rain_classes)
        self.lstm_hidden = lstm_hidden
        self.t_emb = nn.Embedding(horizon, lstm_hidden)
        
    def _batch_edge_index(self, edge_index, batch_size):
        device = edge_index.device
        E = edge_index.size(1)
        edge_index_batch = edge_index.repeat(1, batch_size)
        offset = (
            torch.arange(batch_size, device=device)
            .repeat_interleave(E) * self.n_nodes
        )
        return edge_index_batch + offset
        
    def forward(self, x, edge_index, y_temp=None, y_rain=None, tf_ratio=0.0):
        B, T_in, N, Fdim = x.shape
        device = x.device

        node_ids = torch.arange(N, device=device)
        node_emb = self.node_emb(node_ids)
        node_emb = node_emb.unsqueeze(0).unsqueeze(0).repeat(B, T_in, 1, 1)

        x = torch.cat([x, node_emb], dim=-1)
        x = x.permute(0, 2, 3, 1)
        x = x.reshape(B * N, Fdim + node_emb.size(-1), T_in)

        x = F.relu(self.temp_conv(x))
        x = x.permute(0, 2, 1)
        x = x.reshape(B, N, T_in, -1).permute(0, 2, 1, 3)

        edge_index_batch = self._batch_edge_index(edge_index, B)

        gcn_out_seq = []
        for t in range(T_in):
            xt = x[:, t].reshape(B * N, -1)
            h = F.relu(self.gcn1(xt, edge_index_batch))
            h = F.relu(self.gcn2(h, edge_index_batch))
            gcn_out_seq.append(h.view(B, N, -1))

        gcn_out = torch.stack(gcn_out_seq, dim=1)
        encoder_out = gcn_out.reshape(B, T_in, -1)

        _, (h_n, c_n) = self.encoder_lstm(encoder_out)

        temp_preds = torch.zeros(B, self.horizon, N, device=device)
        rain_logits = torch.zeros(B, self.horizon, N, self.num_rain_classes, device=device)

        prev_temp = torch.zeros(B, N, device=device)
        prev_rain = torch.zeros(B, N, device=device)

        keys   = self.attn_proj_key(encoder_out)
        values = self.attn_proj_value(encoder_out)
        prev_temp = y_temp[:, 0] if self.training else torch.zeros(B, N, device=device)
            
        for t in range(self.horizon):
            # ===== NEW: attention =====
            query = self.attn_proj_query(h_n[-1]).unsqueeze(1)
            attn_score = torch.bmm(query, keys.transpose(1, 2))
            attn_weight = F.softmax(attn_score, dim=-1)
            context = torch.bmm(attn_weight, values).squeeze(1)

            t_embed = self.t_emb(torch.full((B,), t, device=device))
            
            use_tf = (
                self.training
                and y_temp is not None
                and y_rain is not None
                and torch.rand(1).item() < tf_ratio
            )

            if use_tf:
                prev_temp = y_temp[:, t]
                rain_onehot = F.one_hot(
                    y_rain[:, t].long(),
                    num_classes=self.num_rain_classes
                ).float()
                prev_rain = rain_onehot @ torch.arange(
                    self.num_rain_classes,
                    device=device,
                    dtype=torch.float
                )

            decoder_step_input = torch.cat([
                context,
                prev_temp,
                prev_rain,
                t_embed
            ], dim=-1).unsqueeze(1)

            dec_out, (h_n, c_n) = self.decoder_lstm(decoder_step_input, (h_n, c_n))
            dec_out = self.decoder_dropout(dec_out[:, -1])

            temp_step = self.head_temp(dec_out)
            rain_step = self.head_rain(dec_out).view(B, N, self.num_rain_classes)

            temp_preds[:, t] = temp_step
            rain_logits[:, t] = rain_step

            if not use_tf:
                prev_temp = temp_step
                prev_rain = (
                    F.softmax(rain_step, dim=-1)
                    @ torch.arange(self.num_rain_classes, device=device, dtype=torch.float)
                )

        return temp_preds, rain_logits
    
class WeatherGCNLSTM(nn.Module):
    def __init__(
        self,
        n_nodes,
        n_feat,
        horizon,
        num_rain_classes=3,
        node_emb_dim=16,
        gcn_hidden=64,
        gcn_out=48,
        lstm_hidden=128,
        lstm_layers=2,
        dropout=0.3
    ):
        super().__init__()
        self.n_nodes = n_nodes
        self.horizon = horizon
        self.num_rain_classes = num_rain_classes
        self.node_emb = nn.Embedding(n_nodes, node_emb_dim)
        self.temp_conv = nn.Conv1d(in_channels=n_feat + node_emb_dim,out_channels=gcn_hidden, kernel_size=3,padding=1)
        self.gcn1 = GCNConv(gcn_hidden, gcn_hidden)
        self.gcn2 = GCNConv(gcn_hidden, gcn_out)
        self.encoder_lstm = nn.LSTM(input_size=gcn_out * n_nodes,hidden_size=lstm_hidden,num_layers=lstm_layers,batch_first=True,dropout=dropout)
        self.attn_proj_query = nn.Linear(lstm_hidden, lstm_hidden)
        self.attn_proj_key   = nn.Linear(gcn_out * n_nodes, lstm_hidden)
        self.attn_proj_value = nn.Linear(gcn_out * n_nodes, lstm_hidden)
        self.decoder_input_dim = (lstm_hidden + n_nodes + n_nodes +lstm_hidden)
        self.decoder_lstm = nn.LSTM(input_size=self.decoder_input_dim,hidden_size=lstm_hidden,num_layers=lstm_layers,batch_first=True,dropout=dropout)
        self.decoder_dropout = nn.Dropout(dropout)
        self.head_temp = nn.Linear(lstm_hidden, n_nodes)
        self.head_rain = nn.Linear(lstm_hidden, n_nodes * num_rain_classes)
        self.lstm_hidden = lstm_hidden
        self.t_emb = nn.Embedding(horizon, lstm_hidden)
        
    def _batch_edge_index(self, edge_index, batch_size):
        device = edge_index.device
        E = edge_index.size(1)
        edge_index_batch = edge_index.repeat(1, batch_size)
        offset = (
            torch.arange(batch_size, device=device)
            .repeat_interleave(E) * self.n_nodes
        )
        return edge_index_batch + offset
        
    def forward(self, x, edge_index, y_temp=None, y_rain=None, tf_ratio=0.0):
        B, T_in, N, Fdim = x.shape
        device = x.device

        node_ids = torch.arange(N, device=device)
        node_emb = self.node_emb(node_ids)
        node_emb = node_emb.unsqueeze(0).unsqueeze(0).repeat(B, T_in, 1, 1)

        x = torch.cat([x, node_emb], dim=-1)
        x = x.permute(0, 2, 3, 1)
        x = x.reshape(B * N, Fdim + node_emb.size(-1), T_in)

        x = F.relu(self.temp_conv(x))
        x = x.permute(0, 2, 1)
        x = x.reshape(B, N, T_in, -1).permute(0, 2, 1, 3)

        edge_index_batch = self._batch_edge_index(edge_index, B)

        gcn_out_seq = []
        for t in range(T_in):
            xt = x[:, t].reshape(B * N, -1)
            h = F.relu(self.gcn1(xt, edge_index_batch))
            h = F.relu(self.gcn2(h, edge_index_batch))
            gcn_out_seq.append(h.view(B, N, -1))

        gcn_out = torch.stack(gcn_out_seq, dim=1)
        encoder_out = gcn_out.reshape(B, T_in, -1)

        _, (h_n, c_n) = self.encoder_lstm(encoder_out)

        temp_preds = torch.zeros(B, self.horizon, N, device=device)
        rain_logits = torch.zeros(B, self.horizon, N, self.num_rain_classes, device=device)

        prev_temp = torch.zeros(B, N, device=device)
        prev_rain = torch.zeros(B, N, device=device)

        keys   = self.attn_proj_key(encoder_out)
        values = self.attn_proj_value(encoder_out)
        prev_temp = y_temp[:, 0] if self.training else torch.zeros(B, N, device=device)
            
        for t in range(self.horizon):
            # ===== NEW: attention =====
            query = self.attn_proj_query(h_n[-1]).unsqueeze(1)
            attn_score = torch.bmm(query, keys.transpose(1, 2))
            attn_weight = F.softmax(attn_score, dim=-1)
            context = torch.bmm(attn_weight, values).squeeze(1)

            t_embed = self.t_emb(torch.full((B,), t, device=device))
            
            use_tf = (
                self.training
                and y_temp is not None
                and y_rain is not None
                and torch.rand(1).item() < tf_ratio
            )

            if use_tf:
                prev_temp = y_temp[:, t]
                rain_onehot = F.one_hot(
                    y_rain[:, t].long(),
                    num_classes=self.num_rain_classes
                ).float()
                prev_rain = rain_onehot @ torch.arange(
                    self.num_rain_classes,
                    device=device,
                    dtype=torch.float
                )

            decoder_step_input = torch.cat([
                context,
                prev_temp,
                prev_rain,
                t_embed
            ], dim=-1).unsqueeze(1)

            dec_out, (h_n, c_n) = self.decoder_lstm(decoder_step_input, (h_n, c_n))
            dec_out = self.decoder_dropout(dec_out[:, -1])

            temp_step = self.head_temp(dec_out)
            rain_step = self.head_rain(dec_out).view(B, N, self.num_rain_classes)

            temp_preds[:, t] = temp_step
            rain_logits[:, t] = rain_step

            if not use_tf:
                prev_temp = temp_step
                prev_rain = (
                    F.softmax(rain_step, dim=-1)
                    @ torch.arange(self.num_rain_classes, device=device, dtype=torch.float)
                )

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
    tf_ratio = max(0.3, np.exp(-epoch / 40))
    for i in range(0, len(X_train), BATCH_SIZE):
        xb = X_train[i:i+BATCH_SIZE].to(DEVICE)
        yb_temp = y_temp_train[i:i+BATCH_SIZE].to(DEVICE)
        yb_rain = y_rain_train[i:i+BATCH_SIZE].to(DEVICE)
        optimizer.zero_grad()
        pred_temp, pred_rain = model(
            xb,
            edge_index,
            y_temp=yb_temp,
            y_rain=yb_rain,
            tf_ratio=tf_ratio
        )
        B, H, N = pred_temp.shape
        weights = torch.linspace(1.0, 0.1, steps=H, device=DEVICE)
        weights = weights.view(1, H, 1).expand(B, H, N)
        loss_temp = ((pred_temp - yb_temp) ** 2 * weights).mean()
        loss_rain = criterion_rain(
            pred_rain.view(-1, num_rain_classes),
            yb_rain.view(-1)
        )
        loss = loss_temp + 1.5 * loss_rain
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