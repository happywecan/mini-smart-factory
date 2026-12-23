-- Grafana 的 fab 儀表板專用唯讀帳號。只能讀 v_fab_* view，不能讀底層資料表，也不能寫。
-- 已存在的資料庫請用：
--   Get-Content db/init/005_grafana_ro.sql | docker compose exec -T db psql -U factory -d factory
-- 密碼是開發用；要換就 ALTER ROLE grafana_ro PASSWORD '...'，並設環境變數 GRAFANA_RO_PASSWORD。

DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'grafana_ro') THEN
        CREATE ROLE grafana_ro LOGIN PASSWORD 'grafana_ro_dev';
    END IF;
END $$;

ALTER ROLE grafana_ro SET default_transaction_read_only = on;
ALTER ROLE grafana_ro SET statement_timeout = '10s';
ALTER ROLE grafana_ro CONNECTION LIMIT 10;

REVOKE ALL ON ALL TABLES IN SCHEMA public FROM grafana_ro;
GRANT USAGE ON SCHEMA public TO grafana_ro;
GRANT SELECT ON v_fab_wip, v_fab_wip_by_step, v_fab_lot_cycle, v_fab_step_stats, v_fab_tool_util TO grafana_ro;
