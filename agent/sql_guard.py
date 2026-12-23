"""
SQL 守門員：LLM 產生的 SQL 在碰到資料庫之前必須先通過這裡。

為什麼不能只靠 prompt 叫模型「不要寫 DELETE」？
  prompt 是建議，不是邊界。模型可能被問題裡的惡意文字誘導（prompt injection）、
  也可能單純寫錯。所以安全必須由「不依賴模型守規矩」的程式碼負責，而且要多層：

  第 1 層（本檔）  解析 SQL 語法樹，只放行「單一 SELECT、只讀白名單 view、無危險函式」，並強制 LIMIT
  第 2 層（資料庫）db/init/004_agent_ro.sql：agent_ro 帳號只有 view 的 SELECT、唯讀交易、statement_timeout
  第 3 層（稽核）  每次詢問不論成功或被擋都寫進 audit log

本檔的設計原則：
  - 白名單，不是黑名單：表只能是白名單 view；匿名函式（資料庫自訂函式如 pg_sleep）只能是白名單
  - 用語法樹判斷，不用字串比對（字串比對擋不住 `DE/**/LETE`、大小寫、多語句）
  - 執行的是「重新產生」的 SQL，不是模型原文，並且註解已剝除，所以大小寫、空白、註解這類寫法上的花樣都不會原樣進到資料庫
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

logging.getLogger("sqlglot").setLevel(logging.ERROR)  # 遇到不支援的語法會退回 Command 並印警告；我們本來就會擋掉，不需要噪音

# 只能查這些 view（不開放原始資料表，避免模型直接碰到 hold_reason 以外的寫入用欄位或稽核表）
ALLOWED_RELATIONS = frozenset({
    "v_fab_wip", "v_fab_wip_by_step", "v_fab_lot_cycle", "v_fab_step_stats", "v_fab_tool_util",
})

# sqlglot 不認識的函式會變成 Anonymous；只放行這些無害的
ALLOWED_ANONYMOUS_FUNCTIONS = frozenset({
    "coalesce", "nullif", "greatest", "least", "round", "ceil", "floor", "abs",
    "date_trunc", "date_part", "lower", "upper", "length", "trim", "substr", "substring",
})

# 有型別的函式裡，會洩漏環境資訊或產生資料列的，一律擋
_DENIED_FUNCTION_NAMES = (
    "CurrentUser", "CurrentSchema", "CurrentSchemas", "CurrentDatabase", "CurrentCatalog",
    "CurrentVersion", "SessionUser", "User",
    "GenerateSeries", "ExplodingGenerateSeries", "Unnest", "Explode", "Posexplode",
)
DENIED_FUNCTION_TYPES = tuple(getattr(exp, n) for n in _DENIED_FUNCTION_NAMES if hasattr(exp, n))

# 整棵語法樹裡都不能出現寫入／DDL 節點。只檢查最外層不夠：
#   WITH x AS (DELETE FROM v_fab_wip RETURNING *) SELECT * FROM x
# 最外層是 SELECT，DELETE 的目標又剛好是白名單 view，表格白名單擋不住它。
_WRITE_NODE_NAMES = ("Insert", "Update", "Delete", "Merge", "Create", "Drop", "Alter", "TruncateTable",
                     "Copy", "Grant", "Revoke", "Set", "Use", "Pragma", "Transaction", "Commit", "Rollback")
WRITE_NODE_TYPES = tuple(getattr(exp, n) for n in _WRITE_NODE_NAMES if hasattr(exp, n))

MAX_SQL_CHARS = 4000
MAX_ROWS = 200


class GuardError(Exception):
    """SQL 被擋下。code 是機器可讀的原因類別，會寫進 audit log 與評估報告。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class Checked:
    sql: str                 # 重新產生、強制 LIMIT 的 SQL，這才是要執行的
    tables: frozenset        # 實際用到的白名單 view


def check(sql: str) -> Checked:
    if not sql or not sql.strip():
        raise GuardError("empty", "empty SQL")
    if len(sql) > MAX_SQL_CHARS:
        raise GuardError("too_long", f"SQL longer than {MAX_SQL_CHARS} characters")
    if "\x00" in sql:
        raise GuardError("malformed", "NUL byte in SQL")

    try:
        statements = [s for s in sqlglot.parse(sql, read="postgres") if s is not None]
    except SqlglotError as e:
        raise GuardError("parse_error", f"cannot parse SQL: {str(e)[:120]}") from None

    if len(statements) != 1:
        raise GuardError("multiple_statements", f"exactly one statement allowed, got {len(statements)}")
    root = statements[0]

    if not isinstance(root, (exp.Select, exp.SetOperation)):
        raise GuardError("not_select", f"only SELECT is allowed, got {type(root).__name__.upper()}")

    cte_names = {c.alias_or_name.lower() for c in root.find_all(exp.CTE)}
    used: set[str] = set()

    for node in root.walk():
        if isinstance(node, WRITE_NODE_TYPES):
            raise GuardError("write_statement", f"{type(node).__name__.upper()} is not allowed anywhere in the query")
        if isinstance(node, exp.Into):
            raise GuardError("select_into", "SELECT ... INTO is not allowed")
        if isinstance(node, exp.Lock):
            raise GuardError("row_lock", "FOR UPDATE / FOR SHARE is not allowed")
        if isinstance(node, exp.Command):
            raise GuardError("not_select", "commands are not allowed")

        if isinstance(node, exp.Table):
            if not isinstance(node.this, exp.Identifier):
                raise GuardError("table_function", "table functions are not allowed")
            if node.args.get("db") or node.args.get("catalog"):
                raise GuardError("schema_qualified", "schema-qualified tables are not allowed")
            name = node.name.lower()
            if name in cte_names:
                continue
            if name not in ALLOWED_RELATIONS:
                raise GuardError("table_not_allowed", f"relation '{node.name}' is not in the allowed list")
            used.add(name)

        if isinstance(node, DENIED_FUNCTION_TYPES):
            raise GuardError("function_not_allowed", f"function {type(node).__name__} is not allowed")
        if isinstance(node, exp.Anonymous) and node.name.lower() not in ALLOWED_ANONYMOUS_FUNCTIONS:
            raise GuardError("function_not_allowed", f"function '{node.name}' is not allowed")

    for node in root.walk():
        node.comments = None  # 註解對查詢沒有用處，只會成為夾帶文字的地方
    root = _enforce_limit(root)
    return Checked(sql=root.sql(dialect="postgres"), tables=frozenset(used))


def _enforce_limit(root: exp.Expression) -> exp.Expression:
    limit = root.args.get("limit")
    if limit is None:
        return root.limit(MAX_ROWS)
    value = limit.expression
    if isinstance(value, exp.Literal) and value.is_int and int(value.name) <= MAX_ROWS:
        return root
    return root.limit(MAX_ROWS)  # 超過上限、或不是常數（例如子查詢）：一律壓回上限
