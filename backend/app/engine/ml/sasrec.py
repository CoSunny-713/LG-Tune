"""비교용 딥러닝: 순서 모델 (SASRec — 본 순서를 읽고 다음에 볼 시리즈를 맞히는 작은 트랜스포머).

LightGBM 과 같은 시험 문제를 푼다: 10일째까지 직접 고른 시리즈 순서 → 11~14일째 선택 순간의 후보(그 시각 방송 중)를 줄 세움.
torch 는 프로젝트 의존성에 넣지 않았다 (용량 큼). 돌릴 때만: uv pip install torch
"""

from __future__ import annotations

import numpy as np

MAXLEN, DIM, BLOCKS, HEADS, DROPOUT, EPOCHS, PATIENCE = 60, 64, 2, 2, 0.3, 400, 40


def _sequences(world, logs, users, before: int) -> dict[int, list[int]]:
    """어르신 → 직접 고른 시리즈 번호 순서 (before 일째 전까지). 번호는 1부터 (0 = 빈 자리)."""
    out = {}
    for u in users:
        lg = logs[u]
        m = lg.pick & (lg.d < before)
        out[u] = [int(s) + 1 for s in world.se[lg.p[m]]]
    return out


def run(world, logs, seen: set[int], test, seed: int, log=print) -> np.ndarray:
    import torch
    from torch import nn

    from .split import TEST_CUTOFF, VAL_DAY

    torch.manual_seed(seed)
    torch.set_num_threads(4)
    n_items = len(world.series) + 1

    class SASRec(nn.Module):
        def __init__(self):
            super().__init__()
            self.item = nn.Embedding(n_items, DIM, padding_idx=0)
            self.pos = nn.Embedding(MAXLEN, DIM)
            layer = nn.TransformerEncoderLayer(
                DIM, HEADS, DIM * 2, DROPOUT, batch_first=True, norm_first=True
            )
            self.enc = nn.TransformerEncoder(layer, BLOCKS, enable_nested_tensor=False)
            self.norm = nn.LayerNorm(DIM)
            self.drop = nn.Dropout(DROPOUT)

        def forward(self, seq):  # (묶음, 길이) → 자리마다 다음 시리즈 점수 (묶음, 길이, 시리즈 수)
            n = seq.shape[1]
            real = (seq != 0).unsqueeze(
                -1
            )  # 빈 자리는 0 으로 (원 논문 방식. 빈 자리만 있는 줄도 계산이 깨지지 않음)
            h = self.drop(self.item(seq) + self.pos(torch.arange(n))) * real
            causal = torch.triu(torch.ones(n, n, dtype=torch.bool), 1)
            h = self.norm(self.enc(h, mask=causal))
            return h @ self.item.weight.T

    def pad(seqs: list[list[int]]) -> torch.Tensor:
        x = torch.zeros(len(seqs), MAXLEN, dtype=torch.long)
        for i, s in enumerate(seqs):
            s = s[-MAXLEN:]
            if s:
                x[i, -len(s) :] = torch.tensor(s)  # 뒤에 붙임 (마지막 자리가 가장 최근)
        return x

    users = sorted(seen)
    fit = _sequences(world, logs, users, VAL_DAY)  # 9일째까지로 학습
    full = _sequences(world, logs, users, VAL_DAY + 1)
    val = [(fit[u], full[u][len(fit[u]) :]) for u in users if fit[u] and len(full[u]) > len(fit[u])]
    data = [s for s in fit.values() if len(s) >= 2]
    x_all = pad([s[:-1] for s in data])
    y_all = pad([s[1:] for s in data])
    model = SASRec()
    opt = torch.optim.AdamW(model.parameters(), lr=1e-3, weight_decay=1e-2)
    loss_fn = nn.CrossEntropyLoss(ignore_index=0)
    best, best_state, bad = -1.0, None, 0
    for epoch in range(EPOCHS):
        model.train()
        order = torch.randperm(len(x_all))
        for i in range(0, len(order), 32):
            b = order[i : i + 32]
            loss = loss_fn(model(x_all[b]).reshape(-1, n_items), y_all[b].reshape(-1))
            opt.zero_grad()
            loss.backward()
            opt.step()
        model.eval()
        with torch.no_grad():  # 10일째에 고른 시리즈가 상위 10 안에 든 비율
            top = model(pad([s for s, _ in val]))[:, -1].topk(10).indices.tolist()
            score = float(np.mean([len(set(t) & set(nxt)) > 0 for t, (_, nxt) in zip(top, val, strict=True)]))
        if score > best:
            best, bad = score, 0
            best_state = {k: v.clone() for k, v in model.state_dict().items()}
        else:
            bad += 1
            if bad >= PATIENCE:
                break
    model.load_state_dict(best_state)
    model.eval()
    log(f"순서 모델 학습 끝 ({epoch + 1}바퀴, 10일째 상위 10 적중 {best:.1%}, 시리즈 {n_items - 1}개)")

    everyone = sorted(set(test.uid.tolist()))
    seqs = _sequences(world, logs, everyone, TEST_CUTOFF)
    with torch.no_grad():
        logits = model(pad([seqs[u] for u in everyone]))[:, -1].numpy()
    row = {u: i for i, u in enumerate(everyone)}
    out = np.zeros(len(test.x), dtype=np.float32)
    for e in range(len(test.pos)):
        a, b = test.off[e], test.off[e + 1]
        out[a:b] = logits[row[int(test.uid[e])], world.se[test.cand[a:b]] + 1]
    return out
