"""V3 adapter for P6 chip/fundamental screening and composite strategies.

Design boundaries:
- Reuses existing P6/V3 field registry, rule engine, technical inputs, and
  read-only query helpers without modifying shared P6/V1/V2 modules.
- Explicitly isolates market institutional scopes (TWSE: published; TPEx: stocks
  or securities) so distinct scopes never mix or overwrite.
- Stores composite strategies in a dedicated SQLite table
  (`v3_composite_strategies`), leaving legacy `saved_screeners` untouched.
"""
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import Field, ValidationError, model_validator

from app.rules.engine import evaluate
from app.rules.fields import MARKET_FIELDS
from app.rules.schemas import RuleTestRequest, StrictModel, rule_fields
from app.services.market_data_screening import (
    MARKET_DATASETS,
    MARKET_NUMBERS,
    feature_input,
    feature_range,
    technical_inputs,
)
from app.services.screener_quality import ScreenerQuality, TAIPEI

Symbol = Annotated[str, Field(pattern=r"^(?:[0-9]{4,6}|[0-9]{5}[A-Z])$")]
MarketName = Literal["TWSE", "TPEx"]
InstitutionalScope = Literal["published", "stocks", "securities"]


def resolve_institutional_scope(market: MarketName, scope: InstitutionalScope | None) -> InstitutionalScope:
    if market == "TWSE":
        if scope is None or scope == "published":
            return "published"
        raise ValueError("TWSE 市場三大法人僅支援 scope=published")
    if scope is None:
        return "stocks"
    if scope in ("stocks", "securities"):
        return scope
    raise ValueError("TPEx 市場三大法人僅支援 scope=stocks 或 scope=securities")


class V3CompositeScreenRequest(RuleTestRequest):
    allow_market_fields = True
    market: MarketName
    symbols: list[Symbol] = Field(min_length=1, max_length=100)
    history_interval: Literal["day", "week", "month"] = "day"
    history_bars: int = Field(default=360, ge=2, le=600, strict=True)
    candle_table: Literal["candles"] = "candles"
    institutional_market_scope: InstitutionalScope | None = None

    @model_validator(mode="after")
    def validate_scope_and_fields(self):
        self.symbols = list(dict.fromkeys(self.symbols))
        if not (rule_fields(self.rule) & MARKET_FIELDS.keys()):
            raise ValueError("至少需要一個籌碼或基本面欄位")
        self.institutional_market_scope = resolve_institutional_scope(
            self.market, self.institutional_market_scope
        )
        return self


class V3CompositeStrategyCreate(StrictModel):
    name: str = Field(min_length=1, max_length=100, strict=True)
    description: str = Field(default="", max_length=2000, strict=True)
    configuration: V3CompositeScreenRequest

    @model_validator(mode="after")
    def strip_name(self):
        self.name = self.name.strip()
        if not self.name:
            raise ValueError("策略名稱不可空白")
        return self


def _read_market_inputs(repo, fields, symbol, market, at, *, scope, strict, shared):
    observations = {}
    day = at.astimezone(TAIPEI).date()
    for dataset in sorted({MARKET_FIELDS[field][0] for field in fields}):
        start, end = feature_range(dataset, day)
        is_market = dataset in MARKET_DATASETS
        segment = None
        if dataset == "institutional_market":
            segment = scope
        elif dataset == "margin_market" and market == "TPEx":
            segment = "amount"
        cache_key = (dataset, segment)
        if is_market and cache_key in shared:
            rows = shared[cache_key]
        else:
            rows = repo.current(
                dataset,
                start,
                end,
                stock_code=None if is_market else symbol,
                market=market,
                segment=segment,
                page=(100 if is_market else 2, 0),
                as_of=at if strict else None,
            )["data"]
            if is_market:
                shared[cache_key] = rows
        for field in sorted(fields):
            source_dataset, source_field, unit = MARKET_FIELDS[field]
            if source_dataset != dataset:
                continue
            item = feature_input(rows, market, dataset, source_field, unit)
            if item is None:
                continue
            number, evidence = item
            observations[field] = (number, {**evidence, "scope": segment})
    return observations


def screen_composite(payload: V3CompositeScreenRequest, repo, at: datetime, *, strict: bool = False, candle_repo=None):
    """Evaluate technical + chip/fundamental rules with full traceability."""
    fields = rule_fields(payload.rule)
    market_fields = fields & MARKET_FIELDS.keys()
    needs_tech = bool(fields - market_fields)
    if needs_tech and candle_repo is None and not strict:
        raise ValueError("包含技術欄位時需要唯讀 K 線查詢連線")

    quality = ScreenerQuality(payload.history_interval, now=at) if (not strict and needs_tech) else None
    eligible = None
    if not strict and candle_repo is not None:
        eligible = {
            row["symbol"]
            for row in candle_repo.instruments(
                [MARKET_NUMBERS[payload.market]], [], payload.candle_table, payload.symbols
            )
        }

    scope = resolve_institutional_scope(payload.market, payload.institutional_market_scope)
    shared = {}
    results = []
    for symbol in payload.symbols:
        if eligible is not None and symbol not in eligible:
            results.append({
                "symbol": symbol,
                "matched": False,
                "status": "outside_universe",
                "inputs": {},
                "missing_market_fields": sorted(market_fields),
                "warnings": ["商品主檔沒有該市場的有效股票。"],
            })
            continue
        observed = _read_market_inputs(
            repo, market_fields, symbol, payload.market, at,
            scope=scope, strict=strict, shared=shared,
        )
        current, previous, warnings = (
            technical_inputs(candle_repo, payload, symbol, quality) if quality is not None else ({}, {}, [])
        )
        current.update({field: item[0] for field, item in observed.items()})
        decision = evaluate(payload.rule, current, previous)
        if strict and not any(MARKET_FIELDS[field][0] not in MARKET_DATASETS for field in observed):
            decision.update(matched=False, status="insufficient_data", reasons=[])
            warnings.append("缺少可證明此代號與市場在該時點有資料的個股報表。")
        missing = sorted(market_fields - observed.keys())
        if missing:
            warnings.append("部分籌碼或基本面欄位無可用值（已保留 UNKNOWN，不補 0）：" + ", ".join(missing))
        results.append({
            "symbol": symbol,
            **decision,
            "inputs": {field: item[1] for field, item in observed.items()},
            "missing_market_fields": missing,
            "warnings": warnings,
        })

    return {
        "market": payload.market,
        "institutional_market_scope": scope,
        "as_of": at.isoformat(),
        "strict": strict,
        "history_interval": payload.history_interval,
        "matched_count": sum(1 for item in results if item["matched"]),
        "insufficient_data_count": sum(1 for item in results if item["status"] == "insufficient_data"),
        "results": results,
    }


class V3CompositeStrategyStore:
    """Dedicated SQLite table for V3 composite (tech + market-data) strategies."""

    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS v3_composite_strategies (
                id TEXT PRIMARY KEY,
                schema_version INTEGER NOT NULL,
                name TEXT NOT NULL,
                description TEXT NOT NULL,
                configuration TEXT NOT NULL,
                revision INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )""")

    @staticmethod
    def _decode(row):
        if row is None:
            raise KeyError("composite_strategy")
        try:
            configuration = V3CompositeScreenRequest.model_validate(json.loads(row[4])).model_dump(mode="json")
        except (ValidationError, ValueError, TypeError) as exc:
            raise RuntimeError("已儲存複合策略格式無效") from exc
        return {
            "id": row[0],
            "schema_version": row[1],
            "strategy_type": "composite",
            "name": row[2],
            "description": row[3],
            "configuration": configuration,
            "revision": row[5],
            "created_at": row[6],
            "updated_at": row[7],
        }

    def create(self, payload: V3CompositeStrategyCreate) -> dict:
        sid = str(uuid4())
        now = datetime.now(timezone.utc).isoformat()
        cfg = json.dumps(payload.configuration.model_dump(mode="json"), ensure_ascii=False, allow_nan=False)
        row = (sid, 1, payload.name, payload.description, cfg, 1, now, now)
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            db.execute("INSERT INTO v3_composite_strategies VALUES (?,?,?,?,?,?,?,?)", row)
        return self._decode(row)

    def get(self, strategy_id: str) -> dict:
        with closing(sqlite3.connect(self.path, timeout=10)) as db:
            return self._decode(
                db.execute("SELECT * FROM v3_composite_strategies WHERE id=?", (strategy_id,)).fetchone()
            )

    def list(self, limit: int = 50, offset: int = 0) -> dict:
        with closing(sqlite3.connect(self.path, timeout=10)) as db:
            total = db.execute("SELECT COUNT(*) FROM v3_composite_strategies").fetchone()[0]
            rows = db.execute(
                "SELECT * FROM v3_composite_strategies ORDER BY created_at DESC, id LIMIT ? OFFSET ?",
                (limit, offset),
            ).fetchall()
        return {"items": [self._decode(r) for r in rows], "total": total, "limit": limit, "offset": offset}

    def delete(self, strategy_id: str) -> None:
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            if not db.execute("DELETE FROM v3_composite_strategies WHERE id=?", (strategy_id,)).rowcount:
                raise KeyError(strategy_id)
