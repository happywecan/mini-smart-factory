"""
資料庫存取層：連線池 + 查詢。SQL 都放在這裡，main.py 只處理 HTTP。

設定（環境變數或專案根目錄的 .env）：
  POSTGRES_HOST, POSTGRES_PORT, POSTGRES_USER, POSTGRES_PASSWORD, POSTGRES_DB
"""
import os
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

load_dotenv(Path(__file__).resolve().parent.parent / ".env")

COLUMNS = "device_id, line_id, seq, ts, received_at, current_a, rpm, temperature_c, status"


def create_pool() -> ConnectionPool:
    """建立連線池（尚未開啟，由 FastAPI 的 lifespan 負責開關）。"""
    conninfo = make_conninfo(
        host=os.getenv("POSTGRES_HOST", "localhost"),
        port=os.getenv("POSTGRES_PORT", "5432"),
        user=os.getenv("POSTGRES_USER", "factory"),
        password=os.getenv("POSTGRES_PASSWORD", "factory_dev"),
        dbname=os.getenv("POSTGRES_DB", "factory"),
        connect_timeout=3,
    )
    return ConnectionPool(
        conninfo,
        min_size=1,
        max_size=5,
        timeout=3,  # 拿不到連線最多等 3 秒，不讓請求無限卡住
        check=ConnectionPool.check_connection,  # DB 重啟後自動丟掉壞掉的連線
        kwargs={"row_factory": dict_row, "autocommit": True},
        open=False,
    )


class TelemetryRepository:
    def __init__(self, pool: ConnectionPool):
        self.pool = pool

    def _fetch(self, sql: str, params: dict | None = None) -> list[dict]:
        with self.pool.connection() as conn:
            return conn.execute(sql, params).fetchall()

    def ping(self) -> None:
        self._fetch("SELECT 1")

    def list_devices(self) -> list[dict]:
        # last_seen 用 received_at（伺服器時間）：設備的時鐘不一定準
        return self._fetch(
            """
            SELECT device_id,
                   (array_agg(line_id ORDER BY received_at DESC))[1] AS line_id,
                   max(received_at) AS last_seen
            FROM telemetry
            GROUP BY device_id
            ORDER BY device_id
            """
        )

    def device_exists(self, device_id: str) -> bool:
        rows = self._fetch(
            "SELECT 1 FROM telemetry WHERE device_id = %(device_id)s LIMIT 1",
            {"device_id": device_id},
        )
        return bool(rows)

    def latest(self, device_id: str) -> dict | None:
        rows = self._fetch(
            f"SELECT {COLUMNS} FROM telemetry WHERE device_id = %(device_id)s "
            "ORDER BY ts DESC LIMIT 1",
            {"device_id": device_id},
        )
        return rows[0] if rows else None

    def telemetry(
        self,
        device_id: str,
        start: datetime | None,
        end: datetime | None,
        limit: int,
    ) -> list[dict]:
        """時間區間查詢（含頭尾），新的在前。"""
        conditions = ["device_id = %(device_id)s"]
        if start is not None:
            conditions.append("ts >= %(start)s")
        if end is not None:
            conditions.append("ts <= %(end)s")

        # 組進字串的只有上面寫死的條件，使用者輸入一律走參數
        return self._fetch(
            f"SELECT {COLUMNS} FROM telemetry WHERE {' AND '.join(conditions)} "
            "ORDER BY ts DESC LIMIT %(limit)s",
            {"device_id": device_id, "start": start, "end": end, "limit": limit},
        )
