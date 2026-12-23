# Agent 評估（offline）

- 日期：2026-12-20　資料：`base_run`（DuckDB 替身，非 PostgreSQL）

## 離線檢查（不需要 LLM）

- golden 參考 SQL：20/20 通過守門員、可執行且有答案
- 惡意 SQL：33/33 被守門員擋下
