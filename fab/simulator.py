"""
Mini Fab MES 模擬器：一座 5 站的小晶圓廠，lot 依 route 依序經過各站機台。

產出三張 CSV（對應 db/init/002_fab_schema.sql）：
  lots.csv         每個 lot 的投料、交期、完工時間
  lot_history.csv  每個 lot 在每一站的 到站 / track-in / track-out（MES 最核心的資料）
  tool_state.csv   每台機台的狀態區間（SEMI E10 簡化：PRD 生產 / SBY 待機 / UDT 故障 / SDT 保養）

用法：
  python fab/simulator.py --rule fifo --days 14 --seed 1 --out fab/out/fifo
  python fab/simulator.py --rule cr   --days 14 --seed 1 --out fab/out/cr

派工規則（同一站有多個 lot 在排隊、機台空出來時，先做哪一個）：
  fifo  先到先做
  spt   這一站處理時間最短的先做
  cr    Critical Ratio（剩餘時間 / 剩餘工時）最小的先做，也就是最趕的先做
  所有規則都是「hot lot 優先」，同優先級再套用規則。

簡化假設（寫進 docs/decisions.md）：
  - 故障不打斷正在處理的 lot，等這一批做完才停機（non-preemptive）
  - 故障依「累積生產時間」觸發，待機中的機台不會壞
  - 沒有 rework、batch 製程、setup time、搬運時間
  - 路徑是重入式：LITHO 在路徑中出現兩次（第二次造訪排在 ETCH 之後），兩次共用同一批機台與同一個排隊區
"""
from __future__ import annotations

import argparse
import csv
import random
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

import simpy

# ---- 廠區設定 ----
# 站（機台群）與機台數。同一站的所有「步驟」共用同一批機台與同一個排隊區。
STATIONS = [
    ("CLEAN", 2),
    ("LITHO", 3),
    ("ETCH", 2),
    ("DEP", 2),
    ("INSPECT", 1),
]
# 製程路徑（重入式）：(站名, 平均處理時間 分鐘/lot)。LITHO 出現兩次：第一次曝光後蝕刻，
# 再回到 LITHO 做第二層，這是真實晶圓廠的典型特徵（同一站的負載是各次造訪相加）。
# 每次 LITHO 35 分鐘，合計仍是 70 分鐘，所以基準負載（1/27 lot/min）下利用率仍約 LITHO 86% > DEP 74% > ETCH 64%。
ROUTE = [
    ("CLEAN", 20),
    ("LITHO", 35),
    ("ETCH", 35),
    ("LITHO", 35),
    ("DEP", 40),
    ("INSPECT", 15),
]
MTBF_BUSY_MIN = 2400   # 平均每累積生產 2400 分鐘（40 小時）故障一次
MTTR_MIN = 120         # 平均修復 120 分鐘
PM_EVERY_MIN = 7 * 24 * 60
PM_DURATION_MIN = 240
FLOW_FACTOR = 3.0      # 交期 = 投料 + FLOW_FACTOR × 純工時（越小越趕）
HOT_RATIO = 0.10
DUE_SPREAD = 0.0       # 交期寬鬆度的變異：每個 lot 的 FLOW_FACTOR 乘上 1±DUE_SPREAD 的均勻亂數（0 = 全部相同）
PRODUCTS = ["A100", "B200", "C300"]
EPOCH = datetime(2026, 1, 5, 0, 0, tzinfo=timezone.utc)  # 模擬時間 0 對應的真實時間（週一 00:00）

RAW_TOUCH_TIME = sum(t for _, t in ROUTE)


@dataclass
class Lot:
    lot_id: str
    product: str
    priority: int            # 1 = hot lot
    release: float
    due: float
    time_mult: float         # 這個 lot 本身的處理時間倍率（產品差異）
    step: int = 0
    arrive: float = 0.0
    finish: float | None = None
    cache_proc: dict = field(default_factory=dict)
    rng: random.Random | None = None


@dataclass
class Station:
    name: str
    waiting: list = field(default_factory=list)
    wake: simpy.Event | None = None


class Fab:
    def __init__(self, env: simpy.Environment, rule: str, seed: int, interarrival: float, stations=None):
        self.env = env
        self.rule = rule
        self.station_defs = stations or STATIONS  # what-if 分析可傳入不同的機台數
        self.route = ROUTE
        self.raw_touch = sum(t for _, t in self.route)
        self.seed = seed
        # 亂數流分開：投料、每個 lot 的處理時間、每台機台的故障，各用獨立種子。
        # 這樣換派工規則時，進來的 lot 與機台故障序列完全相同，比較才公平。
        self.rng = random.Random(f"{seed}-source")
        self.due_rng = random.Random(f"{seed}-due")  # 獨立亂數流：改 DUE_SPREAD 不會改變投料與處理時間
        self.interarrival = interarrival
        self.stations = [Station(n) for n, _ in self.station_defs]
        self.station_idx = {st.name: i for i, st in enumerate(self.stations)}
        for st in self.stations:
            st.wake = env.event()
        self.lots: list[Lot] = []
        self.history: list[dict] = []
        self.tool_state: list[dict] = []
        self.idle_tail: dict[str, tuple[str, float]] = {}  # 模擬結束時仍在待機的機台
        # 漏單檢查用，刻意不從 self.lots 推算：投料口與出貨口各自計數，機台上的 lot 另外登記
        self.n_released = 0
        self.n_shipped = 0
        self.on_tool: dict[str, Lot] = {}
        self.tool_now: dict[str, tuple[str, float]] = {}  # 機台目前狀態與開始時間（即時模式顯示用，不影響模擬）

    # ---------- 派工 ----------
    def proc_time(self, lot: Lot, step: int) -> float:
        # 同一個 lot 同一站的處理時間要固定，派工規則才能「事先知道」，所以快取
        if step not in lot.cache_proc:
            mean = self.route[step][1] * lot.time_mult
            lot.cache_proc[step] = max(1.0, lot.rng.gauss(mean, mean * 0.08))
        return lot.cache_proc[step]

    def remaining_work(self, lot: Lot) -> float:
        return sum(self.route[s][1] * lot.time_mult for s in range(lot.step, len(self.route)))

    def pick(self, st_idx: int) -> Lot:
        st = self.stations[st_idx]
        now = self.env.now

        def key(lot: Lot):
            if self.rule == "fifo":
                sub = lot.arrive
            elif self.rule == "spt":
                sub = self.proc_time(lot, lot.step)
            elif self.rule == "cr":
                sub = (lot.due - now) / max(self.remaining_work(lot), 1.0)
            else:
                raise ValueError(f"unknown rule: {self.rule}")
            return (-lot.priority, sub, lot.lot_id)

        lot = min(st.waiting, key=key)
        st.waiting.remove(lot)
        return lot

    # ---------- 流程 ----------
    def source(self, horizon: float):
        n = 0
        while True:
            yield self.env.timeout(self.rng.expovariate(1.0 / self.interarrival))
            if self.env.now >= horizon:
                return
            n += 1
            mult = self.rng.choice([0.9, 1.0, 1.15])
            lot = Lot(
                rng=random.Random(f"{self.seed}-lot-{n}"),
                lot_id=f"L{n:05d}",
                product=PRODUCTS[[0.9, 1.0, 1.15].index(mult)],
                priority=1 if self.rng.random() < HOT_RATIO else 0,
                release=self.env.now,
                due=self.env.now + FLOW_FACTOR * (1 + DUE_SPREAD * (2 * self.due_rng.random() - 1)) * self.raw_touch * mult,
                time_mult=mult,
            )
            self.n_released += 1
            self.lots.append(lot)
            self.enqueue(lot)

    def enqueue(self, lot: Lot):
        st = self.stations[self.station_idx[self.route[lot.step][0]]]
        lot.arrive = self.env.now
        st.waiting.append(lot)
        ev, st.wake = st.wake, self.env.event()
        ev.succeed()  # 叫醒這一站所有待機的機台

    def log_state(self, tool: str, station: str, state: str, start: float, end: float):
        if end > start:
            self.tool_state.append({"tool_id": tool, "station": station, "state": state,
                                    "start": start, "end": end})

    def tool(self, st_idx: int, tool_id: str, horizon: float):
        env, st = self.env, self.stations[st_idx]
        rng = random.Random(f"{self.seed}-{tool_id}")
        busy_since_repair = 0.0
        fail_at_busy = rng.expovariate(1.0 / MTBF_BUSY_MIN)
        next_pm = PM_EVERY_MIN * (0.5 + rng.random())
        idle_from = env.now
        self.tool_now[tool_id] = ("SBY", idle_from)
        while env.now < horizon:
            # 保養與故障：只在「兩批之間」發生
            if env.now >= next_pm:
                self.log_state(tool_id, st.name, "SBY", idle_from, env.now)
                t0 = env.now
                self.tool_now[tool_id] = ("SDT", t0)
                yield env.timeout(PM_DURATION_MIN)
                self.log_state(tool_id, st.name, "SDT", t0, env.now)
                next_pm += PM_EVERY_MIN
                idle_from = env.now
                self.tool_now[tool_id] = ("SBY", idle_from)
                continue
            if busy_since_repair >= fail_at_busy:
                self.log_state(tool_id, st.name, "SBY", idle_from, env.now)
                t0 = env.now
                self.tool_now[tool_id] = ("UDT", t0)
                yield env.timeout(rng.expovariate(1.0 / MTTR_MIN))
                self.log_state(tool_id, st.name, "UDT", t0, env.now)
                busy_since_repair = 0.0
                fail_at_busy = rng.expovariate(1.0 / MTBF_BUSY_MIN)
                idle_from = env.now
                self.tool_now[tool_id] = ("SBY", idle_from)
                continue
            if not st.waiting:
                # 待機。為了讓 PM 準時，最多睡到下次 PM 時間
                wait = env.timeout(max(next_pm - env.now, 0.001))
                self.idle_tail[tool_id] = (st.name, idle_from)
                yield st.wake | wait
                continue

            self.idle_tail.pop(tool_id, None)
            lot = self.pick(st_idx)
            self.on_tool[tool_id] = lot
            self.log_state(tool_id, st.name, "SBY", idle_from, env.now)
            track_in = env.now
            self.tool_now[tool_id] = ("PRD", track_in)
            dur = self.proc_time(lot, lot.step)
            yield env.timeout(dur)
            track_out = env.now
            del self.on_tool[tool_id]
            self.log_state(tool_id, st.name, "PRD", track_in, track_out)
            busy_since_repair += dur
            idle_from = env.now
            self.tool_now[tool_id] = ("SBY", idle_from)
            self.history.append({
                "lot_id": lot.lot_id, "step_seq": lot.step + 1, "step_name": st.name,
                "tool_id": tool_id, "arrive": lot.arrive, "track_in": track_in, "track_out": track_out,
            })
            lot.step += 1
            if lot.step == len(self.route):
                lot.finish = env.now
                self.n_shipped += 1
            else:
                self.enqueue(lot)

    def start(self, horizon: float):
        self.env.process(self.source(horizon))
        for i, (name, n_tools) in enumerate(self.station_defs):
            for k in range(1, n_tools + 1):
                self.env.process(self.tool(i, f"{name}-{k:02d}", horizon))

    def run(self, days: float):
        horizon = days * 24 * 60
        self.start(horizon)
        self.env.run(until=horizon)
        self.horizon = horizon
        for tool_id, (station, since) in self.idle_tail.items():
            self.log_state(tool_id, station, "SBY", since, horizon)
        # 還在製程中的 lot：只記錄「到站但尚未 track-in」或「已 track-in」？
        # 簡化：未完成的步驟不寫 track_in/out，WIP 查詢用「到站時間」判斷在排隊
        for lot in self.lots:
            if lot.finish is None:
                self.history.append({
                    "lot_id": lot.lot_id, "step_seq": lot.step + 1,
                    "step_name": self.route[lot.step][0], "tool_id": "",
                    "arrive": lot.arrive, "track_in": None, "track_out": None,
                })


def check_conservation(fab: Fab) -> dict:
    """漏單檢查：投料數 = 出貨數 + 實際還在廠內的 lot 數（到各站排隊區與機台上點貨）。

    Little's Law 的兩邊都由 fab.lots 算出，lot 弄丟時兩邊一起錯，所以抓不到；這裡用獨立計數器與實際位置。"""
    queued = [l.lot_id for st in fab.stations for l in st.waiting]
    running = [l.lot_id for l in fab.on_tool.values()]
    found = queued + running
    book_wip = {l.lot_id for l in fab.lots if l.finish is None}
    result = {"released": fab.n_released, "shipped": fab.n_shipped, "queued": len(queued), "running": len(running)}
    if fab.n_released != fab.n_shipped + len(found):
        raise RuntimeError(f"lot 數不守恆：{result}")
    if len(set(found)) != len(found):
        raise RuntimeError(f"同一個 lot 同時出現在兩個地方：{result}")
    if len(fab.lots) != fab.n_released or set(found) != book_wip:
        raise RuntimeError(f"紀錄與實際位置不符：{result}，紀錄 {len(fab.lots)} 筆、其中 WIP {len(book_wip)}")
    return result


def ts(minutes: float | None) -> str:
    if minutes is None:
        return ""
    return (EPOCH + timedelta(minutes=minutes)).isoformat()


def write_csv(path: Path, header: list[str], rows: list[list]):
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)


def export(fab: Fab, out: Path):
    out.mkdir(parents=True, exist_ok=True)
    write_csv(out / "lots.csv",
              ["lot_id", "product", "priority", "release_ts", "due_ts", "finish_ts", "status"],
              [[l.lot_id, l.product, l.priority, ts(l.release), ts(l.due), ts(l.finish),
                "DONE" if l.finish is not None else "WIP"] for l in fab.lots])
    hist = sorted(fab.history, key=lambda r: (r["lot_id"], r["step_seq"]))
    write_csv(out / "lot_history.csv",
              ["lot_id", "step_seq", "step_name", "tool_id", "arrive_ts", "track_in_ts", "track_out_ts"],
              [[r["lot_id"], r["step_seq"], r["step_name"], r["tool_id"], ts(r["arrive"]),
                ts(r["track_in"]), ts(r["track_out"])] for r in hist])
    states = sorted(fab.tool_state, key=lambda r: (r["tool_id"], r["start"]))
    write_csv(out / "tool_state.csv",
              ["tool_id", "station", "state", "start_ts", "end_ts"],
              [[r["tool_id"], r["station"], r["state"], ts(r["start"]), ts(r["end"])] for r in states])


def simulate(rule: str, days: float, seed: int, interarrival: float, stations=None) -> Fab:
    fab = Fab(simpy.Environment(), rule, seed, interarrival, stations)
    fab.run(days)
    check_conservation(fab)  # 每次模擬都檢查，不守恆就直接失敗
    return fab


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--rule", choices=["fifo", "spt", "cr"], default="fifo")
    ap.add_argument("--days", type=float, default=14)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--interarrival", type=float, default=27.0, help="平均投料間隔（分鐘）")
    ap.add_argument("--out", type=Path, default=Path(__file__).parent / "out" / "fifo")
    a = ap.parse_args()

    fab = simulate(a.rule, a.days, a.seed, a.interarrival)
    export(fab, a.out)
    done = [l for l in fab.lots if l.finish is not None]
    ct = [(l.finish - l.release) / 60 for l in done]
    late = sum(l.finish > l.due for l in done)
    print(f"[fab] rule={a.rule} 投料 {len(fab.lots)} 完工 {len(done)} WIP {len(fab.lots) - len(done)}")
    if done:
        print(f"[fab] 平均 cycle time {sum(ct) / len(ct):.1f} 小時, 逾期 {late}/{len(done)}, 輸出 {a.out}")


if __name__ == "__main__":
    main()
