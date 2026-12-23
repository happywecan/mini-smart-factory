# 整理所有型號的每週快照，存到 Google 雲端硬碟（接在回測 notebook 後面執行）
# 刻意寫成沒有縮排：方便直接貼進 Colab 儲存格
import os, zipfile
import pandas as pd
from google.colab import drive
drive.mount("/content/drive")

OUT = "/content/drive/MyDrive/mini-smart-factory/backblaze_weekly"
os.makedirs(OUT, exist_ok=True)
QUARTERS = ["Q2_2025", "Q3_2025", "Q4_2025", "Q1_2026", "Q2_2026"]
SMART_COLS = [f"smart_{i}_raw" for i in [5, 9, 187, 188, 193, 194, 197, 198, 241, 242]]
COLS = ["date", "serial_number", "model", "failure"] + SMART_COLS

zips = [zipfile.ZipFile(f"data/{q}.zip") for q in QUARTERS]
files = [(z, n) for z in zips for n in sorted(z.namelist()) if n.endswith(".csv") and "__MACOSX" not in n]
day = lambda n: n.split("/")[-1][:-4]
read = lambda z, n, cols: pd.read_csv(z.open(n), usecols=lambda c: c in cols)
tidy = lambda d: d.reindex(columns=COLS).astype({c: "float32" for c in SMART_COLS})
mondays = [(z, n) for z, n in files if pd.Timestamp(day(n)).dayofweek == 0]

# 1. 每週一的全型號快照，一天一個檔（不用一次全部塞進記憶體）
_ = [tidy(read(z, n, COLS)).to_parquet(f"{OUT}/{day(n)}.parquet", index=False) for z, n in mondays]
print("快照:", len(mondays), "個檔案")

# 2. 故障紀錄要看每一天，之後用它算「30 天內會不會壞」
fails = pd.concat([read(z, n, ["date", "serial_number", "model", "failure"]).query("failure == 1") for z, n in files], ignore_index=True)
fails.to_parquet(f"{OUT}/failures.parquet", index=False)
print("故障:", len(fails), "顆,", fails.model.nunique(), "個型號")
print("總大小:", round(sum(os.path.getsize(f"{OUT}/{f}") for f in os.listdir(OUT)) / 1e6), "MB")
