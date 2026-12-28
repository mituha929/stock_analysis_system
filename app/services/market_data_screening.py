"""Build rule inputs from saved reports, with an optional historical cutoff."""
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace

from app.rules.context import build_context
from app.rules.engine import evaluate
from app.rules.fields import MARKET_FIELDS
from app.rules.schemas import rule_fields
from app.services.screener_quality import ScreenerQuality, TAIPEI
from app.signals import analyze_technical

MARKET_DATASETS = frozenset({"institutional_market", "margin_market"})
MARKET_NUMBERS = {"TWSE": 0, "TPEx": 1}


def feature_range(dataset, day):
    if dataset == "revenue":
        last = day.year * 12 + day.month - 2
        return tuple(f"{month // 12:04d}-{month % 12 + 1:02d}" for month in (last - 2, last))
    if dataset in {"income", "balance"}:
        last = day.year * 4 + (day.month - 1) // 3 - 1
        return tuple(f"{quarter // 4:04d}-Q{quarter % 4 + 1}" for quarter in (last - 2, last))
    return (day - timedelta(days=13)).isoformat(), day.isoformat()


def feature_input(rows, market, dataset, source_field, unit):
    if not rows:
        return None
    if dataset == "institutional_market":
        label = "合計" if market == "TWSE" else "三大法人合計*"
        rows = [row for row in rows if row["institution_type"] == label]
    elif dataset == "margin_market":
        rows = [row for row in rows if row["measure"] == "financing_amount"]
    if not rows or (len(rows) > 1 and rows[0]["period"] == rows[1]["period"]):
        return None
    row = rows[0]
    raw = row["values"].get(source_field)
    if raw is None or row["unit"].get(source_field) != unit:
        return None
    value = Decimal(raw)
    if not value.is_finite():
        return None
    number = int(value) if value == value.to_integral_value() else float(value)
    evidence = {name: row[name] for name in ("period", "revision", "source", "published_at", "available_at")}
    return number, {"value": raw, "unit": unit, **evidence}


def market_inputs(repo, fields, symbol, market, at, *, strict, shared):
    observations = {}
    day = at.astimezone(TAIPEI).date()
    for dataset in sorted({MARKET_FIELDS[field][0] for field in fields}):
        start, end = feature_range(dataset, day)
        is_market = dataset in MARKET_DATASETS
        if is_market and dataset in shared:
            rows = shared[dataset]
        else:
            segment = None
            if dataset == "institutional_market":
                segment = "published" if market == "TWSE" else "stocks"
            if dataset == "margin_market" and market == "TPEx":
                segment = "amount"
            rows = repo.current(dataset, start, end, stock_code=None if is_market else symbol,
                                market=market, segment=segment, page=(100 if is_market else 2, 0),
                                as_of=at if strict else None)["data"]
            if is_market:
                shared[dataset] = rows
        for field in sorted(fields):
            source_dataset, source_field, unit = MARKET_FIELDS[field]
            if source_dataset == dataset:
                value = feature_input(rows, market, dataset, source_field, unit)
                if value is not None:
                    observations[field] = value
    return observations


def technical_inputs(repo, payload, symbol, quality):
    candles, metadata = repo.confirmed_candles(symbol, payload.history_interval, "candles",
                                               payload.history_bars, quality)
    problem, reasons, _ = quality.assess(candles, metadata, symbol, [MARKET_NUMBERS[payload.market]])
    if problem or len(candles) < 2:
        return {}, {}, reasons or ["至少需要兩根完整 K 線。"]
    result = analyze_technical(candles)
    current, previous = build_context(SimpleNamespace(candles=candles, **result))
    return current, previous, []


def evaluate_market_rules(payload, repo, at, *, strict=False, candle_repo=None):
    fields = rule_fields(payload.rule)
    market_fields = fields & MARKET_FIELDS.keys()
    quality = (ScreenerQuality(payload.history_interval, now=at)
               if not strict and fields - market_fields else None)
    eligible = (None if strict else {
        row["symbol"] for row in candle_repo.instruments(
            [MARKET_NUMBERS[payload.market]], [], "candles", payload.symbols)
    })
    shared = {}
    results = []
    for symbol in payload.symbols:
        if eligible is not None and symbol not in eligible:
            results.append({"symbol": symbol, "matched": False, "status": "outside_universe",
                            "inputs": {}, "warnings": ["商品主檔沒有該市場的有效股票。"]})
            continue
        observed = market_inputs(repo, market_fields, symbol, payload.market, at, strict=strict, shared=shared)
        current, previous, warnings = technical_inputs(candle_repo, payload, symbol, quality) if quality else ({}, {}, [])
        current.update({field: item[0] for field, item in observed.items()})
        decision = evaluate(payload.rule, current, previous)
        if strict and not any(MARKET_FIELDS[field][0] not in MARKET_DATASETS for field in observed):
            # A market-wide result alone cannot establish that a stock existed
            # in this market at the decision time.
            decision.update(matched=False, status="insufficient_data", reasons=[])
            warnings.append("缺少可證明此代號與市場在該時點有資料的個股報表。")
        results.append({"symbol": symbol, **decision, "inputs": {field: item[1] for field, item in observed.items()},
                        "missing_market_fields": sorted(market_fields - observed.keys()), "warnings": warnings})
    return results
