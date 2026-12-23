"""模擬器的不變條件：不管派工規則，MES 資料都必須自洽。"""
import sys
from collections import defaultdict
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import simulator as sim  # noqa: E402

DAYS = 5


@pytest.fixture(scope="module", params=["fifo", "spt", "cr"])
def fab(request):
    return sim.simulate(request.param, DAYS, seed=3, interarrival=27.0)


def test_finished_lots_visit_every_step_in_order(fab):
    by_lot = defaultdict(list)
    for r in fab.history:
        by_lot[r["lot_id"]].append(r)
    for lot in fab.lots:
        rows = sorted(by_lot[lot.lot_id], key=lambda r: r["step_seq"])
        if lot.finish is not None:
            assert [r["step_name"] for r in rows] == [s[0] for s in sim.ROUTE]
            assert all(r["track_out"] is not None for r in rows)
        else:
            assert rows[-1]["track_out"] is None  # WIP：最後一筆還沒出站


def test_times_are_monotonic(fab):
    for r in fab.history:
        if r["track_in"] is not None:
            assert r["arrive"] <= r["track_in"] < r["track_out"]


def test_lot_moves_forward_in_time(fab):
    by_lot = defaultdict(list)
    for r in fab.history:
        if r["track_out"] is not None:
            by_lot[r["lot_id"]].append(r)
    for rows in by_lot.values():
        rows.sort(key=lambda r: r["step_seq"])
        for a, b in zip(rows, rows[1:]):
            assert a["track_out"] == b["arrive"]  # 出站即到下一站，沒有搬運時間


def test_a_tool_never_runs_two_lots_at_once(fab):
    runs = defaultdict(list)
    for r in fab.history:
        if r["track_in"] is not None:
            runs[r["tool_id"]].append((r["track_in"], r["track_out"]))
    for intervals in runs.values():
        intervals.sort()
        for (_, end), (start, _) in zip(intervals, intervals[1:]):
            assert end <= start


def test_tool_state_intervals_do_not_overlap(fab):
    by_tool = defaultdict(list)
    for r in fab.tool_state:
        by_tool[r["tool_id"]].append((r["start"], r["end"]))
    for intervals in by_tool.values():
        intervals.sort()
        for (_, end), (start, _) in zip(intervals, intervals[1:]):
            assert end <= start + 1e-9


def test_prd_state_matches_lot_processing_time(fab):
    prd = sum(r["end"] - r["start"] for r in fab.tool_state if r["state"] == "PRD")
    run = sum(r["track_out"] - r["track_in"] for r in fab.history if r["track_in"] is not None)
    assert prd == pytest.approx(run)


def test_same_arrivals_for_every_rule():
    """換派工規則時，投料的 lot 必須完全相同，否則比較不公平。"""
    sigs = []
    for rule in ["fifo", "spt", "cr"]:
        f = sim.simulate(rule, DAYS, seed=3, interarrival=27.0)
        sigs.append([(l.lot_id, l.release, l.due, l.priority) for l in f.lots])
    assert sigs[0] == sigs[1] == sigs[2]


def test_deterministic_with_same_seed():
    a = sim.simulate("fifo", DAYS, seed=9, interarrival=27.0)
    b = sim.simulate("fifo", DAYS, seed=9, interarrival=27.0)
    assert [(l.lot_id, l.finish) for l in a.lots] == [(l.lot_id, l.finish) for l in b.lots]


def test_hot_lots_are_faster_than_normal():
    f = sim.simulate("fifo", 10, seed=3, interarrival=27.0)
    done = [l for l in f.lots if l.finish is not None]
    hot = [l.finish - l.release for l in done if l.priority == 1]
    normal = [l.finish - l.release for l in done if l.priority == 0]
    assert hot and normal
    assert sum(hot) / len(hot) < sum(normal) / len(normal)
