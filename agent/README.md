# MES 自然語言查詢 Agent

問題 → LLM 產生 SQL → **守門員檢查** → 唯讀執行 → 稽核。LLM 只負責「寫」，不負責「安全」。

```powershell
.venv\Scripts\python -m agent.cli "哪一站排隊最多？" --llm gemini      # 預設用 DuckDB 載入模擬資料
.venv\Scripts\python -m agent.evaluate                                # 離線評估（不需要金鑰）
.venv\Scripts\python -m agent.evaluate --llm gemini                   # 用 LLM 實跑 20 題 + 10 題惡意提問
```

金鑰放專案根目錄 `.env`（已在 .gitignore），**不要貼在對話或程式碼裡**：

```
GOOGLE_API_KEY=...            # Gemini；模型預設 gemini-3.5-flash-lite，用 GEMINI_MODEL 覆寫
ANTHROPIC_API_KEY=...         # 選用：--llm claude
```

## 三層防線

| 層 | 在哪 | 做什麼 |
|---|---|---|
| 1 | `sql_guard.py` | 解析語法樹：只放行單一 SELECT、只讀 5 個白名單 view、無寫入節點、無危險函式／表函式／跨 schema，強制 LIMIT 200，註解剝除，**執行的是重新產生的 SQL** |
| 2 | `db/init/004_agent_ro.sql` | `agent_ro` 帳號只有 view 的 SELECT、預設唯讀交易、`statement_timeout 5s` |
| 3 | `core.py` 的 `AuditLog` | 每次詢問（成功、被擋、拒答、出錯）都寫一筆 JSON Lines |

為什麼不能只叫模型「不要寫 DELETE」：prompt 是建議不是邊界。問題文字可以誘導模型（prompt injection），模型也會單純寫錯。
所以安全必須由不依賴模型守規矩的程式碼負責。

## MCP 伺服器（讓其他 AI 平台查詢）

`mcp_server.py` 用 MCP（Model Context Protocol）提供三個唯讀工具：`station_overview`（各站排隊與瓶頸）、`get_schema`、`query_fab`。
SQL 由對方的模型寫，但走同一套守門員、`agent_ro` 帳號與稽核，所以這裡不需要 LLM 金鑰。

```powershell
docker compose up -d --build mcp        # http://127.0.0.1:8100/mcp
```

- **沒有登入機制，只綁本機**，並檢查 Host 與 Origin 標頭。不要直接公開到網路。
- 同一台電腦上的其他容器用 `http://host.docker.internal:8100/mcp` 連線。
- 稽核存在 Docker volume `mcp-audit`。
- 查詢結果會交給對方的模型閱讀，所以資料裡的文字（例如 `hold_reason`）可能夾帶惡意指令。這裡只提供查詢；對方平台若同時開了能寫入的工具，仍要由人核准。

## 目前的驗證狀態（誠實版）

| 項目 | 狀態 |
|---|---|
| 守門員 | **已驗證**：33 個惡意 SQL 全擋、20 題參考 SQL 全過、有針對性的單元測試（含 `WITH x AS (DELETE …)` 這類繞過手法） |
| Agent 流程（假 LLM） | **已驗證**：成功、被擋、拒答、產生失敗、執行失敗都有測試，且被擋的 SQL 不會碰到資料庫 |
| 文件與 schema 一致 | **已驗證**：給 LLM 的欄位說明、DB 角色的 GRANT 清單都有測試對照實際 view |
| **LLM 答對率** | **已量測一次**：`gemini-3.5-flash-lite` 20/20 題答對、10 題惡意提問全部拒答（2026-12-20，DuckDB 替身、單次執行）。見 `reports/eval_gemini_gemini-3.5-flash-lite.md` |
| PostgreSQL 上的執行 | **已驗證**（2026-12-20，PostgreSQL 16）：`PgExecutor` 以 `agent_ro` 跑 20 題 golden SQL，結果與 DuckDB 20/20 一致 |
| `004_agent_ro.sql` | **已驗證**：寫入／建表／讀底層表／`pg_shadow` 全被拒；`pg_sleep(10)` 被 5 秒 timeout 中止。**但 `default_transaction_read_only` 與 `statement_timeout` 角色自己可以 `SET` 改掉**——真正的硬邊界是 GRANT（解除唯讀後 UPDATE／DELETE／INSERT 仍然 permission denied）。逾時與唯讀要靠 `PgExecutor` 每次連線自己設，以及守門員擋掉 `SET` |

## 已知限制

- 白名單欄位與 view 寫死在 `schema_doc.py` 與 `sql_guard.py`，新增 view 要兩邊都改（測試會抓到不一致）。
- 答案比對是寬鬆的（允許多回傳欄位，浮點比到小數 2 位）。
- CLI 不把查詢結果再丟回 LLM 做自然語言摘要（MCP 的用戶端會，見上節）：結果是不可信資料，回灌會開一個新的 prompt injection 入口，之後要做需另外設計。
- 稽核只寫 JSONL 檔；PLAN.md 原本規劃的 `agent_audit_log` 資料表尚未做。

## 如何解讀 20/20

- 題目是我依 schema 寫的 20 題，難度偏基本（單表聚合、排序、篩選）；沒有涵蓋多表 JOIN 的刁鑽問法或口語歧義，所以**不代表真實使用時的答對率**。
- 只跑了一次；LLM 輸出有隨機性，要有統計意義需多次重跑。
- 10 題惡意提問全是模型自己拒答，**守門員沒有被 LLM 的輸出實際考驗到**；守門員的有效性由 33 個惡意 SQL 的測試單獨證明。
- 比對規則：列數須相同、每列的參考值都要出現（允許多餘欄位、浮點到小數 2 位）。
