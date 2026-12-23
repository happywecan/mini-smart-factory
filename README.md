# Mini Smart Factory

一座**虛擬晶圓廠**，加上圍繞它做的製造資訊系統：MES、派工與瓶頸分析、自然語言查資料的 Agent、報表自動化。
資料是**模擬**的（不是真實產線），重點是流程怎麼設計、怎麼驗證。

![架構圖](docs/architecture.png)

## Mini Fab：從模擬到報表

SimPy 模擬一座 5 站 10 台機台的小廠，路徑 `CLEAN → LITHO → ETCH → LITHO → DEP → INSPECT`（微影站被**重入**兩次），產生 MES 風格的 lot 歷程與機台狀態，寫進 PostgreSQL，再由四個出口使用：

| 出口 | 做什麼 | 說明 |
|---|---|---|
| **迷你 MES（FastAPI + PostgreSQL）** | 投料、進站、出站、hold；`SELECT … FOR UPDATE` 防止兩個 lot 搶同一台機台；重複進站回 409 | [api/](api/)、`docs/decisions.md` D-013 |
| **派工與瓶頸分析** | FIFO / SPT / CR 三種規則 × 三種負載 × 15 個 seed，配對差與 95% 信賴區間；每次模擬都做漏單檢查 | [fab/README.md](fab/README.md)、[報告](fab/reports/dispatching_report.md) |
| **自然語言查資料（NL→SQL Agent）** | 用 Gemini 產生 SQL，經語法樹守門員，再以唯讀資料庫帳號執行；安全邊界在資料庫權限，不在提示詞 | [agent/README.md](agent/README.md) |
| **報表自動化** | Excel VBA 班報（匯入 → 標瓶頸 → 圖表 → PDF）、Power BI 單頁儀表板、Grafana 產線儀表板、C 寫的機台 log 解析器 | [vba/](vba/README.md)、[powerbi/](powerbi/README.md) |

### 結果摘要（都是模擬，絕對值不可當真實產線，看相對關係）

- **瓶頸是 LITHO**：利用率約 85%、平均排隊約 76 分鐘；在 LITHO 加 1 台，基準負載平均 cycle time 從 8.4 降到 4.8 小時，其他站加機台幾乎沒效果。
- **派工規則有取捨**（重載）：SPT 逾期率最低（約 20%，FIFO 約 77%），但長 lot 被一直插隊，P95 cycle time 是 FIFO 的 2.3 倍、最慢的 lot 等了約 447 小時；CR 的 P95 最低。
- **重入改變結論**：單次經過 LITHO 時 CR 幾乎等於 FIFO；改成重入後 CR 明顯較好（機制是推測，沒做隔離實驗）。
- **模擬器有驗證**：每次模擬都檢查「投料數 = 出貨數 + 廠內實際點到的 lot 數」；統計計算另以 Little's Law 核對（差距 0.08–0.22%）。測試 170 個，另有 7 個需要 PostgreSQL。

### 畫面

| Grafana：產線概況（唯讀帳號讀資料庫 view） | Power BI：單頁儀表板 |
|---|---|
| ![Grafana](docs/img/grafana_fab.png) | ![Power BI](docs/img/powerbi_dashboard.png) |

### 限制

- 沒有搬運、setup、rework、批次製程；重入只做 LITHO 一站；故障不打斷處理中的 lot。
- 利用率是 SEMI E10 狀態的利用率與可用率，**不是完整 OEE**（缺性能率、良率）。
- Power BI 資料來源目前是 CSV（連 PostgreSQL 的做法寫在 `powerbi/pg_source.md`，尚未實測）。

### 快速開始

```powershell
copy .env.example .env                 # 要用 Agent 再填 GOOGLE_API_KEY
docker compose up -d --build
python -m venv .venv; .\.venv\Scripts\Activate.ps1
pip install -r requirements.txt -r requirements-dev.txt
python fab/analysis/experiment.py      # 重跑實驗，約 4 分鐘
python fab/load_pg.py fab/reports/base_run   # 載入資料庫（需設 POSTGRES_DB=factory）
pytest                                 # 不需要 Docker
```

API 文件：<http://localhost:8000/docs>　Grafana：<http://localhost:3000>（只限本機）

---

# 另一部分：設備資料管線與硬碟故障預測

下面是專案最初的部分：MQTT → PostgreSQL → API／Grafana 管線，以及用 Backblaze 真實硬碟資料做的預測性維護回測。

**新設備剛上線、幾乎沒有故障紀錄時，怎麼做預測性維護？**

這個專案包含兩部分：一套設備資料管線（MQTT → PostgreSQL → API／儀表板），以及用真實硬碟故障資料做的預測模型回測。

> **主要結果：** 新機型只有 **5 筆**故障紀錄時，表格基礎模型 [LimiX](https://github.com/limix-ldm-ai/LimiX)-2M 在 1% 誤報率下抓到 **55%** 的故障硬碟。XGBoost 只用新機型資料時抓到 34%，要累積到 100 筆才追上；借用舊機型資料並調參後可到 52%。（三款硬碟平均）

## 1. 問題

預測性維護模型通常需要大量故障紀錄，但新設備剛上線時幾乎沒有。可能的做法有：沿用舊設備的模型、用僅有的少量資料訓練，或使用只需少量範例就能判斷的基礎模型。哪一種比較好？

用 [Backblaze Drive Stats](https://www.backblaze.com/cloud-storage/resources/hard-drive-test-data) 驗證：資料中心硬碟每天的健康指標（SMART）與實際故障紀錄。任務是**預測一顆硬碟會不會在未來 30 天內故障**。

## 2. 架構

**資料管線**（本機 Docker）

```
publisher.py ──MQTT──► Mosquitto ──► subscriber.py ──► PostgreSQL ◄── FastAPI（查詢）
 模擬馬達                                                  ▲
                                                           └────────── Grafana（監控）
```

**模型回測**（Google Colab，T4 GPU）

```
Backblaze 季度資料 ──► 每週快照 + 特徵 ──► 按時間回測 ──► 簡單規則／XGBoost／LimiX
```

> 模型是在 Colab 上批次算分數，再重播進管線顯示（見「硬碟風險儀表板」），不是即時推論。馬達那條資料流仍是模擬資料。

## 3. 關鍵決策

| 決策 | 理由 | 代價 |
|---|---|---|
| 用硬碟資料驗證 | 真實營運資料，故障數量夠多、回測才分得出高下，而且每季更新 | 不是產線機台 |
| 按時間切分訓練與測試 | 訓練資料一律早於測試季 30 天以上，避免用到未來資訊 | 早期可用的訓練資料較少 |
| 看「固定誤報率下抓到幾成」 | 故障樣本極少，準確率沒有意義（全猜正常也超過 99%） | 需要另外選定可接受的誤報率 |
| 先做簡單規則與 XGBoost 基準 | 基礎模型要贏過它們才值得用 | — |
| MQTT 傳輸 | 設備與接收端解耦，支援 QoS | 多一個 broker 要維護 |
| 監控用 Grafana，不自己寫前端 | 把時間花在資料管線與模型 | 客製化受限 |

## 4. 量測數據

回測 2025 Q4、2026 Q1、2026 Q2 三季，每次只用過去的資料；換 5 組訓練範例，共 15 次取平均。「抓到」指故障硬碟在故障前 30 天內至少被示警一次。

### 實驗一：資料充足時

型號 Seagate ST12000NM0008。

| 方法 | 誤報 1% 時抓到 | 誤報 5% 時抓到 | AUC |
|---|---|---|---|
| XGBoost（全部歷史資料） | 73.0% | 81.2% | 0.879 |
| XGBoost（2000 筆） | 72.6% | 82.0% | 0.878 |
| **LimiX-2M（2000 筆）** | **75.2%** | **83.3%** | **0.887** |

LimiX 小幅領先（約 2 個百分點），15 次中對「全部資料的 XGBoost」13 勝 1 平 1 負。

作為對照，簡單規則（任一錯誤指標大於 0 就示警）能抓到約 85%，但誤報率高達約 16%。

### 實驗二：新機型只有 20 筆故障紀錄

換成不同廠牌的 TOSHIBA MG08ACA16TA。新機型的範例只有 20 筆故障 + 980 筆正常。

| 做法 | 誤報 1% 時抓到 | 誤報 5% 時抓到 | AUC |
|---|---|---|---|
| 沿用舊機型的 XGBoost | 35.4% | 39.9% | 0.677 |
| 只用新資料的 XGBoost | 29.3% | 42.5% | 0.722 |
| 舊＋新資料的 XGBoost | 44.0% | 54.9% | 0.739 |
| **只用新資料的 LimiX-2M** | **50.3%** | 60.6% | **0.779** |
| 舊＋新資料的 LimiX-2M | 49.7% | 61.2% | 0.774 |

- 舊模型不能直接搬到新機型。
- 加入舊機型資料對 XGBoost 幫助很大，對 LimiX 幾乎沒有差別。
- 這個實驗的 XGBoost 沒有調參，實驗三調參後差距明顯縮小。

### 實驗三：故障紀錄要幾筆才夠？

三款新機型平均，誤報率 1%。XGBoost 試四組設定並取測試成績最好的（刻意偏袒它）。

| 故障筆數 | LimiX | XGBoost 只用新資料 | XGBoost 舊＋新資料 |
|---|---|---|---|
| 5 | **55.4%** | 33.8% | 51.7% |
| 10 | **56.6%** | 36.6% | 54.1% |
| 20 | **57.7%** | 48.3% | 57.3% |
| 50 | **59.8%** | 54.0% | 58.3% |
| 100 | **60.4%** | 55.4% | 58.6% |

- 沒有舊機型資料可借時，LimiX 優勢很大。
- 有舊資料可借、又願意調參時，兩者相差只有 0.4–3.7 個百分點，其中一款（HGST）在 50 筆以下是 XGBoost 較好。

### 實驗四：範例每月更新，會越來越準嗎？

逐月重播 2025-09 到 2026-05，比較「固定用最初的 20 筆」和「每月加入新故障（最多 200 筆）」。

| 方法 | 固定 20 筆 | 每月更新 |
|---|---|---|
| LimiX | 55.1% | 55.8% |
| XGBoost（只用新資料） | 47.4% | 52.5% |

LimiX 幾乎沒有進步：20 筆就接近它的上限，之後多給資料幫助有限。

## 5. 目前限制

- 只驗證了硬碟（新機型三款），結論不能直接套到其他設備。
- XGBoost 只在實驗三試過四組參數，更完整的調參可能讓差距再縮小。
- 重複實驗共用同一批測試故障，只能排除「訓練範例抽得好」的運氣。
- 測試時正常樣本是抽樣的（每期 3,000–10,000 筆），不是全部。
- 即使是最好的做法，新機型仍有約一半的故障沒抓到。
- LimiX 模型權重有自己的授權條款，商業使用前需確認。
- 資料管線尚未部署到獨立主機；MQTT 允許匿名連線、Grafana 免登入，只適合本機開發。

---

## 重現實驗

在 Google Colab（GPU 執行階段）依序執行，需下載約 6.7 GB 資料：

1. 上傳並執行 `experiments/backblaze_backtest.ipynb`（下載資料、簡單規則與 XGBoost 基準）
2. 把 `experiments/backblaze_limix.py` 的儲存格 A、B、C 依序貼上執行（實驗一）
3. 把 `experiments/backblaze_new_model.py` 的儲存格 D、E 依序貼上執行（實驗二）

實驗三、四：上傳 `experiments/backblaze_extensions.ipynb`，選 GPU 執行階段後「全部執行」（約 25 分鐘），不需要先跑上面三步。`backblaze_extensions_flat.py` 是同一套邏輯的單一儲存格版本。

## 執行資料管線（Windows PowerShell）

需要 Docker Desktop（已啟動）和 Python 3.10 以上。所有指令都在專案根目錄執行：

```powershell
# 1. 建立設定檔
copy .env.example .env

# 2. 啟動 MQTT、PostgreSQL、API、Grafana
docker compose up -d --build
docker compose ps

# 3. 建立 Python 虛擬環境並安裝套件
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

> 如果 `Activate.ps1` 被擋，先執行一次：
> `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`

接著開兩個 PowerShell 視窗（都要先啟用 `.venv`）：

```powershell
# 視窗 A：設備模擬器
python publisher/publisher.py

# 視窗 B：寫入資料庫
python subscriber/subscriber.py
```

想看 MQTT 原始訊息：`docker compose exec mqtt mosquitto_sub -t "factory/#" -v`

### 監控儀表板

打開 <http://localhost:3000>，不用登入。每 5 秒更新，顯示上線設備數、電流／轉速／溫度曲線與最近的異常。

- 只開放本機連線。要從別台電腦看，得先關掉匿名登入、設定密碼，再改 `docker-compose.yml` 的 port 綁定。
- 儀表板定義在 `grafana/dashboards/factory.json`。

### 硬碟風險儀表板

把模型算好的每週風險分數按週重播：`CSV → MQTT → PostgreSQL → Grafana`。分數檔 `drive_scores.csv` 由 `experiments/backblaze_extensions.ipynb` 產生，下載後放到 `drives/`。

```powershell
# 視窗 A：寫入資料庫
python drives/subscriber.py

# 視窗 B：每 5 秒送一週的分數
python drives/replay.py
```

打開 <http://localhost:3000/d/drive-risk>，可以看到最可能故障的 10 顆硬碟，以及它們後來有沒有真的壞。展示用機群是 2000 顆（該期間會故障的全部納入，其餘隨機抽樣），所以命中率會高於整個資料中心的實際情況。

要重播一次，先清空資料表：`docker compose exec db psql -U factory -d factory -c "TRUNCATE drive_risk"`

### 稼動率（OEE）看板

模擬三台機器一個班的生產紀錄，把產能損失拆成停機、速度、不良。說明見 [docs/poc-oee.md](docs/poc-oee.md)。

```powershell
# 視窗 A
python oee/subscriber.py

# 視窗 B
python oee/simulator.py
```

打開 <http://localhost:3000/d/oee>。

### 查詢 API

打開 <http://localhost:8000/docs> 可以直接操作所有 API。

| Endpoint | 說明 |
|---|---|
| `GET /health` | DB 是否連得上（連不上回 503） |
| `GET /devices` | 所有設備與最後上線時間 |
| `GET /devices/{device_id}/latest` | 最新一筆資料 |
| `GET /devices/{device_id}/telemetry?start=&end=&limit=` | 時間區間查詢，新的在前；`limit` 預設 100、上限 1000 |

改了 `api/` 的程式後，重新建置：`docker compose up -d --build api`

### 查資料庫

```powershell
docker compose exec db psql -U factory -d factory
```

```sql
SELECT count(*) FROM telemetry;
SELECT * FROM telemetry ORDER BY id DESC LIMIT 5;

-- 每台設備遺失幾筆
SELECT device_id, sum(lost) AS lost
FROM (
  SELECT device_id, max(seq) - min(seq) + 1 - count(*) AS lost
  FROM telemetry GROUP BY device_id, seq / 1000000   -- publisher 每次啟動分開算
) AS runs
GROUP BY device_id;
```

### 測試

不需要啟動 Docker：

```powershell
pip install -r requirements-dev.txt
pytest
```

### 停止 / 重來

```powershell
docker compose down        # 停止，保留資料
docker compose down -v     # 停止並清空資料庫（schema 會在下次啟動時重建）
```

### 常見問題

| 狀況 | 解法 |
|---|---|
| `port 5432 is already allocated` | 本機已裝 PostgreSQL。把 `.env` 的 `POSTGRES_PORT` 改成 `5433` |
| `port 1883 is already allocated` | 把 `.env` 的 `MQTT_PORT` 改成 `1884` |
| `port 8000 is already allocated` | 把 `.env` 的 `API_PORT` 改成 `8001` |
| `port 3000 is already allocated` | 把 `.env` 的 `GRAFANA_PORT` 改成 `3002` |
| subscriber 連不上 DB | 確認 `docker compose ps` 的 db 是 healthy |
| 改了 `db/init/*.sql` 沒生效 | init SQL 只在資料庫第一次建立時執行，要 `docker compose down -v` |

## 專案結構

**Mini Fab（模擬廠、MES、分析、報表）**

```
fab/              SimPy 模擬器、派工實驗（analysis/）、報告（reports/）、載入資料庫與匯出
api/              FastAPI：設備查詢 API 與迷你 MES（含 PostgreSQL 整合測試）
agent/            自然語言→SQL Agent：sqlglot 守門員、評估集、稽核紀錄
powerbi/          Power BI 單頁儀表板（.pbix）、DAX 量值、連資料庫說明
vba/              Excel VBA 班報（ShiftReport.bas，cp950 編碼，勿用一般編輯器另存）
tools/            C 寫的機台 log 解析器（logparse.c）
```

**設備資料管線與硬碟預測**

```
publisher/        設備模擬器
subscriber/       MQTT → PostgreSQL
drives/           硬碟風險分數的重播與寫入
oee/              稼動率（OEE）模擬與寫入
mosquitto/        MQTT broker 設定
experiments/      硬碟故障預測的回測程式與結果（results.md）
```

**共用**

```
db/init/          資料表、view、唯讀帳號（001–007，依序執行）
grafana/          儀表板與資料來源設定（factory / drives / oee / fab）
docs/             技術決策紀錄（decisions.md）、開發日誌（log.md）、架構圖、截圖
PLAN.md           開發計畫
```

資料來源：Backblaze Drive Stats。
