"""V3.15 API routes for scheduled saved screeners (mounted on 8001)."""
import sqlite3
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response

from app.services.scheduled_screener import ScheduleEnabledRequest, ScheduleUpsertRequest

router = APIRouter(prefix="/api/v1/scheduled-screeners", tags=["V3.15 定期自動選股排程"])


def _scheduler(request: Request):
    svc = getattr(request.app.state, "scheduled_screener_service", None)
    if svc is None:
        raise HTTPException(503, "定期選股排程服務尚未啟動")
    return svc


@router.get("", summary="列出所有策略排程、狀態與下次執行時間")
def list_schedules(svc=Depends(_scheduler)):
    try:
        return {"items": svc.list()}
    except sqlite3.Error as exc:
        raise HTTPException(503, "排程儲存暫時無法使用") from exc


@router.put("/{strategy_id}", summary="建立或更新已儲存策略的排程設定")
def upsert_schedule(strategy_id: str, payload: ScheduleUpsertRequest, svc=Depends(_scheduler)):
    try:
        return svc.upsert(strategy_id, payload)
    except KeyError as exc:
        raise HTTPException(404, "找不到指定的已儲存策略") from exc
    except sqlite3.Error as exc:
        raise HTTPException(503, "排程儲存暫時無法使用") from exc


@router.patch("/{strategy_id}/enabled", summary="啟用或停用策略排程")
def toggle_schedule(strategy_id: str, payload: ScheduleEnabledRequest, svc=Depends(_scheduler)):
    try:
        return svc.set_enabled(strategy_id, payload.enabled)
    except KeyError as exc:
        raise HTTPException(404, "找不到該策略的排程設定") from exc
    except sqlite3.Error as exc:
        raise HTTPException(503, "排程儲存暫時無法使用") from exc


@router.delete("/{strategy_id}", status_code=204, summary="刪除策略排程（保留策略本體與歷史通知）")
def delete_schedule(strategy_id: str, svc=Depends(_scheduler)):
    try:
        svc.delete(strategy_id)
        return Response(status_code=204)
    except KeyError as exc:
        raise HTTPException(404, "找不到該策略的排程設定") from exc
    except sqlite3.Error as exc:
        raise HTTPException(503, "排程儲存暫時無法使用") from exc


@router.post("/{strategy_id}/run", summary="立即執行一次排程比對（建立基準或偵測新符合股票並寫入通知中心）")
def trigger_schedule_now(strategy_id: str, svc=Depends(_scheduler)):
    try:
        return svc.run_schedule(strategy_id, force=True)
    except KeyError as exc:
        raise HTTPException(404, "找不到該策略的排程設定") from exc
    except sqlite3.Error as exc:
        raise HTTPException(503, "排程儲存暫時無法使用") from exc


@router.get("/{strategy_id}/runs", summary="查詢策略排程最近執行紀錄")
def list_schedule_runs(
    strategy_id: str,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    svc=Depends(_scheduler),
):
    try:
        return {"items": svc.runs(strategy_id, limit=limit)}
    except sqlite3.Error as exc:
        raise HTTPException(503, "排程儲存暫時無法使用") from exc
