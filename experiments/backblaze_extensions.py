# 三個延伸實驗（獨立執行，在 Google Colab 用 GPU「全部執行」；每個 "# %%" 是一個儲存格）
# 實驗 1：新型號的故障紀錄要幾筆才夠？
# 實驗 2：範例每個月更新（自我迭代），會不會越來越準？
# 匯出  ：每週的硬碟風險分數 drive_scores.csv，給儀表板用

# %% 安裝與載入 LimiX
import subprocess, sys
subprocess.run([sys.executable, "-m", "pip", "install", "-q", "--no-deps", "ldm-limix"], check=True)
subprocess.run([sys.executable, "-m", "pip", "install", "-q", "kditransform"], check=True)
import os, torch
os.environ.update(RANK="0", WORLD_SIZE="1", MASTER_ADDR="127.0.0.1", MASTER_PORT="29500")
import numpy as np
import pandas as pd
import ldm_limix
from ldm_limix import LimiXPredictor
from huggingface_hub import hf_hub_download

ckpt = hf_hub_download("stable-ai/LimiX-1_2M", "LimiX-1_2M.ckpt")
cfg = os.path.join(os.path.dirname(ldm_limix.__file__), "config", "cls_default_noretrieval.json")
clf = LimiXPredictor(device=torch.device("cuda"), model_path=ckpt, inference_config=cfg)
print("LimiX ready")

# %% 下載資料（約 6.7 GB，五個檔案同時抓）
from concurrent.futures import ThreadPoolExecutor

QUARTERS = ["Q2_2025", "Q3_2025", "Q4_2025", "Q1_2026", "Q2_2026"]
BASE = "https://f001.backblazeb2.com/file/Backblaze-Hard-Drive-Data"
os.makedirs("data", exist_ok=True)


def download(q):
    path = f"data/{q}.zip"
    subprocess.run(["wget", "-q", "-c", "-O", path, f"{BASE}/data_{q}.zip"], check=True)
    print(q, round(os.path.getsize(path) / 1e9, 2), "GB")


with ThreadPoolExecutor(5) as pool:
    list(pool.map(download, QUARTERS))

# %% 讀取：舊型號 + 三個「新」型號的每週快照
import zipfile

OLD = "ST12000NM0008"
SMART = [5, 9, 187, 188, 193, 194, 197, 198, 241, 242]
SMART_COLS = [f"smart_{i}_raw" for i in SMART]
DIFF = [5, 187, 197, 198]
FEATURES = SMART_COLS + [f"smart_{i}_diff7" for i in DIFF]

zips = [zipfile.ZipFile(f"data/{q}.zip") for q in QUARTERS]
files = [(z, n) for z in zips for n in sorted(z.namelist()) if n.endswith(".csv") and "__MACOSX" not in n]


def read(z, n, cols):
    return pd.read_csv(z.open(n), usecols=cols, engine="pyarrow")


fails = pd.concat([read(z, n, ["date", "serial_number", "model", "failure"]).query("failure == 1")
                   for z, n in files], ignore_index=True)
fails["date"] = pd.to_datetime(fails.date)
# 新型號 = 第一季故障最多的另外三個型號（只看第一季，避免偷看未來）
first = fails[fails.date < "2025-07-01"].model.value_counts()
NEW_MODELS = list(first.drop(OLD, errors="ignore").index[:3])
print("新型號:", NEW_MODELS)

wanted = [OLD] + NEW_MODELS
mondays = [(z, n) for z, n in files if pd.Timestamp(n.split("/")[-1][:-4]).dayofweek == 0]
weekly = pd.concat([read(z, n, ["date", "serial_number", "model"] + SMART_COLS).loc[lambda d: d.model.isin(wanted)]
                    for z, n in mondays], ignore_index=True)
weekly["date"] = pd.to_datetime(weekly.date)
weekly[SMART_COLS] = weekly[SMART_COLS].astype("float32")
LAST_LABELLED = fails.date.max() - pd.Timedelta(days=30)  # 之後的快照還不知道答案


def prepare(model):
    d = weekly[weekly.model == model].drop(columns="model").sort_values(["serial_number", "date"], ignore_index=True)
    fail_day = fails[fails.model == model].groupby("serial_number").date.min()
    d["fail_date"] = d.serial_number.map(fail_day)
    left = (d.fail_date - d.date).dt.days
    d["label"] = left.between(1, 30).astype("int8")
    d = d[~(left <= 0)].copy()
    for i in DIFF:  # 已是每週一筆，跟前一筆相減就是 7 天變化
        d[f"smart_{i}_diff7"] = d[f"smart_{i}_raw"] - d.groupby("serial_number")[f"smart_{i}_raw"].shift(1)
    return d


data = {m: prepare(m) for m in wanted}
del weekly
for m, d in data.items():
    print(m, len(d), "筆快照,", d[d.label == 1].serial_number.nunique(), "顆故障硬碟")

# %% 共用函式
from xgboost import XGBClassifier

XGB_DEVICE = "cuda"
# 幫 XGBoost 調參：四組設定都跑，最後取成績最好的那組（刻意偏袒 XGBoost）
XGB_GRID = {
    "原本": dict(n_estimators=300, max_depth=5, learning_rate=0.05, subsample=0.8),
    "淺樹": dict(n_estimators=100, max_depth=2, learning_rate=0.05, subsample=0.8),
    "慢學": dict(n_estimators=300, max_depth=3, learning_rate=0.02, subsample=0.8, colsample_bytree=0.8),
    "重視故障": dict(n_estimators=200, max_depth=3, learning_rate=0.05, scale_pos_weight=20, min_child_weight=0.5),
}


def X(d):
    return d[FEATURES].fillna(-1).to_numpy(dtype="float32")


def pick(d, n, seed):
    return d.sample(min(len(d), n), random_state=seed)


def past(d, when):
    """到 when 為止「答案已經揭曉」的資料。"""
    return d[d.date < when - pd.Timedelta(days=30)]


def examples(p, k, seed, newest=False):
    """k 顆故障硬碟各一筆快照 + 980 筆正常。newest=True 時取最近故障的 k 顆。"""
    pos = p[p.label == 1].sample(frac=1, random_state=seed).drop_duplicates("serial_number")
    pos = pos.sort_values("date").tail(k) if newest else pos.head(k)
    return pd.concat([pos, pick(p[p.label == 0], 980, seed)]).sample(frac=1, random_state=seed)


def old_examples(when, seed):
    p = past(data[OLD], when)
    pos = p[p.label == 1]
    return pd.concat([pos, pick(p[p.label == 0], 50 * len(pos), seed)])


def xgb(train, test, params):
    model = XGBClassifier(device=XGB_DEVICE, **params).fit(X(train), train.label.to_numpy())
    return model.predict_proba(X(test))[:, 1]


def limix(train, test):
    out = []
    for i in range(0, len(test), 1000):
        p = clf.predict(X(train), train.label.to_numpy(), X(test.iloc[i:i + 1000]), task_type="Classification")
        p = p.detach().cpu() if hasattr(p, "detach") else p
        out.append(np.asarray(p)[:, 1])
    return np.concatenate(out)


def caught(test, score, fpr=0.01):
    """固定誤報率下，抓到幾成故障硬碟。"""
    bad = test.label.to_numpy() == 1
    alert = score > np.quantile(score[~bad], 1 - fpr)
    return test.serial_number[alert & bad].nunique() / test.serial_number[bad].nunique()


def test_set(d, start, end, negatives):
    t = d[(d.date >= start) & (d.date <= min(end, LAST_LABELLED))]
    return pd.concat([t[t.label == 1], pick(t[t.label == 0], negatives, 0)])


# %% 實驗 1：故障紀錄要幾筆才夠？
KS = [5, 10, 20, 50, 100]
rows = []
for m in NEW_MODELS:
    for q in ["Q4_2025", "Q1_2026", "Q2_2026"]:
        period = pd.Period(q[3:] + q[:2], freq="Q")
        test = test_set(data[m], period.start_time, period.end_time, 5000)
        if test.label.sum() == 0:
            continue
        for k in KS:
            for seed in range(3):
                train = examples(past(data[m], period.start_time), k, seed)
                base = dict(model=m, q=q, k=k, seed=seed, used=int(train.label.sum()))
                rows.append(dict(**base, method="LimiX", config="-", score=caught(test, limix(train, test))))
                both = pd.concat([old_examples(period.start_time, seed), train])
                for name, params in XGB_GRID.items():
                    rows.append(dict(**base, method="XGB 只用新資料", config=name, score=caught(test, xgb(train, test, params))))
                    rows.append(dict(**base, method="XGB 舊+新資料", config=name, score=caught(test, xgb(both, test, params))))
        print(m, q, "完成", flush=True)
exp1 = pd.DataFrame(rows)
exp1.to_csv("exp1.csv", index=False)

by_config = exp1.groupby(["model", "k", "method", "config"]).score.mean()
best = by_config.groupby(["model", "k", "method"]).max().unstack("method")
print("\n== 實驗 1：誤報 1% 時抓到幾成（三個型號平均）==")
print(best.groupby("k").mean().round(3).to_string())
print("\n== 各型號 ==")
print(best.round(3).to_string())
print("\n實際用到的故障顆數（想要 k 顆，但過去可能沒那麼多）:")
print(exp1.groupby(["model", "k"]).used.mean().round(0).unstack().to_string())

# %% 實驗 2：每個月把新發生的故障加進範例
MONTHS = pd.period_range("2025-09", "2026-05", freq="M")
rows = []
for m in NEW_MODELS:
    d = data[m]
    for month in MONTHS:
        test = test_set(d, month.start_time, month.end_time, 3000)
        if test.label.sum() == 0:
            continue
        for seed in range(3):
            frozen = examples(past(d, MONTHS[0].start_time), 20, seed)  # 停在第一個月
            updated = examples(past(d, month.start_time), 200, seed, newest=True)  # 跟著更新
            for name, train in [("固定", frozen), ("每月更新", updated)]:
                base = dict(model=m, month=str(month), seed=seed, mode=name, used=int(train.label.sum()),
                            failed=int(test[test.label == 1].serial_number.nunique()))
                rows.append(dict(**base, method="LimiX", score=caught(test, limix(train, test))))
                rows.append(dict(**base, method="XGB", score=caught(test, xgb(train, test, XGB_GRID["慢學"]))))
        print(m, month, "完成", flush=True)
exp2 = pd.DataFrame(rows)
exp2.to_csv("exp2.csv", index=False)

print("\n== 實驗 2：每個月抓到幾成（三個型號平均）==")
print(exp2.pivot_table(index="month", columns=["method", "mode"], values="score").round(3).to_string())
print("\n== 全期平均 ==")
print(exp2.pivot_table(index="method", columns="mode", values="score").round(3).to_string())
print("\n== 各型號 ==")
print(exp2.pivot_table(index=["model", "method"], columns="mode", values="score").round(3).to_string())
print("\n範例裡的故障顆數:")
print(exp2[exp2["mode"] == "每月更新"].pivot_table(index="month", columns="model", values="used").to_string())

# %% 匯出儀表板用的分數：第一個新型號，最後 9 週，每週用當時已知的故障當範例
m = "TOSHIBA MG08ACA16TA" if "TOSHIBA MG08ACA16TA" in NEW_MODELS else NEW_MODELS[0]
d = data[m]
weeks = sorted(d[d.date <= LAST_LABELLED].date.unique())[-9:]
recent = d[d.date.isin(weeks)]
# 展示用機群 2000 顆：這段期間會壞的全部放進來，其餘隨機抽健康的
sick = recent[recent.label == 1].serial_number.unique()
healthy = pd.Series(sorted(set(recent.serial_number) - set(sick))).sample(2000 - len(sick), random_state=0)
fleet = recent[recent.serial_number.isin(set(sick) | set(healthy))]
out = []
for week in weeks:
    now = fleet[fleet.date == week].copy()
    train = examples(past(d, pd.Timestamp(week)), 200, 0, newest=True)
    now["score"] = limix(train, now)
    now["examples"] = int(train.label.sum())
    out.append(now)
    print(pd.Timestamp(week).date(), len(now), "顆", flush=True)
scores = pd.concat(out)
scores["model"] = m
scores = scores[["date", "serial_number", "model", "score", "examples",
                 "smart_5_raw", "smart_187_raw", "smart_197_raw", "smart_198_raw", "fail_date"]]
scores.to_csv("drive_scores.csv", index=False)
print(len(scores), "列 → drive_scores.csv")

# %% 下載 drive_scores.csv 到你的電腦（約 2 MB）
from google.colab import files as colab_files

colab_files.download("drive_scores.csv")
