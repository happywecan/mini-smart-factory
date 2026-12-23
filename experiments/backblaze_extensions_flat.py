!pip install -q --no-deps ldm-limix
!pip install -q kditransform
import os, torch, zipfile, subprocess, numpy as np, pandas as pd
from concurrent.futures import ThreadPoolExecutor
os.environ.update(RANK="0", WORLD_SIZE="1", MASTER_ADDR="127.0.0.1", MASTER_PORT="29500")
import ldm_limix
from ldm_limix import LimiXPredictor
from huggingface_hub import hf_hub_download
from xgboost import XGBClassifier
clf = LimiXPredictor(device=torch.device("cuda"), model_path=hf_hub_download("stable-ai/LimiX-1_2M", "LimiX-1_2M.ckpt"), inference_config=os.path.join(os.path.dirname(ldm_limix.__file__), "config", "cls_default_noretrieval.json"))
print("LimiX ready", flush=True)
QUARTERS = ["Q2_2025", "Q3_2025", "Q4_2025", "Q1_2026", "Q2_2026"]
os.makedirs("data", exist_ok=True)
download = lambda q: subprocess.run(["wget", "-q", "-c", "-O", f"data/{q}.zip", f"https://f001.backblazeb2.com/file/Backblaze-Hard-Drive-Data/data_{q}.zip"], check=True)
_ = list(ThreadPoolExecutor(5).map(download, QUARTERS))
print("下載完成", flush=True)
OLD = "ST12000NM0008"
SMART_COLS = [f"smart_{i}_raw" for i in [5, 9, 187, 188, 193, 194, 197, 198, 241, 242]]
DIFF = [5, 187, 197, 198]
FEATURES = SMART_COLS + [f"smart_{i}_diff7" for i in DIFF]
files = [(z, n) for z in [zipfile.ZipFile(f"data/{q}.zip") for q in QUARTERS] for n in sorted(z.namelist()) if n.endswith(".csv") and "__MACOSX" not in n]
read = lambda z, n, cols: pd.read_csv(z.open(n), usecols=cols, engine="pyarrow")
fails = pd.concat([read(z, n, ["date", "serial_number", "model", "failure"]).query("failure == 1") for z, n in files], ignore_index=True).assign(date=lambda d: pd.to_datetime(d.date))
NEW_MODELS = list(fails[fails.date < "2025-07-01"].model.value_counts().drop(OLD, errors="ignore").index[:3])
print("新型號:", NEW_MODELS, flush=True)
mondays = [(z, n) for z, n in files if pd.Timestamp(n.split("/")[-1][:-4]).dayofweek == 0]
weekly = pd.concat([read(z, n, ["date", "serial_number", "model"] + SMART_COLS).loc[lambda d: d.model.isin([OLD] + NEW_MODELS)] for z, n in mondays], ignore_index=True).assign(date=lambda d: pd.to_datetime(d.date))
weekly[SMART_COLS] = weekly[SMART_COLS].astype("float32")
LAST = fails.date.max() - pd.Timedelta(days=30)
rows_of = lambda m: weekly[weekly.model == m].drop(columns="model").sort_values(["serial_number", "date"], ignore_index=True).assign(fail_date=lambda d: d.serial_number.map(fails[fails.model == m].groupby("serial_number").date.min()))
labelled = lambda d: d.assign(left=(d.fail_date - d.date).dt.days).loc[lambda x: ~(x.left <= 0)].assign(label=lambda x: x.left.between(1, 30).astype("int8")).drop(columns="left")
diffs = lambda d: d.assign(**{f"smart_{i}_diff7": d[f"smart_{i}_raw"] - d.groupby("serial_number")[f"smart_{i}_raw"].shift(1) for i in DIFF})
data = {m: diffs(labelled(rows_of(m))) for m in [OLD] + NEW_MODELS}
del weekly
print({m: (len(d), d[d.label == 1].serial_number.nunique()) for m, d in data.items()}, flush=True)
GRID = {"原本": dict(n_estimators=300, max_depth=5, learning_rate=0.05, subsample=0.8), "淺樹": dict(n_estimators=100, max_depth=2, learning_rate=0.05, subsample=0.8), "慢學": dict(n_estimators=300, max_depth=3, learning_rate=0.02, subsample=0.8, colsample_bytree=0.8), "重視故障": dict(n_estimators=200, max_depth=3, learning_rate=0.05, scale_pos_weight=20, min_child_weight=0.5)}
XGB_DEVICE = "cuda"
X = lambda d: d[FEATURES].fillna(-1).to_numpy(dtype="float32")
pick = lambda d, n, seed: d.sample(min(len(d), n), random_state=seed)
past = lambda d, when: d[d.date < when - pd.Timedelta(days=30)]
bad_of = lambda p, seed: p[p.label == 1].sample(frac=1, random_state=seed).drop_duplicates("serial_number")
examples = lambda p, k, seed, newest=False: pd.concat([bad_of(p, seed).sort_values("date").tail(k) if newest else bad_of(p, seed).head(k), pick(p[p.label == 0], 980, seed)]).sample(frac=1, random_state=seed)
old_examples = lambda when, seed: (lambda p: pd.concat([p[p.label == 1], pick(p[p.label == 0], 50 * int(p.label.sum()), seed)]))(past(data[OLD], when))
xgb = lambda tr, te, params: XGBClassifier(device=XGB_DEVICE, **params).fit(X(tr), tr.label.to_numpy()).predict_proba(X(te))[:, 1]
to_np = lambda p: np.asarray(p.detach().cpu() if hasattr(p, "detach") else p)
limix = lambda tr, te: np.concatenate([to_np(clf.predict(X(tr), tr.label.to_numpy(), X(te.iloc[i:i + 1000]), task_type="Classification"))[:, 1] for i in range(0, len(te), 1000)])
caught = lambda te, s: te.serial_number[(te.label == 1) & (s > np.quantile(s[te.label.to_numpy() == 0], 0.99))].nunique() / te.serial_number[te.label == 1].nunique()
window = lambda d, a, b, n: (lambda t: pd.concat([t[t.label == 1], pick(t[t.label == 0], n, 0)]))(d[(d.date >= a) & (d.date <= min(b, LAST))])
log = lambda msg, value: (print(msg, flush=True), value)[1]
KS = [5, 10, 20, 50, 100]
Q = [pd.Period(x, freq="Q") for x in ["2025Q4", "2026Q1", "2026Q2"]]
one = lambda base, te, tr, both: [dict(base, method="LimiX", config="-", score=caught(te, limix(tr, te)))] + [dict(base, method=name, config=c, score=caught(te, xgb(t, te, p))) for name, t in [("XGB 只用新資料", tr), ("XGB 舊+新資料", both)] for c, p in GRID.items()]
per_seed = lambda m, q, te, k, seed: (lambda tr: one(dict(model=m, q=str(q), k=k, seed=seed, used=int(tr.label.sum())), te, tr, pd.concat([old_examples(q.start_time, seed), tr])))(examples(past(data[m], q.start_time), k, seed))
per_q = lambda m, q: (lambda te: [r for k in KS for seed in range(3) for r in per_seed(m, q, te, k, seed)] if te.label.sum() else [])(window(data[m], q.start_time, q.end_time, 5000))
exp1 = pd.DataFrame([r for m in NEW_MODELS for q in Q for r in log(f"實驗1 {m} {q} 完成", per_q(m, q))])
exp1.to_csv("exp1.csv", index=False)
best = exp1.groupby(["model", "k", "method", "config"]).score.mean().groupby(["model", "k", "method"]).max().unstack("method")
report1 = "== 實驗1 平均 ==\n" + best.groupby("k").mean().round(3).to_string() + "\n== 實驗1 各型號 ==\n" + best.round(3).to_string() + "\n== 實際故障顆數 ==\n" + exp1.groupby(["model", "k"]).used.mean().round(0).unstack().to_string()
print(report1, flush=True)
MONTHS = pd.period_range("2025-09", "2026-05", freq="M")
two = lambda base, te, tr: [dict(base, used=int(tr.label.sum()), method="LimiX", score=caught(te, limix(tr, te))), dict(base, used=int(tr.label.sum()), method="XGB", score=caught(te, xgb(tr, te, GRID["慢學"])))]
modes = lambda m, month, seed: [("固定", examples(past(data[m], MONTHS[0].start_time), 20, seed)), ("每月更新", examples(past(data[m], month.start_time), 200, seed, True))]
per_month = lambda m, month: (lambda te: [r for seed in range(3) for mode, tr in modes(m, month, seed) for r in two(dict(model=m, month=str(month), seed=seed, mode=mode), te, tr)] if te.label.sum() else [])(window(data[m], month.start_time, month.end_time, 3000))
exp2 = pd.DataFrame([r for m in NEW_MODELS for month in MONTHS for r in log(f"實驗2 {m} {month} 完成", per_month(m, month))])
exp2.to_csv("exp2.csv", index=False)
report2 = "== 實驗2 每月 ==\n" + exp2.pivot_table(index="month", columns=["method", "mode"], values="score").round(3).to_string() + "\n== 實驗2 全期 ==\n" + exp2.pivot_table(index="method", columns="mode", values="score").round(3).to_string() + "\n== 實驗2 各型號 ==\n" + exp2.pivot_table(index=["model", "method"], columns="mode", values="score").round(3).to_string() + "\n== 更新組故障顆數 ==\n" + exp2[exp2["mode"] == "每月更新"].pivot_table(index="month", columns="model", values="used").to_string()
print(report2, flush=True)
M = "TOSHIBA MG08ACA16TA" if "TOSHIBA MG08ACA16TA" in NEW_MODELS else NEW_MODELS[0]
d = data[M]
weeks = sorted(d[d.date <= LAST].date.unique())[-9:]
recent = d[d.date.isin(weeks)]
sick = set(recent[recent.label == 1].serial_number)
healthy = set(pd.Series(sorted(set(recent.serial_number) - sick)).sample(2000 - len(sick), random_state=0))
fleet = recent[recent.serial_number.isin(sick | healthy)]
score_week = lambda w: (lambda now, tr: now.assign(score=limix(tr, now), examples=int(tr.label.sum()), model=M))(fleet[fleet.date == w], examples(past(d, pd.Timestamp(w)), 200, 0, True))
scores = pd.concat([score_week(w) for w in weeks])
scores[["date", "serial_number", "model", "score", "examples", "smart_5_raw", "smart_187_raw", "smart_197_raw", "smart_198_raw", "fail_date"]].to_csv("drive_scores.csv", index=False)
print(len(scores), "列 → drive_scores.csv", flush=True)
from google.colab import files as colab_files
colab_files.download("drive_scores.csv")
print("全部完成")
