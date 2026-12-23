"""
階段 3 實驗：派工規則比較、瓶頸分析、Little's Law 驗證、what-if（每站各加一台機台）。

用法：  .venv\\Scripts\\python fab/analysis/experiment.py
輸出：  fab/reports/  下的 CSV、圖與 tables.md（報告的數字都從這裡來，不手抄）

實驗設計重點：
  - 每個設定跑 N_SEEDS 個 seed；同一個 seed 下三種規則面對「完全相同的投料與機台故障」，
    所以用「配對差」比較（規則 − FIFO），不是比兩組平均。
  - 暖機：丟掉前 WARMUP_DAYS 天投料的 lot（系統一開始是空的，不代表穩態）。
  - 觀察窗：只看 [WARMUP, DAYS - TAIL] 之間投料的 lot。到觀察結束還沒做完的 lot 不丟掉，以截至當時的停留時間計入。
"""
from __future__ import annotations

import math
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
matplotlib.rcParams["font.sans-serif"] = ["Microsoft JhengHei", "Microsoft YaHei", "PMingLiU", "DejaVu Sans"]
matplotlib.rcParams["axes.unicode_minus"] = False
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import simulator as sim  # noqa: E402

OUT = Path(__file__).resolve().parents[1] / "reports"
DAYS, WARMUP_DAYS, TAIL_DAYS, N_SEEDS = 30, 3, 3, 15
RULES = ["fifo", "spt", "cr"]
LOADS = {"輕載 (30分/lot)": 30.0, "基準 (27分/lot)": 27.0, "重載 (25分/lot)": 25.0}
BASE_IA = 27.0
MEAN_MULT = sum([0.9, 1.0, 1.15]) / 3

# t 分配 97.5% 臨界值（自由度 = N_SEEDS-1），不引入 scipy
T975 = {9: 2.262, 14: 2.145, 19: 2.093, 29: 2.045}


def ci95(x: np.ndarray) -> float:
    t = T975.get(len(x) - 1, 1.96)
    return t * x.std(ddof=1) / math.sqrt(len(x))


def window_lots(fab: sim.Fab):
    lo, hi = WARMUP_DAYS * 1440, (DAYS - TAIL_DAYS) * 1440
    return [l for l in fab.lots if lo <= l.release < hi]


def metrics(fab: sim.Fab) -> dict:
    """沒做完的 lot 不能丟掉（否則會獎勵「把難做的 lot 永遠留在線上」的規則，見 D-016）：
    它們的 cycle time 以「到觀察結束為止已停留的時間」計入（真實值只會更大，所以是下限），
    且若交期已過就算逾期。"""
    lots = window_lots(fab)
    end = fab.horizon
    stay = lambda l: ((l.finish if l.finish is not None else end) - l.release) / 60  # noqa: E731
    ct = np.array([stay(l) for l in lots])
    hot = np.array([stay(l) for l in lots if l.priority == 1])
    normal = np.array([stay(l) for l in lots if l.priority == 0])
    late = [(l.finish > l.due) if l.finish is not None else (end > l.due) for l in lots]
    days = DAYS - WARMUP_DAYS - TAIL_DAYS
    return {
        "lots": len(lots), "unfinished": sum(l.finish is None for l in lots),
        "throughput_per_day": sum(l.finish is not None for l in lots) / days,
        "ct_mean_h": ct.mean(), "ct_p95_h": np.percentile(ct, 95), "ct_max_h": ct.max(),
        "ct_hot_h": hot.mean(), "ct_normal_h": normal.mean(),
        "late_rate": np.mean(late),
    }


def run_grid() -> pd.DataFrame:
    rows = []
    for load, ia in LOADS.items():
        for seed in range(1, N_SEEDS + 1):
            for rule in RULES:
                rows.append({"load": load, "interarrival": ia, "seed": seed, "rule": rule,
                             **metrics(sim.simulate(rule, DAYS, seed, ia))})
    return pd.DataFrame(rows)


def paired_table(df: pd.DataFrame, metric: str) -> pd.DataFrame:
    """每個負載下：各規則的平均值，以及相對 FIFO 的配對差與 95% 信賴區間。"""
    out = []
    for load, g in df.groupby("load", sort=False):
        piv = g.pivot(index="seed", columns="rule", values=metric)
        for rule in RULES:
            d = (piv[rule] - piv["fifo"]).to_numpy()
            out.append({"load": load, "rule": rule, "mean": piv[rule].mean(),
                        "diff_vs_fifo": d.mean() if rule != "fifo" else 0.0,
                        "ci95": ci95(d) if rule != "fifo" else 0.0})
    return pd.DataFrame(out)


def theory_util(ia: float, stations=None) -> dict:
    """排隊論：ρ = λ·E[S] / c。不靠模擬就能算的「紙上利用率」。
    重入式路徑下，同一站的負載是路徑上各次造訪的處理時間相加。"""
    load = {}
    for name, mean in sim.ROUTE:
        load[name] = load.get(name, 0.0) + mean
    return {name: (1 / ia) * load[name] * MEAN_MULT / c for name, c in (stations or sim.STATIONS)}


# ---------------------------------------------------------------- 瓶頸分析（讀 CSV，模擬 BI 工具的用法）
def bottleneck(csv_dir: Path) -> pd.DataFrame:
    def read(name: str, cols: list[str]) -> pd.DataFrame:
        d = pd.read_csv(csv_dir / name)
        for c in cols:  # 時間字串帶微秒與時區，明確指定格式避免 pandas 猜錯
            d[c] = pd.to_datetime(d[c], format="ISO8601", utc=True)
        return d

    hist = read("lot_history.csv", ["arrive_ts", "track_in_ts", "track_out_ts"])
    states = read("tool_state.csv", ["start_ts", "end_ts"])
    states["hours"] = (states.end_ts - states.start_ts).dt.total_seconds() / 3600
    done = hist.dropna(subset=["track_out_ts"]).copy()
    done["queue_min"] = (done.track_in_ts - done.arrive_ts).dt.total_seconds() / 60
    done["proc_min"] = (done.track_out_ts - done.track_in_ts).dt.total_seconds() / 60

    by_state = states.pivot_table(index="station", columns="state", values="hours", aggfunc="sum", fill_value=0)
    total = by_state.sum(axis=1)
    out = pd.DataFrame({
        "utilization": by_state["PRD"] / total,
        "availability": (by_state["PRD"] + by_state["SBY"]) / total,
        "downtime_h_per_tool": (by_state["UDT"] + by_state["SDT"]) / states.groupby("station").tool_id.nunique(),
    })
    step = done.groupby("step_name").agg(avg_queue_min=("queue_min", "mean"), avg_proc_min=("proc_min", "mean"),
                                         p95_queue_min=("queue_min", lambda s: s.quantile(0.95)))
    out = out.join(step)
    out["queue_share_of_stay"] = out.avg_queue_min / (out.avg_queue_min + out.avg_proc_min)
    return out.loc[[n for n, _ in sim.STATIONS]]


# ---------------------------------------------------------------- Little's Law
def littles_law(ia: float, seed: int = 1) -> dict:
    """L = λ·W：平均在製品數 = 到達率 × 平均停留時間。

    兩邊都由同一份 fab.lots 算出，只能檢查統計計算是否一致（差距主要來自觀察窗邊界），
    抓不到弄丟的 lot；漏單由 sim.check_conservation 負責。"""
    fab = sim.simulate("fifo", DAYS, seed, ia)
    lo, hi = WARMUP_DAYS * 1440, DAYS * 1440
    # L：觀察窗內「在系統裡的 lot 數」的時間平均 = 所有 lot 在窗內的停留時間總和 / 窗長
    stay = sum(max(0.0, min(l.finish if l.finish is not None else hi, hi) - max(l.release, lo)) for l in fab.lots)
    L = stay / (hi - lo)
    arrivals = [l for l in fab.lots if lo <= l.release < hi]
    lam = len(arrivals) / (hi - lo)
    W = np.mean([(l.finish if l.finish is not None else hi) - l.release for l in arrivals])
    return {"L_wip": L, "lambda_per_min": lam, "W_min": W, "lambda_x_W": lam * W, "gap_pct": (L - lam * W) / L * 100}


# ---------------------------------------------------------------- what-if
def whatif(ia: float) -> pd.DataFrame:
    rows = []
    for extra in [None] + [n for n, _ in sim.STATIONS]:
        stations = [(n, c + (1 if n == extra else 0)) for n, c in sim.STATIONS]
        ms = [metrics(sim.simulate("fifo", DAYS, s, ia, stations)) for s in range(1, N_SEEDS + 1)]
        rows.append({"extra_tool_at": extra or "（不加）",
                     "ct_mean_h": np.mean([m["ct_mean_h"] for m in ms]),
                     "late_rate": np.mean([m["late_rate"] for m in ms]),
                     "throughput_per_day": np.mean([m["throughput_per_day"] for m in ms])})
    return pd.DataFrame(rows)


# ---------------------------------------------------------------- 交期寬鬆度不同時，CR 有沒有用？
def due_spread_experiment(spread: float = 0.6) -> pd.DataFrame:
    """所有 lot 交期寬鬆度相同時，CR 幾乎等於 FIFO（見報告）。讓每個 lot 的交期寬鬆度不同，檢驗 CR 的價值。"""
    rows = []
    old = sim.DUE_SPREAD
    sim.DUE_SPREAD = spread
    try:
        for load, ia in [("基準 (27分/lot)", 27.0), ("重載 (25分/lot)", 25.0)]:
            late = {r: np.array([metrics(sim.simulate(r, DAYS, s, ia))["late_rate"] for s in range(1, N_SEEDS + 1)]) * 100
                    for r in RULES}
            row = {"FIFO": f"{late['fifo'].mean():.1f}"}
            for r in ["spt", "cr"]:
                d = late[r] - late["fifo"]
                row[r.upper()] = f"{late[r].mean():.1f} ({d.mean():+.1f} ± {ci95(d):.1f})"
            rows.append(pd.Series(row, name=load))
    finally:
        sim.DUE_SPREAD = old
    return pd.DataFrame(rows)


# ---------------------------------------------------------------- 圖
def plot_rules(df: pd.DataFrame, path: Path):
    fig, axes = plt.subplots(1, 3, figsize=(13, 3.8))
    for ax, (metric, title, scale) in zip(axes, [("ct_mean_h", "平均 cycle time (小時)", 1),
                                                 ("ct_p95_h", "P95 cycle time (小時)", 1),
                                                 ("late_rate", "逾期率 (%)", 100)]):
        t = paired_table(df, metric)
        x = np.arange(len(LOADS))
        for i, rule in enumerate(RULES):
            sub = t[t.rule == rule]
            g = df[df.rule == rule].groupby("load", sort=False)[metric]
            ax.bar(x + (i - 1) * 0.27, g.mean().to_numpy() * scale, 0.27, label=rule.upper(),
                   yerr=g.sem().to_numpy() * scale * (T975.get(N_SEEDS - 1, 1.96)), capsize=2)
        ax.set_xticks(x, [l.split(" ")[0] for l in LOADS])
        ax.set_title(title)
        ax.grid(axis="y", alpha=0.3)
    axes[0].legend()
    fig.suptitle(f"三種派工規則（{N_SEEDS} 個 seed 平均，誤差線 = 95% CI）")
    fig.tight_layout()
    fig.savefig(path, dpi=130)
    plt.close(fig)


def plot_bottleneck(b: pd.DataFrame, path: Path):
    fig, axes = plt.subplots(1, 2, figsize=(10, 3.8))
    axes[0].bar(b.index, b.utilization * 100, color=["#888" if i != b.utilization.idxmax() else "#c0392b" for i in b.index])
    axes[0].set_title("機台利用率 (%)")
    axes[1].bar(b.index, b.avg_queue_min, color=["#888" if i != b.avg_queue_min.idxmax() else "#c0392b" for i in b.index])
    axes[1].set_title("平均排隊時間 (分鐘)")
    for ax in axes:
        ax.grid(axis="y", alpha=0.3)
    fig.suptitle("瓶頸站（基準負載、FIFO、30 天）")
    fig.tight_layout()
    fig.savefig(path, dpi=130)
    plt.close(fig)


def plot_whatif(w: pd.DataFrame, path: Path, ia: float):
    fig, ax = plt.subplots(figsize=(7, 3.6))
    ax.bar(w.extra_tool_at, w.ct_mean_h, color=["#888"] + ["#2e86c1"] * (len(w) - 1))
    ax.set_title(f"每站各加 1 台機台後的平均 cycle time（小時，{ia:g} 分/lot，FIFO）")
    ax.grid(axis="y", alpha=0.3)
    fig.tight_layout()
    fig.savefig(path, dpi=130)
    plt.close(fig)


def md(df: pd.DataFrame, floatfmt="{:.2f}") -> str:
    cols = list(df.columns)
    lines = ["| " + " | ".join(map(str, [df.index.name or ""] + cols)) + " |", "|" + "---|" * (len(cols) + 1)]
    for idx, r in df.iterrows():
        lines.append("| " + " | ".join([str(idx)] + [floatfmt.format(v) if isinstance(v, float) else str(v) for v in r]) + " |")
    return "\n".join(lines)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    df = run_grid()
    df.to_csv(OUT / "rule_comparison_runs.csv", index=False)

    parts = [f"<!-- 由 fab/analysis/experiment.py 產生；{N_SEEDS} seeds × {DAYS} 天，暖機 {WARMUP_DAYS} 天 -->\n"]
    for metric, title, scale in [("ct_mean_h", "平均 cycle time（小時）", 1), ("ct_p95_h", "P95 cycle time（小時）", 1),
                                 ("late_rate", "逾期率（%）", 100), ("ct_hot_h", "Hot lot 平均 cycle time（小時）", 1),
                                 ("ct_normal_h", "一般 lot 平均 cycle time（小時）", 1),
                                 ("throughput_per_day", "產出（lot/天）", 1),
                                 ("unfinished", "觀察結束時仍未完成的 lot 數", 1),
                                 ("ct_max_h", "最慢的 lot 停留時間（小時，下限）", 1)]:
        t = paired_table(df, metric)
        t[["mean", "diff_vs_fifo", "ci95"]] *= scale
        wide = t.pivot(index="load", columns="rule", values=["mean", "diff_vs_fifo", "ci95"])
        wide = wide.reindex(list(LOADS))
        rows = {}
        for load in wide.index:
            rows[load] = {"FIFO": f"{wide.loc[load, ('mean', 'fifo')]:.2f}"}
            for r in ["spt", "cr"]:
                rows[load][r.upper()] = (f"{wide.loc[load, ('mean', r)]:.2f} "
                                         f"({wide.loc[load, ('diff_vs_fifo', r)]:+.2f} ± {wide.loc[load, ('ci95', r)]:.2f})")
        parts.append(f"### {title}\n\n括號內 = 相對 FIFO 的配對差 ± 95% CI（CI 含 0 代表沒有顯著差異）\n\n" + md(pd.DataFrame(rows).T))
    plot_rules(df, OUT / "fig_rules.png")

    parts.append("### 紙上利用率（排隊論 ρ = λ·E[S]/c）\n\n" + md(pd.DataFrame(
        {ln: {k: v * 100 for k, v in theory_util(ia).items()} for ln, ia in LOADS.items()}).round(1)))

    csv_dir = OUT / "base_run"
    sim.export(sim.simulate("fifo", DAYS, 1, BASE_IA), csv_dir)
    b = bottleneck(csv_dir)
    b.to_csv(OUT / "bottleneck.csv")
    parts.append("### 瓶頸分析（基準負載，seed=1，由 CSV 算出）\n\n" + md(b.round(3)))
    plot_bottleneck(b, OUT / "fig_bottleneck.png")

    ll = pd.DataFrame({ln: littles_law(ia) for ln, ia in LOADS.items()}).T
    parts.append("### Little's Law 一致性檢查（L 應接近 λ×W；抓不到漏單）\n\n" + md(ll, "{:.4f}"))

    cons = pd.DataFrame({ln: sim.check_conservation(sim.simulate("fifo", DAYS, 1, ia)) for ln, ia in LOADS.items()}).T
    parts.append("### 漏單檢查（released = shipped + queued + running，FIFO，seed=1）\n\n" + md(cons))

    for ia in (27.0, 25.0):
        w = whatif(ia)
        w.to_csv(OUT / f"whatif_{int(ia)}.csv", index=False)
        parts.append(f"### What-if：每站各加 1 台機台（{ia:g} 分/lot，FIFO）\n\n" + md(w.set_index("extra_tool_at"), "{:.3f}"))
        if ia == 25.0:
            plot_whatif(w, OUT / "fig_whatif.png", ia)

    ds = due_spread_experiment()
    parts.append("### 逾期率（%）— 每個 lot 的交期寬鬆度不同（FLOW_FACTOR × 1±0.6）\n\n"
                 "括號內 = 相對 FIFO 的配對差 ± 95% CI\n\n" + md(ds))

    (OUT / "tables.md").write_text("\n\n".join(parts) + "\n", encoding="utf-8")
    print((OUT / "tables.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    main()
