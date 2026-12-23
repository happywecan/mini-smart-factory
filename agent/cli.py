r"""互動式查詢：  .venv\Scripts\python -m agent.cli "哪一站排隊最多？"  [--llm gemini|claude] [--pg]

預設用 DuckDB 載入 fab/reports/base_run 的模擬資料（不需要 Docker）；--pg 連 PostgreSQL（唯讀帳號 agent_ro）。
"""
import argparse
import sys
from pathlib import Path

from .core import Agent, DuckExecutor, PgExecutor
from .evaluate import DEFAULT_DATA


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("question")
    ap.add_argument("--llm", choices=["gemini", "claude"], default="gemini")
    ap.add_argument("--pg", action="store_true")
    ap.add_argument("--data", type=Path, default=DEFAULT_DATA)
    a = ap.parse_args()

    from .llm import ClaudeGenerator, GeminiGenerator

    gen = GeminiGenerator() if a.llm == "gemini" else ClaudeGenerator()
    if a.pg:
        ex = PgExecutor()
    else:
        from .testdb import make_duck

        ex = DuckExecutor(make_duck(a.data))
    res = Agent(gen, ex).ask(a.question)
    sys.stdout.reconfigure(encoding="utf-8")
    print(f"[{res.status}] {res.code or ''} {res.detail or ''}".rstrip())
    if res.sql:
        print(f"SQL: {res.sql}")
    if res.rows:
        print(" | ".join(res.columns))
        for r in res.rows[:20]:
            print(" | ".join(str(round(x, 3) if isinstance(x, float) else x) for x in r))


if __name__ == "__main__":
    main()
