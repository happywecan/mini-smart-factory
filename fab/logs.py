"""
機台事件 log：產生器（含刻意注入的損毀）與 Python 參考解析器。

格式、判定順序與 tools/logparse.c 完全相同（兩邊用同一份規格寫，才能做差異測試）：
    <ts>|<tool>|<TRACK_IN|TRACK_OUT>|<lot>|<step>*<XOR 校驗碼 2 位大寫 hex>

產生 log：  .venv\\Scripts\\python fab/logs.py --days 3 --out fab/out/machine.log
"""
from __future__ import annotations

import argparse
import random
import re
import sys
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import simulator as sim  # noqa: E402

MAX_LINE = 255
_TS = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z")
_TOOL = re.compile(r"[A-Z]{1,8}-\d{2}")
_LOT = re.compile(r"[A-Z]\d{5}")


def checksum(payload: str) -> str:
    x = 0
    for b in payload.encode("latin-1"):
        x ^= b
    return f"{x:02X}"


def fmt_ts(minutes: float) -> str:
    t = sim.EPOCH + timedelta(minutes=minutes)
    return t.strftime("%Y-%m-%dT%H:%M:%S.") + f"{t.microsecond // 1000:03d}Z"


def good_lines(fab: sim.Fab) -> list[tuple[float, str, tuple]]:
    """依時間排序的合法事件：(時間, 完整一行, (ts, tool, event, lot, step))。"""
    ev = []
    for r in fab.history:
        if r["track_in"] is None:
            continue
        for kind, t in (("TRACK_IN", r["track_in"]), ("TRACK_OUT", r["track_out"])):
            fields = (fmt_ts(t), r["tool_id"], kind, r["lot_id"], str(r["step_seq"]))
            payload = "|".join(fields)
            ev.append((t, f"{payload}*{checksum(payload)}", fields))
    ev.sort(key=lambda e: (e[0], e[1]))
    return ev


def make_log(fab: sim.Fab, seed: int = 0, p_flip=0.01, p_trunc=0.005, p_dup=0.01, p_garbage=0.002, n_long=3):
    """回傳 (行列表, 真值)。真值是這份 log 的「正確解析結果」，用來驗證解析器。"""
    rng = random.Random(seed)
    lines, expect_rows = [], []
    truth = {"total": 0, "ok": 0, "bad_checksum": 0, "malformed": 0, "too_long": 0}

    def add_good(line, fields):
        lines.append(line); truth["total"] += 1; truth["ok"] += 1; expect_rows.append(",".join(fields))

    for _, line, fields in good_lines(fab):
        u = rng.random()
        if u < p_flip:  # 位元組損毀：換掉 payload 內一個字元（不動校驗碼本身）
            pos = rng.randrange(len(line) - 3)
            repl = rng.choice([c for c in "0123456789ABCXYZ-" if c != line[pos]])
            lines.append(line[:pos] + repl + line[pos + 1:])
            truth["total"] += 1; truth["bad_checksum"] += 1
        elif u < p_flip + p_trunc:  # 傳輸中斷：行被截斷
            lines.append(line[: rng.randrange(1, len(line))])
            truth["total"] += 1; truth["malformed"] += 1
        else:
            add_good(line, fields)
            if rng.random() < p_dup:  # 重送：完全相同的合法行出現兩次
                add_good(line, fields)
        if rng.random() < p_garbage:
            lines.append("###" + "".join(chr(rng.randrange(33, 127)) for _ in range(rng.randrange(5, 40))).replace("*", "+"))
            truth["total"] += 1; truth["malformed"] += 1
    for _ in range(n_long):  # 超長行：不能讓解析器緩衝區溢位
        pos = rng.randrange(len(lines) + 1)
        lines.insert(pos, "X" * rng.randrange(MAX_LINE + 1, 5000))
        truth["total"] += 1; truth["too_long"] += 1
    return lines, truth, expect_rows


def parse_line(line: str) -> tuple[str, tuple | None]:
    """Python 參考解析器。回傳 (類別, 欄位)；類別 ∈ ok / bad_checksum / malformed / too_long。"""
    if len(line) > MAX_LINE:
        return "too_long", None
    if "\x00" in line or len(line) < 4 or line[-3] != "*" or not re.fullmatch(r"[0-9A-F]{2}", line[-2:]):
        return "malformed", None
    payload = line[:-3]
    if checksum(payload) != line[-2:]:
        return "bad_checksum", None
    parts = payload.split("|")
    if (len(parts) != 5 or "*" in payload or not _TS.fullmatch(parts[0]) or not _valid_date(parts[0])
            or not _TOOL.fullmatch(parts[1]) or parts[2] not in ("TRACK_IN", "TRACK_OUT")
            or not _LOT.fullmatch(parts[3]) or not re.fullmatch(r"[1-9]", parts[4])):
        return "malformed", None
    return "ok", tuple(parts)


def _valid_date(ts: str) -> bool:
    mo, d, h, mi, s = int(ts[5:7]), int(ts[8:10]), int(ts[11:13]), int(ts[14:16]), int(ts[17:19])
    return 1 <= mo <= 12 and 1 <= d <= 31 and h <= 23 and mi <= 59 and s <= 59


def parse_text(text: str):
    """與 C 版相同的行切割：\\n 結尾、去掉行尾 \\r、空行不計。"""
    stats = {"total": 0, "ok": 0, "bad_checksum": 0, "malformed": 0, "too_long": 0}
    rows = []
    for raw in text.split("\n"):
        line = raw[:-1] if raw.endswith("\r") else raw
        if not line:
            continue
        kind, fields = parse_line(line)
        stats["total"] += 1
        stats[kind] += 1
        if fields:
            rows.append(",".join(fields))
    return stats, rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=float, default=3)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--out", type=Path, default=Path(__file__).parent / "out" / "machine.log")
    a = ap.parse_args()
    fab = sim.simulate("fifo", a.days, a.seed, 27.0)
    lines, truth, _ = make_log(fab, seed=a.seed)
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_bytes(("\n".join(lines) + "\n").encode("latin-1"))
    print(f"[logs] {len(lines)} 行 → {a.out}；真值 {truth}")


if __name__ == "__main__":
    main()
