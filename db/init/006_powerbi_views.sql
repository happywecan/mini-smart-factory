-- Power BI 直接連 PostgreSQL 用的星狀結構 view（欄位與 fab/export_reports.py 的 CSV 完全相同）。
-- 時間欄位一律轉成 UTC 的不含時區時間，與 CSV 一致，Power BI 不會自行位移。
-- 帳號 bi_ro 只能讀 pbi_* view，不能讀底層資料表。
-- 已存在的資料庫請用：
--   Get-Content db/init/006_powerbi_views.sql | docker compose exec -T db psql -U factory -d factory

-- 派工規則實驗的逐次結果（fab/analysis/experiment.py 產生，由 fab/load_pg.py 載入）
CREATE TABLE IF NOT EXISTS fab_rule_runs (
    "load"             TEXT NOT NULL,
    interarrival       DOUBLE PRECISION NOT NULL,
    seed               INTEGER NOT NULL,
    rule               TEXT NOT NULL,
    lots               INTEGER,
    unfinished         INTEGER,
    throughput_per_day DOUBLE PRECISION,
    ct_mean_h          DOUBLE PRECISION,
    ct_p95_h           DOUBLE PRECISION,
    ct_max_h           DOUBLE PRECISION,
    ct_hot_h           DOUBLE PRECISION,
    ct_normal_h        DOUBLE PRECISION,
    late_rate          DOUBLE PRECISION
);

-- 站別維度：重入式流程下同一站會在路徑出現多次，所以以站名為單位（step_seq 取最早出現的順序）
CREATE OR REPLACE VIEW pbi_dim_station AS
SELECT ord AS step_seq, step_name FROM fab_station;

CREATE OR REPLACE VIEW pbi_dim_tool AS
SELECT tool_id, station FROM fab_tool;

CREATE OR REPLACE VIEW pbi_dim_lot AS
SELECT lot_id, product, priority,
       release_ts AT TIME ZONE 'UTC' AS release_ts,
       due_ts     AT TIME ZONE 'UTC' AS due_ts,
       finish_ts  AT TIME ZONE 'UTC' AS finish_ts,
       status
FROM fab_lot;

CREATE OR REPLACE VIEW pbi_fact_lot_step AS
SELECT lot_id, step_seq, step_name, tool_id,
       arrive_ts    AT TIME ZONE 'UTC' AS arrive_ts,
       track_in_ts  AT TIME ZONE 'UTC' AS track_in_ts,
       track_out_ts AT TIME ZONE 'UTC' AS track_out_ts,
       EXTRACT(EPOCH FROM (track_in_ts - arrive_ts)) / 60.0    AS queue_min,
       EXTRACT(EPOCH FROM (track_out_ts - track_in_ts)) / 60.0 AS process_min
FROM fab_lot_history;

CREATE OR REPLACE VIEW pbi_fact_tool_state AS
SELECT tool_id, station, state,
       start_ts AT TIME ZONE 'UTC' AS start_ts,
       end_ts   AT TIME ZONE 'UTC' AS end_ts,
       EXTRACT(EPOCH FROM (end_ts - start_ts)) / 3600.0 AS hours
FROM fab_tool_state;

CREATE OR REPLACE VIEW pbi_fact_rule_runs AS
SELECT * FROM fab_rule_runs;

DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'bi_ro') THEN
        CREATE ROLE bi_ro LOGIN PASSWORD 'bi_ro_dev';   -- 開發用密碼
    END IF;
END $$;

ALTER ROLE bi_ro SET default_transaction_read_only = on;
ALTER ROLE bi_ro SET statement_timeout = '60s';
ALTER ROLE bi_ro CONNECTION LIMIT 5;

REVOKE ALL ON ALL TABLES IN SCHEMA public FROM bi_ro;
GRANT USAGE ON SCHEMA public TO bi_ro;
GRANT SELECT ON pbi_dim_station, pbi_dim_tool, pbi_dim_lot, pbi_fact_lot_step,
                pbi_fact_tool_state, pbi_fact_rule_runs TO bi_ro;
