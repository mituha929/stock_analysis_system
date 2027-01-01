"""V3.13: Natural-language alert preview and confirmed creation.

Guarantees:
- Resolves company name or stock code against active instruments (read-only);
  ambiguity returns candidate list and status='needs_clarification' without guessing.
- Parses alert conditions deterministically via L0 (single or clean AND clauses)
  or falls back to bounded local Ollama routing; enforces strict operator fidelity
  (e.g. '超過' -> '>', never silently relaxed to '>=').
- Preview binds full validated AlertCreate payload into a single-use expiring
  token; confirming or re-sending creates at most one alert.
"""
from copy import deepcopy
import re
from typing import Literal
import unicodedata

from pydantic import Field, ValidationError, field_validator, model_validator

from app.ai.ollama_client import AIError, OllamaConfig
from app.ai.preview_store import PreviewStore
from app.ai.router import (
    InferenceLimiter,
    RoutingConfig,
    RoutingLog,
    default_limiter,
    default_routing_log,
    parse_rule_routed,
    try_parse_l0,
)
from app.ai.schemas import ParseRequest
from app.ai.strategy_editor import _safe_explain_rule
from app.ai.validation import validated_rule
from app.rules.schemas import StrictModel, rule_fields
from app.schemas.alerts import AlertCreate

alert_preview_store = PreviewStore(ttl=600, capacity=64)

_SYMBOL_RE = re.compile(r"(?<![A-Z0-9_.])([0-9]{4,6}[A-Z]?)(?![A-Z0-9_.])")
_PRICE_OR_VALUE_BEFORE_NUM = re.compile(
    r"(?:高於|大於|超過|低於|小於|不低於|不高於|不超過|至少|最多|>=|<=|>|<|==|!=|突破|跌破|站上|跌回|介於|到|至|均量|成交量|量)\s*$"
)
_VALUE_UNIT_AFTER_NUM = re.compile(r"^\s*(?:元|塊|張|股|倍|%|萬|億|點|分|秒)")
_QUOTE_HINT = re.compile(r"即時報價|即時價格|盤中即時|即時提醒|報價快取")
_DISALLOWED_ALERT = re.compile(
    r"下單|委託買|委託賣|自動交易|執行\s*SQL|DROP\s+TABLE|DELETE\s+FROM|import\s+os",
    re.I,
)
_MA_MONTH_CTX = re.compile(
    r"(?:站上|突破|高於|大於|超過|低於|小於|跌破|穿越|交叉|守住|回測|貼近|接近|收在)\s*月線|"
    r"月線\s*(?:之上|上方|之下|下方|上|下|以上|以下|支撐|壓力|均線|高於|低於|大於|小於)"
)
_INTERVAL_HINTS = (
    (re.compile(r"60\s*分[鐘Kk線]"), "60m"),
    (re.compile(r"15\s*分[鐘Kk線]"), "15m"),
    (re.compile(r"5\s*分[鐘Kk線]"), "5m"),
    (re.compile(r"1\s*分[鐘Kk線]"), "1m"),
    (re.compile(r"[週周][線Kk]|[週周]\s*[Kk]"), "week"),
    (re.compile(r"月線|月\s*[Kk]"), "month"),
    (re.compile(r"(?<![0-9一二三四五六七八九十廿])日線|日\s*[Kk]"), "day"),
)
_AND_SPLIT = re.compile(r"\s*(?:，\s*而且|，\s*並且|，\s*同時|，\s*且|而且|並且|同時|且|\bAND\b)\s*", re.I)
_OR_OR_PAREN = re.compile(r"或|或者|還是|\bOR\b|[()（）]", re.I)
_QUOTE_FIELDS = frozenset({"price", "volume", "change_percent"})


class AlertPreviewRequest(StrictModel):
    text: str = Field(min_length=1, max_length=2000, strict=True)
    symbol: str | None = Field(default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$")
    name: str | None = Field(default=None, max_length=100)
    source: Literal["mysql", "quote"] | None = None
    history_interval: Literal["1m", "5m", "15m", "60m", "day", "week", "month"] | None = None
    candle_table: Literal["candles", "odd_lot_candle"] = "candles"
    check_interval_seconds: int | None = Field(default=None, ge=1, le=86400, strict=True)
    cooldown_seconds: int = Field(default=300, ge=0, le=604800, strict=True)
    quote_max_age_seconds: int = Field(default=60, ge=1, le=3600, strict=True)
    replaces: str | None = Field(default=None, max_length=128)

    @model_validator(mode="after")
    def clean(self):
        self.text = self.text.strip()
        if not self.text:
            raise ValueError("提醒條件不可空白")
        if self.symbol is not None:
            self.symbol = self.symbol.strip().upper()
        if self.name is not None:
            self.name = self.name.strip() or None
        return self


class AlertConfirmRequest(StrictModel):
    preview_id: str = Field(min_length=16, max_length=128)
    revision: str = Field(min_length=32, max_length=64)
    confirmed: Literal[True]
    assumptions_confirmed: Literal[True]

    @field_validator("confirmed", "assumptions_confirmed", mode="before")
    @classmethod
    def explicit_bool(cls, value):
        if type(value) is not bool or value is not True:
            raise ValueError("必須明確以布林值 true 確認建立提醒")
        return value


class AlertCancelRequest(StrictModel):
    preview_id: str = Field(min_length=16, max_length=128)


def _detect_interval(text: str, explicit: str | None) -> tuple[str, list[str]]:
    cleaned_for_period = _MA_MONTH_CTX.sub(" ", text)
    detected = []
    for pattern, code in _INTERVAL_HINTS:
        if pattern.search(cleaned_for_period):
            detected.append(code)
    if explicit:
        if detected and set(detected) - {explicit}:
            return explicit, [f"文字提及週期（{', '.join(detected)}）與所選週期（{explicit}）不一致，請先確認。"]
        return explicit, []
    if len(set(detected)) > 1:
        return "day", ["文字同時提及多個 K 線週期，請指定單一週期。"]
    return (detected[0] if detected else "day"), []


def resolve_alert_symbol(text: str, explicit_symbol: str | None, instruments: list[dict]) -> tuple[dict | None, list[dict], list[str], str]:
    """Resolve text/explicit symbol to a unique active instrument.

    Returns (matched_instrument, candidates, issues, stripped_condition_text).
    """
    normalized = unicodedata.normalize("NFKC", text)
    by_symbol = {}
    for row in instruments:
        sym = str(row["symbol"]).upper()
        if sym not in by_symbol:
            by_symbol[sym] = {"symbol": sym, "name": str(row.get("name") or "").strip(), "market_no": row.get("market_no")}

    if explicit_symbol:
        code = explicit_symbol.upper()
        matched = by_symbol.get(code)
        if instruments and matched is None:
            return None, [], [f"商品主檔找不到有效代號 {code}，請確認股票代號。"], normalized
        matched = matched or {"symbol": code, "name": "", "market_no": None}
        cleaned = _strip_symbol_and_wrapper(normalized, matched["symbol"], matched["name"])
        return matched, [], [], cleaned

    codes = []
    for match in _SYMBOL_RE.finditer(normalized.upper()):
        code = match.group(1)
        prefix_ctx = normalized[:match.start()]
        suffix_ctx = normalized[match.end():]
        if _PRICE_OR_VALUE_BEFORE_NUM.search(prefix_ctx) or _VALUE_UNIT_AFTER_NUM.match(suffix_ctx):
            continue
        if code not in codes:
            codes.append(code)
    if instruments and codes:
        known_codes = [c for c in codes if c in by_symbol]
        if known_codes:
            codes = known_codes
        else:
            # Check if a company name matches before failing on an unknown number.
            has_name_match = any(len(it["name"]) >= 2 and it["name"] in normalized for it in by_symbol.values())
            if has_name_match:
                codes = []
    if len(codes) > 1:
        cands = [by_symbol[c] for c in codes if c in by_symbol] or [{"symbol": c, "name": "", "market_no": None} for c in codes]
        return None, cands, ["文字中包含多個股票代號，單筆提醒請只選擇一檔股票。"], normalized
    if len(codes) == 1:
        code = codes[0]
        matched = by_symbol.get(code)
        if instruments and matched is None:
            return None, [], [f"商品主檔找不到有效代號 {code}，請確認股票代號。"], normalized
        matched = matched or {"symbol": code, "name": "", "market_no": None}
        cleaned = _strip_symbol_and_wrapper(normalized, matched["symbol"], matched["name"])
        return matched, [], [], cleaned

    # Name resolution against active instruments (exact substring matches, longest first).
    exact_matches = []
    for item in by_symbol.values():
        name = item["name"]
        if len(name) >= 2 and name in normalized:
            exact_matches.append(item)
    if exact_matches:
        max_len = max(len(item["name"]) for item in exact_matches)
        best = [item for item in exact_matches if len(item["name"]) == max_len]
        if len(best) == 1:
            cleaned = _strip_symbol_and_wrapper(normalized, best[0]["symbol"], best[0]["name"])
            return best[0], [], [], cleaned
        return None, sorted(best, key=lambda x: x["symbol"]), ["公司名稱對應多檔股票，請從候選清單選擇唯一代號。"], normalized

    # Partial-name ambiguity check (e.g. "當國泰股價..." matches both 國泰金 and 國泰建).
    stopwords = {"黃金", "交叉", "死亡", "成交", "均量", "均線", "提醒", "通知", "收盤", "股價", "風險", "方向", "分數", "而且", "超過", "高於", "低於", "量比", "價格", "條件", "股票", "即時", "報價"}
    partial = {}
    for item in by_symbol.values():
        name = item["name"]
        if len(name) >= 2:
            prefix = name[:2]
            if prefix not in stopwords and prefix in normalized:
                partial[item["symbol"]] = item
    if len(partial) == 1:
        only = next(iter(partial.values()))
        cleaned = _strip_symbol_and_wrapper(normalized, only["symbol"], only["name"])
        return only, [], [], cleaned
    if len(partial) > 1:
        def _cand_rank(item):
            sym = item["symbol"]
            is_common_stock = len(sym) == 4 and sym.isdigit() and not sym.startswith("00")
            is_etf = sym.startswith("00")
            return (0 if is_common_stock else 1 if not is_etf else 2, sym)
        cands = sorted(partial.values(), key=_cand_rank)[:10]
        return None, cands, ["公司名稱存在歧義，請從候選清單選擇要監控的股票代號。"], normalized

    return None, [], ["無法辨識要監控的股票，請提供明確股票代號或完整公司名稱。"], normalized


def _strip_symbol_and_wrapper(text: str, symbol: str, name: str) -> str:
    s = text.strip()
    s = re.sub(r"^(?:請|幫我|如果|若)?(?:當)?", "", s).strip()
    if name:
        s = s.replace(name, " ")
        if len(name) >= 2 and name[:2] in s:
            s = s.replace(name[:2], " ", 1)
    if symbol:
        s = re.sub(rf"(?<![A-Z0-9_.]){re.escape(symbol)}(?![A-Z0-9_.])", " ", s, flags=re.I)
    s = re.sub(r"(?:的時候|時)?(?:請)?(?:提醒我|通知我|發送通知|建立提醒|設提醒|提醒|通知)[。！!？?]*$", "", s).strip()
    s = re.sub(r"^(?:的|這檔|股票|代號)\s*", "", s).strip()
    # Strip explicit K-line timeframe words without stripping MA aliases like 「月線」「五日線」.
    s = re.sub(r"(?:60|15|5|1)\s*分[鐘Kk線]|[週周]\s*[Kk]線?|月\s*[Kk]線?|(?<![0-9一二三四五六七八九十廿])日\s*[Kk]線?", " ", s)
    s = _QUOTE_HINT.sub(" ", s)
    return re.sub(r"\s+", " ", s).strip(" ，,。、")


def _try_parse_alert_condition_l0(condition_text: str):
    """Parse single or clean multi-AND alert conditions deterministically via L0."""
    if not condition_text or _OR_OR_PAREN.search(condition_text):
        return None
    parts = [p.strip(" ，,。") for p in _AND_SPLIT.split(condition_text) if p.strip(" ，,。")]
    if not parts:
        return None
    parsed_rules = []
    assumptions = []
    for part in parts:
        normalized_part = part.replace("不要超過", "不超過").replace("不要高於", "不高於").replace("不要低於", "不低於")
        res = try_parse_l0(normalized_part, market_data=False)
        if res is None:
            return None
        rule, part_assumptions, _ = res
        parsed_rules.append(rule)
        assumptions.extend(a.model_dump(mode="json") for a in part_assumptions)
    combined = parsed_rules[0] if len(parsed_rules) == 1 else {"logic": "AND", "rules": parsed_rules}
    return validated_rule(combined).model_dump(mode="json"), assumptions


def make_alert_preview(
    payload: AlertPreviewRequest,
    instruments: list[dict],
    *,
    store: PreviewStore | None = None,
    client_factory=None,
    limiter: InferenceLimiter | None = None,
    routing_log: RoutingLog | None = None,
) -> dict:
    pstore = store or alert_preview_store
    if payload.replaces:
        pstore.invalidate(payload.replaces)

    issues = []
    if _DISALLOWED_ALERT.search(payload.text):
        issues.append("提醒僅支援條件監控與通知，不支援真實下單、自動交易或執行 SQL。")

    interval, interval_issues = _detect_interval(payload.text, payload.history_interval)
    issues.extend(interval_issues)

    matched, candidates, sym_issues, cond_text = resolve_alert_symbol(payload.text, payload.symbol, instruments)
    issues.extend(sym_issues)

    rule = None
    assumptions = []
    model_used = "router-no-llm"

    if not issues:
        if not cond_text:
            issues.append("找不到可辨識的提醒條件，請補充價格或技術指標條件。")
        else:
            l0 = _try_parse_alert_condition_l0(cond_text)
            if l0 is not None:
                rule, assumptions = l0
                model_used = "router-l0-deterministic"
            else:
                parsed = parse_rule_routed(
                    ParseRequest(text=cond_text, history_interval=interval),
                    OllamaConfig.from_env(),
                    routing_config=RoutingConfig.from_env(),
                    limiter=limiter or default_limiter,
                    routing_log=routing_log or default_routing_log,
                    client_factory=client_factory,
                )
                model_used = parsed.model
                assumptions = [a.model_dump(mode="json") for a in parsed.assumptions]
                if parsed.rule is None or parsed.unresolved_conditions:
                    issues.extend(parsed.unresolved_conditions or ["提醒條件尚未釐清，請補充明確數值或指標。"])
                else:
                    rule = parsed.rule.model_dump(mode="json")

    alert_config = None
    explanation = None
    source = payload.source
    if rule is not None and not issues:
        used_fields = rule_fields(validated_rule(rule))
        if source is None:
            source = "quote" if (_QUOTE_HINT.search(payload.text) and used_fields <= _QUOTE_FIELDS) else "mysql"
        check_interval = payload.check_interval_seconds if payload.check_interval_seconds is not None else (5 if source == "quote" else 60)
        display_name = payload.name or f"{matched['name'] or matched['symbol']} 條件提醒"
        try:
            validated_alert = AlertCreate.model_validate(
                {
                    "name": display_name[:100],
                    "symbol": matched["symbol"],
                    "source": source,
                    "history_interval": interval,
                    "candle_table": payload.candle_table,
                    "enabled": True,
                    "check_interval_seconds": check_interval,
                    "cooldown_seconds": payload.cooldown_seconds,
                    "quote_max_age_seconds": payload.quote_max_age_seconds,
                    "rule": rule,
                }
            )
            alert_config = validated_alert.model_dump(mode="json")
            explanation = _safe_explain_rule(alert_config["rule"], interval)
        except ValidationError as exc:
            issues.append("提醒設定驗證未通過：" + "; ".join(err["msg"] for err in exc.errors()))
            rule = None

    unresolved = list(dict.fromkeys(issues))
    data = {
        "operation": "create_alert",
        "original_text": payload.text,
        "symbol": matched["symbol"] if matched else None,
        "symbol_name": matched["name"] if matched else None,
        "candidates": candidates,
        "alert_config": alert_config if not unresolved else None,
        "explanation": explanation if not unresolved else None,
        "assumptions": assumptions,
        "unresolved_conditions": unresolved,
        "model": model_used,
    }
    response = deepcopy(data)
    response["status"] = "draft" if data["alert_config"] is not None else "needs_clarification"
    response["requires_confirmation"] = True
    response["warnings"] = [
        "確認建立後，首次檢查僅建立基準；後續由不符合轉為符合（False → True）才觸發通知。",
        "quote 即時模式需先在 8000 登入並訂閱自選股；mysql 模式使用已儲存 K 線。",
    ]
    if data["alert_config"] is not None:
        response.update(pstore.issue(data))
    else:
        response.update(preview_id=None, revision=None, expires_at=None)
    return response


def confirm_alert_create(payload: AlertConfirmRequest, alert_service, *, store: PreviewStore | None = None) -> dict:
    pstore = store or alert_preview_store
    # Single-use atomic claim prevents duplicate alert creation on double-click/retry.
    data = pstore.read(payload.preview_id, payload.revision, claim=True)
    if data.get("operation") != "create_alert" or not data.get("alert_config"):
        raise AIError("preview_changed", "此預覽不是有效的提醒建立預覽，請重新產生。", 409)
    validated = AlertCreate.model_validate(data["alert_config"])
    created = alert_service.create(validated)
    return {
        "created": True,
        "alert": created,
        "assumptions": data["assumptions"],
        "explanation": data["explanation"],
    }
