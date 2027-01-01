"""V3.12~V3.14 AI write-action routes (mounted on 8001 standalone service)."""
import sqlite3

from fastapi import APIRouter, Depends, HTTPException, Request

from app.ai.alert_builder import (
    AlertCancelRequest,
    AlertConfirmRequest,
    AlertPreviewRequest,
    alert_preview_store,
    confirm_alert_create,
    make_alert_preview,
)
from app.ai.ollama_client import AIError
from app.ai.save_strategy import SaveAIStrategyRequest, save_ai_strategy
from app.ai.strategy_editor import (
    StrategyModifyCancelRequest,
    StrategyModifyConfirmRequest,
    StrategyModifyPreviewRequest,
    confirm_strategy_modify,
    make_strategy_modify_preview,
    modify_preview_store,
)
from app.api.alerts import service as alert_service_dep
from app.api.saved_screeners import store as saved_screener_store
from app.services.mysql_instrument_repository import MySQLRepositoryError
from app.services.saved_screener_store import InvalidStoredStrategy
from app.services.screener_repository import ScreenerRepository

router = APIRouter(prefix="/api/v1/ai", tags=["V3.12-V3.14 AI 策略與提醒操作"])


def _load_active_instruments(candle_table: str = "candles") -> list[dict]:
    markets = [5, 6] if candle_table == "odd_lot_candle" else [0, 1, 4]
    with ScreenerRepository() as repo:
        return repo.instruments(markets, [], candle_table)


@router.post(
    "/strategies/{strategy_id}/modify/preview",
    summary="V3.12：用自然語言產生已儲存策略的修改前／後白話預覽（不寫入）",
)
def preview_strategy_modify(
    strategy_id: str,
    payload: StrategyModifyPreviewRequest,
    repository=Depends(saved_screener_store),
):
    try:
        strategy = repository.get(strategy_id)
    except KeyError as exc:
        raise HTTPException(404, "找不到選股策略") from exc
    except (InvalidStoredStrategy, sqlite3.Error) as exc:
        raise HTTPException(503, str(exc)) from exc

    if payload.expected_revision is not None and strategy["revision"] != payload.expected_revision:
        refreshed = make_strategy_modify_preview(strategy, payload.instruction, replaces=payload.replaces)
        raise HTTPException(
            409,
            {
                "code": "strategy_revision_conflict",
                "message": f"策略版本已變更為 {strategy['revision']}，已依最新策略重新產生預覽，請先核對。",
                "current_revision": strategy["revision"],
                "refreshed_preview": refreshed,
            },
        )

    try:
        return make_strategy_modify_preview(strategy, payload.instruction, replaces=payload.replaces)
    except AIError as exc:
        raise HTTPException(exc.status, exc.detail()) from exc


@router.post(
    "/strategies/modify/confirm",
    summary="V3.12：確認並套用已儲存策略修改（使用 expected_revision 防並行覆蓋）",
)
def confirm_strategy_modify_route(
    payload: StrategyModifyConfirmRequest,
    repository=Depends(saved_screener_store),
):
    try:
        return confirm_strategy_modify(payload, repository)
    except KeyError as exc:
        raise HTTPException(404, "找不到選股策略，可能已被刪除") from exc
    except AIError as exc:
        detail = exc.detail()
        if exc.code == "strategy_revision_conflict" and exc.errors:
            detail["current_revision"] = exc.errors[0]["current_revision"]
            detail["refreshed_preview"] = exc.errors[0]["refreshed_preview"]
        raise HTTPException(exc.status, detail) from exc
    except (InvalidStoredStrategy, sqlite3.Error) as exc:
        raise HTTPException(503, str(exc)) from exc


@router.post(
    "/strategies/modify/cancel",
    summary="V3.12：取消策略修改預覽並使舊預覽失效",
)
def cancel_strategy_modify_route(payload: StrategyModifyCancelRequest):
    modify_preview_store.invalidate(payload.preview_id)
    return {"cancelled": True}


@router.post(
    "/alerts/preview",
    summary="V3.13：用自然語言產生提醒預覽（解析公司名／代號、條件與預設冷卻，不寫入）",
)
def preview_ai_alert(payload: AlertPreviewRequest):
    try:
        instruments = _load_active_instruments(payload.candle_table)
    except MySQLRepositoryError as exc:
        if payload.symbol is None:
            raise HTTPException(503, f"無法查詢商品主檔以解析公司名稱：{exc}") from exc
        instruments = []
    try:
        return make_alert_preview(payload, instruments)
    except AIError as exc:
        raise HTTPException(exc.status, exc.detail()) from exc


@router.post(
    "/alerts/confirm",
    status_code=201,
    summary="V3.13：確認預覽並建立單筆提醒（重複確認回傳 409）",
)
def confirm_ai_alert(payload: AlertConfirmRequest, alerts=Depends(alert_service_dep)):
    try:
        return confirm_alert_create(payload, alerts)
    except AIError as exc:
        raise HTTPException(exc.status, exc.detail()) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except sqlite3.Error as exc:
        raise HTTPException(503, "提醒儲存暫時無法使用") from exc


@router.post(
    "/alerts/cancel",
    summary="V3.13：取消提醒預覽並使舊預覽失效",
)
def cancel_ai_alert(payload: AlertCancelRequest):
    alert_preview_store.invalidate(payload.preview_id)
    return {"cancelled": True}


@router.post(
    "/rules/save-strategy",
    status_code=201,
    summary="V3.14：從有效的 AI 選股預覽或已確認結果直接儲存為選股策略（單次授權，後續重跑免呼叫模型）",
)
def save_ai_rule_as_strategy(
    payload: SaveAIStrategyRequest,
    repository=Depends(saved_screener_store),
):
    try:
        return save_ai_strategy(payload, repository)
    except AIError as exc:
        raise HTTPException(exc.status, exc.detail()) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except sqlite3.Error as exc:
        raise HTTPException(503, "策略儲存暫時無法使用") from exc
