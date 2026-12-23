"""
Mini Fab MES 端點（/fab/...）。

分三層，跟 main.py 同樣的切法：
  規則層  check_*()        純函式：給定目前狀態，決定這個動作能不能做。不碰資料庫，單獨可測
  資料層  MesRepository    SQL 與交易。每個寫入動作都在一個交易裡「鎖住 → 讀狀態 → 檢查 → 寫入 → 留稽核」
  HTTP 層 router           只負責把錯誤翻成狀態碼

狀態碼約定：404 找不到 lot / 機台；409 動作與目前狀態衝突（例如已 hold 的 lot 不能 track-in）；
           422 參數格式錯誤（FastAPI 自動處理）。

lot 的生命週期：
  RELEASE ──► QUEUE（在某站排隊） ──track-in──► RUN（在機台上）
                  ▲                                │ track-out
                  └──── 下一站排隊 ◄────────────────┤
                                                   └─ 最後一站 → DONE
  HOLD 可以在任何 WIP 狀態下打上，之後不能 track-in，release 後才能繼續。
"""
from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from psycopg_pool import ConnectionPool

MAX_LIMIT = 1000


# ============================== 規則層 ==============================
class MesError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


def check_track_in(lot: dict, step: dict | None, tool: dict | None, tool_id: str, busy_lot: str | None) -> None:
    """lot：fab_lot 的一列；step：lot 目前這一站的 history 列；tool：機台主檔；busy_lot：這台機台正在處理的 lot。"""
    if lot["status"] == "DONE":
        raise MesError(409, f"lot '{lot['lot_id']}' is already finished")
    if lot["hold_reason"] is not None:
        raise MesError(409, f"lot '{lot['lot_id']}' is on hold: {lot['hold_reason']}")
    if step is None:
        raise MesError(409, f"lot '{lot['lot_id']}' has no open step")
    if step["track_in_ts"] is not None:
        raise MesError(409, f"lot '{lot['lot_id']}' is already running on {step['tool_id']}")
    if tool is None:
        raise MesError(404, f"tool '{tool_id}' not found")
    if tool["station"] != step["step_name"]:
        raise MesError(409, f"tool '{tool_id}' belongs to {tool['station']}, but lot is waiting at {step['step_name']}")
    if busy_lot is not None:
        raise MesError(409, f"tool '{tool_id}' is busy with lot '{busy_lot}'")


def check_track_out(lot: dict, step: dict | None) -> None:
    # 已 hold 的 lot 允許 track-out：機台上的 lot 總不能因為 hold 而卡在機台裡
    if lot["status"] == "DONE":
        raise MesError(409, f"lot '{lot['lot_id']}' is already finished")
    if step is None or step["track_in_ts"] is None:
        raise MesError(409, f"lot '{lot['lot_id']}' is not running on any tool")


def check_hold(lot: dict) -> None:
    if lot["status"] == "DONE":
        raise MesError(409, f"lot '{lot['lot_id']}' is already finished")
    if lot["hold_reason"] is not None:
        raise MesError(409, f"lot '{lot['lot_id']}' is already on hold: {lot['hold_reason']}")


def check_release_hold(lot: dict) -> None:
    if lot["hold_reason"] is None:
        raise MesError(409, f"lot '{lot['lot_id']}' is not on hold")


# ============================== 資料層 ==============================
class MesRepository:
    def __init__(self, pool: ConnectionPool):
        self.pool = pool

    def _fetch(self, sql: str, params: dict | None = None) -> list[dict]:
        with self.pool.connection() as conn:
            return conn.execute(sql, params).fetchall()

    # ---- 查詢 ----
    def wip(self, step: str | None, state: str | None, held: bool | None, limit: int) -> list[dict]:
        cond, params = ["TRUE"], {"limit": limit}
        if step:
            cond.append("step_name = %(step)s")
            params["step"] = step
        if state:
            cond.append("lot_state = %(state)s")
            params["state"] = state
        if held is not None:
            cond.append("hold_reason IS NOT NULL" if held else "hold_reason IS NULL")
        # 同優先級先看等最久的：hot lot 在前，再依到站時間
        return self._fetch(
            f"SELECT * FROM v_fab_wip WHERE {' AND '.join(cond)} "
            "ORDER BY priority DESC, arrive_ts LIMIT %(limit)s",
            params,
        )

    def wip_by_step(self) -> list[dict]:
        return self._fetch(
            "SELECT s.step_name, coalesce(w.queued, 0) AS queued, coalesce(w.running, 0) AS running "
            "FROM fab_station s LEFT JOIN v_fab_wip_by_step w USING (step_name) ORDER BY s.ord"
        )

    def tool_util(self) -> list[dict]:
        return self._fetch("SELECT * FROM v_fab_tool_util ORDER BY tool_id")

    def get_lot(self, lot_id: str) -> dict | None:
        rows = self._fetch("SELECT * FROM fab_lot WHERE lot_id = %(l)s", {"l": lot_id})
        return rows[0] if rows else None

    def lot_history(self, lot_id: str) -> list[dict]:
        return self._fetch("SELECT * FROM fab_lot_history WHERE lot_id = %(l)s ORDER BY step_seq", {"l": lot_id})

    def lot_events(self, lot_id: str) -> list[dict]:
        return self._fetch("SELECT * FROM fab_lot_event WHERE lot_id = %(l)s ORDER BY event_id", {"l": lot_id})

    # ---- 寫入（每個都是一個交易） ----
    def _locked_lot(self, conn, lot_id: str) -> dict:
        # FOR UPDATE：同一個 lot 的兩個請求會排隊，不會同時讀到舊狀態
        row = conn.execute("SELECT * FROM fab_lot WHERE lot_id = %(l)s FOR UPDATE", {"l": lot_id}).fetchone()
        if row is None:
            raise MesError(404, f"lot '{lot_id}' not found")
        return row

    def _open_step(self, conn, lot_id: str) -> dict | None:
        return conn.execute(
            "SELECT * FROM fab_lot_history WHERE lot_id = %(l)s AND track_out_ts IS NULL", {"l": lot_id}
        ).fetchone()

    @staticmethod
    def _event(conn, lot_id: str, event: str, step_seq=None, tool_id=None, note=None) -> None:
        conn.execute(
            "INSERT INTO fab_lot_event (lot_id, event, step_seq, tool_id, note) "
            "VALUES (%(l)s, %(e)s, %(s)s, %(t)s, %(n)s)",
            {"l": lot_id, "e": event, "s": step_seq, "t": tool_id, "n": note},
        )

    def release_lot(self, product: str, priority: int, due_in_hours: float) -> dict:
        with self.pool.connection() as conn, conn.transaction():
            lot = conn.execute(
                "INSERT INTO fab_lot (lot_id, product, priority, release_ts, due_ts, status) "
                "VALUES ('W' || lpad(nextval('fab_lot_seq')::text, 5, '0'), %(p)s, %(pr)s, now(), "
                "        now() + make_interval(secs => %(due)s), 'WIP') RETURNING *",
                {"p": product, "pr": priority, "due": due_in_hours * 3600},
            ).fetchone()
            first = conn.execute("SELECT step_seq, step_name FROM fab_route ORDER BY step_seq LIMIT 1").fetchone()
            conn.execute(
                "INSERT INTO fab_lot_history (lot_id, step_seq, step_name, arrive_ts) "
                "VALUES (%(l)s, %(s)s, %(n)s, now())",
                {"l": lot["lot_id"], "s": first["step_seq"], "n": first["step_name"]},
            )
            self._event(conn, lot["lot_id"], "RELEASE", first["step_seq"], note=f"product={product}")
            return lot

    def track_in(self, lot_id: str, tool_id: str) -> None:
        with self.pool.connection() as conn, conn.transaction():
            lot = self._locked_lot(conn, lot_id)
            step = self._open_step(conn, lot_id)
            # 鎖住機台那一列：兩個不同 lot 同時要上同一台機台時，第二個要等第一個提交後才檢查「機台忙不忙」
            tool = conn.execute("SELECT * FROM fab_tool WHERE tool_id = %(t)s FOR UPDATE", {"t": tool_id}).fetchone()
            busy = conn.execute(
                "SELECT lot_id FROM fab_lot_history "
                "WHERE tool_id = %(t)s AND track_in_ts IS NOT NULL AND track_out_ts IS NULL LIMIT 1",
                {"t": tool_id},
            ).fetchone()
            check_track_in(lot, step, tool, tool_id, busy["lot_id"] if busy else None)
            conn.execute(
                "UPDATE fab_lot_history SET tool_id = %(t)s, track_in_ts = now() "
                "WHERE lot_id = %(l)s AND step_seq = %(s)s",
                {"t": tool_id, "l": lot_id, "s": step["step_seq"]},
            )
            self._event(conn, lot_id, "TRACK_IN", step["step_seq"], tool_id)

    def track_out(self, lot_id: str) -> dict:
        """出站。回傳 lot 目前的位置：下一站名稱，或 None（已完工）。"""
        with self.pool.connection() as conn, conn.transaction():
            lot = self._locked_lot(conn, lot_id)
            step = self._open_step(conn, lot_id)
            check_track_out(lot, step)
            conn.execute(
                "UPDATE fab_lot_history SET track_out_ts = now() WHERE lot_id = %(l)s AND step_seq = %(s)s",
                {"l": lot_id, "s": step["step_seq"]},
            )
            self._event(conn, lot_id, "TRACK_OUT", step["step_seq"], step["tool_id"])
            nxt = conn.execute(
                "SELECT step_seq, step_name FROM fab_route WHERE step_seq = %(s)s + 1", {"s": step["step_seq"]}
            ).fetchone()
            if nxt is None:
                conn.execute("UPDATE fab_lot SET status = 'DONE', finish_ts = now() WHERE lot_id = %(l)s", {"l": lot_id})
                return {"lot_id": lot_id, "status": "DONE", "next_step": None}
            conn.execute(
                "INSERT INTO fab_lot_history (lot_id, step_seq, step_name, arrive_ts) "
                "VALUES (%(l)s, %(s)s, %(n)s, now())",
                {"l": lot_id, "s": nxt["step_seq"], "n": nxt["step_name"]},
            )
            return {"lot_id": lot_id, "status": "WIP", "next_step": nxt["step_name"]}

    def hold(self, lot_id: str, reason: str) -> None:
        with self.pool.connection() as conn, conn.transaction():
            lot = self._locked_lot(conn, lot_id)
            check_hold(lot)
            step = self._open_step(conn, lot_id)
            conn.execute("UPDATE fab_lot SET hold_reason = %(r)s WHERE lot_id = %(l)s", {"r": reason, "l": lot_id})
            self._event(conn, lot_id, "HOLD", step["step_seq"] if step else None, note=reason)

    def release_hold(self, lot_id: str, note: str | None) -> None:
        with self.pool.connection() as conn, conn.transaction():
            lot = self._locked_lot(conn, lot_id)
            check_release_hold(lot)
            step = self._open_step(conn, lot_id)
            conn.execute("UPDATE fab_lot SET hold_reason = NULL WHERE lot_id = %(l)s", {"l": lot_id})
            self._event(conn, lot_id, "RELEASE_HOLD", step["step_seq"] if step else None, note=note)


# ============================== HTTP 層 ==============================
class WipRow(BaseModel):
    lot_id: str
    product: str
    priority: int
    step_name: str
    tool_id: str | None
    lot_state: Literal["QUEUE", "RUN"]
    arrive_ts: datetime
    track_in_ts: datetime | None
    due_ts: datetime
    hold_reason: str | None


class StepSummary(BaseModel):
    step_name: str
    queued: int
    running: int


class ToolUtil(BaseModel):
    tool_id: str
    station: str
    prd_hours: float | None
    sby_hours: float | None
    udt_hours: float | None
    sdt_hours: float | None
    availability: float | None
    utilization: float | None


class LotRow(BaseModel):
    lot_id: str
    product: str
    priority: int
    release_ts: datetime
    due_ts: datetime
    finish_ts: datetime | None
    status: Literal["WIP", "DONE"]
    hold_reason: str | None


class HistoryRow(BaseModel):
    step_seq: int
    step_name: str
    tool_id: str | None
    arrive_ts: datetime
    track_in_ts: datetime | None
    track_out_ts: datetime | None


class LotDetail(LotRow):
    history: list[HistoryRow]


class EventRow(BaseModel):
    event_id: int
    ts: datetime
    event: str
    step_seq: int | None
    tool_id: str | None
    note: str | None


class ReleaseRequest(BaseModel):
    product: str = Field(min_length=1, max_length=20)
    priority: Literal[0, 1] = 0
    due_in_hours: float = Field(default=12, gt=0, le=24 * 30)


class TrackInRequest(BaseModel):
    tool_id: str = Field(min_length=1, max_length=40)


class HoldRequest(BaseModel):
    reason: str = Field(min_length=1, max_length=200)


class ReleaseHoldRequest(BaseModel):
    note: str | None = Field(default=None, max_length=200)


class TrackOutResult(BaseModel):
    lot_id: str
    status: Literal["WIP", "DONE"]
    next_step: str | None


def get_mes(request: Request) -> MesRepository:
    return request.app.state.mes


Mes = Annotated[MesRepository, Depends(get_mes)]
router = APIRouter(prefix="/fab", tags=["fab"])


def _require_lot(mes: MesRepository, lot_id: str) -> dict:
    lot = mes.get_lot(lot_id)
    if lot is None:
        raise MesError(404, f"lot '{lot_id}' not found")
    return lot


@router.get("/wip", response_model=list[WipRow])
def wip(
    mes: Mes,
    step: str | None = None,
    state: Literal["QUEUE", "RUN"] | None = None,
    held: bool | None = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = 100,
):
    """在線 lot 清單。hot lot 在前，同優先級等最久的在前。"""
    return mes.wip(step, state, held, limit)


@router.get("/wip/summary", response_model=list[StepSummary])
def wip_summary(mes: Mes):
    """每站排隊 / 處理中的 lot 數，依製程順序。排隊最多的站就是瓶頸候選。"""
    return mes.wip_by_step()


@router.get("/tools/utilization", response_model=list[ToolUtil])
def tool_utilization(mes: Mes):
    return mes.tool_util()


@router.post("/lots", response_model=LotRow, status_code=201)
def release_lot(body: ReleaseRequest, mes: Mes):
    """投料一個新 lot，進入第一站排隊。"""
    return mes.release_lot(body.product, body.priority, body.due_in_hours)


@router.get("/lots/{lot_id}", response_model=LotDetail)
def get_lot(lot_id: str, mes: Mes):
    lot = _require_lot(mes, lot_id)
    return {**lot, "history": mes.lot_history(lot_id)}


@router.get("/lots/{lot_id}/events", response_model=list[EventRow])
def lot_events(lot_id: str, mes: Mes):
    """稽核軌跡：這個 lot 被透過 API 做過的每一個動作（模擬器產生的歷史資料不在這裡）。"""
    _require_lot(mes, lot_id)
    return mes.lot_events(lot_id)


@router.post("/lots/{lot_id}/track-in", status_code=204)
def track_in(lot_id: str, body: TrackInRequest, mes: Mes):
    mes.track_in(lot_id, body.tool_id)


@router.post("/lots/{lot_id}/track-out", response_model=TrackOutResult)
def track_out(lot_id: str, mes: Mes):
    return mes.track_out(lot_id)


@router.post("/lots/{lot_id}/hold", status_code=204)
def hold(lot_id: str, body: HoldRequest, mes: Mes):
    mes.hold(lot_id, body.reason)


@router.post("/lots/{lot_id}/release-hold", status_code=204)
def release_hold(lot_id: str, mes: Mes, body: ReleaseHoldRequest | None = None):
    mes.release_hold(lot_id, body.note if body else None)
