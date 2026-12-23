# 新型號只有 20 筆故障紀錄時，哪種做法最好？（接在 backblaze_limix.py 之後執行）
# 刻意寫成沒有縮排：方便直接貼進 Colab 儲存格

# --- 儲存格 D：載入新型號 ---
import zipfile
SMART_COLS = [f"smart_{i}_raw" for i in [5, 9, 187, 188, 193, 194, 197, 198, 241, 242]]
zips = [zipfile.ZipFile(f"data/{q}.zip") for q in ["Q2_2025", "Q3_2025", "Q4_2025", "Q1_2026", "Q2_2026"]]
files = [(z, n) for z in zips for n in sorted(z.namelist()) if n.endswith(".csv") and "__MACOSX" not in n]
read = lambda z, n, cols: pd.read_csv(z.open(n), usecols=cols, engine="pyarrow")
fails = pd.concat([read(z, n, ["date", "serial_number", "model", "failure"]).query("failure == 1") for z, n in files], ignore_index=True)
# 新型號 = 第一季故障數最多的「另一個」型號（只看第一季，避免偷看未來）
NEW = fails[pd.to_datetime(fails.date) < "2025-07-01"].model.value_counts().drop("ST12000NM0008", errors="ignore").index[0]
print("新型號:", NEW)
mondays = [(z, n) for z, n in files if pd.Timestamp(n.split("/")[-1][:-4]).dayofweek == 0]
new = pd.concat([read(z, n, ["date", "serial_number", "model"] + SMART_COLS).loc[lambda d: d.model == NEW] for z, n in mondays], ignore_index=True)
new["date"] = pd.to_datetime(new.date)
new = new.sort_values(["serial_number", "date"], ignore_index=True)
new[SMART_COLS] = new[SMART_COLS].astype("float32")
fail_day = pd.to_datetime(fails[fails.model == NEW].set_index("serial_number").date).groupby(level=0).min()
left = (new.serial_number.map(fail_day) - new.date).dt.days
new["label"] = left.between(1, 30).astype("int8")
new = new[~(left <= 0)].copy()
# 資料已是每週一筆，跟前一筆相減就是 7 天變化
_ = [new.__setitem__(f"smart_{i}_diff7", new[f"smart_{i}_raw"] - new.groupby("serial_number")[f"smart_{i}_raw"].shift(1)) for i in [5, 187, 197, 198]]
new = new[new.date <= "2026-05-31"]
print(len(new), "筆快照,", new[new.label == 1].serial_number.nunique(), "顆故障硬碟")

# --- 儲存格 E：比較五種做法 ---
npast = lambda q: new[new.date < start(q) - pd.Timedelta(days=30)]
ntests = {q: test(new[(new.date >= start(q)) & (new.date <= end(q))]) for q in Q}
# 新型號的範例：20 顆故障硬碟各一筆 + 980 筆正常
few_new = lambda p, s: pd.concat([pick(p[p.label == 1].sample(frac=1, random_state=s).drop_duplicates("serial_number"), 20, s), pick(p[p.label == 0], 980, s)]).sample(frac=1, random_state=s)
methods = lambda q, s, te, tr: [("A 沿用舊型號XGB", xgb(full_s(past(q), s), te)), ("B 只用新資料XGB", xgb(tr, te)), ("C 舊+新XGB", xgb(pd.concat([full_s(past(q), s), tr]), te)), ("D 只用新資料LimiX", limix(tr, te)), ("E 舊+新LimiX", limix(pd.concat([few_s(past(q), s), tr]), te))]
res = pd.DataFrame([dict(seed=s, **row(q, name, ntests[q], score)) for s in range(1, 6) for q in Q for name, score in methods(q, s, ntests[q], few_new(npast(q), s))])
print(res.groupby("方法")[["誤報1趴抓到", "誤報5趴抓到", "AUC"]].mean().round(3).to_string())
w = res.pivot_table(index=["seed", "季"], columns="方法", values="誤報1趴抓到")
print(w.groupby("季").mean().round(3).T.to_string())
print({c: (int((w["D 只用新資料LimiX"] > w[c]).sum()), int((w["E 舊+新LimiX"] > w[c]).sum())) for c in ["A 沿用舊型號XGB", "B 只用新資料XGB", "C 舊+新XGB"]})
print({q: int(t.label.sum()) for q, t in ntests.items()}, {q: t[t.label == 1].serial_number.nunique() for q, t in ntests.items()})
