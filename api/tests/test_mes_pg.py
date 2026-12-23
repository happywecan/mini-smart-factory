"""MES 在「真的 PostgreSQL」上的整合測試：交易、FOR UPDATE 鎖、並發競爭。

假資料庫（FakeMes）測不到這些，所以另外放這裡。會 TRUNCATE fab_lot* 表，因此只在明確指定的測試資料庫上執行：

    $env:MES_PG_TEST_DB = "fab_verify"      # 名稱必須以 _verify 或 _test 結尾；該庫要先套用 002、003
    .venv\\Scripts\\python -m pytest api/tests/test_mes_pg.py -v
"""
import os
import threading

import pytest

DB = os.getenv("MES_PG_TEST_DB", "")
pytestmark = pytest.mark.skipif(
    not DB.endswith(("_verify", "_test")), reason="未設定 MES_PG_TEST_DB（需以 _verify / _test 結尾）"
)


@pytest.fixture
def repo(monkeypatch):
    monkeypatch.setenv("POSTGRES_DB", DB)
    from api.db import create_pool
    from api.mes import MesRepository

    pool = create_pool()
    pool.open(wait=True, timeout=5)
    with pool.connection() as c:
        c.execute("TRUNCATE fab_lot_event, fab_lot_history, fab_lot RESTART IDENTITY")
    yield MesRepository(pool)
    pool.close()


def new_lot(repo, hot=0):
    return repo.release_lot("A100", hot, 24)["lot_id"]


def race(fns):
    """同時放行多個執行緒，回傳每個的 (成功?, 結果或例外)。"""
    gate, out = threading.Barrier(len(fns)), [None] * len(fns)

    def run(i, fn):
        gate.wait()
        try:
            out[i] = (True, fn())
        except Exception as e:  # noqa: BLE001
            out[i] = (False, e)

    ts = [threading.Thread(target=run, args=(i, f)) for i, f in enumerate(fns)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    return out


def test_full_lifecycle_through_all_steps(repo):
    """走完整條重入式路徑：LITHO 出現兩次，第二次造訪是新的 step_seq，不是覆寫第一次。"""
    lot = new_lot(repo)
    path = [("CLEAN", "CLEAN-01"), ("LITHO", "LITHO-01"), ("ETCH", "ETCH-01"),
            ("LITHO", "LITHO-02"), ("DEP", "DEP-01"), ("INSPECT", "INSPECT-01")]
    for seq, (step, tool) in enumerate(path, start=1):
        row = repo.wip(None, None, None, 10)[0]
        assert row["step_name"] == step and row["lot_state"] == "QUEUE"
        repo.track_in(lot, tool)
        assert repo.wip(None, None, None, 10)[0]["lot_state"] == "RUN"
        res = repo.track_out(lot)
        assert res["next_step"] == (path[seq][0] if seq < len(path) else None)
    assert res["status"] == "DONE" and res["next_step"] is None
    assert repo.wip(None, None, None, 10) == []
    assert [e["event"] for e in repo.lot_events(lot)] == ["RELEASE"] + ["TRACK_IN", "TRACK_OUT"] * len(path)
    assert repo.get_lot(lot)["finish_ts"] is not None
    hist = repo.lot_history(lot)
    assert [(h["step_seq"], h["step_name"]) for h in hist] == [(i, n) for i, (n, _) in enumerate(path, 1)]
    assert [h["tool_id"] for h in hist if h["step_name"] == "LITHO"] == ["LITHO-01", "LITHO-02"]


def test_reentrant_lot_does_not_free_or_hold_the_first_visit_tool(repo):
    """第二次造訪 LITHO 時，第一次造訪用過的機台已經釋放，別的 lot 可以立刻用。"""
    a, b = new_lot(repo), new_lot(repo)
    for tool in ("CLEAN-01", "LITHO-01", "ETCH-01"):
        repo.track_in(a, tool)
        repo.track_out(a)
    repo.track_in(b, "CLEAN-01")        # b 還在第一站，用同一台 CLEAN，不受影響
    repo.track_out(b)
    repo.track_in(b, "LITHO-01")        # a 第一次造訪用過 LITHO-01，現在已釋放，b 可以用
    with pytest.raises(Exception):
        repo.track_in(a, "LITHO-01")    # a 第二次造訪 LITHO：LITHO-01 被 b 占用，必須被擋
    repo.track_in(a, "LITHO-02")        # 換另一台就可以


def test_two_lots_racing_for_one_tool_only_one_wins(repo):
    a, b = new_lot(repo), new_lot(repo)
    for _ in range(5):  # 重複多次，降低「剛好沒撞上」的機率
        r = race([lambda: repo.track_in(a, "CLEAN-01"), lambda: repo.track_in(b, "CLEAN-01")])
        wins = [ok for ok, _ in r]
        assert wins.count(True) == 1, r
        loser = next(x for ok, x in r if not ok)
        assert getattr(loser, "status", None) == 409 and "busy" in loser.detail
        winner = a if r[0][0] else b
        repo.track_out(winner)  # 清場，進入下一輪
        with repo.pool.connection() as c:
            c.execute("UPDATE fab_lot_history SET tool_id=NULL, track_in_ts=NULL, track_out_ts=NULL "
                      "WHERE lot_id=%s AND step_seq=1", (winner,))
            c.execute("DELETE FROM fab_lot_history WHERE lot_id=%s AND step_seq=2", (winner,))
            c.execute("DELETE FROM fab_lot_event WHERE lot_id=%s AND event<>'RELEASE'", (winner,))
        a, b = winner if winner == a else a, winner if winner == b else b


def test_same_lot_double_track_in_only_one_succeeds(repo):
    lot = new_lot(repo)
    r = race([lambda: repo.track_in(lot, "CLEAN-01"), lambda: repo.track_in(lot, "CLEAN-02")])
    assert [ok for ok, _ in r].count(True) == 1
    with repo.pool.connection() as c:
        n = c.execute("SELECT count(*) AS n FROM fab_lot_history WHERE lot_id=%s AND track_in_ts IS NOT NULL",
                      (lot,)).fetchone()["n"]
    assert n == 1
    assert [e["event"] for e in repo.lot_events(lot)].count("TRACK_IN") == 1


def test_concurrent_track_out_does_not_double_advance(repo):
    lot = new_lot(repo)
    repo.track_in(lot, "CLEAN-01")
    r = race([lambda: repo.track_out(lot)] * 4)
    assert [ok for ok, _ in r].count(True) == 1
    with repo.pool.connection() as c:
        steps = c.execute("SELECT count(*) AS n FROM fab_lot_history WHERE lot_id=%s", (lot,)).fetchone()["n"]
    assert steps == 2  # CLEAN 完成 + 剛到達 LITHO，沒有被重複推進


def test_hold_blocks_track_in_but_allows_track_out(repo):
    lot = new_lot(repo)
    repo.hold(lot, "particle")
    with pytest.raises(Exception) as e:
        repo.track_in(lot, "CLEAN-01")
    assert e.value.status == 409 and "hold" in e.value.detail
    repo.release_hold(lot, "ok")
    repo.track_in(lot, "CLEAN-01")
    repo.hold(lot, "late hold")
    assert repo.track_out(lot)["next_step"] == "LITHO"


def test_failed_operation_rolls_back_completely(repo):
    lot = new_lot(repo)
    before = len(repo.lot_events(lot))
    with pytest.raises(Exception):
        repo.track_in(lot, "LITHO-01")  # 站別不符 → 409
    with repo.pool.connection() as c:
        row = c.execute("SELECT tool_id, track_in_ts FROM fab_lot_history WHERE lot_id=%s", (lot,)).fetchone()
    assert row["tool_id"] is None and row["track_in_ts"] is None and len(repo.lot_events(lot)) == before
