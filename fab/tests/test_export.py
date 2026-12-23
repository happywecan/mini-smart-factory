"""匯出報表的檢查：VBA 班報與 Power BI 吃的 CSV 必須與 view 一致、關聯鍵必須完整。"""
import csv
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "fab"))
import export_reports as ex  # noqa: E402
from agent.testdb import make_duck  # noqa: E402

DATA = ROOT / "fab" / "reports" / "base_run"
pytestmark = pytest.mark.skipif(not DATA.exists(), reason="先執行 fab/analysis/experiment.py")


@pytest.fixture(scope="module")
def out(tmp_path_factory):
    d = tmp_path_factory.mktemp("export")
    src = ex.Source(False, DATA)
    ex.export(src, d)
    return d, src


def read(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def test_shift_files_match_views(out):
    d, src = out
    assert len(read(d / "shift/wip.csv")) == src.query("SELECT count(*) FROM v_fab_wip")[1][0][0]
    assert len(read(d / "shift/tool_util.csv")) == 10
    assert [r["step_name"] for r in read(d / "shift/step_stats.csv")] == ["CLEAN", "LITHO", "ETCH", "DEP", "INSPECT"]
    assert [r["step_name"] for r in read(d / "shift/wip_by_step.csv")] == ["CLEAN", "LITHO", "ETCH", "DEP", "INSPECT"]


def test_summary_numbers_match_direct_queries(out):
    d, src = out
    s = {r["metric"]: r for r in read(d / "shift/summary.csv")}
    assert int(s["完工 lot 數"]["value"]) == src.query("SELECT count(*) FROM v_fab_lot_cycle")[1][0][0]
    assert s["瓶頸站（平均排隊最長）"]["value"] == "LITHO"
    assert float(s["逾期率"]["value"]) == pytest.approx(
        src.query("SELECT avg(CASE WHEN is_late THEN 1.0 ELSE 0.0 END) FROM v_fab_lot_cycle")[1][0][0], abs=1e-6)
    assert {r["kind"] for r in s.values()} <= {"int", "hours", "pct", "text", "minutes"}  # VBA 的 Select Case 只認這些


def test_late_lots_sorted_by_lateness_and_really_late(out):
    d, _ = out
    rows = read(d / "shift/late_lots.csv")
    late = [float(r["hours_late"]) for r in rows]
    assert late == sorted(late, reverse=True) and all(x > 0 for x in late) and len(rows) == 20


def test_vba_column_names_exist_in_csv(out):
    """VBA 用欄名找欄位（avg_queue_min、utilization、step_name…）；CSV 改欄名會讓巨集靜默失效。"""
    d, _ = out
    vba = (ROOT / "vba" / "ShiftReport.bas").read_text(encoding="cp950")  # VBA 匯入用系統字碼頁（繁中 = Big5），檔案必須是 cp950
    steps = read(d / "shift/step_stats.csv")[0]
    util = read(d / "shift/tool_util.csv")[0]
    assert '"avg_queue_min"' in vba and "avg_queue_min" in steps
    assert '"utilization"' in vba and "utilization" in util


def test_powerbi_star_schema_keys_are_complete(out):
    d, _ = out
    p = d / "powerbi"
    stations = {r["step_name"] for r in read(p / "dim_station.csv")}
    tools = {r["tool_id"]: r["station"] for r in read(p / "dim_tool.csv")}
    lots = [r["lot_id"] for r in read(p / "dim_lot.csv")]
    assert len(lots) == len(set(lots))                                   # 維度表主鍵唯一
    steps = read(p / "fact_lot_step.csv")
    assert {r["lot_id"] for r in steps} <= set(lots)                     # 事實表的外鍵都找得到維度
    assert {r["step_name"] for r in steps} <= stations
    assert {r["tool_id"] for r in steps if r["tool_id"]} <= set(tools)
    states = read(p / "fact_tool_state.csv")
    assert {r["tool_id"] for r in states} <= set(tools)
    assert set(tools.values()) <= stations
    assert all(float(r["hours"]) > 0 for r in states)


def test_powerbi_rule_runs_have_columns_used_by_dax(out):
    d, _ = out
    cols = set(read(d / "powerbi/fact_rule_runs.csv")[0])
    dax = (ROOT / "powerbi" / "measures.dax").read_text(encoding="utf-8")
    for c in ["ct_mean_h", "ct_p95_h", "late_rate", "unfinished", "rule", "load"]:
        assert c in cols and c in dax


def test_dax_uses_only_exported_columns(out):
    import re

    d, _ = out
    schema = {f.stem: set(read(f)[0]) for f in (d / "powerbi").glob("*.csv")}
    dax = (ROOT / "powerbi" / "measures.dax").read_text(encoding="utf-8")
    for table, col in re.findall(r"\b(dim_\w+|fact_\w+)\[(\w+)\]", dax):
        assert table in schema and col in schema[table], f"{table}[{col}]"
