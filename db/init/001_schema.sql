-- 只在資料庫第一次建立時執行。修改後需 `docker compose down -v` 重建。

CREATE TABLE IF NOT EXISTS telemetry (
    id           BIGSERIAL PRIMARY KEY,
    device_id    TEXT        NOT NULL,
    line_id      TEXT        NOT NULL,
    seq          BIGINT      NOT NULL,             -- 設備端流水號，用來算遺失率
    ts           TIMESTAMPTZ NOT NULL,             -- 設備端產生時間
    received_at  TIMESTAMPTZ NOT NULL DEFAULT now(), -- 伺服器收到時間，用來算延遲
    current_a    REAL,                             -- 馬達電流 (A)
    rpm          REAL,                             -- 轉速
    temperature_c REAL,                            -- 溫度 (°C)
    status       TEXT                              -- 模擬器標記：normal / anomaly（只供驗證用）
);

CREATE INDEX IF NOT EXISTS idx_telemetry_device_ts ON telemetry (device_id, ts DESC);

-- 同一台設備同一個 seq 只收一次（QoS 1 可能重送）
CREATE UNIQUE INDEX IF NOT EXISTS uq_telemetry_device_seq ON telemetry (device_id, seq);
