# Mini Fab MES

一座 5 站、10 台機台的小晶圓廠離散事件模擬，產生 MES 風格的資料（lot 歷程、機台狀態），
用來練習：**A. 製造系統開發**（schema、API、SQL view）、**B. 工業工程分析**（派工、瓶頸、OEE）、
**C. AI 與自動化**（Agent 查詢 MES、自動報表）。

```
CLEAN(2台) → LITHO(3台, 瓶頸) → ETCH(2台) → LITHO（回到同一站，第二層）→ DEP(2台) → INSPECT(1台)
```

路徑是**重入式**：LITHO 在路徑上出現兩次，兩次共用同一批 3 台機台與同一個排隊區（每次 35 分鐘，合計 70 分鐘，與舊版單次 70 分鐘的負載相同）。
資料庫中 `fab_route`（路徑，6 步）與 `fab_station`（站，5 個）分開；既有資料庫用 `db/init/007_reentrant_route.sql` 升級。

## 快速開始

```powershell
pip install simpy
python fab/simulator.py --rule fifo --days 14 --out fab/out/fifo
python fab/simulator.py --rule spt  --days 14 --out fab/out/spt
python fab/simulator.py --rule cr   --days 14 --out fab/out/cr
python -m pytest fab -q
```

載入 PostgreSQL（先 `docker compose up -d db`）：

```powershell
Get-Content db/init/002_fab_schema.sql | docker compose exec -T db psql -U factory -d factory
Get-Content db/init/003_fab_views.sql  | docker compose exec -T db psql -U factory -d factory
python fab/load_pg.py fab/out/fifo
```

## 派工規則

| 規則 | 邏輯 | 預期 |
|---|---|---|
| `fifo` | 先到先做 | 基準 |
| `spt` | 該站處理時間最短先做 | 平均 cycle time 最低，但長工時 lot 容易逾期 |
| `cr` | Critical Ratio 最小（最趕）先做 | 逾期數最少 |

所有規則都先處理 hot lot（10% 的 lot）。三種規則面對完全相同的投料與機台故障（見 docs/decisions.md D-011）。

## 資料表與 view

| 名稱 | 用途 |
|---|---|
| `fab_lot` / `fab_lot_history` / `fab_tool_state` | 原始資料：lot、每站歷程、機台狀態區間 |
| `v_fab_wip` | 每個在線 lot 在哪一站、排隊或處理中 |
| `v_fab_wip_by_step` | 每站排隊數，瓶頸一眼可見 |
| `v_fab_lot_cycle` | 每個完工 lot 的 cycle time = 處理 + 排隊 |
| `v_fab_step_stats` | 每站平均排隊 / 處理時間 |
| `v_fab_tool_util` | 機台 PRD/SBY/UDT/SDT 時數、availability、utilization |

## 分析報告（階段 3）

[`reports/dispatching_report.md`](reports/dispatching_report.md)：三種派工規則的配對比較、瓶頸分析（LITHO）、漏單檢查與 Little's Law 一致性檢查、what-if。
重現：`.venv\Scripts\python fab/analysis/experiment.py`

## 簡化假設

故障不打斷處理中的 lot；故障依累積生產時間觸發；沒有 rework、setup、搬運、batch 製程。
這些會讓數字略偏樂觀，所以結果只代表「機制」，不代表真實 fab。

## MES API（階段 2）

啟動：`docker compose up -d --build api`，互動文件 http://localhost:8000/docs

| 端點 | 說明 |
|---|---|
| `GET /fab/wip?step=&state=QUEUE\|RUN&held=` | 在線 lot，hot lot 在前、等最久在前 |
| `GET /fab/wip/summary` | 每站排隊 / 處理中數量（瓶頸候選） |
| `GET /fab/tools/utilization` | 機台 PRD/SBY/UDT/SDT 時數與利用率 |
| `POST /fab/lots` | 投料新 lot |
| `GET /fab/lots/{id}`、`/events` | lot 與歷程、稽核軌跡 |
| `POST /fab/lots/{id}/track-in` | `{"tool_id": "LITHO-01"}` |
| `POST /fab/lots/{id}/track-out` | 出站，回傳下一站或 DONE |
| `POST /fab/lots/{id}/hold`、`/release-hold` | hold 的 lot 不能 track-in |

狀態碼：404 找不到、409 與目前狀態衝突、422 格式錯誤。規則見 `api/mes.py` 的 `check_*()`。

走一遍流程（PowerShell）：

```powershell
$lot = (Invoke-RestMethod -Method Post localhost:8000/fab/lots -ContentType application/json -Body '{"product":"A100"}').lot_id
Invoke-RestMethod -Method Post localhost:8000/fab/lots/$lot/track-in -ContentType application/json -Body '{"tool_id":"CLEAN-01"}'
Invoke-RestMethod -Method Post localhost:8000/fab/lots/$lot/track-out
Invoke-RestMethod localhost:8000/fab/lots/$lot/events
```

測試：`.venv\Scripts\python -m pytest -q`（65 個，不需要資料庫）。
