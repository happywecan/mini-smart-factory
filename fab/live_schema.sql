-- 即時展示模式（fab/live.py）專用，只套用在 factory_live，不會進正式資料庫。
CREATE TABLE IF NOT EXISTS live_clock (
    id SMALLINT PRIMARY KEY CHECK (id = 1), sim_now TIMESTAMPTZ NOT NULL, speed REAL NOT NULL, updated_at TIMESTAMPTZ NOT NULL
);
CREATE TABLE IF NOT EXISTS live_tool (
    tool_id TEXT PRIMARY KEY, station TEXT NOT NULL, state TEXT NOT NULL, since_ts TIMESTAMPTZ NOT NULL, lot_id TEXT
);
-- 每秒一筆各站排隊數；ts 是現實時間，給 Grafana 畫會動的曲線
CREATE TABLE IF NOT EXISTS live_queue (ts TIMESTAMPTZ NOT NULL, station TEXT NOT NULL, queued INT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_live_queue ON live_queue (ts);

CREATE OR REPLACE VIEW v_live_status AS
SELECT c.sim_now, c.speed, c.updated_at,
       (SELECT count(*) FROM fab_lot WHERE status = 'WIP') AS wip,
       (SELECT count(*) FROM fab_lot WHERE finish_ts > c.sim_now - interval '24 hours') AS done_24h,
       (SELECT avg((finish_ts > due_ts)::int)::float FROM fab_lot WHERE status = 'DONE') AS late_rate
FROM live_clock c;

CREATE OR REPLACE VIEW v_live_tools AS
SELECT t.tool_id, t.station, t.state, t.lot_id, round(EXTRACT(EPOCH FROM (c.sim_now - t.since_ts)) / 60) AS minutes
FROM live_tool t CROSS JOIN live_clock c;

CREATE OR REPLACE VIEW v_live_queue AS SELECT ts, station, queued FROM live_queue;

CREATE OR REPLACE VIEW v_live_moves AS
SELECT track_out_ts AS ts, lot_id, step_name, tool_id FROM fab_lot_history WHERE track_out_ts IS NOT NULL;

GRANT SELECT ON v_live_status, v_live_tools, v_live_queue, v_live_moves TO grafana_ro;
