"""分析腳本的自我檢查：模擬器若寫錯，這些「物理定律」會先抓到。"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "analysis"))
import experiment as ex  # noqa: E402
import simulator as sim  # noqa: E402


def test_littles_law_holds():
    """L = λW。兩邊來自同一份紀錄，只檢查統計計算一致；漏單由 check_conservation 抓。"""
    for ia in (30.0, 27.0):
        assert abs(ex.littles_law(ia)["gap_pct"]) < 1.0


@pytest.mark.parametrize("rule", ["fifo", "spt", "cr"])
def test_lots_are_conserved(rule):
    fab = sim.simulate(rule, ex.DAYS, 1, 25.0)
    c = sim.check_conservation(fab)
    assert c["shipped"] > 0 and c["queued"] + c["running"] > 0
    assert c["released"] == c["shipped"] + c["queued"] + c["running"]


def _lose_one_lot(monkeypatch):
    original = sim.Fab.enqueue

    def enqueue(self, lot):
        if lot.lot_id == "L00500" and lot.step == 2:
            return  # 故意弄丟：不放進任何排隊區
        original(self, lot)

    monkeypatch.setattr(sim.Fab, "enqueue", enqueue)


def test_conservation_catches_a_lost_lot(monkeypatch):
    _lose_one_lot(monkeypatch)
    with pytest.raises(RuntimeError, match="不守恆"):
        sim.simulate("fifo", ex.DAYS, 1, 27.0)


def test_littles_law_alone_misses_a_lost_lot(monkeypatch):
    """說明為什麼需要漏單檢查：同一個錯誤，Little's Law 照樣通過。"""
    _lose_one_lot(monkeypatch)
    monkeypatch.setattr(sim, "check_conservation", lambda fab: {})
    assert abs(ex.littles_law(27.0)["gap_pct"]) < 1.0


def test_conservation_catches_a_duplicated_lot():
    fab = sim.simulate("fifo", ex.DAYS, 1, 25.0)
    st = next(s for s in fab.stations if s.waiting)
    st.waiting.append(st.waiting[0])
    with pytest.raises(RuntimeError):
        sim.check_conservation(fab)


def test_conservation_catches_a_lot_missing_from_the_records():
    fab = sim.simulate("fifo", ex.DAYS, 1, 27.0)
    fab.lots.pop(100)
    with pytest.raises(RuntimeError, match="紀錄"):
        sim.check_conservation(fab)


def test_bottleneck_is_litho(tmp_path):
    sim.export(sim.simulate("fifo", 14, 1, 27.0), tmp_path)
    b = ex.bottleneck(tmp_path)
    assert b.utilization.idxmax() == "LITHO"
    assert b.avg_queue_min.idxmax() == "LITHO"
    # 紙上利用率（排隊論）也要指向同一站
    theory = ex.theory_util(27.0)
    assert max(theory, key=theory.get) == "LITHO"


def test_unfinished_lots_are_counted_not_dropped():
    """重載下 SPT 會讓長工時 lot 一直等；這些 lot 必須算進 cycle time，不能被丟掉。"""
    fab = sim.simulate("spt", ex.DAYS, 1, 25.0)
    m = ex.metrics(fab)
    assert m["unfinished"] > 0
    stuck = [l for l in ex.window_lots(fab) if l.finish is None]
    assert m["ct_max_h"] >= max((fab.horizon - l.release) / 60 for l in stuck) - 1e-9
    assert m["late_rate"] > 0


def test_extra_tool_at_bottleneck_helps_more_than_elsewhere():
    def ct(extra):
        stations = [(n, c + (n == extra)) for n, c in sim.STATIONS]
        # 單一 seed 太吵（非瓶頸站的增益會隨機忽大忽小），取 5 個 seed 平均
        return sum(ex.metrics(sim.simulate("fifo", ex.DAYS, s, 27.0, stations))["ct_mean_h"] for s in range(1, 6)) / 5

    base = ct(None)
    gains = {n: base - ct(n) for n, _ in sim.STATIONS}
    assert max(gains, key=gains.get) == "LITHO"
    assert gains["LITHO"] > 3 * max(v for n, v in gains.items() if n != "LITHO")


def test_due_spread_changes_only_due_dates():
    a = sim.simulate("fifo", 5, 3, 27.0)
    old = sim.DUE_SPREAD
    sim.DUE_SPREAD = 0.6
    try:
        b = sim.simulate("fifo", 5, 3, 27.0)
    finally:
        sim.DUE_SPREAD = old
    assert [(l.lot_id, l.release, l.priority) for l in a.lots] == [(l.lot_id, l.release, l.priority) for l in b.lots]
    assert [l.finish for l in a.lots] == [l.finish for l in b.lots]  # FIFO 不看交期，完工時間不變
    assert [l.due for l in a.lots] != [l.due for l in b.lots]
