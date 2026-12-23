# Power BI 儀表板

資料：`.venv\Scripts\python fab/export_reports.py` → `fab/export/powerbi/*.csv`（星狀結構）。
量值：[`measures.dax`](measures.dax)。

> **狀態（2026-12-20）：`MiniFab.pbix` 已建立並在 Power BI Desktop 驗證。**
> 6 張資料表載入成功（筆數 1572 / 7798 / 12083 / 135 等與 CSV 一致）、4 個關聯、19 個量值都能計算，
> 結果與預期一致。**2026-12-20 改為重入式路徑後已重新整理並存檔**（完工 1546、WIP 26、平均 cycle time 6.76、逾期率 23.9%、瓶頸 LITHO、LITHO 平均排隊 75.5 分）。資料來源目前仍是 CSV；改連 PostgreSQL 的步驟與限制見 `pg_source.md`（尚未在 Desktop 實測，不要當成已驗證）。
> **報表共 4 頁，已在 Power BI Desktop 看過畫面：** 第 1 頁各站平均排隊直條圖 + 瓶頸站卡片；第 2 頁平均 cycle time 卡片、逾期率卡片、依產品逾期率；
> 第 3 頁機台表格（利用率／可用率／停機時數）；第 4 頁派工規則 × 負載的逾期率與 P95 cycle time。現已整合為單頁儀表板：上排 3 張 KPI 卡（平均 cycle time、逾期率、瓶頸站），中排各站排隊時間＋各機台利用率，下排派工規則比較（逾期率、P95 cycle time）。
> 目前 `.pbix` 綁定本機匯出 CSV 的絕對路徑，在不同環境開啟時需於 Power Query 更新 `fab/export/powerbi/*.csv` 來源路徑（或改依 `pg_source.md` 改接資料庫）。

## 建立步驟

1. Power BI Desktop → 取得資料 → 文字/CSV，一次匯入 `fab/export/powerbi/` 的 6 個檔
   （`dim_station`、`dim_tool`、`dim_lot`、`fact_lot_step`、`fact_tool_state`、`fact_rule_runs`）。
   時間欄位（`*_ts`）資料類型設為「日期/時間」；時間皆為 UTC。
2. 模型檢視，建立關聯（全部多對一、單向）：

   | 多（事實） | 一（維度） |
   |---|---|
   | `fact_lot_step[lot_id]` | `dim_lot[lot_id]` |
   | `fact_lot_step[step_name]` | `dim_station[step_name]` |
   | `fact_tool_state[tool_id]` | `dim_tool[tool_id]` |
   | `dim_tool[station]` | `dim_station[step_name]` |

3. 新增量值：把 `measures.dax` 裡每一段貼成獨立的新量值。
4. 建議四頁：

   | 頁 | 視覺效果 | 要看出什麼 |
   |---|---|---|
   | 在線與瓶頸 | 卡片：WIP Lots、Bottleneck Station；直條圖：`dim_station[step_name]` × Avg Queue Min；堆疊直條：Avg Queue Min + Avg Process Min | LITHO 排隊遠高於其他站 |
   | Cycle time 與逾期 | 卡片：Avg Cycle Hours、Late Rate；直條：依 `dim_lot[product]` | 逾期率約 16%（基準） |
   | 機台 | 矩陣：`tool_id` × Utilization / Availability / Downtime Hours | LITHO 三台利用率 84–87% |
   | 派工規則 | 群組直條：`rule` × Rule Late Rate，交叉篩選 `load` | SPT 逾期少但 P95 高；CR≈FIFO |

## 驗證清單（做完請對照，數字應與下表一致，來源是 fab/reports/base_run）

| 量值 | 預期值 |
|---|---|
| Lots Done | 1546 |
| WIP Lots | 26 |
| Avg Cycle Hours | 約 6.76 |
| Late Rate | 約 23.9% |
| Bottleneck Station | LITHO |
| LITHO 的 Avg Queue Min | 約 76（兩次造訪平均） |
