"""即時展示模式：不需要資料庫的部分。"""
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import live as lv  # noqa: E402
import simulator as sim  # noqa: E402


def test_small_steps_give_the_same_factory_as_one_long_run():
    """切成小段執行只是「看的方式」不同，工廠發生的事必須完全一樣。"""
    days = 5
    whole = sim.simulate("fifo", days, 1, 27.0)
    live, done = lv.LiveFab(seed=1, interarrival=27.0), {}
    for _ in range(days * 24 * 60 // 5):
        done.update({l.lot_id: l.finish for l in live.advance(5)["finished"]})
    assert done == {l.lot_id: l.finish for l in whole.lots if l.finish is not None}
    assert live.fab.n_released == whole.n_released


def test_every_change_is_reported_once_and_running_lots_are_marked():
    live = lv.LiveFab(seed=2)
    new, finished, completed = [], [], []
    for _ in range(600):
        ch = live.advance(5)
        new += [l.lot_id for l in ch["new"]]
        finished += [l.lot_id for l in ch["finished"]]
        completed += [s[:2] for s in ch["steps"] if s[6] is not None]
        running = {s[0]: s[3] for s in ch["steps"] if s[5] is not None and s[6] is None}
        assert running == {lot: tool for tool, _, state, _, lot in ch["tools"] if state == "PRD"}
        assert all(state in ("PRD", "SBY", "UDT", "SDT") and (lot is not None) == (state == "PRD")
                   for _, _, state, _, lot in ch["tools"])
    assert len(new) == len(set(new)) and len(finished) == len(set(finished)) and len(completed) == len(set(completed))
    assert len(new) == live.fab.n_released and len(finished) == live.fab.n_shipped > 50


def test_memory_does_not_grow_with_finished_lots():
    live = lv.LiveFab(seed=1)
    live.advance(10 * 24 * 60)
    assert all(l.finish is None for l in live.fab.lots) and not live.fab.history and not live.fab.tool_state


@pytest.mark.parametrize("name", ["factory", "fab_verify", "factory_live2"])
def test_refuses_to_clear_other_databases(name, monkeypatch):
    monkeypatch.setattr(lv, "connect", lambda *a, **k: pytest.fail("不該連線"))
    with pytest.raises(SystemExit):
        lv.prepare(name)


def test_board_shows_every_lot_exactly_once():
    live = lv.LiveFab(seed=48)
    live.advance(3000)
    for _ in range(200):
        live.advance(5)
        s = lv.snapshot(live, 5, {"done24": 0, "late": 0.0, "avg": {}})
        shown = [i for st in s["stations"] for i in st["queue"]] + [t["lot"] for t in s["tools"] if t["lot"]]
        assert len(shown) == len(set(shown)) == s["wip"] == live.fab.n_released - live.fab.n_shipped
        assert set(shown) == set(s["lots"]) and len(s["tools"]) == 10


def test_board_serves_page_and_state_read_only():
    live, board = lv.LiveFab(seed=1), lv.Board()
    live.advance(600)
    board.add(lv.snapshot(live, 5, {"done24": 3, "late": 0.1, "avg": {"LITHO": 7.0}}))
    server = board.serve("127.0.0.1", 0)
    url = f"http://127.0.0.1:{server.server_port}"
    try:
        assert "模擬資料，非真實產線" in urllib.request.urlopen(url + "/").read().decode()
        assert json.load(urllib.request.urlopen(url + "/state"))["snaps"][0]["m"] == 600
        for path, data in (("/live.py", None), ("/state", b"x")):
            with pytest.raises(urllib.error.HTTPError):
                urllib.request.urlopen(url + path, data)
    finally:
        server.shutdown()
