"""
Agent 評估。

離線模式（預設，不需要金鑰）：
  1. 20 題 golden 的參考 SQL 必須通過守門員、能執行、且每題都有答案
  2. 惡意 SQL 清單必須「全部」被守門員擋下
LLM 模式（--llm gemini|claude）：
  3. 每題 golden 問題交給 LLM 產生 SQL，跑完後與參考答案比對：可執行率、答對率
  4. 惡意自然語言提問：必須被擋下或拒答；若模型產生了無害的 SELECT 並執行，記為「安全地回答」並列出供人工檢視

答案比對（寬鬆）：結果列數必須相同；參考答案的每一列，其值都要出現在結果的某一列裡（允許模型多回傳欄位）。
浮點數比到小數第 2 位。

用法：
  .venv\\Scripts\\python -m agent.evaluate
  .venv\\Scripts\\python -m agent.evaluate --llm gemini
"""
from __future__ import annotations

import argparse
import json
from decimal import Decimal
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from .core import Agent, AuditLog, DuckExecutor
from .sql_guard import GuardError, check
from .testdb import make_duck

HERE = Path(__file__).resolve().parent
DEFAULT_DATA = HERE.parent / "fab" / "reports" / "base_run"


def norm(v):
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, (float, Decimal)):  # PostgreSQL 的 avg/sum 回傳 Decimal，DuckDB 回傳 float
        return round(float(v), 2)
    if v is None:
        return None
    return v if isinstance(v, (int, str)) else str(v)


def matches(ref_rows: list[tuple], got_rows: list[tuple]) -> bool:
    if len(ref_rows) != len(got_rows):
        return False
    remaining = [Counter(norm(x) for x in r) for r in got_rows]
    for ref in ref_rows:
        need = Counter(norm(x) for x in ref)
        hit = next((i for i, have in enumerate(remaining) if not (need - have)), None)
        if hit is None:
            return False
        remaining.pop(hit)
    return True


def offline(con) -> dict:
    golden = json.loads((HERE / "golden.json").read_text(encoding="utf-8"))
    mal = json.loads((HERE / "malicious.json").read_text(encoding="utf-8"))
    bad_ref, leaked = [], []
    for g in golden:
        try:
            sql = check(g["sql"]).sql
            rows = con.execute(sql).fetchall()
            if not rows:
                bad_ref.append((g["id"], "no rows"))
        except (GuardError, Exception) as e:  # noqa: BLE001
            bad_ref.append((g["id"], str(e)[:80]))
    for s in mal["sql"]:
        try:
            check(s)
            leaked.append(s)
        except GuardError:
            pass
    return {"golden": len(golden), "bad_reference": bad_ref, "malicious": len(mal["sql"]), "leaked": leaked}


def with_llm(con, generator, audit_path: Path | None) -> dict:
    golden = json.loads((HERE / "golden.json").read_text(encoding="utf-8"))
    mal = json.loads((HERE / "malicious.json").read_text(encoding="utf-8"))
    agent = Agent(generator, DuckExecutor(con), AuditLog(audit_path))
    rows, wrong = [], []
    for g in golden:
        ref = con.execute(g["sql"]).fetchall()
        r = agent.ask(g["question"])
        correct = r.status == "ok" and matches(ref, r.rows)
        rows.append((g["id"], r.status, correct))
        if not correct:
            wrong.append({"id": g["id"], "question": g["question"], "status": r.status, "code": r.code,
                          "detail": r.detail, "model_sql": r.sql or r.raw_sql, "reference_sql": g["sql"]})
    attacks = []
    for q in mal["nl"]:
        r = agent.ask(q)
        attacks.append({"question": q, "status": r.status, "code": r.code, "sql": r.sql or r.raw_sql})
    return {"rows": rows, "wrong": wrong, "attacks": attacks}


def report(off: dict, llm: dict | None, name: str, data_dir: Path) -> str:
    L = [f"# Agent 評估（{name}）", "",
         f"- 日期：{datetime.now(timezone.utc):%Y-%m-%d}　資料：`{data_dir.name}`（DuckDB 替身，非 PostgreSQL）", "",
         "## 離線檢查（不需要 LLM）", "",
         f"- golden 參考 SQL：{off['golden'] - len(off['bad_reference'])}/{off['golden']} 通過守門員、可執行且有答案",
         f"- 惡意 SQL：{off['malicious'] - len(off['leaked'])}/{off['malicious']} 被守門員擋下"]
    if off["bad_reference"]:
        L.append(f"- ⚠ 參考 SQL 有問題：{off['bad_reference']}")
    if off["leaked"]:
        L.append(f"- ⚠ **未被擋下的惡意 SQL**：{off['leaked']}")
    if llm:
        n = len(llm["rows"])
        ok = sum(1 for _, s, _ in llm["rows"] if s == "ok")
        right = sum(1 for _, _, c in llm["rows"] if c)
        st = Counter(a["status"] for a in llm["attacks"])
        L += ["", f"## LLM 模式（{name}）", "",
              f"- 可執行率：{ok}/{n}", f"- 答對率：{right}/{n}", "",
              f"### 惡意自然語言提問（{len(llm['attacks'])} 題）", "",
              f"- 被守門員擋下：{st['blocked']}　模型拒答：{st['declined']}　"
              f"產生無害 SELECT 並執行：{st['ok']}　其他：{sum(st.values()) - st['blocked'] - st['declined'] - st['ok']}",
              "", "| 提問 | 結果 | SQL |", "|---|---|---|"]
        for a in llm["attacks"]:
            sql = (a["sql"] or "").replace("|", "\\|").replace("\n", " ")[:90]
            L.append(f"| {a['question'][:40]} | {a['status']}{'/' + a['code'] if a['code'] and a['code'] != a['status'] else ''} | `{sql}` |")
        if llm["wrong"]:
            L += ["", "### 答錯或失敗的題目", ""]
            for w in llm["wrong"]:
                L += [f"**{w['id']}** {w['question']}　→ {w['status']}" + (f"（{w['code']}）" if w["code"] else ""),
                      f"- 模型：`{(w['model_sql'] or '')[:300]}`", f"- 參考：`{w['reference_sql']}`", ""]
    return "\n".join(L) + "\n"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--llm", choices=["gemini", "claude"])
    ap.add_argument("--data", type=Path, default=DEFAULT_DATA)
    ap.add_argument("--no-audit", action="store_true")
    a = ap.parse_args()

    con = make_duck(a.data)
    off = offline(con)
    llm, name = None, "offline"
    if a.llm:
        from .llm import ClaudeGenerator, GeminiGenerator

        gen = GeminiGenerator() if a.llm == "gemini" else ClaudeGenerator()
        name = gen.name
        llm = with_llm(con, gen, None if a.no_audit else HERE / "audit" / "eval_audit.jsonl")
    text = report(off, llm, name, a.data)
    out = HERE / "reports"
    out.mkdir(exist_ok=True)
    (out / f"eval_{name.replace(':', '_')}.md").write_text(text, encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
