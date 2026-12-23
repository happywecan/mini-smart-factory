"""minifab 情境的檢查：投料吻合公布的產出量、批次要湊滿 3 個 lot、解讀 A 會過載。"""
import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "minifab_sim", Path(__file__).resolve().parents[1] / "calibration" / "minifab_sim.py")
mf = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mf)


def test_outs_match_release_rate_and_published_counts():
    r = mf.run(seed=1, years=3, occupancy="C", travel=True)
    # 公布：9 年平均 Pa 23934 lots → 每年約 2659；這裡 2 年（暖機 1 年後）
    assert r["Pa wafer"]["n_done"] == pytest.approx(2 * 365 * 7.28571, rel=0.01)
    assert r["T_wafer"]["n_done"] == pytest.approx(2 * 365 * 0.42857, rel=0.05)


def test_bottleneck_is_me_and_utilization_matches_published_load():
    r = mf.run(seed=1, years=3, occupancy="C", travel=True)
    assert max(r["util"], key=r["util"].get) == "Me"
    assert r["util"]["Me"] == pytest.approx(0.913, abs=0.03)   # 公布：最大投料率的 91.3%


def test_interpretation_A_overloads_the_bottleneck():
    r = mf.run(seed=1, years=2, occupancy="A", travel=True)
    assert r["unfinished"] > 1000                               # 載入/卸載全佔機台 → 125% 負載，lot 一直堆積


def test_batch_machine_waits_for_three_lots():
    import simpy
    env = simpy.Environment()
    fab = mf.MiniFab(env, 1, "B", travel=False)
    for i in range(2):
        l = mf.Lot(f"x{i}", "Pa wafer", 0.0); fab.lots.append(l); fab.enqueue(l)
    assert fab.next_job("Ma&b") is None                          # 只有 2 個 lot，S1 批次機台不能開工
    l = mf.Lot("x2", "Pa wafer", 0.0); fab.lots.append(l); fab.enqueue(l)
    key, lots = fab.next_job("Ma&b")
    assert key[0] == "S1" and len(lots) == 3


def test_operators_with_literal_fractions_and_no_breaks_barely_change_results():
    base = mf.run(seed=1, years=3, occupancy="C", travel=True)
    ops = mf.run(seed=1, years=3, occupancy="C", travel=True, operators="literal", mt1_for_pm=False, breaks=False)
    assert ops["Pa wafer"]["ct_days"] == pytest.approx(base["Pa wafer"]["ct_days"], rel=0.05)
    assert ops["op_util"]["PO1"] < 0.05                         # 字面比例下操作員幾乎不被佔用


def test_operator_breaks_plus_mt1_destabilize_the_near_saturated_bottleneck():
    r = mf.run(seed=1, years=3, occupancy="C", travel=True, operators="literal")
    assert r["unfinished"] > 500                                # 瓶頸只有約 4% 餘裕，休息 + 等 MT1 就會堆積
