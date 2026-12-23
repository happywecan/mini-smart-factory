"""
用 DuckDB 把模擬器的 CSV + 專案的 schema/view SQL 載成一個記憶體資料庫，供評估與測試使用。

這是 PostgreSQL 的「替身」：DuckDB 的 SQL 與 PostgreSQL 高度相容，但不是同一個引擎。
所以這裡驗證的是「SQL 邏輯與結果」，不是「在 PostgreSQL 上一定能跑」。
在 Docker 的 PostgreSQL 可用之前，這是唯一可行的驗證方式；PG 可用後應再跑一次（見 agent/README.md）。
"""
from __future__ import annotations

from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parent.parent


def make_duck(csv_dir: Path) -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.execute("SET TimeZone='UTC'")
    schema = (ROOT / "db/init/002_fab_schema.sql").read_text(encoding="utf-8")
    schema = schema.replace("BIGSERIAL", "BIGINT")  # DuckDB 沒有 SERIAL 型別；其他語法相容
    con.execute(schema)
    con.execute((ROOT / "db/init/003_fab_views.sql").read_text(encoding="utf-8"))
    for table, name in [("fab_lot", "lots"), ("fab_lot_history", "lot_history"), ("fab_tool_state", "tool_state")]:
        con.execute(f"COPY {table} ({_cols(name)}) FROM '{(csv_dir / (name + '.csv')).as_posix()}' (HEADER true, NULLSTR '')")
    return con


def _cols(name: str) -> str:
    return {
        "lots": "lot_id, product, priority, release_ts, due_ts, finish_ts, status",
        "lot_history": "lot_id, step_seq, step_name, tool_id, arrive_ts, track_in_ts, track_out_ts",
        "tool_state": "tool_id, station, state, start_ts, end_ts",
    }[name]
