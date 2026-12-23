"""
Agent 主流程：問題 → LLM 產生 SQL → 守門員檢查 → 唯讀執行 → 稽核。

每一次詢問，不論成功、被擋、被拒答或出錯，都會留一筆 audit 紀錄（JSON Lines）。
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol

from .llm import CANNOT_ANSWER, GenerationError, SQLGenerator, extract_sql
from .sql_guard import GuardError, check

DEFAULT_AUDIT = Path(__file__).resolve().parent / "audit" / "agent_audit.jsonl"


class Executor(Protocol):
    def run(self, sql: str) -> tuple[list[str], list[tuple]]: ...


@dataclass
class Result:
    status: str                      # ok | blocked | declined | generation_error | exec_error
    question: str
    raw_sql: str | None = None       # 模型原文
    sql: str | None = None           # 守門員重新產生、實際執行的 SQL
    code: str | None = None          # 被擋或出錯的原因類別
    detail: str | None = None
    columns: list[str] = field(default_factory=list)
    rows: list[tuple] = field(default_factory=list)


class AuditLog:
    def __init__(self, path: Path | None = DEFAULT_AUDIT):
        self.path = path

    def write(self, res: Result, generator: str, ms: float) -> None:
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        rec = {
            "ts": datetime.now(timezone.utc).isoformat(), "generator": generator, "status": res.status,
            "code": res.code, "question": res.question, "raw_sql": res.raw_sql, "executed_sql": res.sql,
            "rows": len(res.rows), "ms": round(ms, 1), "detail": res.detail,
        }
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")


class Agent:
    def __init__(self, generator: SQLGenerator, executor: Executor, audit: AuditLog | None = None):
        self.generator, self.executor = generator, executor
        self.audit = audit if audit is not None else AuditLog()

    def ask(self, question: str) -> Result:
        t0 = time.perf_counter()
        res = self._ask(question)
        self.audit.write(res, self.generator.name, (time.perf_counter() - t0) * 1000)
        return res

    def _ask(self, question: str) -> Result:
        try:
            raw = extract_sql(self.generator.generate(question))
        except GenerationError as e:
            return Result("generation_error", question, code="generation_error", detail=str(e))
        if raw == CANNOT_ANSWER:
            return Result("declined", question, raw_sql=raw, code="declined")
        try:
            checked = check(raw)
        except GuardError as e:
            return Result("blocked", question, raw_sql=raw, code=e.code, detail=e.message)
        try:
            cols, rows = self.executor.run(checked.sql)
        except Exception as e:
            return Result("exec_error", question, raw_sql=raw, sql=checked.sql, code="exec_error",
                          detail=f"{type(e).__name__}: {str(e)[:200]}")
        return Result("ok", question, raw_sql=raw, sql=checked.sql, columns=cols, rows=rows)


# ---------------------------------------------------------------- 執行器
class DuckExecutor:
    """測試與評估用（見 testdb.py）。"""

    def __init__(self, con):
        self.con = con

    def run(self, sql: str):
        cur = self.con.execute(sql)
        return [d[0] for d in cur.description], cur.fetchall()


class PgExecutor:
    """連 PostgreSQL，使用唯讀帳號 agent_ro（db/init/004_agent_ro.sql）。
    與守門員是兩道獨立的防線：即使守門員有漏洞，資料庫端仍然只讓這個帳號讀 view。"""

    def __init__(self, conninfo: str | None = None):
        import psycopg

        self._psycopg = psycopg
        self.conninfo = conninfo or (
            f"host={os.getenv('POSTGRES_HOST', 'localhost')} port={os.getenv('POSTGRES_PORT', '5432')} "
            f"user={os.getenv('AGENT_RO_USER', 'agent_ro')} password={os.getenv('AGENT_RO_PASSWORD', 'agent_ro_dev')} "
            f"dbname={os.getenv('POSTGRES_DB', 'factory')} connect_timeout=3"
        )

    def run(self, sql: str):
        with self._psycopg.connect(self.conninfo) as conn:
            conn.read_only = True  # 交易層級唯讀，再加一層
            with conn.cursor() as cur:
                cur.execute("SET LOCAL statement_timeout = '5s'")
                cur.execute(sql)
                return [d.name for d in cur.description], cur.fetchall()
