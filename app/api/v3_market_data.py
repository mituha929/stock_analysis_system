"""V3-owned integration routes reusing P6 auth, rate limits, and read-only DB."""
from datetime import datetime, timezone
import sqlite3
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from mysql.connector import Error as MySQLDriverError

from app.ai.ollama_client import AIError
from app.ai.router import parse_rule_routed
from app.ai.schemas import ParseRequest, ParseResponse
from app.api.market_data import authorize, mysql_reader
from app.api.screener import scan_lock
from app.rules.fields import field_metadata
from app.services.mysql_instrument_repository import MySQLRepositoryError
from app.services.screener_repository import ScreenerRepository
from app.services.v3_market_data_adapter import (
    V3CompositeScreenRequest,
    V3CompositeStrategyCreate,
    screen_composite,
)

router = APIRouter(
    prefix="/api/v1/v3/market-data",
    tags=["V3 籌碼與基本面整合"],
    dependencies=[Depends(authorize)],
)


def _strategy_store(request: Request):
    store = getattr(request.app.state, "v3_composite_strategy_store", None)
    if store is None:
        raise HTTPException(503, "V3 複合策略儲存服務尚未啟動")
    return store


@router.get("/fields", summary="查詢 V3 可用技術／籌碼／基本面欄位與市場範圍口徑")
def list_fields():
    return {
        "fields": field_metadata(market_data=True),
        "institutional_market_scopes": {"TWSE": ["published"], "TPEx": ["stocks", "securities"]},
        "notes": [
            "缺值或未對應的產業財報科目一律保留 UNKNOWN / insufficient_data，不補 0。",
            "上市與上櫃市場法人 scope 不可混用；TPEx 市場融資金額使用官方看板 segment=amount。",
        ],
    }


@router.post("/rule-draft", response_model=ParseResponse, summary="經 A3 路由器產生籌碼／基本面／技術複合規則草稿")
def rule_draft(payload: ParseRequest):
    try:
        return parse_rule_routed(payload, market_data=True)
    except AIError as exc:
        raise HTTPException(exc.status, exc.detail()) from exc


@router.post("/screen", summary="執行 V3 技術＋籌碼／基本面複合選股（唯讀 MySQL）")
def screen(payload: V3CompositeScreenRequest):
    if not scan_lock.acquire(blocking=False):
        raise HTTPException(409, {"code": "scan_busy", "message": "已有選股工作執行中，請稍後重試。"})
    try:
        now = datetime.now(timezone.utc)
        with mysql_reader() as reader, ScreenerRepository() as candle_repo:
            return screen_composite(payload, reader, now, strict=False, candle_repo=candle_repo)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except (MySQLRepositoryError, MySQLDriverError) as exc:
        raise HTTPException(503, "資料庫暫時無法使用") from exc
    finally:
        scan_lock.release()


@router.post("/strategies", status_code=201, summary="儲存 V3 複合選股策略")
def create_strategy(payload: V3CompositeStrategyCreate, store=Depends(_strategy_store)):
    try:
        return store.create(payload)
    except sqlite3.Error as exc:
        raise HTTPException(503, "複合策略儲存暫時無法使用") from exc


@router.get("/strategies", summary="列出 V3 複合選股策略")
def list_strategies(
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    store=Depends(_strategy_store),
):
    try:
        return store.list(limit=limit, offset=offset)
    except (sqlite3.Error, RuntimeError) as exc:
        raise HTTPException(503, str(exc)) from exc


@router.get("/strategies/{strategy_id}", summary="讀取單一 V3 複合選股策略")
def get_strategy(strategy_id: str, store=Depends(_strategy_store)):
    try:
        return store.get(strategy_id)
    except KeyError as exc:
        raise HTTPException(404, "找不到複合策略") from exc
    except (sqlite3.Error, RuntimeError) as exc:
        raise HTTPException(503, str(exc)) from exc


@router.delete("/strategies/{strategy_id}", status_code=204, summary="刪除 V3 複合選股策略")
def delete_strategy(strategy_id: str, store=Depends(_strategy_store)):
    try:
        store.delete(strategy_id)
        return Response(status_code=204)
    except KeyError as exc:
        raise HTTPException(404, "找不到複合策略") from exc
    except sqlite3.Error as exc:
        raise HTTPException(503, "複合策略儲存暫時無法使用") from exc


@router.post("/strategies/{strategy_id}/run", summary="執行已儲存的 V3 複合選股策略（唯讀）")
def run_strategy(strategy_id: str, store=Depends(_strategy_store)):
    try:
        snapshot = store.get(strategy_id)
    except KeyError as exc:
        raise HTTPException(404, "找不到複合策略") from exc
    except (sqlite3.Error, RuntimeError) as exc:
        raise HTTPException(503, str(exc)) from exc
    result = screen(V3CompositeScreenRequest.model_validate(snapshot["configuration"]))
    return {"strategy": snapshot, **result}
