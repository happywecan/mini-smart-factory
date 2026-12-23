"""
SEMATECH MIMAC minifab 的獨立模擬：批次機台 + 以時間計的預防保養／維修。

為什麼不改 fab/simulator.py：主模擬器的 157 個測試與全部報告都建立在「一次一個 lot、無批次」的假設上，
批次會改變派工與統計的語意。minifab 當成獨立情境，兩邊互不影響。

模型（公布資料 = fab/calibration/minifab_params.json，來源見 README.md）：
  - 3 個機台群：Ma&b（2 台，做 S1 與 S5）、Mc&d（2 台，S2 與 S4）、Me（1 台，S3 與 S6）
  - S1、S5 是批次機台：湊滿 75 片（= 3 個 lot）才開始；batch id 相同的 lot 才能一起做
    （S1 全部產品同 batch id；S5 的 Pa 是 2、Pb 是 3、T_wafer 可 2 或 3，這裡簡化為 2）
  - 派工：各機台挑「最久的可開始工作」（FIFO），資料集沒有指定規則
  - 保養 PM：以日曆時間計、間隔固定（cf 寫 constant）、non-preemptive（等手上這批做完才停）；
    各機台的起始相位隨機錯開，避免同群機台同時保養
  - 維修 EM（只有 Mc&d）：間隔與長度在平均值 ±50% 內均勻亂數（cf 寫 uniform）
  - 投料：每個產品固定間隔（cf 寫 constant time between lot releases），lot = 25 片
  - 處理時間：常數（cf 寫 constant）
操作員（`--operators`）：
  none     不建模
  literal  依 `.ts` 字面：載入時操作員佔用「載入時間 × Operator Load Fraction」、卸載同理（比例都 ≤ 0.067，幾乎不佔用）
  full     操作員佔用整段載入與卸載時間（fraction = 1），用來看最壞情況
  操作員組（PO1、PO2、MT1 各 1 人）有休息（`.os`：60 分/6 小時 + 60 分/12 小時；MT1 為 45 與 30 分），休息是 non-preemptive；
  預防保養與維修需要 MT1 到場（`.ts` 的 Operator Set 欄位），機台等不到人就一直停著。
  資料集的 `.pr` 操作員寫 P01/P02、`.os` 寫 PO1/PO2（字母 O），視為同一組；"P01 & P02" 視為二選一，挑較不忙的。
沒有建模：setup（minifab 資料中為 0）、搬運是否佔用操作員（只當固定延遲）。

occupancy 兩種解讀（見 README「解碼驗證」，公布值無法同時吻合兩者）：
  A  機台佔用 = 載入 + 卸載 + 每批處理時間
  B  機台佔用 = 每批處理時間（載入/卸載與其他 lot 的處理重疊）
  C  機台佔用同 B，但每個 lot 在每步仍要多等「載入 + 卸載」時間才能進下一步（不佔機台）
     C 是唯一同時吻合兩個公布值（純處理 0.6 天、投料 = 最大的 91.3%）的解讀，但那是我們的猜測
"""
from __future__ import annotations

import argparse
import json
import random
import statistics
from collections import defaultdict
from pathlib import Path

import simpy

PARAMS = json.loads((Path(__file__).with_name("minifab_params.json")).read_text(encoding="utf-8"))
LOT_WAFERS = 25
BATCH_ID = {("S1", "Pa wafer"): "1", ("S1", "Pb wafer"): "1", ("S1", "T_wafer"): "1",
            ("S5", "Pa wafer"): "2", ("S5", "Pb wafer"): "3", ("S5", "T_wafer"): "2"}  # T_wafer 原為 "2 or 3"
PRODUCTS = [("Pa wafer", 7.28571), ("Pb wafer", 4.28571), ("T_wafer", 0.42857)]
WARMUP_DAYS = 365


class Lot:
    __slots__ = ("lot_id", "product", "release", "step", "arrive", "finish")

    def __init__(self, lot_id, product, release):
        self.lot_id, self.product, self.release = lot_id, product, release
        self.step, self.arrive, self.finish = 0, release, None


class MiniFab:
    def __init__(self, env: simpy.Environment, seed: int, occupancy: str = "A", travel: bool = True,
                 interarrival_scale: float = 1.0, operators: str = "none",
                 mt1_for_pm: bool = True, breaks: bool = True):
        self.env, self.occupancy, self.travel, self.opmode = env, occupancy, travel, operators
        self.mt1_for_pm = mt1_for_pm
        self.scale = interarrival_scale  # >1 = 投料變稀（負載變輕）
        self.rng = random.Random(seed)
        self.route = {p: [r for r in PARAMS["pr"] if r["product"] == p] for p, _ in PRODUCTS}
        self.queues: dict[tuple[str, str], list[Lot]] = defaultdict(list)  # (step, batch_id) -> lots
        self.group_of_step = {r["step"]: r["group"] for r in self.route["Pa wafer"]}
        self.ts = {g["group"]: g for g in PARAMS["ts"]}
        self.wake = {g: env.event() for g in self.ts}
        self.lots: list[Lot] = []
        self.busy_min: dict[str, float] = defaultdict(float)
        self.ops: dict[str, simpy.PriorityResource] = {}
        self.op_busy: dict[str, float] = defaultdict(float)
        if operators != "none":
            for o in PARAMS["os"]:
                self.ops[o["operator_set"]] = simpy.PriorityResource(env, capacity=o["quantity"])
                for b in (o["breaks"] if breaks else []):
                    env.process(self.op_break(o["operator_set"], b["between"], b["duration"]))

    def op_break(self, name: str, between: float, duration: float):
        """休息：到點後排隊等目前工作做完（優先權高於一般工作），再休息 duration。"""
        yield self.env.timeout(between * self.rng.random())
        while True:
            with self.ops[name].request(priority=-1) as req:
                yield req
                yield self.env.timeout(duration)
            yield self.env.timeout(between)

    def use_op(self, names: list[str], minutes: float):
        """操作員佔用 minutes 分鐘；多個候選挑目前最不忙的。回傳是 generator，用 yield from。"""
        if self.opmode == "none" or minutes <= 0:
            return
        names = [n.replace("P0", "PO") for n in names]  # P01 -> PO1
        name = min(names, key=lambda n: len(self.ops[n].queue) + self.ops[n].count)
        with self.ops[name].request(priority=0) as req:
            yield req
            yield self.env.timeout(minutes)
            self.op_busy[name] += minutes

    # ---- 工作內容 ----
    def step_row(self, lot: Lot) -> dict:
        return self.route[lot.product][lot.step]

    def occupy_time(self, row: dict) -> float:
        base = row["per_batch"]
        return base + row["load"] + row["unload"] if self.occupancy == "A" else base  # B、C 只佔每批時間

    def qkey(self, lot: Lot):
        row = self.step_row(lot)
        return (row["step"], BATCH_ID.get((row["step"], lot.product), "-"))

    def enqueue(self, lot: Lot):
        lot.arrive = self.env.now
        self.queues[self.qkey(lot)].append(lot)
        ev, self.wake[self.group_of_step[self.step_row(lot)["step"]]] = (
            self.wake[self.group_of_step[self.step_row(lot)["step"]]], self.env.event())
        ev.succeed()

    def next_job(self, group: str):
        """回傳 (queue key, lots)：這一群可開始的、等最久的工作。"""
        best = None
        for (step, bid), q in self.queues.items():
            if not q or self.group_of_step[step] != group:
                continue
            need = next(r["batch_max_wafers"] for r in PARAMS["pr"] if r["step"] == step) // LOT_WAFERS
            if len(q) < need:
                continue  # 批次還沒湊滿
            head = q[0].arrive
            if best is None or head < best[0]:
                best = (head, (step, bid), need)
        if best is None:
            return None
        _, key, need = best
        q = self.queues[key]
        lots, self.queues[key] = q[:need], q[need:]
        return key, lots

    # ---- 流程 ----
    def source(self, product: str, rate_per_day: float, horizon: float, n0: int):
        interval = 1440.0 / rate_per_day * self.scale
        yield self.env.timeout(interval * self.rng.random())  # 各產品起始相位錯開
        n = 0
        while self.env.now < horizon:
            n += 1
            lot = Lot(f"{product[:2]}{n:06d}", product, self.env.now)
            self.lots.append(lot)
            self.enqueue(lot)
            yield self.env.timeout(interval)

    def machine(self, group: str, idx: int, horizon: float):
        env, spec = self.env, self.ts[group]
        rng = random.Random(f"{group}-{idx}-{self.rng.random()}")
        pm = next((d for d in spec["downtimes"] if d["name"] == "PM"), None)
        em = next((d for d in spec["downtimes"] if d["name"] == "EM"), None)
        next_pm = pm["between"] * rng.random() if pm else float("inf")
        next_em = em["between"] * (0.5 + rng.random()) if em else float("inf")
        while env.now < horizon:
            if env.now >= next_pm:  # 保養：兩批之間才停；需要 MT1 到場
                if self.opmode == "none" or not self.mt1_for_pm:
                    yield env.timeout(pm["duration"])
                else:
                    yield from self.use_op(["MT1"], pm["duration"])
                next_pm += pm["between"]
                continue
            if env.now >= next_em:
                dur_em = em["duration"] * (0.5 + rng.random())
                if self.opmode == "none" or not self.mt1_for_pm:
                    yield env.timeout(dur_em)
                else:
                    yield from self.use_op(["MT1"], dur_em)
                next_em = env.now + em["between"] * (0.5 + rng.random())
                continue
            job = self.next_job(group)
            if job is None:
                wake = self.wake[group]
                yield wake | env.timeout(max(min(next_pm, next_em) - env.now, 0.001))
                continue
            key, lots = job
            row = self.step_row(lots[0])
            dur = self.occupy_time(row)
            lf, uf = (1.0, 1.0) if self.opmode == "full" else (spec["op_load_fraction"], spec["op_unload_fraction"])
            if self.opmode != "none":
                yield from self.use_op(row["operators"], row["load"] * lf)
            yield env.timeout(dur)
            if self.opmode != "none":
                yield from self.use_op(row["operators"], row["unload"] * uf)
            self.busy_min[group] += dur
            extra = row["load"] + row["unload"] if self.occupancy == "C" else 0.0
            for lot in lots:
                if self.travel or extra:
                    env.process(self.advance(lot, (row["travel"] if self.travel else 0.0) + extra))
                else:
                    self.advance_now(lot)

    def advance(self, lot: Lot, travel: float):
        yield self.env.timeout(travel)
        self.advance_now(lot)

    def advance_now(self, lot: Lot):
        lot.step += 1
        if lot.step == len(self.route[lot.product]):
            lot.finish = self.env.now
        else:
            self.enqueue(lot)


def run(seed: int, years: float, occupancy: str, travel: bool, scale: float = 1.0, operators: str = "none",
        mt1_for_pm: bool = True, breaks: bool = True) -> dict:
    env = simpy.Environment()
    fab = MiniFab(env, seed, occupancy, travel, scale, operators, mt1_for_pm, breaks)
    horizon = years * 365 * 1440
    for i, (p, rate) in enumerate(PRODUCTS):
        env.process(fab.source(p, rate, horizon, i))
    for g, spec in fab.ts.items():
        for k in range(spec["quantity"]):
            env.process(fab.machine(g, k, horizon))
    env.run(until=horizon)
    out = {"util": {g: round(fab.busy_min[g] / (fab.ts[g]["quantity"] * horizon), 3) for g in fab.ts}}
    start = WARMUP_DAYS * 1440
    for p, _ in PRODUCTS:
        done = [l for l in fab.lots if l.product == p and l.release >= start and l.finish is not None]
        out[p] = {"n_done": len(done), "ct_days": round(statistics.fmean((l.finish - l.release) for l in done) / 1440, 3) if done else None}
    out["op_util"] = {k: round(v / horizon, 3) for k, v in fab.op_busy.items()}
    out["unfinished"] = sum(l.finish is None for l in fab.lots)
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--years", type=float, default=10)
    ap.add_argument("--reps", type=int, default=10)
    ap.add_argument("--occupancy", choices=["A", "B", "C"], default="A")
    ap.add_argument("--no-travel", action="store_true")
    ap.add_argument("--scale", type=float, default=1.0, help="投料間隔倍率（>1 負載較輕）")
    ap.add_argument("--operators", choices=["none", "literal", "full"], default="none")
    ap.add_argument("--no-mt1", action="store_true", help="預防保養/維修不需要 MT1（消融實驗）")
    ap.add_argument("--no-breaks", action="store_true", help="操作員不休息（消融實驗）")
    a = ap.parse_args()
    res = [run(s, a.years, a.occupancy, not a.no_travel, a.scale, a.operators, not a.no_mt1, not a.no_breaks) for s in range(1, a.reps + 1)]
    print(f"operators={a.operators} occupancy={a.occupancy} travel={not a.no_travel} scale={a.scale} years={a.years} reps={a.reps}")
    for p, _ in PRODUCTS:
        cts = [r[p]["ct_days"] for r in res if r[p]["ct_days"]]
        print(f"  {p:11s} CT {statistics.fmean(cts):.3f} d (rep sd {statistics.pstdev(cts):.3f}) outs/rep {statistics.fmean(r[p]['n_done'] for r in res):.0f}")
    print("  util", {g: round(statistics.fmean(r['util'][g] for r in res), 3) for g in res[0]['util']},
          "op_util", {k: round(statistics.fmean(r['op_util'].get(k, 0) for r in res), 3) for k in ("PO1", "PO2", "MT1")}, "unfinished/rep", round(statistics.fmean(r['unfinished'] for r in res)))
