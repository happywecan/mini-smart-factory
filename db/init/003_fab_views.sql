-- Mini Fab MES 查詢用 view。可重複執行。
-- 這些 view 同時是 MES API、Grafana、Power BI、NL→SQL Agent（白名單）的共同資料來源。

-- 目前每個 lot 在哪一站、什麼狀態
CREATE OR REPLACE VIEW v_fab_wip AS
SELECT l.lot_id, l.product, l.priority, h.step_name, h.tool_id,
       CASE WHEN h.track_in_ts IS NULL THEN 'QUEUE' ELSE 'RUN' END AS lot_state,
       h.arrive_ts,
       h.track_in_ts,
       l.due_ts,
       l.hold_reason
FROM fab_lot l
JOIN fab_lot_history h ON h.lot_id = l.lot_id
WHERE l.status = 'WIP' AND h.track_out_ts IS NULL;

-- 每個站的排隊情況（瓶頸一眼可見：排隊 lot 數最多的站）
CREATE OR REPLACE VIEW v_fab_wip_by_step AS
SELECT step_name,
       count(*) FILTER (WHERE lot_state = 'QUEUE') AS queued,
       count(*) FILTER (WHERE lot_state = 'RUN')   AS running
FROM v_fab_wip
GROUP BY step_name;

-- 每個已完工 lot 的 cycle time 拆解：純處理時間 vs 排隊時間
CREATE OR REPLACE VIEW v_fab_lot_cycle AS
SELECT l.lot_id, l.product, l.priority, l.release_ts, l.finish_ts, l.due_ts,
       EXTRACT(EPOCH FROM (l.finish_ts - l.release_ts)) / 3600.0 AS cycle_hours,
       SUM(EXTRACT(EPOCH FROM (h.track_out_ts - h.track_in_ts))) / 3600.0 AS process_hours,
       SUM(EXTRACT(EPOCH FROM (h.track_in_ts - h.arrive_ts))) / 3600.0 AS queue_hours,
       (l.finish_ts > l.due_ts) AS is_late
FROM fab_lot l
JOIN fab_lot_history h ON h.lot_id = l.lot_id
WHERE l.status = 'DONE'
GROUP BY l.lot_id, l.product, l.priority, l.release_ts, l.finish_ts, l.due_ts;

-- 每站平均排隊與處理時間（只看已走完該站的 lot）
CREATE OR REPLACE VIEW v_fab_step_stats AS
SELECT step_name,
       min(step_seq) AS step_seq,
       count(*) AS lots,
       avg(EXTRACT(EPOCH FROM (track_in_ts - arrive_ts))) / 60.0  AS avg_queue_min,
       avg(EXTRACT(EPOCH FROM (track_out_ts - track_in_ts))) / 60.0 AS avg_process_min
FROM fab_lot_history
WHERE track_out_ts IS NOT NULL
GROUP BY step_name;

-- 機台時間分配與 OEE 的「稼動」部分
--   availability = (PRD+SBY) / 總時間        機台有沒有壞
--   utilization  = PRD / 總時間              機台有沒有在做事
CREATE OR REPLACE VIEW v_fab_tool_util AS
SELECT tool_id, station,
       SUM(EXTRACT(EPOCH FROM (end_ts - start_ts))) FILTER (WHERE state = 'PRD') / 3600.0 AS prd_hours,
       SUM(EXTRACT(EPOCH FROM (end_ts - start_ts))) FILTER (WHERE state = 'SBY') / 3600.0 AS sby_hours,
       SUM(EXTRACT(EPOCH FROM (end_ts - start_ts))) FILTER (WHERE state = 'UDT') / 3600.0 AS udt_hours,
       SUM(EXTRACT(EPOCH FROM (end_ts - start_ts))) FILTER (WHERE state = 'SDT') / 3600.0 AS sdt_hours,
       SUM(EXTRACT(EPOCH FROM (end_ts - start_ts))) FILTER (WHERE state IN ('PRD', 'SBY'))
         / NULLIF(SUM(EXTRACT(EPOCH FROM (end_ts - start_ts))), 0) AS availability,
       SUM(EXTRACT(EPOCH FROM (end_ts - start_ts))) FILTER (WHERE state = 'PRD')
         / NULLIF(SUM(EXTRACT(EPOCH FROM (end_ts - start_ts))), 0) AS utilization
FROM fab_tool_state
GROUP BY tool_id, station;
