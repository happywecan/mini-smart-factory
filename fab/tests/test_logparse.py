"""
C 解析器 tools/logparse.c 的測試。需要 gcc（沒有就跳過）。

三種驗證：
  1. 真值比對：log 是我們自己產生的，損毀的種類與數量已知，解析器的統計必須完全吻合，輸出內容也必須完全吻合
  2. 差異測試：同一份輸入，C 版與 Python 參考版（fab/logs.py）的結果必須逐筆相同
  3. 對抗輸入：空檔、沒有結尾換行、CRLF、超長行、NUL 位元組、二進位垃圾——不能崩潰、不能溢位
"""
import random
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "fab"))
import logs  # noqa: E402
import simulator as sim  # noqa: E402

pytestmark = pytest.mark.skipif(shutil.which("gcc") is None, reason="需要 gcc")


@pytest.fixture(scope="module")
def exe(tmp_path_factory):
    out = tmp_path_factory.mktemp("bin") / "logparse.exe"
    r = subprocess.run(["gcc", "-O2", "-Wall", "-Wextra", "-Werror", "-o", str(out), str(ROOT / "tools/logparse.c")],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr  # 任何警告都視為失敗
    return out


def run(exe, data: bytes, tmp_path):
    f = tmp_path / "in.log"
    f.write_bytes(data)
    r = subprocess.run([str(exe), str(f)], capture_output=True)
    assert r.returncode == 0
    stats = dict(kv.split("=") for kv in r.stderr.decode().split())
    rows = r.stdout.decode("latin-1").replace("\r\n", "\n").split("\n")
    assert rows[0] == "ts,tool_id,event,lot_id,step_seq"
    return {k: int(v) for k, v in stats.items()}, [x for x in rows[1:] if x]


@pytest.fixture(scope="module")
def sample():
    fab = sim.simulate("fifo", 3, 1, 27.0)
    return logs.make_log(fab, seed=7)


def test_stats_and_content_match_ground_truth(exe, tmp_path, sample):
    lines, truth, expect_rows = sample
    stats, rows = run(exe, ("\n".join(lines) + "\n").encode("latin-1"), tmp_path)
    assert stats == truth
    assert rows == expect_rows  # 內容逐筆相同（含重送的重複行與順序）
    assert truth["bad_checksum"] > 0 and truth["malformed"] > 0 and truth["too_long"] == 3


def test_c_and_python_reference_agree(exe, tmp_path, sample):
    lines, _, _ = sample
    text = "\n".join(lines) + "\n"
    c_stats, c_rows = run(exe, text.encode("latin-1"), tmp_path)
    py_stats, py_rows = logs.parse_text(text)
    assert c_stats == py_stats and c_rows == py_rows


def test_every_valid_row_is_a_real_event_and_none_are_lost(exe, tmp_path, sample):
    lines, _, _ = sample
    _, rows = run(exe, ("\n".join(lines) + "\n").encode("latin-1"), tmp_path)
    fab = sim.simulate("fifo", 3, 1, 27.0)
    truth_events = {",".join(f) for _, _, f in logs.good_lines(fab)}
    assert set(rows) <= truth_events                   # 沒有憑空多出來的事件
    assert len(set(rows)) > 0.95 * len(truth_events)   # 只有被損毀的那 ~1.5% 遺失


def test_random_fuzz_c_equals_python(exe, tmp_path):
    rng = random.Random(0)
    base = "2026-01-05T00:03:53.751Z|LITHO-01|TRACK_IN|L00001|2"
    pool = []
    for _ in range(3000):
        s = list(base)
        for _ in range(rng.choice([0, 0, 1, 2, 3])):
            op = rng.randrange(4)
            i = rng.randrange(len(s))
            if op == 0:
                s[i] = chr(rng.randrange(32, 127))
            elif op == 1:
                del s[i]
            elif op == 2:
                s.insert(i, rng.choice("|*0AZ-"))
            else:
                s[i] = "|"
        payload = "".join(s)
        # 一半的行重新算正確校驗碼，才會走到「欄位格式」檢查
        pool.append(f"{payload}*{logs.checksum(payload)}" if rng.random() < 0.5 else f"{payload}*{rng.randrange(256):02X}")
    text = "\n".join(pool) + "\n"
    c_stats, c_rows = run(exe, text.encode("latin-1"), tmp_path)
    py_stats, py_rows = logs.parse_text(text)
    assert c_stats == py_stats and c_rows == py_rows


GOOD = f"2026-01-05T00:03:53.751Z|LITHO-01|TRACK_IN|L00001|2"
GOOD_LINE = f"{GOOD}*{logs.checksum(GOOD)}"


@pytest.mark.parametrize(
    "data, ok, total",
    [
        (b"", 0, 0),
        (b"\n\n\n", 0, 0),
        (GOOD_LINE.encode(), 1, 1),                         # 沒有結尾換行
        ((GOOD_LINE + "\r\n").encode() * 2, 2, 2),          # CRLF
        (GOOD_LINE.encode() + b"\x00junk\n", 0, 1),         # NUL 不能把後面的垃圾藏起來
        (b"\xff\xfe\x01\x02\n", 0, 1),                      # 二進位垃圾
        (b"A" * 100000 + b"\n" + GOOD_LINE.encode() + b"\n", 1, 2),  # 超長行之後仍能正常解析下一行
        (b"A" * 100000, 0, 1),                              # 超長且沒有換行
        (b"*" * 300 + b"\n", 0, 1),
    ],
)
def test_adversarial_inputs(exe, tmp_path, data, ok, total):
    stats, rows = run(exe, data, tmp_path)
    assert stats["ok"] == ok and stats["total"] == total and len(rows) == ok
    assert stats["ok"] + stats["bad_checksum"] + stats["malformed"] + stats["too_long"] == stats["total"]


def test_boundary_line_lengths(exe, tmp_path):
    for n, kind in [(255, "malformed"), (256, "too_long")]:
        stats, _ = run(exe, b"X" * n + b"\n", tmp_path)
        assert stats[kind] == 1


def test_date_and_field_validation(exe, tmp_path):
    def line(payload):
        return f"{payload}*{logs.checksum(payload)}\n".encode()

    bad = ["2026-13-05T00:03:53.751Z|LITHO-01|TRACK_IN|L00001|2", "2026-01-05T24:03:53.751Z|LITHO-01|TRACK_IN|L00001|2",
           "2026-01-05T00:03:53.751Z|litho-01|TRACK_IN|L00001|2", "2026-01-05T00:03:53.751Z|LITHO-01|TRACK_UP|L00001|2",
           "2026-01-05T00:03:53.751Z|LITHO-01|TRACK_IN|L0001|2", "2026-01-05T00:03:53.751Z|LITHO-01|TRACK_IN|L00001|0",
           "2026-01-05T00:03:53.751Z|LITHO-01|TRACK_IN|L00001|2|x", "2026-01-05T00:03:53.751Z|LITHO-01|TRACK_IN|L00001"]
    stats, rows = run(exe, b"".join(line(b) for b in bad) + line(GOOD), tmp_path)
    assert stats["ok"] == 1 and stats["malformed"] == len(bad) and rows == [GOOD.replace("|", ",")]


def test_missing_file_exit_code(exe, tmp_path):
    assert subprocess.run([str(exe), str(tmp_path / "nope.log")], capture_output=True).returncode == 2
    assert subprocess.run([str(exe)], capture_output=True).returncode == 1


def test_c_is_faster_than_python_reference(exe, tmp_path, sample, capsys):
    """不是效能保證，只是確認用 C 寫是有意義的。實際倍數印出來供參考（pytest -s 可見）。"""
    import time

    lines, _, _ = sample
    text = ("\n".join(lines) + "\n") * 40  # ~60k 行
    f = tmp_path / "big.log"
    f.write_bytes(text.encode("latin-1"))
    t0 = time.perf_counter()
    subprocess.run([str(exe), str(f)], capture_output=True)
    c = time.perf_counter() - t0
    t0 = time.perf_counter()
    logs.parse_text(text)
    py = time.perf_counter() - t0
    print(f"\n[bench] {text.count(chr(10))} 行：C {c * 1000:.0f} ms（含啟動），Python {py * 1000:.0f} ms，約 {py / c:.1f}×")
    assert c < py
