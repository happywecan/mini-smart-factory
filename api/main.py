"""
查詢 API。

啟動（本機開發）：uvicorn api.main:app --reload
互動文件：        http://localhost:8000/docs
"""
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Annotated

import psycopg
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from psycopg_pool import PoolTimeout
from pydantic import BaseModel

from . import mes
from .db import TelemetryRepository, create_pool

MAX_LIMIT = 1000


class Health(BaseModel):
    status: str
    database: bool


class Device(BaseModel):
    device_id: str
    line_id: str
    last_seen: datetime


class Telemetry(BaseModel):
    device_id: str
    line_id: str
    seq: int
    ts: datetime
    received_at: datetime
    current_a: float | None
    rpm: float | None
    temperature_c: float | None
    status: str | None


@asynccontextmanager
async def lifespan(app: FastAPI):
    pool = create_pool()
    pool.open()  # 不等 DB 就緒：DB 掛掉時 API 仍要能啟動並回報 /health
    app.state.repo = TelemetryRepository(pool)
    app.state.mes = mes.MesRepository(pool)
    try:
        yield
    finally:
        pool.close()


app = FastAPI(title="Mini Smart Factory API", version="0.2.0", lifespan=lifespan)
app.include_router(mes.router)


def get_repo(request: Request) -> TelemetryRepository:
    return request.app.state.repo


Repo = Annotated[TelemetryRepository, Depends(get_repo)]


@app.exception_handler(psycopg.OperationalError)
@app.exception_handler(PoolTimeout)
def database_unavailable(request: Request, exc: Exception):
    return JSONResponse(status_code=503, content={"detail": "database unavailable"})


@app.exception_handler(mes.MesError)
def mes_error(request: Request, exc: mes.MesError):
    return JSONResponse(status_code=exc.status, content={"detail": exc.detail})


def require_device(repo: TelemetryRepository, device_id: str) -> None:
    if not repo.device_exists(device_id):
        raise HTTPException(status_code=404, detail=f"device '{device_id}' not found")


def as_utc(value: datetime | None) -> datetime | None:
    """沒帶時區的時間一律當作 UTC。"""
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


@app.get("/health", response_model=Health, responses={503: {"model": Health}})
def health(repo: Repo):
    """API 與資料庫是否正常。DB 連不上時回 503。"""
    try:
        repo.ping()
    except (psycopg.OperationalError, PoolTimeout):
        return JSONResponse(status_code=503, content={"status": "error", "database": False})
    return Health(status="ok", database=True)


@app.get("/devices", response_model=list[Device])
def list_devices(repo: Repo):
    """列出所有設備與最後上線時間。"""
    return repo.list_devices()


@app.get("/devices/{device_id}/latest", response_model=Telemetry)
def latest(device_id: str, repo: Repo):
    """某台設備最新的一筆資料。"""
    row = repo.latest(device_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"device '{device_id}' not found")
    return row


@app.get("/devices/{device_id}/telemetry", response_model=list[Telemetry])
def telemetry(
    device_id: str,
    repo: Repo,
    start: Annotated[datetime | None, Query(description="起始時間（含），ISO 8601；沒帶時區視為 UTC")] = None,
    end: Annotated[datetime | None, Query(description="結束時間（含），ISO 8601；沒帶時區視為 UTC")] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = 100,
):
    """時間區間查詢，新的在前。區間內沒資料回空陣列；設備不存在回 404。"""
    start, end = as_utc(start), as_utc(end)
    if start is not None and end is not None and start > end:
        raise HTTPException(status_code=422, detail="start must not be later than end")
    require_device(repo, device_id)
    return repo.telemetry(device_id, start, end, limit)
