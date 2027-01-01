from threading import Lock

from fastapi import APIRouter, HTTPException, Request

from app.ai.ollama_client import AIError, OllamaClient, OllamaConfig
from app.ai.preview_provider import parse_preview_rule
from app.ai.rule_parser import parse_rule
from app.ai.router import RoutingConfig, default_limiter, default_routing_log, parse_rule_routed
from app.ai.schemas import ParseRequest, ParseResponse, ValidateRequest, ValidateResponse
from app.ai.validation import validated_rule
from app.ai.preview_schemas import PreviewRequest, ReviseRequest, ExecuteRequest, InvalidateRequest
from app.ai.preview_store import preview_store
from app.ai.preview_service import make_preview, revise_preview, confirmed_data
from app.ai.save_strategy import issue_save_token, revoke_save_token_for_preview
from app.ai.single_stock import STOCK_INTENTS, make_entry_preview, analyze_entry
from app.ai.rule_preview import input_issues
from app.api.screener import scan_lock
from app.services.screener_repository import ScreenerRepository
from app.services.screener_service import screen
from app.services.screener_quality import ScreenerQuality
from app.services.mysql_instrument_repository import MySQLRepositoryError
from app.services.v3_watchlist import resolve_watchlist

router = APIRouter(prefix="/api/v1/ai/rules")
parse_lock = Lock()


@router.get("/routing", tags=["V3.8 自然語言規則解析"], summary="查看 Ollama 任務路由設定與佇列狀態（不含提示詞與秘密）")
def routing_status():
    try:
        base = OllamaConfig.from_env()
        cfg = RoutingConfig.from_env(base)
        return {
            "enabled": base.enabled,
            "mode": cfg.mode,
            "small_enabled": cfg.small_enabled,
            "small_model": cfg.small_model,
            "large_model": cfg.large_model,
            "small_timeout_seconds": cfg.small_timeout,
            "large_timeout_seconds": cfg.large_timeout,
            "max_concurrency": 1,
            "keep_alive": base.keep_alive,
            "queue": default_limiter.snapshot(),
            "recent": default_routing_log.recent(20),
        }
    except AIError as exc:
        raise HTTPException(exc.status, exc.detail()) from exc


@router.post("/parse", response_model=ParseResponse, tags=["V3.8 自然語言規則解析"], summary="將自然語言解析為待確認的規則草稿",
             description="僅呼叫設定的 Ollama，驗證現有欄位、型態及規則深度。不執行選股、不讀寫資料庫、不呼叫群益。語意仍須人工確認；未解決條件回傳 rule=null。")
def parse_rules(payload: ParseRequest):
    if not parse_lock.acquire(blocking=False):
        raise HTTPException(409, {"code": "ai_busy", "message": "已有條件解析正在進行，請稍後重試。"})
    try:
        return parse_rule(payload, OllamaClient(OllamaConfig.from_env()))
    except AIError as exc:
        raise HTTPException(exc.status, exc.detail()) from exc
    finally:
        parse_lock.release()


@router.post("/parse-routed", response_model=ParseResponse, tags=["V3.8 自然語言規則解析"], summary="經 L0/L1/L2/ASK 路由器解析自然語言規則草稿",
             description="使用確定性任務分類、單並發有界佇列、小模型失敗最多升級一次大模型。預設關閉小模型導流。")
def parse_rules_routed(payload: ParseRequest):
    try:
        return parse_rule_routed(payload)
    except AIError as exc:
        raise HTTPException(exc.status, exc.detail()) from exc


@router.post("/validate", response_model=ValidateResponse, tags=["V3.9 規則驗證"],
             summary="驗證規則草稿，不呼叫模型或執行選股",
             description="檢查欄位、運算子、型態、數值範圍與 AND/OR 結構。錯誤以 errors[].path 的 JSON Pointer 定位；通過不代表語意正確，仍須人工確認。")
def validate_rules(payload: ValidateRequest):
    try:
        return ValidateResponse(rule=validated_rule(payload.rule))
    except AIError as exc:
        raise HTTPException(exc.status, exc.detail()) from exc


@router.post("/preview", tags=["V3.10 AI 條件預覽"],summary="產生白話規則及待確認版本，不執行選股")
def preview_rules(payload: PreviewRequest, request: Request):
    if payload.replaces:
        preview_store.invalidate(payload.replaces)
        revoke_save_token_for_preview(payload.replaces)
    entry=make_entry_preview(payload)
    if entry is not None:
        return entry
    issues=input_issues(payload.text,payload.settings)
    watchlist=None
    if payload.settings.universe.kind=="watchlist":
        try:
            watchlist=resolve_watchlist(request)
        except HTTPException as exc:
            issues.append(str(exc.detail))
    owns_parse = False
    try:
        parsed = None
        if not issues and watchlist != []:
            if payload.provider == "qwen":
                if not parse_lock.acquire(blocking=False):
                    raise AIError("ai_busy", "本機模型正在處理其他工作，請稍後再試。", 409)
                owns_parse = True
            parsed = parse_preview_rule(
                ParseRequest(text=payload.text, history_interval=payload.history_interval), payload.provider,
            )
        return make_preview(payload.text,payload.settings,parsed,issues,watchlist)
    except AIError as exc:
        detail = exc.detail()
        if payload.provider == "gemini" and (
            exc.code.startswith("gemini_")
            or exc.code in {"invalid_json", "invalid_rule", "invalid_assumption", "unsupported_field"}
        ):
            detail["can_retry_with_qwen"] = True
        raise HTTPException(exc.status, detail) from exc
    finally:
        if owns_parse:
            parse_lock.release()


@router.post("/preview/revise",tags=["V3.10 AI 條件預覽"],summary="修改已有草稿，產生新預覽並使舊版本失效")
def revise_rules(payload: ReviseRequest):
    try: return revise_preview(payload)
    except AIError as exc: raise HTTPException(exc.status,exc.detail()) from exc


@router.post("/preview/invalidate",tags=["V3.10 AI 條件預覽"],summary="修改輸入後使舊預覽失效")
def invalidate_rules(payload: InvalidateRequest):
    revoke_save_token_for_preview(payload.preview_id)
    if payload.editable: preview_store.revoke_for_edit(payload.preview_id)
    else: preview_store.invalidate(payload.preview_id)
    return {"invalidated":True}


@router.post("/execute",tags=["V3.11 確認選股"],summary="執行已確認規則或單股分析，唯讀 MySQL")
def execute_rules(payload: ExecuteRequest):
    if not scan_lock.acquire(blocking=False):
        raise HTTPException(409,{"code":"scan_busy","message":"已有選股執行中，請稍後再試；預覽尚未消耗。"})
    owns_parse=False
    try:
        preview=preview_store.read(payload.preview_id,payload.revision)
        if preview.get("intent") in STOCK_INTENTS:
            if not parse_lock.acquire(blocking=False):
                raise AIError("scan_busy","已有 AI 解析進行中，請稍後再試；預覽尚未消耗。",409)
            owns_parse=True
            return analyze_entry(payload,OllamaClient(OllamaConfig.from_env()),ScreenerRepository)
        data,config=confirmed_data(payload)
        policy=ScreenerQuality(
            config.history_interval,
            use_previous_trading_day=payload.settings.use_previous_trading_day,
        )
        with ScreenerRepository() as repository:
            result=screen(config,repository,data["resolved_watchlist"],quality_policy=policy)
        revoke_save_token_for_preview(payload.preview_id)
        exec_save_token=issue_save_token(
            config.model_dump(mode="json"), source_kind="execution", original_text=data["original_text"]
        )
        return {**result,"save_token":exec_save_token,"confirmed_preview":dict(revision=payload.revision,
            original_text=data["original_text"],configuration=config.model_dump(mode="json"),
            resolved_watchlist=data["resolved_watchlist"],assumptions=data["assumptions"])}
    except AIError as exc:
        raise HTTPException(exc.status,exc.detail()) from exc
    except MySQLRepositoryError as exc:
        raise HTTPException(503,{"code":"database_unavailable","message":str(exc)+"；本次預覽已消耗，重試前請重新預覽及確認。"}) from exc
    except ValueError as exc:
        raise HTTPException(422,{"code":"invalid_execution","message":str(exc)}) from exc
    finally:
        if owns_parse: parse_lock.release()
        scan_lock.release()
