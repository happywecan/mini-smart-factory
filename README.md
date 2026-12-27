<div align="center">

# Mini Smart Factory

**一座虛擬晶圓廠與製造資訊系統原型：涵蓋 MES 併發交易、派工與瓶頸分析、安全 NL→SQL Agent、報表自動化，以及設備 IoT 管線與冷啟動故障預測回測。**

![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-MES%20%26%20API-009688?logo=fastapi&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-Row%20Lock%20%26%20RBAC-4169E1?logo=postgresql&logoColor=white)
![SimPy](https://img.shields.io/badge/SimPy-Discrete%20Event%20Sim-FF6F00)
![Docker](https://img.shields.io/badge/Docker-Compose-2496ED?logo=docker&logoColor=white)
![MQTT](https://img.shields.io/badge/MQTT-Mosquitto-660066?logo=eclipsemosquitto&logoColor=white)
![Grafana](https://img.shields.io/badge/Grafana-Dashboards-F46800?logo=grafana&logoColor=white)
![Power BI](https://img.shields.io/badge/Power%20BI-DAX%20%26%20BI-F2C811?logo=powerbi&logoColor=black)

[系統架構](#系統架構) · [Part 1：Mini Fab](#part-1mini-fab虛擬晶圓廠與製造資訊系統) · [Part 2：設備管線與故障預測](#part-2設備資料管線與硬碟故障預測) · [快速開始](#快速開始) · [專案結構](#專案結構)

</div>

> [!NOTE]
> **專案定位聲明**：Mini Fab 產線資料與馬達訊號為**模擬資料**（非真實產線經驗），硬碟預測回測則採用公開的真實營運資料集（Backblaze Drive Stats）。本專案的核心在於展示**系統架構設計、併發與安全邊界實作、對照實驗與驗證方法**，所有已知限制均如實記錄。

## 即時展示

![模擬晶圓廠即時看板：貨塞在微影站，AI 的回答與看板一致](docs/media/mini_fab_demo.gif)

模擬工廠持續運轉，每個圓點是一批貨；用中文提問，AI 經人核准後以唯讀方式查詢，答案和看板一致。
▶ [完整影片（42 秒）](docs/media/mini_fab_demo.mp4)　·　[自己跑起來](fab/README.md#即時展示模式)

*模擬資料，非真實產線。影片以實際錄下的資料與聊天畫面合成：縮短了等待 AI 的時間、調整了打字節奏，滑鼠游標為後製。聊天介面來自另一個專案 [general-ai-agent](https://github.com/happywecan/general-ai-agent)。*

---

## 系統架構

整個系統圍繞同一個 **PostgreSQL + Docker** 基礎設施，串接兩條製造資訊主線：

![系統架構圖](docs/architecture.png)

| 主線 | 核心問題 | 主要技術與產出 |
|---|---|---|
| **Part 1：Mini Fab** | 如何設計可驗證的晶圓廠 MES、派工分析與安全 AI 查詢？ | SimPy 模擬、FastAPI + PostgreSQL 交易鎖、sqlglot + 唯讀角色 Agent、Grafana / Power BI / Excel VBA / C Log 解析器 |
| **Part 2：設備管線與故障預測** | 新設備剛上線、幾乎沒有故障紀錄時，如何建構資料管線與預測性維護？ | MQTT (Mosquitto) → PostgreSQL → FastAPI / Grafana、Backblaze 真實硬碟冷啟動回測（LimiX-2M vs XGBoost） |

---

## Part 1：Mini Fab（虛擬晶圓廠與製造資訊系統）

使用 **SimPy** 模擬一座 **5 站 10 台機台**的小型晶圓廠，製程路徑為 `CLEAN → LITHO → ETCH → LITHO → DEP → INSPECT`（微影站 `LITHO` 被**重入**兩次），產生 MES 風格的 lot 歷程與機台狀態寫入 PostgreSQL，並延伸出四個應用出口：

### 核心模組一覽

| 模組 | 做了什麼 | 關鍵設計與驗證 | 文件 |
|---|---|---|---|
| **迷你 MES** | 投料、進站（track-in）、出站（track-out）、HOLD、查詢 WIP | `SELECT … FOR UPDATE` 鎖定 lot 與機台列防止併發搶機台；重複進站回 `409`；以真實 PostgreSQL 競態測試驗證 | [api/](api/)、[D-013](docs/decisions.md) |
| **派工與瓶頸分析** | FIFO / SPT / CR 三種規則 × 三種負載 × 15 個 seed | 配對差與 95% 信賴區間；每次模擬執行漏單守恆檢查；Little's Law 核對誤差 0.08–0.22% | [fab/README.md](fab/README.md)、[完整報告](fab/reports/dispatching_report.md) |
| **NL→SQL Agent** | 自然語言查詢 MES 資料庫 | Gemini 產 SQL → `sqlglot` AST 語法樹守門員 → PostgreSQL 唯讀帳號 `agent_ro` 執行；**安全邊界在資料庫權限而非提示詞** | [agent/README.md](agent/README.md) |
| **MCP 伺服器** | 讓支援 MCP 的 AI 平台查詢工廠資料 | 三個唯讀工具，沿用同一套 SQL 守門員、唯讀帳號與稽核；僅開放本機 | [agent/README.md](agent/README.md) |
| **即時展示模式** | 同一座模擬工廠持續運轉，看板每秒更新 | 沿用相同模擬規則，寫入獨立資料庫 `factory_live`，不影響報告的固定資料；仍是模擬資料 | [fab/README.md](fab/README.md) |
| **報表與工具** | 班報自動化、產線儀表板、機台 log 解析 | Excel VBA 一鍵產出班報與 PDF、Power BI 單頁儀表板、Grafana 監控看板、C 語言 log 解析器 | [vba/](vba/README.md)、[powerbi/](powerbi/README.md) |

### 關鍵實驗結果（模擬資料，看相對關係而非絕對值）

| 面向 | 觀察到的關鍵結果 |
|---|---|
| **瓶頸定位** | 瓶頸在 **LITHO**（利用率約 **85%**、平均排隊約 **76 分鐘**）；在 LITHO 加 1 台機台，基準負載平均 cycle time 從 **8.4 → 4.8 小時**，其他站加機台幾乎無效。 |
| **派工取捨（重載）** | **SPT** 逾期率最低（約 **20%**，FIFO 約 **77%**），但長 lot 持續被插隊，P95 cycle time 是 FIFO 的 **2.3 倍**、最慢 lot 等了約 **447 小時**；**CR** 的 P95 最低。 |
| **重入效應** | 單次經過 LITHO 時 CR 幾乎等同 FIFO；改成重入式後 CR 表現明顯優於 FIFO（機制為推測，尚未做隔離實驗）。 |
| **正確性驗證** | 每次模擬檢查 `投料數 = 出貨數 + 廠內實際盤點 WIP`；Little's Law 核對差距 **0.08–0.22%**；共 **190 個單元測試**（另含 7 個 PostgreSQL 整合測試）。 |

### 視覺化與實驗圖表

| Grafana：產線概況（唯讀帳號讀資料庫 view） | Power BI：單頁儀表板 |
|---|---|
| ![Grafana](docs/img/grafana_fab.png) | ![Power BI](docs/img/powerbi_dashboard.png) |

| 瓶頸分析（各站排隊與利用率） | 派工規則比較（FIFO / SPT / CR 取捨） |
|---|---|
| ![瓶頸分析](fab/reports/fig_bottleneck.png) | ![派工規則比較](fab/reports/fig_rules.png) |

> [!IMPORTANT]
> **Mini Fab 已知限制**
> - 未模擬搬運時間、setup、rework、批次製程；重入僅涵蓋 `LITHO` 一站；機台故障不打斷處理中的 lot。
> - 機台指標為 SEMI E10 狀態之利用率與可用率，**非完整 OEE**（缺性能率與良率）。
> - Power BI 目前以 CSV 為資料來源（連 PostgreSQL 的步驟整理於 [powerbi/pg_source.md](powerbi/pg_source.md)，尚未實測）。

---

## Part 2：設備資料管線與硬碟故障預測

> **研究問題**：新設備剛上線、幾乎沒有故障紀錄時，應該沿用舊設備模型、只用少量新資料訓練，還是使用表格基礎模型？

本部分包含兩條實作：**本機 Docker 設備資料管線**，以及以 [Backblaze Drive Stats](https://www.backblaze.com/cloud-storage/resources/hard-drive-test-data) 真實營運資料進行的**未來 30 天故障預測回測**（Google Colab T4 GPU）。

> **核心發現**：新機型只有 **5 筆**故障紀錄時，表格基礎模型 [LimiX](https://github.com/limix-ldm-ai/LimiX)-2M 在 1% 誤報率下可抓到 **55.4%** 的故障硬碟；只用新機型資料的 XGBoost 僅抓到 **33.8%**，需累積至 100 筆才追上；若借用舊機型資料並調參，XGBoost 可達 **51.7%**（三款新機型平均）。

### 管線與回測流程

```text
[設備資料管線（本機 Docker）]
publisher.py ──MQTT──► Mosquitto ──► subscriber.py ──► PostgreSQL ◄── FastAPI（查詢）
 (模擬馬達)                                                ▲
                                                           └────────── Grafana（監控）

[模型回測（Google Colab，T4 GPU）]
Backblaze 季度資料 ──► 每週快照 + 特徵 ──► 按時間切分回測 ──► 簡單規則 / XGBoost / LimiX
```

> 模型於 Colab 批次計算風險分數後，再重播進 MQTT → PostgreSQL → Grafana 管線顯示（「硬碟風險儀表板」），非線上即時推論；馬達資料流為模擬資料。

### 關鍵工程決策

| 決策 | 理由 | 代價 |
|---|---|---|
| 用 Backblaze 硬碟資料驗證 | 真實營運資料、故障數足夠分出高下且每季更新 | 非產線機台 |
| 嚴格按時間切分訓練／測試 | 訓練資料一律早於測試季 30 天以上，杜絕未來資訊洩漏 | 早期可用訓練資料較少 |
| 評估「固定誤報率下的召回率」 | 故障樣本極少，準確率失真（全猜正常也 > 99%） | 需另行選定可接受誤報率 |
| 先建立簡單規則與 XGBoost 基準 | 基礎模型必須贏過基準才具備導入價值 | — |
| 採用 MQTT 傳輸 | 設備端與接收端解耦、支援 QoS | 多維護一個 broker |
| 監控採用 Grafana | 專注於資料管線與模型驗證，不重造前端輪子 | 介面客製化受限 |

### 量測數據（2025 Q4、2026 Q1、2026 Q2 三季 × 5 組訓練抽樣，共 15 次平均）

> 「抓到」定義：故障硬碟在實際故障前 30 天內至少被示警一次。完整實驗紀錄見 [experiments/results.md](experiments/results.md)。

**實驗三：新機型故障紀錄要幾筆才夠？（三款新機型平均，誤報率 1%）**
*註：XGBoost 測試四組參數並取測試最佳成績（刻意偏袒基準模型）。*

| 新機型故障筆數 | LimiX-2M | XGBoost（僅新資料） | XGBoost（舊＋新資料） |
|---:|---:|---:|---:|
| **5** | **55.4%** | 33.8% | 51.7% |
| **10** | **56.6%** | 36.6% | 54.1% |
| **20** | **57.7%** | 48.3% | 57.3% |
| **50** | **59.8%** | 54.0% | 58.3% |
| **100** | **60.4%** | 55.4% | 58.6% |

- 沒有舊機型資料可借時，LimiX 優勢顯著。
- 有舊機型資料且願意調參時，兩者差距縮小至 0.4–3.7 個百分點（其中 HGST 在 50 筆以下由 XGBoost 領先）。

<details>
<summary><strong>展開查看完整實驗數據（實驗一、二、四與已知限制）</strong></summary>

#### 實驗一：資料充足時（Seagate ST12000NM0008）

| 方法 | 誤報 1% 時抓到 | 誤報 5% 時抓到 | AUC |
|---|---:|---:|---:|
| XGBoost（全部歷史資料） | 73.0% | 81.2% | 0.879 |
| XGBoost（2000 筆） | 72.6% | 82.0% | 0.878 |
| **LimiX-2M（2000 筆）** | **75.2%** | **83.3%** | **0.887** |

- LimiX 小幅領先約 2 個百分點（15 次比較對全量 XGBoost 為 13 勝 1 平 1 負）。
- 簡單規則（任一錯誤指標 > 0 即示警）雖可抓到約 85%，但誤報率高達約 16%。

#### 實驗二：新機型只有 20 筆故障紀錄（TOSHIBA MG08ACA16TA，20 故障 + 980 正常）

| 做法 | 誤報 1% 時抓到 | 誤報 5% 時抓到 | AUC |
|---|---:|---:|---:|
| 沿用舊機型的 XGBoost | 35.4% | 39.9% | 0.677 |
| 只用新資料的 XGBoost | 29.3% | 42.5% | 0.722 |
| 舊＋新資料的 XGBoost | 44.0% | 54.9% | 0.739 |
| **只用新資料的 LimiX-2M** | **50.3%** | 60.6% | **0.779** |
| 舊＋新資料的 LimiX-2M | 49.7% | **61.2%** | 0.774 |

- 舊模型不能直接搬到新機型；加入舊機型資料對 XGBoost 幫助很大，對 LimiX 幾乎無差別。本實驗 XGBoost 未調參，實驗三調參後差距明顯縮小。

#### 實驗四：範例每月更新，會越來越準嗎？（逐月重播 2025-09 至 2026-05）

| 方法 | 固定最初 20 筆 | 每月加入新故障（最多 200 筆） |
|---|---:|---:|
| LimiX | 55.1% | 55.8% |
| XGBoost（只用新資料） | 47.4% | 52.5% |

- LimiX 在 20 筆左右已接近上限，後續增加資料效益有限。

#### 預測性維護部分已知限制
- 僅驗證硬碟資料（新機型三款），結論不可直接推論至其他設備。
- XGBoost 僅於實驗三嘗試四組參數，更完整的調參可能進一步縮小差距。
- 重複實驗共用同一批測試故障，僅能排除訓練抽樣運氣。
- 測試期正常樣本採抽樣（每期 3,000–10,000 筆），非全量。
- 即使在最佳設定下，新機型仍有約一半故障未被抓到。
- LimiX 權重具獨立授權條款，商用前需確認授權。
- 資料管線尚未部署至獨立主機；MQTT 允許匿名連線、Grafana 免登入，僅限本機開發使用。

</details>

---

## 快速開始

需要 **Docker Desktop（已啟動）** 與 **Python 3.10+**。以下指令於專案根目錄（Windows PowerShell）執行：

```powershell
copy .env.example .env                        # 要使用 NL→SQL Agent 再填入 GOOGLE_API_KEY
docker compose up -d --build                  # 啟動 MQTT、PostgreSQL、API、MCP、Grafana
python -m venv .venv; .\.venv\Scripts\Activate.ps1
pip install -r requirements.txt -r requirements-dev.txt

python fab/analysis/experiment.py             # 重跑派工實驗（約 4 分鐘）
python fab/load_pg.py fab/reports/base_run    # 載入模擬資料至資料庫（需設 POSTGRES_DB=factory）
docker compose --profile live up -d --build   # 選用：即時展示模式，看板在 http://localhost:8102
pytest                                        # 執行單元測試（不需 Docker）
```

- **Swagger API 文件**：<http://localhost:8000/docs>
- **Grafana 監控看板**：<http://localhost:3000>（僅限本機，免登入）

<details>
<summary><strong>展開完整操作手冊（設備管線、硬碟重播、OEE 看板、Colab 回測、API、SQL 與排錯）</strong></summary>

### 1. 啟動模擬設備資料管線

> 若 `Activate.ps1` 被系統阻擋，先執行一次：`Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`

開啟兩個 PowerShell 視窗（皆需先啟用 `.venv`）：

```powershell
# 視窗 A：設備模擬器
python publisher/publisher.py

# 視窗 B：寫入資料庫
python subscriber/subscriber.py
```

檢視 MQTT 原始訊息：`docker compose exec mqtt mosquitto_sub -t "factory/#" -v`
監控看板：<http://localhost:3000>（定義於 `grafana/dashboards/factory.json`，每 5 秒更新，僅開放本機連線）。

### 2. 硬碟風險儀表板（CSV → MQTT → PostgreSQL → Grafana）

由 `experiments/backblaze_extensions.ipynb` 產生 `drive_scores.csv` 並放至 `drives/` 後：

```powershell
# 視窗 A：寫入資料庫
python drives/subscriber.py

# 視窗 B：每 5 秒重播一週的分數
python drives/replay.py
```

打開 <http://localhost:3000/d/drive-risk>（展示機群為 2000 顆，含該期間所有故障碟加隨機抽樣正常碟，命中率高於全資料中心）。
重播前清空資料表：`docker compose exec db psql -U factory -d factory -c "TRUNCATE drive_risk"`

### 3. 稼動率（OEE）看板

模擬三台機器一個班的生產紀錄，拆解停機、速度、不良損失（詳見 [docs/poc-oee.md](docs/poc-oee.md)）：

```powershell
# 視窗 A
python oee/subscriber.py

# 視窗 B
python oee/simulator.py
```

打開 <http://localhost:3000/d/oee>。

### 4. 重現 Backblaze 模型回測（Google Colab GPU，需下載約 6.7 GB 資料）

1. 上傳並執行 `experiments/backblaze_backtest.ipynb`（下載資料、簡單規則與 XGBoost 基準）
2. 依序貼上執行 `experiments/backblaze_limix.py` 的儲存格 A、B、C（實驗一）
3. 依序貼上執行 `experiments/backblaze_new_model.py` 的儲存格 D、E（實驗二）
4. 實驗三、四：上傳 `experiments/backblaze_extensions.ipynb` 選 GPU 全部執行（約 25 分鐘，無需先跑前 3 步；`backblaze_extensions_flat.py` 為單儲存格版本）。

### 5. 設備查詢 API（完整文件見 `/docs`）

| Endpoint | 說明 |
|---|---|
| `GET /health` | DB 是否連得上（失敗回 503） |
| `GET /devices` | 所有設備與最後上線時間 |
| `GET /devices/{device_id}/latest` | 最新一筆資料 |
| `GET /devices/{device_id}/telemetry?start=&end=&limit=` | 時間區間查詢，新到舊；`limit` 預設 100、上限 1000 |

修改 `api/` 程式碼後重建容器：`docker compose up -d --build api`

### 6. 查詢資料庫與漏包檢查

```powershell
docker compose exec db psql -U factory -d factory
```

```sql
SELECT count(*) FROM telemetry;
SELECT * FROM telemetry ORDER BY id DESC LIMIT 5;

-- 計算每台設備遺失筆數（publisher 每次啟動以 seq / 1000000 分開計算）
SELECT device_id, sum(lost) AS lost
FROM (
  SELECT device_id, max(seq) - min(seq) + 1 - count(*) AS lost
  FROM telemetry GROUP BY device_id, seq / 1000000
) AS runs
GROUP BY device_id;
```

### 7. 停止與重置

```powershell
docker compose down        # 停止服務，保留資料
docker compose down -v     # 停止並清空資料庫（下次啟動會重新執行 db/init/*.sql）
```

### 8. 常見問題排錯

| 狀況 | 解法 |
|---|---|
| `port 5432 is already allocated` | 本機已有 PostgreSQL，將 `.env` 的 `POSTGRES_PORT` 改為 `5433` |
| `port 1883 is already allocated` | 將 `.env` 的 `MQTT_PORT` 改為 `1884` |
| `port 8000 is already allocated` | 將 `.env` 的 `API_PORT` 改為 `8001` |
| `port 3000 is already allocated` | 將 `.env` 的 `GRAFANA_PORT` 改為 `3002` |
| `subscriber` 連不上 DB | 確認 `docker compose ps` 中 `db` 狀態為 `healthy` |
| 修改 `db/init/*.sql` 未生效 | init SQL 僅在首次建庫時執行，需先 `docker compose down -v` |

</details>

---

## 專案結構

```text
Mini Smart factory/
├── fab/              # SimPy 晶圓廠模擬器、派工實驗 (analysis/)、報告與圖表 (reports/)、載入與匯出
├── api/              # FastAPI：迷你 MES（交易鎖與 PG 整合測試）＋ 設備查詢 API
├── agent/            # 自然語言→SQL Agent：sqlglot 守門員、黃金題集、惡意測試與稽核；唯讀 MCP 伺服器
├── powerbi/          # Power BI 單頁儀表板 (.pbix)、DAX 量值、PostgreSQL 連線說明
├── vba/              # Excel VBA 班報 (ShiftReport.bas，cp950 編碼，勿用一般編輯器另存)
├── tools/            # C 語言機台 log 解析器 (logparse.c)
├── publisher/        # 模擬設備 MQTT Publisher
├── subscriber/       # MQTT → PostgreSQL Subscriber
├── drives/           # 硬碟風險分數重播與寫入
├── oee/              # OEE 稼動率模擬與寫入
├── experiments/      # Backblaze 硬碟預測回測程式與結果 (results.md)
├── db/init/          # PostgreSQL Schema、View 與唯讀角色初始化腳本 (001–007)
├── grafana/          # Grafana 儀表板與資料來源設定 (factory / drives / oee / fab)
├── mosquitto/        # MQTT Broker 設定
├── docs/             # 技術決策紀錄 (decisions.md)、開發日誌 (log.md)、架構圖與截圖
└── PLAN.md           # 專案階段開發藍圖
```

---

<div align="center">
<sub>資料來源：模擬資料（Mini Fab / 設備感測）與 <a href="https://www.backblaze.com/cloud-storage/resources/hard-drive-test-data">Backblaze Drive Stats</a></sub>
</div>
