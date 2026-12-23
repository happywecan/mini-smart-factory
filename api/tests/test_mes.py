"""
MES 端點測試。不需要資料庫：
  - 規則層：直接測 check_*() 純函式
  - HTTP 層：用記憶體版的 FakeMes（同樣呼叫 check_*()）走完整個 lot 生命週期
  - 主檔一致性：SQL 裡的站別與機台必須跟模擬器一致
SQL 本身（交易、鎖）要在真的 PostgreSQL 上驗證，見 fab/README.md。
"""
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from api import mes
from api.main import app

ROOT = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 1, 5, 8, 0, tzinfo=timezone.utc)

ROUTE = ["CLEAN", "LITHO", "ETCH", "LITHO", "DEP", "INSPECT"]
TOOLS = {"CLEAN-01": "CLEAN", "LITHO-01": "LITHO", "LITHO-02": "LITHO", "ETCH-01": "ETCH",
         "DEP-01": "DEP", "INSPECT-01": "INSPECT"}


# ---------------------------------------------------------------- 規則層
def lot(**kw):
    base = {"lot_id": "W1", "status": "WIP", "hold_reason": None}
    return {**base, **kw}


def step(**kw):
    base = {"step_seq": 2, "step_name": "LITHO", "tool_id": None, "track_in_ts": None}
    return {**base, **kw}


@pytest.mark.parametrize(
    "lot_, step_, tool, busy, status",
    [
        (lot(status="DONE"), None, {"station": "LITHO"}, None, 409),
        (lot(hold_reason="particle"), step(), {"station": "LITHO"}, None, 409),
        (lot(), None, {"station": "LITHO"}, None, 409),
        (lot(), step(track_in_ts=NOW, tool_id="LITHO-01"), {"station": "LITHO"}, None, 409),
        (lot(), step(), None, None, 404),
        (lot(), step(), {"station": "ETCH"}, None, 409),          # 機台不屬於這一站
        (lot(), step(), {"station": "LITHO"}, "W9", 409),         # 機台忙碌中
    ],
)
def test_track_in_rejections(lot_, step_, tool, busy, status):
    with pytest.raises(mes.MesError) as e:
        mes.check_track_in(lot_, step_, tool, "LITHO-01", busy)
    assert e.value.status == status


def test_track_in_ok():
    mes.check_track_in(lot(), step(), {"station": "LITHO"}, "LITHO-01", None)


def test_track_out_rules():
    mes.check_track_out(lot(), step(track_in_ts=NOW))
    mes.check_track_out(lot(hold_reason="x"), step(track_in_ts=NOW))  # hold 的 lot 仍可出站
    for bad_lot, bad_step in [(lot(status="DONE"), None), (lot(), None), (lot(), step())]:
        with pytest.raises(mes.MesError):
            mes.check_track_out(bad_lot, bad_step)


def test_hold_and_release_rules():
    mes.check_hold(lot())
    with pytest.raises(mes.MesError):
        mes.check_hold(lot(hold_reason="x"))
    with pytest.raises(mes.MesError):
        mes.check_hold(lot(status="DONE"))
    mes.check_release_hold(lot(hold_reason="x"))
    with pytest.raises(mes.MesError):
        mes.check_release_hold(lot())


# ---------------------------------------------------------------- HTTP 層
class FakeMes:
    """記憶體版 MesRepository：用同樣的 check_*()，所以 HTTP 行為與真實版一致。"""

    def __init__(self):
        self.lots, self.hist, self.events, self.n = {}, {}, [], 0

    def _ev(self, lot_id, event, step_seq=None, tool_id=None, note=None):
        self.events.append({"event_id": len(self.events) + 1, "ts": NOW, "event": event, "lot_id": lot_id,
                            "step_seq": step_seq, "tool_id": tool_id, "note": note})

    def _open(self, lot_id):
        return next((h for h in self.hist[lot_id] if h["track_out_ts"] is None), None)

    def _lot(self, lot_id):
        if lot_id not in self.lots:
            raise mes.MesError(404, f"lot '{lot_id}' not found")
        return self.lots[lot_id]

    def release_lot(self, product, priority, due_in_hours):
        self.n += 1
        lid = f"W{self.n:05d}"
        self.lots[lid] = {"lot_id": lid, "product": product, "priority": priority, "release_ts": NOW,
                          "due_ts": NOW, "finish_ts": None, "status": "WIP", "hold_reason": None}
        self.hist[lid] = [{"step_seq": 1, "step_name": ROUTE[0], "tool_id": None, "arrive_ts": NOW,
                           "track_in_ts": None, "track_out_ts": None}]
        self._ev(lid, "RELEASE", 1)
        return self.lots[lid]

    def track_in(self, lot_id, tool_id):
        l, s = self._lot(lot_id), self._open(lot_id)
        tool = {"station": TOOLS[tool_id]} if tool_id in TOOLS else None
        busy = next((lid for lid, hs in self.hist.items() for h in hs
                     if h["tool_id"] == tool_id and h["track_in_ts"] and not h["track_out_ts"]), None)
        mes.check_track_in(l, s, tool, tool_id, busy)
        s["tool_id"], s["track_in_ts"] = tool_id, NOW
        self._ev(lot_id, "TRACK_IN", s["step_seq"], tool_id)

    def track_out(self, lot_id):
        l, s = self._lot(lot_id), self._open(lot_id)
        mes.check_track_out(l, s)
        s["track_out_ts"] = NOW
        self._ev(lot_id, "TRACK_OUT", s["step_seq"], s["tool_id"])
        if s["step_seq"] == len(ROUTE):
            l["status"], l["finish_ts"] = "DONE", NOW
            return {"lot_id": lot_id, "status": "DONE", "next_step": None}
        nxt = ROUTE[s["step_seq"]]
        self.hist[lot_id].append({"step_seq": s["step_seq"] + 1, "step_name": nxt, "tool_id": None,
                                  "arrive_ts": NOW, "track_in_ts": None, "track_out_ts": None})
        return {"lot_id": lot_id, "status": "WIP", "next_step": nxt}

    def hold(self, lot_id, reason):
        l = self._lot(lot_id)
        mes.check_hold(l)
        l["hold_reason"] = reason
        self._ev(lot_id, "HOLD", note=reason)

    def release_hold(self, lot_id, note):
        l = self._lot(lot_id)
        mes.check_release_hold(l)
        l["hold_reason"] = None
        self._ev(lot_id, "RELEASE_HOLD", note=note)

    def get_lot(self, lot_id):
        return self.lots.get(lot_id)

    def lot_history(self, lot_id):
        return self.hist[lot_id]

    def lot_events(self, lot_id):
        return [e for e in self.events if e["lot_id"] == lot_id]

    def wip(self, step_name, state, held, limit):
        rows = []
        for lid, l in self.lots.items():
            s = self._open(lid)
            if l["status"] != "WIP" or s is None:
                continue
            rows.append({**l, "step_name": s["step_name"], "tool_id": s["tool_id"],
                         "lot_state": "RUN" if s["track_in_ts"] else "QUEUE",
                         "arrive_ts": s["arrive_ts"], "track_in_ts": s["track_in_ts"]})
        if step_name:
            rows = [r for r in rows if r["step_name"] == step_name]
        if state:
            rows = [r for r in rows if r["lot_state"] == state]
        if held is not None:
            rows = [r for r in rows if (r["hold_reason"] is not None) == held]
        return rows[:limit]

    def wip_by_step(self):
        rows = self.wip(None, None, None, 1000)
        return [{"step_name": n, "queued": sum(r["step_name"] == n and r["lot_state"] == "QUEUE" for r in rows),
                 "running": sum(r["step_name"] == n and r["lot_state"] == "RUN" for r in rows)} for n in dict.fromkeys(ROUTE)]

    def tool_util(self):
        return []


@pytest.fixture
def fake():
    return FakeMes()


@pytest.fixture
def client(fake):
    app.dependency_overrides[mes.get_mes] = lambda: fake
    yield TestClient(app)
    app.dependency_overrides.clear()


def new_lot(client, **body):
    res = client.post("/fab/lots", json={"product": "A100", **body})
    assert res.status_code == 201
    return res.json()["lot_id"]


def run_step(client, lot_id, tool):
    assert client.post(f"/fab/lots/{lot_id}/track-in", json={"tool_id": tool}).status_code == 204
    return client.post(f"/fab/lots/{lot_id}/track-out")


def test_full_lot_lifecycle(client):
    lid = new_lot(client, priority=1)
    steps = ["CLEAN-01", "LITHO-01", "ETCH-01", "LITHO-02", "DEP-01", "INSPECT-01"]  # LITHO 重入：第二次用另一台
    for i, tool in enumerate(steps):
        res = run_step(client, lid, tool)
        assert res.status_code == 200
        assert res.json()["next_step"] == (ROUTE[i + 1] if i < len(steps) - 1 else None)
    assert res.json()["status"] == "DONE"

    detail = client.get(f"/fab/lots/{lid}").json()
    assert detail["status"] == "DONE" and detail["finish_ts"] is not None
    assert [h["step_name"] for h in detail["history"]] == ROUTE
    events = [e["event"] for e in client.get(f"/fab/lots/{lid}/events").json()]
    assert events == ["RELEASE"] + ["TRACK_IN", "TRACK_OUT"] * len(ROUTE)  # 每個動作都有稽核


def test_wip_and_summary_follow_the_lot(client):
    lid = new_lot(client)
    assert client.get("/fab/wip?state=QUEUE").json()[0]["step_name"] == "CLEAN"
    client.post(f"/fab/lots/{lid}/track-in", json={"tool_id": "CLEAN-01"})
    assert client.get("/fab/wip?state=RUN").json()[0]["tool_id"] == "CLEAN-01"
    summary = {r["step_name"]: r for r in client.get("/fab/wip/summary").json()}
    assert summary["CLEAN"] == {"step_name": "CLEAN", "queued": 0, "running": 1}


def test_cannot_track_in_to_busy_tool(client):
    a, b = new_lot(client), new_lot(client)
    assert client.post(f"/fab/lots/{a}/track-in", json={"tool_id": "CLEAN-01"}).status_code == 204
    res = client.post(f"/fab/lots/{b}/track-in", json={"tool_id": "CLEAN-01"})
    assert res.status_code == 409 and "busy" in res.json()["detail"]


def test_cannot_use_tool_of_another_station(client):
    lid = new_lot(client)
    res = client.post(f"/fab/lots/{lid}/track-in", json={"tool_id": "ETCH-01"})
    assert res.status_code == 409


def test_unknown_tool_and_lot_return_404(client):
    lid = new_lot(client)
    assert client.post(f"/fab/lots/{lid}/track-in", json={"tool_id": "NOPE-01"}).status_code == 404
    assert client.get("/fab/lots/NOPE").status_code == 404
    assert client.post("/fab/lots/NOPE/track-out").status_code == 404
    assert client.get("/fab/lots/NOPE/events").status_code == 404


def test_hold_blocks_track_in_until_released(client):
    lid = new_lot(client)
    assert client.post(f"/fab/lots/{lid}/hold", json={"reason": "particle count high"}).status_code == 204
    assert client.get("/fab/wip?held=true").json()[0]["hold_reason"] == "particle count high"
    res = client.post(f"/fab/lots/{lid}/track-in", json={"tool_id": "CLEAN-01"})
    assert res.status_code == 409 and "hold" in res.json()["detail"]
    assert client.post(f"/fab/lots/{lid}/hold", json={"reason": "again"}).status_code == 409
    assert client.post(f"/fab/lots/{lid}/release-hold", json={"note": "re-measured OK"}).status_code == 204
    assert client.post(f"/fab/lots/{lid}/track-in", json={"tool_id": "CLEAN-01"}).status_code == 204
    assert client.post(f"/fab/lots/{lid}/release-hold").status_code == 409  # 沒被 hold


def test_track_out_without_track_in_is_rejected(client):
    lid = new_lot(client)
    assert client.post(f"/fab/lots/{lid}/track-out").status_code == 409


def test_finished_lot_cannot_be_changed(client):
    lid = new_lot(client)
    for tool in ["CLEAN-01", "LITHO-01", "ETCH-01", "LITHO-02", "DEP-01", "INSPECT-01"]:
        run_step(client, lid, tool)
    assert client.post(f"/fab/lots/{lid}/hold", json={"reason": "x"}).status_code == 409
    assert client.post(f"/fab/lots/{lid}/track-out").status_code == 409


@pytest.mark.parametrize(
    "path, body",
    [
        ("/fab/lots", {"product": ""}),
        ("/fab/lots", {"product": "A100", "priority": 2}),
        ("/fab/lots", {"product": "A100", "due_in_hours": 0}),
        ("/fab/lots/W1/hold", {"reason": ""}),
        ("/fab/lots/W1/track-in", {}),
    ],
)
def test_bad_body_returns_422(client, path, body):
    assert client.post(path, json=body).status_code == 422


def test_bad_wip_filters_return_422(client):
    assert client.get("/fab/wip?state=BOGUS").status_code == 422
    assert client.get("/fab/wip?limit=0").status_code == 422


# ---------------------------------------------------------------- 主檔一致性
def test_sql_master_data_matches_simulator():
    sys.path.insert(0, str(ROOT / "fab"))
    import simulator as sim

    sql = (ROOT / "db/init/002_fab_schema.sql").read_text(encoding="utf-8")
    route_sql = re.search(r"INSERT INTO fab_route.*?VALUES(.*?)ON CONFLICT", sql, re.S).group(1)
    assert re.findall(r"\(\d+, '(\w+)'\)", route_sql) == [name for name, _ in sim.ROUTE]

    tools_sql = re.search(r"INSERT INTO fab_tool.*?VALUES(.*?)ON CONFLICT", sql, re.S).group(1)
    tools = dict(re.findall(r"\('([\w-]+)', '(\w+)'\)", tools_sql))
    expected = {f"{name}-{k:02d}": name for name, n in sim.STATIONS for k in range(1, n + 1)}
    assert tools == expected
