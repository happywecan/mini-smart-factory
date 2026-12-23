"""
把 fab/simulator.py 產生的 CSV 載入 PostgreSQL（先清空 fab_* 表再載入，可重複執行）。

用法：python fab/load_pg.py fab/out/fifo
"""
import argparse
import os
from pathlib import Path

import psycopg
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

# (表名, CSV 檔, 欄位對應：CSV 欄位 → 表欄位)
TABLES = [
    ("fab_lot", "lots.csv", "lot_id, product, priority, release_ts, due_ts, finish_ts, status"),
    ("fab_lot_history", "lot_history.csv",
     "lot_id, step_seq, step_name, tool_id, arrive_ts, track_in_ts, track_out_ts"),
    ("fab_tool_state", "tool_state.csv", "tool_id, station, state, start_ts, end_ts"),
]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("csv_dir", type=Path)
    a = ap.parse_args()

    conn_str = (
        f"host={os.getenv('POSTGRES_HOST', 'localhost')} port={os.getenv('POSTGRES_PORT', '5432')} "
        f"user={os.getenv('POSTGRES_USER', 'factory')} password={os.getenv('POSTGRES_PASSWORD', 'factory_dev')} "
        f"dbname={os.getenv('POSTGRES_DB', 'factory')}"
    )
    with psycopg.connect(conn_str) as conn, conn.cursor() as cur:
        cur.execute("TRUNCATE fab_lot_event, fab_tool_state, fab_lot_history, fab_lot")
        for table, fname, cols in TABLES:
            # CSV 的空字串代表 NULL
            with cur.copy(f"COPY {table} ({cols}) FROM STDIN WITH (FORMAT csv, HEADER true)") as cp:
                cp.write((a.csv_dir / fname).read_bytes())
            cur.execute(f"SELECT count(*) FROM {table}")
            print(f"[load] {table}: {cur.fetchone()[0]} 筆")
        # 派工規則實驗結果（選用；需先套用 db/init/006_powerbi_views.sql）
        runs = ROOT / "fab" / "reports" / "rule_comparison_runs.csv"
        cur.execute("SELECT to_regclass('fab_rule_runs')")
        if runs.exists() and cur.fetchone()[0] is not None:
            cur.execute("TRUNCATE fab_rule_runs")
            with cur.copy("COPY fab_rule_runs FROM STDIN WITH (FORMAT csv, HEADER true)") as cp:
                cp.write(runs.read_bytes())
            cur.execute("SELECT count(*) FROM fab_rule_runs")
            print(f"[load] fab_rule_runs: {cur.fetchone()[0]} 筆")


if __name__ == "__main__":
    main()
