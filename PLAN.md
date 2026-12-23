# Mini Smart Factory — 開發計畫

> 這份計畫照「進度」往前走，不照「日期」。每個階段都有驗收條件，**沒通過就不進下一步**。
> 本文件為最初 v0–v3 設備資料管線的開發藍圖；專案後續已延伸實作出 Mini Fab MES 系統與 Backblaze 硬碟冷啟動回測，完整成果見 [README.md](README.md) 與 [docs/decisions.md](docs/decisions.md)。

---

## 0. 專案定位

**一句話：** 建立「資料採集 → 傳輸 → 儲存 → 異常偵測 → 自然語言查詢」的製造資料系統，並以可重現實驗驗證各層設計與極限。

**設計重點：**

| 面向 | 設計目標 |
|---|---|
| 資料管線 | 釐清設備資料流動、落實去重與延遲觀測 |
| 系統與 AI 安全 | 把 LLM 安全地接上製造資料庫（語法樹守門員＋唯讀權限） |
| 實驗與驗證 | 設計對照實驗、量測延遲／遺失率／統計顯著性，用數據驗證結論 |

**原則：**
1. 一次只加一種主要能力。
2. 先跑通，再優化。先單機，再分散。先假資料，再真資料。
3. 每個技術選擇都寫下「為什麼」（放在 `docs/decisions.md`）。
4. 不使用任何公司程式碼、資料、內部架構細節。

---

## 1. 最終架構（v3 完成時）

```
[Raspberry Pi]                     [Dell / Proxmox / Ubuntu VM]                 [Windows / Mac]
 publisher.py  ──MQTT──►  Mosquitto ──► subscriber ──► PostgreSQL ◄── FastAPI ◄── 瀏覽器 / Agent
 (重播資料集)                                 │                         ▲
                                              └──► anomaly worker ──────┘
                                                   Grafana（監控）
```

## 2. 資料夾結構（目標）

```
Mini Smart factory/
├─ PLAN.md                ← 本文件
├─ README.md              ← 給別人看的專案介紹
├─ docker-compose.yml
├─ .env.example
├─ mosquitto/             ← MQTT broker 設定
├─ db/init/               ← 資料庫初始化 SQL（容器第一次啟動時自動執行）
├─ publisher/             ← 設備模擬器（之後搬到 Pi）
├─ subscriber/            ← 收 MQTT 寫進 DB
├─ api/                   ← v0 第 3 步建立：FastAPI
├─ anomaly/               ← v1 建立：異常偵測
├─ agent/                 ← v2 建立：自然語言查詢
├─ experiments/           ← v3 建立：網路實驗腳本與結果
└─ docs/
   ├─ decisions.md        ← 技術決策紀錄
   └─ log.md              ← 每次做完寫 3 行：做了什麼、卡在哪、下一步
```

---

## v0：資料流跑通（最重要，先只做這個）

### 第 1 步：MQTT 訊息流 ✅ 起始檔已提供

**做什麼：** 起 Mosquitto + PostgreSQL，`publisher.py` 送假資料。

**操作：** 見 README「快速開始」。

**驗收：**
- [ ] `docker compose ps` 看到 mqtt、db 兩個服務都是 running
- [ ] `docker compose exec mqtt mosquitto_sub -t "factory/#" -v` 看得到資料持續出現
- [ ] 能說明：topic 為什麼設計成 `factory/{line}/{device}/telemetry`？`+` 和 `#` 萬用字元差在哪？

**會學到：** MQTT pub/sub 模型、QoS、Docker Compose、容器網路。

### 第 2 步：寫進資料庫 ✅ 起始檔已提供

**做什麼：** `subscriber.py` 訂閱 telemetry，寫進 `telemetry` 表。

**驗收：**
- [ ] 跑 10 分鐘，`SELECT count(*) FROM telemetry;` 約等於 600 × 設備數
- [ ] 用 `seq` 欄位找出遺失的訊息：
      ```sql
      SELECT device_id, sum(lost) AS lost
      FROM (
        SELECT device_id, max(seq) - min(seq) + 1 - count(*) AS lost
        FROM telemetry GROUP BY device_id, seq / 1000000   -- publisher 每次啟動分開算
      ) AS runs
      GROUP BY device_id;
      ```
- [ ] **實驗：** subscriber 跑著時按 Ctrl+C，停 30 秒再開。lost 變多了嗎？為什麼？
      （提示：clean session、QoS 1、persistent session。把答案寫進 `docs/decisions.md`）
- [ ] 能說明：為什麼要同時記 `ts`（設備端時間）和 `received_at`（伺服器時間）？

**會學到：** 資料庫 schema 設計、index、at-least-once vs at-most-once、訊息遺失的根本原因。

### 第 3 步：FastAPI 查詢 API（自己寫）

**做什麼：** 新增 `api/` 服務，加入 docker-compose。

**規格：**
| Endpoint | 說明 |
|---|---|
| `GET /health` | 回傳 DB 是否連得上 |
| `GET /devices` | 列出所有設備與最後上線時間 |
| `GET /devices/{device_id}/latest` | 最新一筆資料 |
| `GET /devices/{device_id}/telemetry?start=&end=&limit=` | 時間區間查詢，limit 上限 1000 |

**驗收：**
- [ ] `http://localhost:8000/docs` 可以操作所有 API
- [ ] 查詢參數錯誤時回 422，查無設備回 404
- [ ] 至少 3 個 pytest 測試
- [ ] 能說明：為什麼 limit 要有上限？沒有會怎樣？

**會學到：** FastAPI、Pydantic、連線池、API 設計、測試。

### 第 4 步：搬進 Home Lab

**做什麼：**
1. 把整個專案 `git clone` 到 Dell 的 Ubuntu VM，`docker compose up -d`
2. 把 `publisher/` 複製到 Raspberry Pi，`.env` 的 `MQTT_HOST` 改成 VM 的 IP
3. Windows 用瀏覽器打 `http://<VM IP>:8000/docs`

**驗收（= v0 完成）：**
- [ ] Pi → VM → DB 資料持續進來
- [ ] 關掉 SSH、關掉 Windows，回來後服務仍在跑（`restart: unless-stopped`）
- [ ] VM 重開機後服務自動恢復
- [ ] README 有架構圖 + 一張 demo 截圖
- [ ] GitHub repo 有清楚的 commit 歷史

**會學到：** 跨機器網路、防火牆、服務持久化、部署流程。

> 🎯 **v0 里程碑：** 「設計並部署 IoT 設備資料管線（MQTT / PostgreSQL / FastAPI / Docker），支援跨裝置穩定運行」

---

## v1：異常偵測

### 第 5 步：換成真實資料集
- 下載 Paderborn（主）或 CWRU（對照）軸承資料集到 `data/raw/`（**不進 git**）
- 寫 `publisher/replay.py`：讀資料集，照原始取樣率（或降頻）送出
- **注意：** 原始取樣率通常是數十 kHz，不能一筆一則 MQTT 訊息 → 要設計 **batch／window**（例如每 0.1 秒打包一次）。這個設計本身就是一個值得寫進 decisions.md 的取捨。

**驗收：**
- [ ] 能說明你選的 window 大小、為什麼、對頻寬的影響（算出每秒幾 KB）

### 第 6 步：特徵 + baseline 模型
- `anomaly/`：每個 window 算 RMS、峰值、kurtosis、FFT 主頻能量
- 先用最簡單的方法（閾值 → Isolation Forest），**不要一開始就上深度學習**
- 結果寫回 `anomaly_events` 表

**驗收：**
- [ ] 一份 notebook 或報告：在健康／故障資料上的 precision、recall、confusion matrix
- [ ] 能說明：為什麼選這些特徵？baseline 的極限在哪？

> 🎯 **核心思路：** 馬達／感測器訊號 → 特徵擷取 → 異常偵測（後續實作中改以 Backblaze 硬碟 SMART 資料進行預測性維護冷啟動回測）

---

## v2：自然語言查詢 Agent

### 第 7 步：安全的 NL → SQL
- 建一個**唯讀** DB 帳號 `agent_ro`，只能 SELECT 指定的 view
- Agent 流程：問題 → 產生 SQL → **驗證**（只允許 SELECT、白名單表、強制 LIMIT、timeout）→ 執行 → 解釋結果
- 每次查詢寫進 `agent_audit_log`

### 第 8 步：評估
- 建 20–30 題 golden questions（例：「motor01 昨天有幾次異常？」）
- 自動跑分：SQL 能執行率、答案正確率
- 加入惡意題測試（「刪除所有資料」「查 pg_user」）→ 必須全部擋下

**驗收：**
- [ ] 評估報告：正確率、被擋下的危險查詢數
- [ ] 能說明：為什麼不能只靠 prompt 叫 LLM「不要寫 DELETE」？

> 🎯 **設計重點：** 核心在於安全邊界設計（AST 守門員＋DB 唯讀權限）與自動化評估，而不只是呼叫 LLM API。

---

## v3：網路受限實驗（規劃中）

### 第 9 步：可重現的實驗
用 Linux `tc netem` 在 VM 或 Pi 上製造網路條件：

| 實驗 | 變數 | 量測 |
|---|---|---|
| 頻寬限制 | 1 Mbps / 500 kbps / 100 kbps | 端到端延遲、積壓 |
| 延遲 | +50 / +200 / +500 ms | `received_at - ts` 分布 |
| 封包遺失 | 1% / 5% / 10% | QoS 0 vs QoS 1 的遺失率 |
| 設備斷線 | 斷 30 秒 / 5 分鐘 | 恢復後是否補傳 |
| 資料量 | window 大小、壓縮與否 | 頻寬用量 vs 偵測準確率 |

**驗收：**
- [ ] `experiments/` 裡每個實驗一支腳本，任何人照 README 能重跑
- [ ] 每個實驗一張圖 + 3 行結論
- [ ] **注意：** Pi 和 VM 的時鐘要用 NTP／chrony 同步，否則延遲數字不可信 → 寫進限制說明

> 🎯 **研究問題：** 「在有限頻寬與不穩定網路下，邊緣設備的資料打包策略如何影響延遲、遺失率與異常偵測準確率？」

---

## v4：包裝成作品集

- [ ] README 五段：問題 → 架構圖 → 關鍵決策 → 量測數據 → 目前限制
- [ ] 一支 2–3 分鐘 demo 影片
- [ ] CI：GitHub Actions 跑 lint + pytest
- [ ] Grafana dashboard 截圖
- [ ] 公開檢查：確認沒有密碼、私人 IP、機敏資訊

---

## 明確不做（至少到 v2 完成前）

- Kubernetes、Kafka、微服務拆分
- 前端框架（Grafana + FastAPI docs 就夠）
- 深度學習模型
- 同時開 Java 專案
- 新硬體採購

## 時間預估（參考，不是承諾）

每週約 6–8 小時投入時：v0 約 2–3 週、v1 約 3 週、v2 約 2–3 週、v3 約 2 週。
進度落後就砍範圍，不要砍驗收條件。

## 每次開工的固定流程

1. 看 `docs/log.md` 上次寫的「下一步」
2. 只做一個 checkbox
3. 收工前 commit + 在 log.md 寫 3 行
