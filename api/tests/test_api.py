"""
API 層測試：用假的 repository 取代資料庫，不需要啟動 Docker。
執行：pytest
"""
from datetime import datetime, timezone

import psycopg
import pytest
from fastapi.testclient import TestClient

from api.main import app, get_repo

NOW = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)

ROW = {
    "device_id": "motor01",
    "line_id": "line1",
    "seq": 1,
    "ts": NOW,
    "received_at": NOW,
    "current_a": 5.0,
    "rpm": 1480.0,
    "temperature_c": 40.0,
    "status": "normal",
}


class FakeRepo:
    def __init__(self):
        self.db_up = True
        self.last_query = None

    def ping(self):
        if not self.db_up:
            raise psycopg.OperationalError("down")

    def list_devices(self):
        self.ping()
        return [{"device_id": "motor01", "line_id": "line1", "last_seen": NOW}]

    def device_exists(self, device_id):
        return device_id == "motor01"

    def latest(self, device_id):
        return ROW if device_id == "motor01" else None

    def telemetry(self, device_id, start, end, limit):
        self.last_query = (device_id, start, end, limit)
        return [ROW]


@pytest.fixture
def repo():
    return FakeRepo()


@pytest.fixture
def client(repo):
    app.dependency_overrides[get_repo] = lambda: repo
    # 不用 with：不觸發 lifespan，所以不會真的去連資料庫
    yield TestClient(app)
    app.dependency_overrides.clear()


def test_health_ok(client):
    res = client.get("/health")
    assert res.status_code == 200
    assert res.json() == {"status": "ok", "database": True}


def test_health_reports_database_down(client, repo):
    repo.db_up = False
    res = client.get("/health")
    assert res.status_code == 503
    assert res.json() == {"status": "error", "database": False}


def test_database_down_returns_503(client, repo):
    repo.db_up = False
    assert client.get("/devices").status_code == 503


def test_list_devices(client):
    res = client.get("/devices")
    assert res.status_code == 200
    assert res.json()[0]["device_id"] == "motor01"


def test_latest(client):
    res = client.get("/devices/motor01/latest")
    assert res.status_code == 200
    assert res.json()["seq"] == 1


@pytest.mark.parametrize("path", ["/devices/nope/latest", "/devices/nope/telemetry"])
def test_unknown_device_returns_404(client, path):
    assert client.get(path).status_code == 404


@pytest.mark.parametrize(
    "query",
    [
        "limit=0",
        "limit=1001",
        "limit=abc",
        "start=yesterday",
        "start=2026-01-02T00:00:00Z&end=2026-01-01T00:00:00Z",
    ],
)
def test_bad_query_returns_422(client, query):
    assert client.get(f"/devices/motor01/telemetry?{query}").status_code == 422


def test_limit_defaults_to_100_and_allows_1000(client, repo):
    client.get("/devices/motor01/telemetry")
    assert repo.last_query[3] == 100
    assert client.get("/devices/motor01/telemetry?limit=1000").status_code == 200
    assert repo.last_query[3] == 1000


def test_naive_time_is_treated_as_utc(client, repo):
    # 一個有時區、一個沒有：不能因為無法比較而噴 500
    res = client.get("/devices/motor01/telemetry?start=2026-01-01T00:00:00&end=2026-01-02T00:00:00Z")
    assert res.status_code == 200
    assert repo.last_query[1] == datetime(2026, 1, 1, tzinfo=timezone.utc)
