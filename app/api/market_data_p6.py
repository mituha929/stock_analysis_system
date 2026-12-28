"""Private rule drafts, screens and strict historical replay over market reports."""
from datetime import date, datetime, timezone
import re
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from mysql.connector import Error as MySQLDriverError
from pydantic import AwareDatetime, Field, model_validator

from app.ai.ollama_client import AIError, OllamaClient, OllamaConfig
from app.ai.rule_parser import parse_rule
from app.ai.schemas import ParseRequest, ParseResponse
from app.api.ai_rules import parse_lock
from app.api.market_data import Market, Page, authorize, market_name, mysql_reader
from app.api.screener import scan_lock
from app.rules.fields import MARKET_FIELDS, field_metadata
from app.rules.schemas import RuleTestRequest, rule_fields
from app.services.market_data_queries import MarketDataQueries
from app.services.market_data_screening import MARKET_DATASETS, evaluate_market_rules
from app.services.mysql_instrument_repository import MySQLRepositoryError
from app.services.screener_repository import ScreenerRepository

router = APIRouter(prefix="/api/v1/market-data", tags=["P6 籌碼選股與回測"],
                   dependencies=[Depends(authorize)])
Symbol = Annotated[str, Field(pattern=r"^(?:[0-9]{4,6}|[0-9]{5}[A-Z])$")]
Dataset = Literal["institutional_stock", "institutional_market", "margin", "margin_market", "revenue", "income", "balance"]


class MarketRuleRequest(RuleTestRequest):
    allow_market_fields = True
    symbols: list[Symbol] = Field(min_length=1, max_length=100)
    market: Market
    history_interval: Literal["day", "week", "month"] = "day"
    candle_table: Literal["candles"] = "candles"

    @model_validator(mode="after")
    def market_scope(self):
        self.market = market_name(self.market)
        self.symbols = list(dict.fromkeys(self.symbols))
        if not rule_fields(self.rule) & MARKET_FIELDS.keys():
            raise ValueError("至少需要一個籌碼或基本面欄位")
        return self


class MarketScreenRequest(MarketRuleRequest):
    history_bars: int = Field(default=360, ge=2, le=600, strict=True)


class MarketDraftRequest(ParseRequest):
    history_interval: Literal["day", "week", "month"] = "day"


class MarketBacktestRequest(MarketRuleRequest):
    as_of: list[AwareDatetime] = Field(min_length=1, max_length=60)

    @model_validator(mode="after")
    def historical_scope(self):
        fields = rule_fields(self.rule)
        if fields - MARKET_FIELDS.keys():
            raise ValueError("嚴格回測只接受具備歷史版本的籌碼與基本面欄位")
        if all(MARKET_FIELDS[field][0] in MARKET_DATASETS for field in fields):
            raise ValueError("嚴格回測至少需要一個個股欄位，以核對歷史股票與市場")
        if any(left >= right for left, right in zip(self.as_of, self.as_of[1:])):
            raise ValueError("as_of 必須依時間遞增且不可重複")
        if self.as_of[-1] > datetime.now(timezone.utc):
            raise ValueError("as_of 不可晚於現在")
        if len(self.symbols) * len(self.as_of) > 200:
            raise ValueError("每次最多 200 個股票與時點組合")
        return self


def validate_period_range(dataset, start, end):
    def position(value):
        if dataset in {"income", "balance"}:
            if not re.fullmatch(r"[0-9]{4}-Q[1-4]", value):
                raise ValueError
            return int(value[:4]) * 4 + int(value[-1])
        if dataset == "revenue":
            day = date.fromisoformat(value + "-01")
            if day.isoformat()[:7] != value:
                raise ValueError
            return day.year * 12 + day.month
        day = date.fromisoformat(value)
        if day.isoformat() != value:
            raise ValueError
        return day.toordinal()

    limit = 20 if dataset in {"income", "balance"} else 60 if dataset == "revenue" else 366
    try:
        if not 0 <= position(end) - position(start) < limit:
            raise ValueError
    except ValueError as exc:
        raise HTTPException(422, f"請指定有效的起訖期別，最多 {limit} 個期間") from exc


@router.get("/fields", summary="列出籌碼、基本面和技術規則欄位")
def fields():
    return {"fields": field_metadata(True), "backtest_fields": list(MARKET_FIELDS)}


@router.post("/rule-draft", response_model=ParseResponse, summary="用 Ollama 產生待確認的選股規則")
def rule_draft(payload: MarketDraftRequest):
    if not parse_lock.acquire(blocking=False):
        raise HTTPException(409, "已有條件解析正在進行")
    try:
        return parse_rule(payload, OllamaClient(OllamaConfig.from_env()), market_data=True)
    except AIError as exc:
        raise HTTPException(exc.status, exc.detail()) from exc
    finally:
        parse_lock.release()


@router.get("/as-of", summary="查詢指定時點可得的報表版本")
def as_of_report(dataset: Dataset, market: Market, as_of: AwareDatetime,
                 start: Annotated[str, Query(max_length=10)], end: Annotated[str, Query(max_length=10)],
                 page: Page, stock_code: Symbol | None = None,
                 scope: Literal["stocks", "securities", "published", "amount"] | None = None):
    if as_of > datetime.now(timezone.utc):
        raise HTTPException(422, "as_of 不可晚於現在")
    validate_period_range(dataset, start, end)
    market = market_name(market)
    if (stock_code is None) != (dataset in MARKET_DATASETS):
        raise HTTPException(422, "個股資料需要 stock_code，市場資料使用 market")
    if dataset == "institutional_market":
        allowed = ("stocks", "securities") if market == "TPEx" else ("published",)
        scope = scope or allowed[0]
        if scope not in allowed:
            raise HTTPException(422, "市場法人統計範圍不符")
    elif scope is not None and not (dataset == "margin_market" and market == "TPEx" and scope == "amount"):
        raise HTTPException(422, "資料集不支援這個統計範圍")
    with mysql_reader() as repo:
        data = repo.current(dataset, start, end, stock_code=stock_code, market=market, segment=scope,
                            page=page, as_of=as_of)
    return {"as_of": as_of, **data}


@router.post("/screen", summary="以最新報表和完整 K 線執行選股規則")
def screen(payload: MarketScreenRequest):
    if not scan_lock.acquire(blocking=False):
        raise HTTPException(409, "已有選股或回測正在執行")
    try:
        at = datetime.now(timezone.utc)
        with ScreenerRepository() as session:
            repo = MarketDataQueries(session.connection, mysql=True)
            results = evaluate_market_rules(payload, repo, at, candle_repo=session)
        return {"market": payload.market, "evaluated_at": at,
                "matched_count": sum(row["matched"] for row in results), "results": results}
    except (MySQLRepositoryError, MySQLDriverError) as exc:
        raise HTTPException(503, "無法讀取選股資料") from exc
    finally:
        scan_lock.release()


@router.post("/backtest", summary="按指定時點重播規則，計算符合與資料不足次數")
def backtest(payload: MarketBacktestRequest):
    if not scan_lock.acquire(blocking=False):
        raise HTTPException(409, "已有選股或回測正在執行")
    try:
        with mysql_reader() as repo:
            results = [{"as_of": point, "results": evaluate_market_rules(payload, repo, point, strict=True)}
                       for point in payload.as_of]
        decisions = [decision for point in results for decision in point["results"]]
        return {"market": payload.market, "decision_count": len(decisions),
                "matched_count": sum(row["matched"] for row in decisions),
                "insufficient_data_count": sum(row["status"] == "insufficient_data" for row in decisions),
                "results": results}
    finally:
        scan_lock.release()
