"""
即時展示模式：讓同一座模擬工廠一直跑，邊跑邊寫進獨立的資料庫（factory_live）。

  - 沿用 simulator.py 的規則（投料、派工、故障、保養），不是隨機亂填數字
  - 現實 1 秒 = 工廠 LIVE_SPEED 分鐘；啟動時先在背後跑 3 天，所以一開始就有資料
  - 只保留工廠時間最近 3 天，所以平均排隊、利用率會跟著變動
  - 分析報告的數字來自固定資料（factory），完全不受影響；這裡只用於展示

用法：docker compose --profile live up -d --build      （或 python fab/live.py）
"""
from __future__ import annotations

import json
import os
import signal
import threading
from collections import deque
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import psycopg
import simpy
from psycopg import sql

import simulator as sim

ROOT = Path(__file__).resolve().parent.parent
WINDOW_MIN = 3 * 24 * 60      # 保留的工廠時間；同時是啟動時先跑的長度
HISTORY = 150                 # 看板曲線保留的點數
SAMPLE_KEEP = "1 hour"        # 排隊曲線保留的現實時間
SCHEMA = ("002_fab_schema.sql", "003_fab_views.sql", "004_agent_ro.sql", "005_grafana_ro.sql")


def at(minutes: float):
    return sim.EPOCH + timedelta(minutes=minutes)


class LiveFab:
    """一直往前跑的模擬工廠。advance() 前進一段工廠時間，回傳這段期間要寫進資料庫的變化。"""

    def __init__(self, seed: int = 1, interarrival: float = 25.0, rule: str = "fifo"):
        self.fab = sim.Fab(simpy.Environment(), rule, seed, interarrival)
        self.fab.start(float("inf"))

    @property
    def now(self) -> float:
        return self.fab.env.now

    def advance(self, minutes: float) -> dict:
        fab = self.fab
        known = {l.lot_id for l in fab.lots}
        fab.env.run(until=fab.env.now + minutes)
        queued = [l for st in fab.stations for l in st.waiting]
        if fab.n_released != fab.n_shipped + len(queued) + len(fab.on_tool):
            raise RuntimeError("lot 數不守恆")
        change = {
            "new": [l for l in fab.lots if l.lot_id not in known],
            "finished": [l for l in fab.lots if l.finish is not None],
            "steps": [(h["lot_id"], h["step_seq"], h["step_name"], h["tool_id"], at(h["arrive"]),
                       at(h["track_in"]), at(h["track_out"])) for h in fab.history]
            + [(l.lot_id, l.step + 1, fab.route[l.step][0], None, at(l.arrive), None, None) for l in queued]
            + [(l.lot_id, l.step + 1, fab.route[l.step][0], tool, at(l.arrive), at(fab.tool_now[tool][1]), None)
               for tool, l in fab.on_tool.items()],
            "states": [(s["tool_id"], s["station"], s["state"], at(s["start"]), at(s["end"])) for s in fab.tool_state],
            "tools": [(tool, tool.rsplit("-", 1)[0], state, at(since), getattr(fab.on_tool.get(tool), "lot_id", None))
                      for tool, (state, since) in sorted(fab.tool_now.items())],
        }
        # 已寫出的紀錄不留在記憶體，才能長時間執行
        fab.history.clear()
        fab.tool_state.clear()
        fab.lots = [l for l in fab.lots if l.finish is None]
        return change


def snapshot(live: LiveFab, speed: float, stats: dict) -> dict:
    """看板的一格畫面：每一批貨現在在哪裡。stats 是剛從資料庫查出的統計。"""
    fab = live.fab
    lots = [l for st in fab.stations for l in st.waiting] + list(fab.on_tool.values())
    return {
        "m": live.now, "speed": speed, "wip": len(lots), "done24": stats["done24"], "late": stats["late"],
        "stations": [{"name": st.name, "queue": [l.lot_id for l in st.waiting], "avg": stats["avg"].get(st.name, 0.0)}
                     for st in fab.stations],
        "tools": [{"id": tool, "station": tool.rsplit("-", 1)[0], "state": state, "since": since,
                   "lot": getattr(fab.on_tool.get(tool), "lot_id", None)} for tool, (state, since) in sorted(fab.tool_now.items())],
        "lots": {l.lot_id: {"product": l.product, "step": l.step + 1} for l in lots},
    }


class Board:
    """看板網頁：/ 是畫面，/state 是最近幾格快照。只能讀，不接受任何修改。"""

    def __init__(self):
        self.snaps, self.hist = deque(maxlen=4), deque(maxlen=HISTORY)
        self.body = b""

    def add(self, snap: dict):
        self.snaps.append(snap)
        self.hist.append({"m": snap["m"], "q": [len(s["queue"]) for s in snap["stations"]]})
        self.body = json.dumps({"snaps": list(self.snaps), "hist": list(self.hist)}).encode()

    def serve(self, bind: str, port: int) -> ThreadingHTTPServer:
        page = (Path(__file__).parent / "live.html").read_bytes()
        board = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                path = self.path.split("?")[0]
                body, kind = {"/": (page, "text/html; charset=utf-8"),
                              "/state": (board.body, "application/json")}.get(path, (None, None))
                self.send_response(200 if body else 503 if path == "/state" else 404)
                self.send_header("Content-Type", kind or "text/plain")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body or b"")))
                self.end_headers()
                self.wfile.write(body or b"")

            def log_message(self, *_):
                pass

        server = ThreadingHTTPServer((bind, port), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server


def connect(dbname: str, **kw):
    return psycopg.connect(host=os.getenv("POSTGRES_HOST", "localhost"), port=os.getenv("POSTGRES_PORT", "5432"),
                           user=os.getenv("POSTGRES_USER", "factory"), password=os.getenv("POSTGRES_PASSWORD", "factory_dev"),
                           dbname=dbname, connect_timeout=5, **kw)


def prepare(dbname: str):
    """建立展示用資料庫並清空。只接受 _live 結尾的名稱，避免誤清正式資料。"""
    if not dbname.endswith("_live"):
        raise SystemExit(f"LIVE_DB 必須以 _live 結尾，收到：{dbname}")
    with connect("postgres", autocommit=True) as c:
        if not c.execute("SELECT 1 FROM pg_database WHERE datname = %s", (dbname,)).fetchone():
            c.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(dbname)))
    with connect(dbname) as c:
        for name in SCHEMA:
            c.execute((ROOT / "db/init" / name).read_text(encoding="utf-8"))
        c.execute((Path(__file__).parent / "live_schema.sql").read_text(encoding="utf-8"))
        c.execute("TRUNCATE fab_lot_event, fab_tool_state, fab_lot_history, fab_lot, live_tool, live_queue, live_clock")


def write(conn, live: LiveFab, ch: dict, speed: float, ago: float | None = 0) -> dict:
    """寫入變化並回傳最新統計。ago 是這一格距離現在幾秒（啟動時補歷史用）；None 表示不記錄曲線。"""
    with conn.transaction(), conn.cursor() as cur:
        cur.executemany("INSERT INTO fab_lot (lot_id, product, priority, release_ts, due_ts, status) VALUES (%s,%s,%s,%s,%s,'WIP')",
                        [(l.lot_id, l.product, l.priority, at(l.release), at(l.due)) for l in ch["new"]])
        cur.executemany("""INSERT INTO fab_lot_history (lot_id, step_seq, step_name, tool_id, arrive_ts, track_in_ts, track_out_ts)
                           VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (lot_id, step_seq) DO UPDATE SET
                           tool_id = EXCLUDED.tool_id, track_in_ts = EXCLUDED.track_in_ts, track_out_ts = EXCLUDED.track_out_ts""",
                        ch["steps"])
        cur.executemany("UPDATE fab_lot SET status = 'DONE', finish_ts = %s WHERE lot_id = %s",
                        [(at(l.finish), l.lot_id) for l in ch["finished"]])
        cur.executemany("INSERT INTO fab_tool_state (tool_id, station, state, start_ts, end_ts) VALUES (%s,%s,%s,%s,%s)", ch["states"])
        cur.executemany("""INSERT INTO live_tool (tool_id, station, state, since_ts, lot_id) VALUES (%s,%s,%s,%s,%s)
                           ON CONFLICT (tool_id) DO UPDATE SET state = EXCLUDED.state, since_ts = EXCLUDED.since_ts,
                           lot_id = EXCLUDED.lot_id""", ch["tools"])
        cur.execute("""INSERT INTO live_clock (id, sim_now, speed, updated_at) VALUES (1, %s, %s, now())
                       ON CONFLICT (id) DO UPDATE SET sim_now = EXCLUDED.sim_now, updated_at = now()""", (at(live.now), speed))
        if ago is not None:
            cur.executemany("INSERT INTO live_queue (ts, station, queued) VALUES (now() - make_interval(secs => %s), %s, %s)",
                            [(ago, st.name, len(st.waiting)) for st in live.fab.stations])
        cutoff = at(live.now - WINDOW_MIN)
        cur.execute("DELETE FROM fab_lot_history h USING fab_lot l WHERE l.lot_id = h.lot_id AND l.finish_ts < %s", (cutoff,))
        cur.execute("DELETE FROM fab_lot WHERE finish_ts < %s", (cutoff,))
        cur.execute("DELETE FROM fab_tool_state WHERE end_ts < %s", (cutoff,))
        cur.execute(f"DELETE FROM live_queue WHERE ts < now() - interval '{SAMPLE_KEEP}'")
        done24, late = cur.execute("SELECT done_24h, late_rate FROM v_live_status").fetchone()
        avg = cur.execute("SELECT step_name, avg_queue_min::float FROM v_fab_step_stats").fetchall()
    return {"done24": done24, "late": late or 0.0, "avg": {k: v or 0.0 for k, v in avg}}


def main():
    dbname, speed = os.getenv("LIVE_DB", "factory_live"), float(os.getenv("LIVE_SPEED", "5"))
    stop = threading.Event()
    for s in (signal.SIGTERM, signal.SIGINT):
        signal.signal(s, lambda *_: stop.set())
    prepare(dbname)
    live = LiveFab(int(os.getenv("LIVE_SEED", "48")), float(os.getenv("LIVE_INTERARRIVAL", "25")))
    with connect(dbname, autocommit=True) as conn:
        write(conn, live, live.advance(WINDOW_MIN - HISTORY * speed), speed, ago=None)
        board = Board()
        for k in range(HISTORY, 0, -1):          # 最後一段細跑，看板一打開就有曲線
            board.add(snapshot(live, speed, write(conn, live, live.advance(speed), speed, ago=k)))
        board.serve(os.getenv("LIVE_BIND", "127.0.0.1"), int(os.getenv("LIVE_PORT", "8102")))
        print(f"[live] {dbname} 已啟動：1 秒 = 工廠 {speed:g} 分鐘", flush=True)
        while not stop.wait(1.0):
            board.add(snapshot(live, speed, write(conn, live, live.advance(speed), speed)))


if __name__ == "__main__":
    main()
