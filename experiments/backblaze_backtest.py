# Backblaze 硬碟故障預測回測（在 Google Colab 執行，每個 "# %%" 是一個儲存格）
# 問題：這顆硬碟會不會在未來 30 天內壞掉？

# %% 1. 下載資料（約 6.7 GB）
import os, subprocess

QUARTERS = ["Q2_2025", "Q3_2025", "Q4_2025", "Q1_2026", "Q2_2026"]
BASE = "https://f001.backblazeb2.com/file/Backblaze-Hard-Drive-Data"
os.makedirs("data", exist_ok=True)
for q in QUARTERS:
    path = f"data/{q}.zip"
    subprocess.run(["wget", "-q", "-c", "-O", path, f"{BASE}/data_{q}.zip"], check=True)
    print(q, round(os.path.getsize(path) / 1e9, 2), "GB")

# %% 2. 讀取：只留一個硬碟型號
import zipfile
import numpy as np
import pandas as pd

SMART = [5, 9, 187, 188, 193, 194, 197, 198, 241, 242]
COLS = ["date", "serial_number", "model", "failure"] + [f"smart_{i}_raw" for i in SMART]


def daily_files(q):
    z = zipfile.ZipFile(f"data/{q}.zip")
    return z, sorted(n for n in z.namelist() if n.endswith(".csv") and "__MACOSX" not in n)


# 型號只用第一季來挑（故障最多的），避免偷看未來
z, names = daily_files(QUARTERS[0])
fails = []
for n in names:
    d = pd.read_csv(z.open(n), usecols=["model", "failure"])
    fails.append(d.loc[d.failure == 1, "model"])
MODEL = pd.concat(fails).value_counts().index[0]
print("型號:", MODEL)

parts = []
for q in QUARTERS:
    z, names = daily_files(q)
    for n in names:
        d = pd.read_csv(z.open(n), usecols=lambda c: c in COLS)
        parts.append(d[d.model == MODEL].drop(columns="model"))
    print(q, "讀完")
df = pd.concat(parts, ignore_index=True)
del parts
df = df.reindex(columns=[c for c in COLS if c != "model"])
df["date"] = pd.to_datetime(df["date"])
smart = [c for c in df.columns if c.startswith("smart_")]
df[smart] = df[smart].astype("float32")
df = df.sort_values(["serial_number", "date"], ignore_index=True)
print(len(df), "列,", df.serial_number.nunique(), "顆硬碟,", int(df.failure.sum()), "次故障")

# %% 3. 標籤與特徵
HORIZON = 30
fail_date = df[df.failure == 1].groupby("serial_number")["date"].min()
days_left = (df.serial_number.map(fail_date) - df.date).dt.days
df["label"] = days_left.between(1, HORIZON).astype("int8")
df = df[~(days_left <= 0)].copy()  # 故障當天以後不算：要「提前」抓到才有用

WATCH = ["smart_5_raw", "smart_187_raw", "smart_197_raw", "smart_198_raw"]
grouped = df.groupby("serial_number")
for c in WATCH:
    df[c.replace("raw", "diff7")] = df[c] - grouped[c].shift(7)  # 一週內的變化
FEATURES = smart + [c for c in df.columns if c.endswith("diff7")]

# 每週一取一次快照；最後 30 天還不知道答案，丟掉
snap = df[(df.date.dt.dayofweek == 0) & (df.date <= df.date.max() - pd.Timedelta(days=HORIZON))].copy()
print(len(snap), "筆快照, 其中", int(snap.label.sum()), "筆是 30 天內會壞")

# %% 4. 回測：每一輪只用過去的資料訓練
import shutil
from sklearn.metrics import average_precision_score
from xgboost import XGBClassifier

DEVICE = "cuda" if shutil.which("nvidia-smi") else "cpu"
RULE_COLS = WATCH + ["smart_188_raw"]
results = []
for q in QUARTERS[2:]:
    period = pd.Period(q[3:] + q[:2], freq="Q")
    # 訓練資料要早於測試季 30 天以上，否則標籤會用到測試期間的資訊
    train = snap[snap.date < period.start_time - pd.Timedelta(days=HORIZON)]
    test = snap[(snap.date >= period.start_time) & (snap.date <= period.end_time)]
    pos = train[train.label == 1]
    neg = train[train.label == 0]
    neg = neg.sample(min(len(neg), len(pos) * 50), random_state=0)
    tr = pd.concat([pos, neg])

    model = XGBClassifier(n_estimators=300, max_depth=5, learning_rate=0.05,
                          subsample=0.8, device=DEVICE, eval_metric="aucpr")
    model.fit(tr[FEATURES], tr.label)
    score = model.predict_proba(test[FEATURES])[:, 1]

    positive = test.label.to_numpy() == 1
    failed = test.serial_number[positive].nunique()
    rule = (test[RULE_COLS] > 0).any(axis=1).to_numpy()
    rule_fpr = rule[~positive].mean()
    # 讓 XGBoost 的誤報率跟規則一樣，比誰抓到比較多
    xgb = score > np.quantile(score[~positive], 1 - rule_fpr)

    for name, alert in [("簡單規則", rule), ("XGBoost", xgb)]:
        results.append({
            "測試季": q, "方法": name, "故障硬碟數": failed,
            "抓到比例": round(test.serial_number[alert & positive].nunique() / failed, 3),
            "誤報率": round(float(alert[~positive].mean()), 4),
            "PR-AUC": round(average_precision_score(positive, score), 3) if name == "XGBoost" else None,
        })
    print(q, "完成")
pd.DataFrame(results)
