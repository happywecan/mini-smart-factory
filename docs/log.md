# 開發日誌

每次收工寫 3 行：做了什麼、卡在哪、下一步。

---

## 2026-12-10
- 做了：建立專案骨架與計畫
- 卡在：—
- 下一步：v0 第 1 步，`docker compose up -d` 並用 mosquitto_sub 看到訊息


## 2026-12-10（第 3 步）
- 做了：新增 api/（FastAPI 4 個 endpoint + 14 個測試），加入 docker-compose；本機端到端跑通約 30 秒
- 卡在：DB 中斷時，subscriber 會丟掉當下那一筆（重連後沒有重試寫入）
- 下一步：完成第 2 步的 10 分鐘測試與斷線實驗，填 decisions.md 的 D-002～D-004（2026-12-21 已補；D-004 的對照實驗結果從未記錄，文中已註明）
- 後續：已修掉上述掉資料問題（subscriber 重連後重寫同一筆）；斷 DB 數秒、送 30 筆，30 筆都寫入

## 2026-12-19（Fab MES 階段 1）
- 做了：新增 fab/（SimPy 模擬器、5 站 10 台機台、三種派工規則）、db/init 002/003（schema + 5 個 view）、fab/load_pg.py、21 個 pytest 全過
- 卡在：第一版三規則共用亂數流，結果不可比（見 decisions D-011），已修
- 下一步：用 Docker 的 PostgreSQL 驗證 view；階段 2 做 MES API（track-in/out、hold/release、WIP 查詢）

## 2026-12-19（Fab MES 階段 2）
- 做了：api/mes.py（/fab/wip、/fab/wip/summary、投料、track-in/out、hold/release-hold、稽核事件）；schema 加 hold_reason、fab_route、fab_tool、fab_lot_event；25 個新測試，全專案 60 個通過（pytest.ini 補上 fab/tests）
- 卡在：Docker Desktop 起不來，MES 的 SQL（交易、FOR UPDATE）沒在真 PostgreSQL 上驗證
- 下一步：重啟 Docker 後跑一次完整流程（README 的 curl 範例）；補 partial unique index；再進階段 3（派工規則比較與瓶頸報告）

## 2026-12-19（Fab MES 階段 3）
- 做了：fab/analysis/experiment.py（3 規則 × 3 負載 × 15 seed 配對比較、瓶頸分析、Little's Law、what-if、交期寬鬆度實驗）、fab/reports/dispatching_report.md + 3 張圖、5 個分析測試，全專案 65 個通過
- 發現：LITHO 是瓶頸（利用率 85%、排隊占停留 63%）；加一台 LITHO 的效果是其他站的 5 倍以上；SPT 平均最好但重載下最慢 lot 等 426 小時；CR 在交期寬鬆度一致時等於 FIFO
- 卡在：第一版防呆把沒做完的 lot 排除，會偏袒 SPT（見 D-016）；單 seed 的 what-if 測試太吵，改 5 seed 平均
- 下一步：Docker 修好後驗證階段 2 的 SQL；階段 4（NL→SQL Agent 接 MES view、C 語言 log 解析工具、VBA 班報、Power BI）

## 2026-12-19（Fab MES 階段 4）
- 做了：agent/（SQL 守門員、LLM 介面 Gemini/Claude、稽核、評估 20 題 golden + 33 惡意 SQL + 10 惡意提問）、db/init/004_agent_ro.sql、tools/logparse.c + fab/logs.py（含差異測試）、fab/export_reports.py、vba/ShiftReport.bas、powerbi/measures.dax；全專案 156 個測試通過
- 卡在：Docker 仍起不來（階段 2 的 SQL 與 004 角色未在 PostgreSQL 驗證）；（2026-12-20 更新：額度恢復，gemini-3.5-flash-lite 評估 20/20、惡意提問 10/10 拒答）；VBA 與 DAX 未在 Excel / Power BI 實跑
- 下一步：補 Google 額度後跑 `agent.evaluate --llm gemini`；Docker 恢復後驗證 SQL；依 `vba/README.md` 與 `powerbi/README.md` 清單進行實測

## 2026-12-20（Docker 修復與 PostgreSQL 驗證）
- Docker Desktop 起不來的原因：Docker 上次非正常結束，在 `%LOCALAPPDATA%\Docker\run\dockerInference` 與 `%LOCALAPPDATA%\docker-secrets-engine\engine.sock` 留下 Unix socket 檔，啟動時無法移除（Win32 錯誤 1920，刪除、`fsutil`、.NET 皆失敗）。解法：停掉 Docker 程序後，把含殘留檔的資料夾**改名**（`*.stale-20261220` / `.stale2-*`，可確認無誤後自行刪除），再只啟動一次。教訓：重複啟動會讓第二個實例與第一個搶同一個 socket
- 套用 002–004 到拋棄式資料庫 `fab_verify`（沒有動 `factory` 的遙測資料）：schema、view、角色全部成功；view 數字與 DuckDB 完全一致
- 新增 `api/tests/test_mes_pg.py`（6 個，需 `MES_PG_TEST_DB`）：完整流程、兩 lot 搶同一機台、同 lot 重複上機、重複出站、HOLD 規則、失敗回滾。**變異測試**：拿掉機台的 `FOR UPDATE` 後搶機台測試失敗（兩個都成功），確認測試有鑑別力
- 修正 `agent/evaluate.py`：PG 回傳 Decimal，原比對把它當字串，真 PG 驗證時 9/20 誤判
- VBA 班報實跑通過：確認可匯入 `.bas` 並產出工作表、圖表與 PDF；過程中修正 `.bas` 須存成 Big5 (cp950)（UTF-8 中文會亂碼），且將不在 Big5 字碼頁內的 `◀` 改為 `<-`
- 補上 `api/Dockerfile` 漏複製的 `mes.py`（舊容器沒有 /fab 路由）；正式資料庫已套用 002–004 並載入模擬資料
- Power BI：以 TMDL 檢視匯入 6 表 + 4 關聯 + 19 量值，重新整理並以 DAX 查詢驗證數字一致後存成 `powerbi/MiniFab.pbix`；最終整合為單頁儀表板（上排 KPI 卡片、中排排隊與機台利用率、下排派工規則比較）

## 2026-12-20（資料串接與重入式模擬）
- 做了（階段 1）：Grafana 新增 fab 儀表板（`grafana/dashboards/fab.json`，唯讀帳號 `grafana_ro`，只能讀 `v_fab_*`）；新增 `pbi_*` view 與唯讀帳號 `bi_ro`（`db/init/006`），Power BI 可直接連 PostgreSQL；`fab/load_pg.py` 一併載入派工實驗結果。DuckDB 與 PG 匯出的 CSV 逐列比對，數值差異 < 0.001。
- 做了（階段 2）：路徑改為重入式（D-022）。全部實驗重跑；`fab/reports/dispatching_report.md` 重寫。
- 發現：CR 在重入式路徑下明顯優於 FIFO（舊版幾乎相同）；SPT 重載最慢 lot 447 小時。
- 踩到的坑：API 容器是舊映像，`/fab/wip/summary` 把 LITHO 列了兩次，要 `docker compose up -d --build api`；Grafana 的 barchart 面板在單一數值欄位時沒有畫出來，改用 bargauge。
- 資料庫：套用 007 並重新載入模擬資料前先以 `pg_dump` 在專案外備份 `factory` 資料庫。
- 還沒做：Power BI 改連 PostgreSQL（需在 Desktop 操作）、VBA 班報用新資料重跑（只確認 CSV 欄位與列數形狀相同）。

## 2026-12-22（漏單檢查）
- 做了：模擬器加入獨立的漏單檢查，更正「Little's Law 證明沒有丟 lot」的錯誤說法（D-023）；全部實驗重跑，原有數字不變。
- 測試：170 通過、7 略過（需要 PostgreSQL，這次沒有跑）。

## 2026-12-27（唯讀 MCP 伺服器）
- 做了：`agent/mcp_server.py` 與 compose 服務 `mcp`（D-024）。
- 發現：匯出資料沒有標記加工中，`v_fab_wip_by_step` 的 `running` 一律是 0，`queued` 其實包含機台上的 lot；已寫進 MCP 工具說明。
- Docker 又因殘留的 `dockerInference` 起不來；同樣把 `Docker\run` 改名後恢復。

## 2026-12-27（即時展示模式）
- 做了：`fab/live.py`、即時看板（`live.html` 與 Grafana 版）、即時版 MCP（D-025）；從 general-ai-agent 聊天平台用中文查詢成功，答案與看板一致。
- 確認：模擬器加了機台目前狀態的紀錄後，固定資料重新產生與原檔逐位元相同。
