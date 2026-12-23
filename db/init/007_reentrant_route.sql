-- 既有資料庫升級：製程路徑改為重入式（LITHO 出現兩次）。全新資料庫不需要，002 已是新結構。
-- 套用：Get-Content db/init/007_reentrant_route.sql | docker compose exec -T db psql -U factory -d factory
-- 注意：路徑從 5 步變 6 步，舊的模擬資料與新路徑不一致，套用後請重新載入：
--   python fab/load_pg.py fab/reports/base_run      （會清空 fab_* 資料表再載入）
BEGIN;

CREATE TABLE IF NOT EXISTS fab_station (
    step_name TEXT PRIMARY KEY,
    ord       SMALLINT NOT NULL UNIQUE
);
INSERT INTO fab_station (step_name, ord) VALUES
    ('CLEAN', 1), ('LITHO', 2), ('ETCH', 3), ('DEP', 4), ('INSPECT', 5)
ON CONFLICT DO NOTHING;

ALTER TABLE fab_tool  DROP CONSTRAINT IF EXISTS fab_tool_station_fkey;
ALTER TABLE fab_route DROP CONSTRAINT IF EXISTS fab_route_step_name_key;
ALTER TABLE fab_route DROP CONSTRAINT IF EXISTS fab_route_step_name_fkey;

ALTER TABLE fab_tool  ADD CONSTRAINT fab_tool_station_fkey    FOREIGN KEY (station)   REFERENCES fab_station (step_name);
ALTER TABLE fab_route ADD CONSTRAINT fab_route_step_name_fkey FOREIGN KEY (step_name) REFERENCES fab_station (step_name);

DELETE FROM fab_route;
INSERT INTO fab_route (step_seq, step_name) VALUES
    (1, 'CLEAN'), (2, 'LITHO'), (3, 'ETCH'), (4, 'LITHO'), (5, 'DEP'), (6, 'INSPECT');

COMMIT;
