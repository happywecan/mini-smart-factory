# 極數 LimiX-2M vs XGBoost（接在 backblaze_backtest 之後執行，用到 snap 與 FEATURES）
# 刻意寫成沒有縮排：方便直接貼進 Colab 儲存格

# --- 儲存格 A：安裝與載入 ---
!pip install -q --no-deps ldm-limix
!pip install -q kditransform
import os, torch
os.environ.update(RANK="0", WORLD_SIZE="1", MASTER_ADDR="127.0.0.1", MASTER_PORT="29500")
import ldm_limix
from ldm_limix import LimiXPredictor
from huggingface_hub import hf_hub_download
ckpt = hf_hub_download("stable-ai/LimiX-1_2M", "LimiX-1_2M.ckpt")
cfg = os.path.join(os.path.dirname(ldm_limix.__file__), "config", "cls_default_noretrieval.json")
clf = LimiXPredictor(device=torch.device("cuda"), model_path=ckpt, inference_config=cfg)
print("LimiX ready")

# --- 儲存格 B：比較 ---
import numpy as np, pandas as pd
from sklearn.metrics import roc_auc_score
from xgboost import XGBClassifier
start = lambda q: pd.Period(q[3:] + q[:2], freq="Q").start_time
end = lambda q: pd.Period(q[3:] + q[:2], freq="Q").end_time
take = lambda d, n: d.sample(min(len(d), n), random_state=0)
past = lambda q: snap[snap.date < start(q) - pd.Timedelta(days=30)]
now = lambda q: snap[(snap.date >= start(q)) & (snap.date <= end(q))]
# 少量範例：500 筆故障 + 1500 筆正常
few = lambda p: pd.concat([take(p[p.label == 1], 500), take(p[p.label == 0], 1500)]).sample(frac=1, random_state=0)
full = lambda p: pd.concat([p[p.label == 1], take(p[p.label == 0], 50 * int(p.label.sum()))])
# 測試：該季全部故障快照 + 抽 10000 筆正常（三種方法用同一份）
test = lambda t: pd.concat([t[t.label == 1], take(t[t.label == 0], 10000)])
X = lambda d: d[FEATURES].fillna(-1).to_numpy(dtype="float32")
xgb = lambda tr, te: XGBClassifier(n_estimators=300, max_depth=5, learning_rate=0.05, subsample=0.8, device="cuda").fit(X(tr), tr.label.to_numpy()).predict_proba(X(te))[:, 1]
to_np = lambda p: np.asarray(p.detach().cpu() if hasattr(p, "detach") else p)
limix = lambda tr, te: np.concatenate([to_np(clf.predict(X(tr), tr.label.to_numpy(), X(te.iloc[i:i + 1000]), task_type="Classification"))[:, 1] for i in range(0, len(te), 1000)])
caught = lambda te, s, fpr: te.serial_number[(te.label == 1) & (s > np.quantile(s[te.label.to_numpy() == 0], 1 - fpr))].nunique() / te.serial_number[te.label == 1].nunique()
row = lambda q, name, te, s: dict(季=q, 方法=name, 誤報1趴抓到=round(caught(te, s, 0.01), 3), 誤報5趴抓到=round(caught(te, s, 0.05), 3), AUC=round(roc_auc_score(te.label, s), 3))
run = lambda q, te, tr: [row(q, "XGBoost 全部資料", te, xgb(full(past(q)), te)), row(q, "XGBoost 2000筆", te, xgb(tr, te)), row(q, "LimiX 2000筆", te, limix(tr, te))]
table = pd.DataFrame([r for q in ["Q4_2025", "Q1_2026", "Q2_2026"] for r in run(q, test(now(q)), few(past(q)))])
table

# --- 儲存格 C：換 5 組範例重跑，確認差距不是抽樣運氣 ---
Q = ["Q4_2025", "Q1_2026", "Q2_2026"]
pick = lambda d, n, s: d.sample(min(len(d), n), random_state=s)
few_s = lambda p, s: pd.concat([pick(p[p.label == 1], 500, s), pick(p[p.label == 0], 1500, s)]).sample(frac=1, random_state=s)
full_s = lambda p, s: pd.concat([p[p.label == 1], pick(p[p.label == 0], 50 * int(p.label.sum()), s)])
tests = {q: test(now(q)) for q in Q}
one = lambda q, s, tr: [dict(seed=s, **row(q, "A_XGB_full", tests[q], xgb(full_s(past(q), s), tests[q]))), dict(seed=s, **row(q, "B_XGB_2000", tests[q], xgb(tr, tests[q]))), dict(seed=s, **row(q, "C_LimiX_2000", tests[q], limix(tr, tests[q])))]
many = pd.DataFrame([r for s in range(1, 6) for q in Q for r in one(q, s, few_s(past(q), s))])
w = many.pivot_table(index=["seed", "季"], columns="方法", values="誤報1趴抓到")
print(many.groupby(["seed", "方法"])["誤報1趴抓到"].mean().unstack().round(3))
print(many.groupby("方法")[["誤報1趴抓到", "誤報5趴抓到", "AUC"]].mean().round(3))
print("LimiX vs XGB_full win/tie/loss:", (w.C_LimiX_2000 > w.A_XGB_full).sum(), (w.C_LimiX_2000 == w.A_XGB_full).sum(), (w.C_LimiX_2000 < w.A_XGB_full).sum())
print("LimiX vs XGB_2000 win/tie/loss:", (w.C_LimiX_2000 > w.B_XGB_2000).sum(), (w.C_LimiX_2000 == w.B_XGB_2000).sum(), (w.C_LimiX_2000 < w.B_XGB_2000).sum())
