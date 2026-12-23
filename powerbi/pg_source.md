# Power BI 直接連 PostgreSQL

資料庫是單一資料來源：模擬 → CSV → `fab/load_pg.py` → PostgreSQL → `pbi_*` view → Power BI。
CSV 路線（`fab/export/powerbi/*.csv`）保留作為離線備援，兩者欄位與數值一致（已逐列比對，數值差異 < 0.001）。

## 連線
- 伺服器 `localhost:5432`，資料庫 `factory`，帳號 `bi_ro`（密碼見 `db/init/006_powerbi_views.sql`，開發用）。
- 先 `docker compose up -d db`；若是既有資料庫要先套用 `db/init/006_powerbi_views.sql`，再 `python fab/load_pg.py fab/reports/base_run`。
- `bi_ro` 只能讀下列 6 個 view，不能讀底層資料表，也不能寫。

## 對照表（Power BI 資料表 ← PostgreSQL view）

| Power BI 資料表 | view | 說明 |
|---|---|---|
| `dim_station` | `pbi_dim_station` | 站別（以站名為單位，重入式流程下同站只出現一列） |
| `dim_tool` | `pbi_dim_tool` | 機台 |
| `dim_lot` | `pbi_dim_lot` | lot（時間為 UTC） |
| `fact_lot_step` | `pbi_fact_lot_step` | 每個 lot 每個步驟的到站 / 進站 / 出站，含 `queue_min`、`process_min` |
| `fact_tool_state` | `pbi_fact_tool_state` | 機台狀態區間（PRD/SBY/UDT/SDT），含 `hours` |
| `fact_rule_runs` | `pbi_fact_rule_runs` | 派工規則實驗逐次結果 |

關係與量值不變（`powerbi/measures.dax`）。
