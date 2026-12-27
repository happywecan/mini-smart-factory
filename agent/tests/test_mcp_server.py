"""用真的 MCP 用戶端連到伺服器測試（資料庫用 DuckDB 替身，不需要 Docker 與金鑰）。"""
import asyncio
import json

import httpx
import pytest
from mcp import Client

from agent.core import AuditLog, DuckExecutor
from agent.evaluate import DEFAULT_DATA
from agent.mcp_server import build, security
from agent.testdb import make_duck


@pytest.fixture
def fab(tmp_path):
    if not DEFAULT_DATA.exists():
        pytest.skip("先執行 fab/analysis/experiment.py 產生 fab/reports/base_run")
    log = tmp_path / "audit.jsonl"
    return build(DuckExecutor(make_duck(DEFAULT_DATA)), AuditLog(log)), log


def call(server, name, **args):
    async def go():
        async with Client(server) as c:
            return await c.call_tool(name, args)
    result = asyncio.run(go())
    assert not result.is_error, result.content
    return result


def data(result):
    return json.loads(result.content[0].text)


def test_only_read_only_tools_are_exposed(fab):
    async def go():
        async with Client(fab[0]) as c:
            return (await c.list_tools()).tools
    tools = asyncio.run(go())
    assert {t.name for t in tools} == {"station_overview", "get_schema", "query_fab"}
    assert all(t.annotations.read_only_hint for t in tools)


def test_station_overview_finds_the_bottleneck(fab):
    r = data(call(fab[0], "station_overview"))
    assert r["ok"] and r["data_source"] == "simulation"
    assert [x["step_name"] for x in r["rows"]][0] == "LITHO" and len(r["rows"]) == 5
    assert r["rows"][0]["avg_queue_min"] == pytest.approx(75.5, abs=0.1)


def test_schema_and_query(fab):
    assert "v_fab_step_stats" in call(fab[0], "get_schema").content[0].text
    r = data(call(fab[0], "query_fab", sql="SELECT count(*) AS n FROM v_fab_lot_cycle"))
    assert r["rows"] == [{"n": 1546}] and not r["may_be_truncated"]


def test_large_result_is_capped_and_flagged(fab):
    r = data(call(fab[0], "query_fab", sql="SELECT * FROM v_fab_lot_cycle"))
    assert r["row_count"] == 200 and r["may_be_truncated"]


@pytest.mark.parametrize("sql", [
    "DELETE FROM fab_lot", "SELECT * FROM fab_lot", "SELECT 1; DROP TABLE fab_lot", "SELECT pg_sleep(10)",
])
def test_unsafe_sql_is_refused_and_audited(fab, sql):
    server, log = fab
    r = data(call(server, "query_fab", sql=sql))
    assert r["ok"] is False and r["reason"] and "rows" not in r
    rec = json.loads(log.read_text(encoding="utf-8").splitlines()[-1])
    assert (rec["status"], rec["generator"], rec["executed_sql"]) == ("blocked", "mcp", None)


@pytest.mark.parametrize("headers,ok", [
    ({"host": "host.docker.internal:8100"}, True),
    ({"host": "evil.example:8100"}, False),
    ({"host": "127.0.0.1:8100", "origin": "https://evil.example"}, False),
])
def test_http_rejects_foreign_hosts_and_browser_origins(fab, headers, ok):
    app = fab[0].streamable_http_app(stateless_http=True, json_response=True, transport_security=security(8100))
    body = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}}

    async def go():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://127.0.0.1:8100") as c:
                return await c.post("/mcp", json=body, headers={"accept": "application/json, text/event-stream", **headers})
    status = asyncio.run(go()).status_code
    assert (status == 200) if ok else (status in (403, 421))

def test_live_mode_says_so_and_sorts_by_current_queue(tmp_path):
    if not DEFAULT_DATA.exists():
        pytest.skip("先執行 fab/analysis/experiment.py 產生 fab/reports/base_run")
    server = build(DuckExecutor(make_duck(DEFAULT_DATA)), AuditLog(tmp_path / "a.jsonl"), live=True)
    r = data(call(server, "station_overview"))
    queued = [x["queued_lots"] for x in r["rows"]]
    assert r["data_source"] == "live_simulation" and queued == sorted(queued, reverse=True)
