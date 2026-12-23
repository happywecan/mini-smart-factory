"""
匯出報表資料：給 Excel VBA 班報與 Power BI 用的 CSV。兩者都不直接連資料庫，只吃這裡產生的檔案。

  fab/export/shift/     VBA 班報的輸入（vba/ShiftReport.bas 讀這個資料夾）
  fab/export/powerbi/   Power BI 的星狀結構（維度表 + 事實表）

資料來源：
  預設   DuckDB 載入模擬器 CSV（fab/reports/base_run），不需要 Docker
  --pg   PostgreSQL 的同名 view / 資料表（需先 load_pg.py）

用法：.venv\\Scripts\\python fab/export_reports.py [--pg] [--data fab/reports/base_run] [--out fab/export]
"""
from __future__ import annotations

import argparse
import csv
import os
import sys
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# 摘要表：每個指標一列。SQL 全部只讀白名單 view，與 Agent 用的是同一批資料來源
SUMMARY = [
    ("完工 lot 數", "SELECT count(*) FROM v_fab_lot_cycle", "int"),
    ("線上 lot 數 (WIP)", "SELECT count(*) FROM v_fab_wip", "int"),
    ("平均 cycle time (小時)", "SELECT avg(cycle_hours) FROM v_fab_lot_cycle", "hours"),
    ("平均排隊時間 (小時)", "SELECT avg(queue_hours) FROM v_fab_lot_cycle", "hours"),
    ("逾期率", "SELECT avg(CASE WHEN is_late THEN 1.0 ELSE 0.0 END) FROM v_fab_lot_cycle", "pct"),
    ("Hot lot 平均 cycle time (小時)", "SELECT avg(cycle_hours) FROM v_fab_lot_cycle WHERE priority = 1", "hours"),
    ("瓶頸站（平均排隊最長）", "SELECT step_name FROM v_fab_step_stats ORDER BY avg_queue_min DESC, step_name LIMIT 1", "text"),
    ("瓶頸站平均排隊 (分鐘)", "SELECT max(avg_queue_min) FROM v_fab_step_stats", "minutes"),
    ("利用率最高機台", "SELECT tool_id FROM v_fab_tool_util ORDER BY utilization DESC, tool_id LIMIT 1", "text"),
    ("該機台利用率", "SELECT max(utilization) FROM v_fab_tool_util", "pct"),
]

SHIFT_QUERIES = {
    "wip.csv": "SELECT lot_id, product, priority, step_name, tool_id, lot_state, arrive_ts, due_ts, hold_reason "
               "FROM v_fab_wip ORDER BY priority DESC, arrive_ts",
    "wip_by_step.csv": "SELECT w.step_name, w.queued, w.running FROM v_fab_wip_by_step w "
                       "JOIN fab_station r ON r.step_name = w.step_name ORDER BY r.ord",
    "step_stats.csv": "SELECT step_seq, step_name, lots, avg_queue_min, avg_process_min FROM v_fab_step_stats ORDER BY step_seq",
    "tool_util.csv": "SELECT tool_id, station, prd_hours, sby_hours, udt_hours, sdt_hours, availability, utilization "
                     "FROM v_fab_tool_util ORDER BY tool_id",
    "late_lots.csv": "SELECT lot_id, product, priority, due_ts, finish_ts, cycle_hours, queue_hours, "
                     "(epoch(finish_ts) - epoch(due_ts)) / 3600.0 AS hours_late "
                     "FROM v_fab_lot_cycle WHERE is_late ORDER BY hours_late DESC, lot_id LIMIT 20",
}

POWERBI_QUERIES = {
    "dim_station.csv": "SELECT ord AS step_seq, step_name FROM fab_station ORDER BY ord",
    "dim_tool.csv": "SELECT tool_id, station FROM fab_tool ORDER BY tool_id",
    "dim_lot.csv": "SELECT lot_id, product, priority, release_ts, due_ts, finish_ts, status FROM fab_lot ORDER BY lot_id",
    "fact_lot_step.csv": "SELECT lot_id, step_seq, step_name, tool_id, arrive_ts, track_in_ts, track_out_ts, "
                         "(epoch(track_in_ts) - epoch(arrive_ts)) / 60.0 AS queue_min, "
                         "(epoch(track_out_ts) - epoch(track_in_ts)) / 60.0 AS process_min "
                         "FROM fab_lot_history ORDER BY lot_id, step_seq",
    "fact_tool_state.csv": "SELECT tool_id, station, state, start_ts, end_ts, "
                           "(epoch(end_ts) - epoch(start_ts)) / 3600.0 AS hours FROM fab_tool_state ORDER BY tool_id, start_ts",
}


def fmt(v):
    if v is None:
        return ""
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, datetime):  # Excel / Power BI 都能直接辨識；一律 UTC，欄名 / 文件註明
        return v.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, (float, Decimal)):
        return f"{float(v):.6g}" if abs(float(v)) < 1e-3 and v != 0 else f"{float(v):.6f}".rstrip("0").rstrip(".")
    return str(v)


class Source:
    def __init__(self, pg: bool, data: Path):
        self.pg = pg
        if pg:
            import psycopg

            self.con = psycopg.connect(
                f"host={os.getenv('POSTGRES_HOST', 'localhost')} port={os.getenv('POSTGRES_PORT', '5432')} "
                f"user={os.getenv('POSTGRES_USER', 'factory')} password={os.getenv('POSTGRES_PASSWORD', 'factory_dev')} "
                f"dbname={os.getenv('POSTGRES_DB', 'factory')}")
        else:
            from agent.testdb import make_duck

            self.con = make_duck(data)

    def query(self, sql: str):
        if self.pg:
            # PostgreSQL 沒有 epoch(x)，改寫成 extract(epoch from x)
            import re

            sql = re.sub(r"epoch\((\w+)\)", r"extract(epoch from \1)", sql)
            with self.con.cursor() as cur:
                cur.execute(sql)
                return [d.name for d in cur.description], cur.fetchall()
        cur = self.con.execute(sql)
        return [d[0] for d in cur.description], cur.fetchall()


def write_csv(path: Path, cols, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as f:  # BOM：Excel 才會正確辨識 UTF-8 中文
        w = csv.writer(f)
        w.writerow(cols)
        w.writerows([[fmt(v) for v in r] for r in rows])


def export(src: Source, out: Path) -> dict:
    counts = {}
    for name, sql in SHIFT_QUERIES.items():
        cols, rows = src.query(sql)
        write_csv(out / "shift" / name, cols, rows)
        counts[f"shift/{name}"] = len(rows)
    summary = []
    for label, sql, kind in SUMMARY:
        v = src.query(sql)[1][0][0]
        summary.append((label, fmt(v), kind))
    write_csv(out / "shift" / "summary.csv", ["metric", "value", "kind"], summary)
    counts["shift/summary.csv"] = len(summary)
    for name, sql in POWERBI_QUERIES.items():
        cols, rows = src.query(sql)
        write_csv(out / "powerbi" / name, cols, rows)
        counts[f"powerbi/{name}"] = len(rows)
    runs = ROOT / "fab" / "reports" / "rule_comparison_runs.csv"
    if runs.exists():  # 派工規則實驗的逐次結果，Power BI 可畫第三頁
        (out / "powerbi" / "fact_rule_runs.csv").write_bytes(runs.read_bytes())
        counts["powerbi/fact_rule_runs.csv"] = sum(1 for _ in runs.open(encoding="utf-8")) - 1
    return counts


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pg", action="store_true")
    ap.add_argument("--data", type=Path, default=ROOT / "fab" / "reports" / "base_run")
    ap.add_argument("--out", type=Path, default=ROOT / "fab" / "export")
    a = ap.parse_args()
    counts = export(Source(a.pg, a.data), a.out)
    sys.stdout.reconfigure(encoding="utf-8")
    for k, v in counts.items():
        print(f"{k:34s}{v:>8d} 列")
    print(f"→ {a.out}")


if __name__ == "__main__":
    main()
