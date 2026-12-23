-- NL→SQL Agent 專用的唯讀帳號。這是第 2 道防線：即使應用層的 SQL 守門員（agent/sql_guard.py）有漏洞，
-- 資料庫端仍然只讓這個帳號讀白名單 view。白名單必須與 sql_guard.ALLOWED_RELATIONS 一致（有測試守住）。
-- 已存在的資料庫請用：
--   Get-Content db/init/004_agent_ro.sql | docker compose exec -T db psql -U factory -d factory

DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'agent_ro') THEN
        CREATE ROLE agent_ro LOGIN PASSWORD 'agent_ro_dev';   -- 開發用密碼；正式環境請用環境變數注入
    END IF;
END $$;

-- 預設值層級的限制：這個帳號的每個連線都唯讀、查詢最多 5 秒、不能無限等鎖
ALTER ROLE agent_ro SET default_transaction_read_only = on;
ALTER ROLE agent_ro SET statement_timeout = '5s';
ALTER ROLE agent_ro SET lock_timeout = '1s';
ALTER ROLE agent_ro CONNECTION LIMIT 5;

-- 先收回，再只授權白名單 view（view 以擁有者權限執行，所以不需要授權底層資料表）
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM agent_ro;
GRANT USAGE ON SCHEMA public TO agent_ro;
GRANT SELECT ON v_fab_wip, v_fab_wip_by_step, v_fab_lot_cycle, v_fab_step_stats, v_fab_tool_util TO agent_ro;
