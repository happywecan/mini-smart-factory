"""
解析 SEMATECH MIMAC 的 minifab 資料集，輸出結構化參數與兩種「處理時間」解讀的檢查。

原始資料不放在 repo（來源：https://p2schedgen.fernuni-hagen.de/index.php/downloads/simulation
的 MIMAC_datasets.zip，頁面沒有標示授權；readme 寫 available to anyone）。
用法：python fab/calibration/minifab_parse.py <minifab 資料夾> [輸出 json]
欄位規格見 MIMAC 附的 testbed.tex。時間單位：分鐘，且都是平均值。
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

GROUP = {"Ma": "Ma&b", "Mb": "Ma&b", "Mc": "Mc&d", "Md": "Mc&d", "Me": "Me"}


def parse_pr(path: Path) -> list[dict]:
    rows = []
    for line in path.read_text(encoding="latin1").splitlines():
        if not line.strip():
            continue
        t = line.split()
        i = next(k for k, x in enumerate(t) if x in ("P01", "P02"))  # 操作員欄（可能是 "P01 & P02"）
        ops = [t[i], t[i + 2]] if t[i + 1] == "&" else [t[i]]  # "P01 & P02" = 兩個操作員組任一個（規格：多筆代表替代資源）
        j = i + 3 if t[i + 1] == "&" else i + 1
        n = t[j:]
        rows.append({
            "product": line[:10].strip(), "step": next(x for x in t if re.fullmatch(r"S\d", x)),
            "tool": t[i - 1], "group": GROUP[t[i - 1]], "operators": ops,
            "load": float(n[0]), "unload": float(n[1]), "per_wafer": float(n[2]),
            "per_lot": float(n[4]), "per_batch": float(n[5]), "batch_max_wafers": int(n[7]),
            "travel": float(t[-2]),
        })
    return rows


def parse_ts(path: Path) -> list[dict]:
    out = []
    for line in path.read_text(encoding="latin1").splitlines():
        if not line.strip():
            continue
        t = line.split()
        qty = int(next(x for x in t if re.fullmatch(r"\d+", x)))
        downs = [{"name": t[k], "type": int(t[k + 1]), "between": float(t[k + 2]), "duration": float(t[k + 3])}
                 for k, x in enumerate(t) if x in ("PM", "EM") and k + 3 < len(t)]
        k = t.index(str(qty))
        out.append({"group": t[0], "quantity": qty, "op_load_fraction": float(t[k + 1]),
                    "op_unload_fraction": float(t[k + 2]), "op_process_fraction": float(t[k + 3]), "downtimes": downs})
    return out


def parse_vr(path: Path) -> list[dict]:
    return [{"product": l.split()[2] if False else " ".join(l.split()[:-2]), "start_rate_per_day": float(l.split()[-2]), "lot_size": int(l.split()[-1])}
            for l in path.read_text(encoding="latin1").splitlines() if l.strip()]


def parse_os(path: Path) -> list[dict]:
    out = []
    for line in path.read_text(encoding="latin1").splitlines():
        if not line.strip():
            continue
        t = line.split()
        qty_i = next(k for k, x in enumerate(t) if re.fullmatch(r"\d+", x))
        nums = [float(x) for x in t[qty_i + 1:] if re.fullmatch(r"\d+\.\d+", x)]
        out.append({"operator_set": t[0], "quantity": int(t[qty_i]),
                    "breaks": [{"between": nums[k], "duration": nums[k + 1]} for k in range(0, len(nums) - 1, 2)]})
    return out


def check(rows: list[dict], ts: list[dict]) -> dict:
    """兩種解讀：A = 載入 + 卸載 + 每批時間；B = 只算每批時間。比對公布值（raw 0.6 天、投料 = 最大投料的 91.3%）。"""
    qty = {g["group"]: g["quantity"] for g in ts}
    steps = [r for r in rows if r["product"] == "Pa wafer"]
    res = {}
    for name, f in {"A_load+unload+batch": lambda r: r["load"] + r["unload"] + r["per_batch"],
                    "B_batch_only": lambda r: r["per_batch"]}.items():
        need: dict[str, float] = {}
        for r in steps:
            need[r["group"]] = need.get(r["group"], 0) + f(r) / (r["batch_max_wafers"] / 25)
        cap = {g: round(1440 * qty[g] / m, 2) for g, m in need.items()}
        res[name] = {"raw_days_per_lot": round(sum(f(r) for r in steps) / 1440, 3), "max_lots_per_day": cap,
                     "load_at_12_lots_per_day": round(12 / min(cap.values()), 3)}
    return res


if __name__ == "__main__":
    d = Path(sys.argv[1])
    rows, ts, vr = parse_pr(d / "Mf.pr"), parse_ts(d / "Mf.ts"), parse_vr(d / "Mf.vr")
    out = {"source": "SEMATECH MIMAC minifab", "pr": rows, "ts": ts, "vr": vr, "os": parse_os(d / "Mf.os"), "check": check(rows, ts),
           "published": {"raw_days": 0.6, "load_pct_of_max": 91.3, "avg_cycle_days": [1.8, 1.8, 1.9]}}
    dest = Path(sys.argv[2]) if len(sys.argv) > 2 else Path(__file__).with_name("minifab_params.json")
    dest.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(out["check"], ensure_ascii=False, indent=1)); print("->", dest)
