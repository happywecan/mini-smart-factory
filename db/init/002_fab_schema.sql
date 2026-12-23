-- Mini Fab MES 資料表。資料來源：fab/simulator.py 輸出的 CSV，經 fab/load_pg.py 載入。
-- 只在資料庫第一次建立時自動執行；已存在的資料庫請用：
--   docker compose exec -T db psql -U factory -d factory < db/init/002_fab_schema.sql

CREATE TABLE IF NOT EXISTS fab_lot (
    lot_id      TEXT PRIMARY KEY,
    product     TEXT        NOT NULL,
    priority    SMALLINT    NOT NULL DEFAULT 0,   -- 1 = hot lot
    release_ts  TIMESTAMPTZ NOT NULL,             -- 投料時間
    due_ts      TIMESTAMPTZ NOT NULL,             -- 交期
    finish_ts   TIMESTAMPTZ,                      -- 完工時間；NULL = 還在線上
    status      TEXT        NOT NULL CHECK (status IN ('WIP', 'DONE')),
    hold_reason TEXT                              -- NULL = 正常；有值 = 被 hold，不可 track-in
);
-- 已存在的舊資料庫補欄位（新建資料庫上是 no-op）
ALTER TABLE fab_lot ADD COLUMN IF NOT EXISTS hold_reason TEXT;

-- 每個 lot 在每一站一筆。三個時間欄位決定 lot 在哪個狀態：
--   track_in_ts IS NULL                         → 在該站排隊（QUEUE）
--   track_in_ts NOT NULL, track_out_ts IS NULL  → 在機台上處理（RUN）
--   兩者都有                                     → 此站完成
CREATE TABLE IF NOT EXISTS fab_lot_history (
    lot_id       TEXT        NOT NULL REFERENCES fab_lot (lot_id),
    step_seq     SMALLINT    NOT NULL,
    step_name    TEXT        NOT NULL,
    tool_id      TEXT,
    arrive_ts    TIMESTAMPTZ NOT NULL,
    track_in_ts  TIMESTAMPTZ,
    track_out_ts TIMESTAMPTZ,
    PRIMARY KEY (lot_id, step_seq)
);
CREATE INDEX IF NOT EXISTS idx_fab_history_step ON fab_lot_history (step_name, arrive_ts);

-- 機台狀態區間（SEMI E10 簡化版）：PRD 生產 / SBY 待機 / UDT 非預期故障 / SDT 預定保養
CREATE TABLE IF NOT EXISTS fab_tool_state (
    tool_id  TEXT        NOT NULL,
    station  TEXT        NOT NULL,
    state    TEXT        NOT NULL CHECK (state IN ('PRD', 'SBY', 'UDT', 'SDT')),
    start_ts TIMESTAMPTZ NOT NULL,
    end_ts   TIMESTAMPTZ NOT NULL,
    CHECK (end_ts > start_ts)
);
CREATE INDEX IF NOT EXISTS idx_fab_tool_state ON fab_tool_state (tool_id, start_ts);

-- ---------- MES 主檔與稽核（階段 2：API 寫入用） ----------

-- 站（機台群）：一個站可以被路徑經過多次（重入式，例如 LITHO）。機台屬於站，不屬於路徑上的某一步
CREATE TABLE IF NOT EXISTS fab_station (
    step_name TEXT PRIMARY KEY,
    ord       SMALLINT NOT NULL UNIQUE      -- 顯示順序（第一次出現的位置）
);
INSERT INTO fab_station (step_name, ord) VALUES
    ('CLEAN', 1), ('LITHO', 2), ('ETCH', 3), ('DEP', 4), ('INSPECT', 5)
ON CONFLICT DO NOTHING;

-- 製程路徑：lot 依 step_seq 依序走。同一站可出現多次。必須與 fab/simulator.py 的 ROUTE 一致（有測試守住）
CREATE TABLE IF NOT EXISTS fab_route (
    step_seq  SMALLINT PRIMARY KEY,
    step_name TEXT NOT NULL REFERENCES fab_station (step_name)
);
INSERT INTO fab_route (step_seq, step_name) VALUES
    (1, 'CLEAN'), (2, 'LITHO'), (3, 'ETCH'), (4, 'LITHO'), (5, 'DEP'), (6, 'INSPECT')
ON CONFLICT DO NOTHING;

-- 機台主檔：每台機台屬於哪一站。track-in 時用來擋「把 lot 放到不對的站的機台」
CREATE TABLE IF NOT EXISTS fab_tool (
    tool_id TEXT PRIMARY KEY,
    station TEXT NOT NULL REFERENCES fab_station (step_name)
);
INSERT INTO fab_tool (tool_id, station) VALUES
    ('CLEAN-01', 'CLEAN'), ('CLEAN-02', 'CLEAN'),
    ('LITHO-01', 'LITHO'), ('LITHO-02', 'LITHO'), ('LITHO-03', 'LITHO'),
    ('ETCH-01', 'ETCH'), ('ETCH-02', 'ETCH'),
    ('DEP-01', 'DEP'), ('DEP-02', 'DEP'),
    ('INSPECT-01', 'INSPECT')
ON CONFLICT DO NOTHING;

-- 稽核軌跡：API 每一次寫入都留一筆（MES 的基本要求：任何狀態變更都要查得到誰、何時、為什麼）
CREATE TABLE IF NOT EXISTS fab_lot_event (
    event_id BIGSERIAL PRIMARY KEY,
    lot_id   TEXT        NOT NULL REFERENCES fab_lot (lot_id),
    ts       TIMESTAMPTZ NOT NULL DEFAULT now(),
    event    TEXT        NOT NULL CHECK (event IN ('RELEASE', 'TRACK_IN', 'TRACK_OUT', 'HOLD', 'RELEASE_HOLD')),
    step_seq SMALLINT,
    tool_id  TEXT,
    note     TEXT
);
CREATE INDEX IF NOT EXISTS idx_fab_event_lot ON fab_lot_event (lot_id, ts);

CREATE SEQUENCE IF NOT EXISTS fab_lot_seq START 90001;  -- API 新投料的 lot 編號，避開模擬器的 L00001…
