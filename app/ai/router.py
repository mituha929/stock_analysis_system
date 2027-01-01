"""Deterministic L0/L1/L2/ASK task router, single-fallback dispatch and bounded queue.

RAM/disk policy (16GB host):
- Zero LLM calls for classification.
- Concurrency hard-capped at 1; bounded FIFO waiting queue (default 3).
- Sanitized in-memory ring buffer (max 64 entries); no raw prompts or secrets logged.
- Small model is opt-in (OLLAMA_ROUTING_MODE=auto & OLLAMA_SMALL_ENABLED=true)
  until benchmarked and approved by the user.
"""
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timezone
import os
import re
from threading import Condition, Event
from time import monotonic, perf_counter
from typing import Literal
import unicodedata
from uuid import uuid4

from app.ai.ollama_client import AIError, OllamaClient, OllamaConfig
from app.ai.rule_parser import parse_rule
from app.ai.schemas import Assumption, ParseRequest, ParseResponse
from app.ai.validation import validated_rule

RouteLevel = Literal["L0", "L1", "L2", "ASK"]

_ASK_PATTERNS = re.compile(
    r"會賺錢|穩賺|保證.*(?:獲利|上漲)|一定.*(?:漲|賺)|必漲|上漲機率|獲利機率"
    r"|下單|委託買|委託賣|自動交易|執行\s*SQL|DROP\s+TABLE|DELETE\s+FROM|import\s+os"
    r"|明顯放量|稍微放量|漲很多|跌很多|不錯的股票|幫我選好股",
    re.I,
)
_COMPOUND_MARKERS = re.compile(r"且|並且|而且|同時|或|或者|還是|以及|\bAND\b|\bOR\b|[()（）;；]", re.I)
_CLAUSE_SEPARATORS = re.compile(r"[，,、]")
_SIMPLE_L0_VALIDATED_HINT = re.compile(r"^(?:stock|symbol):[0-9]{4,6}[A-Z]?$", re.I)
_FALLBACK_CODES = frozenset({
    "invalid_json",
    "invalid_response",
    "incomplete_response",
    "unsupported_field",
    "invalid_rule",
    "invalid_assumption",
    "ollama_timeout",
})

_L0_FIELD_ALIASES = {
    "股價": "price", "收盤價": "price", "價格": "price", "price": "price",
    "五日線": "ma5", "5日線": "ma5", "五日均線": "ma5", "5日均線": "ma5",
    "十日線": "ma10", "10日線": "ma10", "十日均線": "ma10", "10日均線": "ma10",
    "月線": "ma20", "20日線": "ma20", "二十日線": "ma20", "20日均線": "ma20", "二十日均線": "ma20",
    "季線": "ma60", "60日線": "ma60", "六十日線": "ma60", "60日均線": "ma60", "六十日均線": "ma60",
    "半年線": "ma120", "120日線": "ma120", "120日均線": "ma120",
    "年線": "ma240", "240日線": "ma240", "240日均線": "ma240",
    "ma5": "ma5", "ma10": "ma10", "ma20": "ma20", "ma60": "ma60", "ma120": "ma120", "ma240": "ma240",
    "ema12": "ema12", "ema26": "ema26",
    "布林上軌": "bollinger_upper", "布林中軌": "bollinger_middle", "布林下軌": "bollinger_lower",
    "rsi": "rsi14", "rsi6": "rsi6", "rsi12": "rsi12", "rsi14": "rsi14",
    "kd_k": "kd_k", "k值": "kd_k", "kd_d": "kd_d", "d值": "kd_d",
    "adx": "adx", "atr": "atr14", "atr14": "atr14", "roc12": "roc12",
    "方向分數": "direction_score", "direction_score": "direction_score",
    "風險分數": "risk_score", "risk_score": "risk_score",
    "趨勢分數": "trend_score", "動能分數": "momentum_score",
    "量價分數": "volume_score", "結構分數": "structure_score",
    "5日量比": "volume_ratio_5d", "20日量比": "volume_ratio_20d",
    "volume_ratio_5d": "volume_ratio_5d", "volume_ratio_20d": "volume_ratio_20d",
    "漲跌幅": "change_percent", "change_percent": "change_percent",
}
_L0_TW_MA_ASSUMPTIONS = {
    "五日線": ("五日線", "採用 5 日均線（ma5）"),
    "5日線": ("5日線", "採用 5 日均線（ma5）"),
    "十日線": ("十日線", "採用 10 日均線（ma10）"),
    "10日線": ("10日線", "採用 10 日均線（ma10）"),
    "月線": ("月線", "採用 20 日均線（ma20）"),
    "季線": ("季線", "採用 60 日均線（ma60）"),
    "半年線": ("半年線", "採用 120 日均線（ma120）"),
    "年線": ("年線", "採用 240 日均線（ma240）"),
}
_L0_FIELD_PATTERN = "|".join(sorted((re.escape(k) for k in _L0_FIELD_ALIASES), key=len, reverse=True))
_L0_OP_MAP = (
    ("大於等於", ">="), ("不要低於", ">="), ("不低於", ">="), ("至少", ">="), (">=", ">="),
    ("小於等於", "<="), ("不要高於", "<="), ("不要超過", "<="), ("不高於", "<="), ("不超過", "<="), ("最多", "<="), ("<=", "<="),
    ("向上穿越", "cross_above"), ("剛向上穿越", "cross_above"), ("黃金交叉", "cross_above"),
    ("向下穿越", "cross_below"), ("剛向下穿越", "cross_below"),
    ("高於", ">"), ("大於", ">"), ("超過", ">"), ("站上", ">"), ("突破", ">"), (">", ">"),
    ("低於", "<"), ("小於", "<"), ("跌破", "<"), ("<", "<"),
    ("等於", "=="), ("==", "=="), ("不等於", "!="), ("!=", "!="),
)
_L0_OP_PATTERN = "|".join(re.escape(k) for k, _ in _L0_OP_MAP)
_L0_OP_LOOKUP = dict(_L0_OP_MAP)
_L0_BOOL_SIGNALS = {
    "kd黃金交叉": ("kd_golden_cross", True),
    "kd死亡交叉": ("kd_death_cross", True),
    "macd黃金交叉": ("macd_golden_cross", True),
    "macd死亡交叉": ("macd_death_cross", True),
    "突破20日高點": ("breakout_20d_high", True),
    "股價突破20日高點": ("breakout_20d_high", True),
    "跌破20日低點": ("breakdown_20d_low", True),
    "股價跌破20日低點": ("breakdown_20d_low", True),
}
_L0_FIELD_VS_FIELD = re.compile(rf"^({_L0_FIELD_PATTERN})({_L0_OP_PATTERN})({_L0_FIELD_PATTERN})$", re.I)
_L0_FIELD_VS_NUM = re.compile(rf"^({_L0_FIELD_PATTERN})({_L0_OP_PATTERN})(-?\d+(?:\.\d+)?)(?:倍|%|元|分)?$", re.I)
_L0_BETWEEN = re.compile(rf"^({_L0_FIELD_PATTERN})介於(-?\d+(?:\.\d+)?)(?:到|至|~|-)(-?\d+(?:\.\d+)?)(?:之間)?$", re.I)
_L0_VOL_RATIO = re.compile(r"^(?:成交量|量)比(5|20)日均量(高|大於|超過|不低於|至少)(-?\d+(?:\.\d+)?)倍$", re.I)
_L0_VOL_RATIO_PREFIX = re.compile(r"^(?:成交量|量)(超過|高於|大於|不低於|至少(?:是)?|大於等於)(5|20)日均量(?:的)?(-?\d+(?:\.\d+)?)倍$", re.I)


def try_parse_l0(text: str, *, market_data: bool = False) -> tuple[dict, list[Assumption], str] | None:
    """Deterministic zero-LLM parser for unambiguous single-condition queries."""
    if market_data:
        return None
    cleaned = (text or "").strip()
    if not cleaned or _ASK_PATTERNS.search(cleaned) or _COMPOUND_MARKERS.search(cleaned) or _CLAUSE_SEPARATORS.search(cleaned):
        return None
    compact = "".join(unicodedata.normalize("NFKC", cleaned).split())
    # Strip pure outer wrapper phrases only.
    for prefix in ("找", "篩選", "查詢"):
        if compact.startswith(prefix):
            compact = compact[len(prefix):]
    for suffix in ("的股票", "股票"):
        if compact.endswith(suffix):
            compact = compact[:-len(suffix)]
    low = compact.casefold()
    if not low:
        return None

    rule = None
    assumptions: list[Assumption] = []
    reason = ""

    if low in _L0_BOOL_SIGNALS:
        field, val = _L0_BOOL_SIGNALS[low]
        rule = {"field": field, "operator": "==", "value": val}
        reason = "l0_boolean_signal"
    else:
        m_vol = _L0_VOL_RATIO.fullmatch(low)
        m_vol_pre = None if m_vol else _L0_VOL_RATIO_PREFIX.fullmatch(low)
        m_fvf = None if (m_vol or m_vol_pre) else _L0_FIELD_VS_FIELD.fullmatch(low)
        m_num = None if (m_vol or m_vol_pre or m_fvf) else _L0_FIELD_VS_NUM.fullmatch(low)
        m_btw = None if (m_vol or m_vol_pre or m_fvf or m_num) else _L0_BETWEEN.fullmatch(low)

        if m_vol:
            days, op_word, raw_num = m_vol.groups()
            op = ">=" if op_word in ("不低於", "至少") else ">"
            num = int(raw_num) if "." not in raw_num else float(raw_num)
            rule = {"field": f"volume_ratio_{days}d", "operator": op, "value": num}
            reason = "l0_volume_ratio"
        elif m_vol_pre:
            op_word, days, raw_num = m_vol_pre.groups()
            op = ">=" if op_word.startswith(("不低於", "至少", "大於等於")) else ">"
            num = int(raw_num) if "." not in raw_num else float(raw_num)
            rule = {"field": f"volume_ratio_{days}d", "operator": op, "value": num}
            reason = "l0_volume_ratio"
        elif m_fvf:
            lhs_raw, op_raw, rhs_raw = m_fvf.groups()
            lhs, rhs = _L0_FIELD_ALIASES[lhs_raw.casefold()], _L0_FIELD_ALIASES[rhs_raw.casefold()]
            rule = {"field": lhs, "operator": _L0_OP_LOOKUP[op_raw], "value": {"field": rhs}}
            reason = "l0_field_comparison"
            for tok in (lhs_raw, rhs_raw):
                if tok.casefold() == "rsi":
                    assumptions.append(Assumption(source_text="RSI", interpreted_as="未指定 RSI 週期，採用 rsi14"))
                elif tok in _L0_TW_MA_ASSUMPTIONS:
                    src, interp = _L0_TW_MA_ASSUMPTIONS[tok]
                    assumptions.append(Assumption(source_text=src, interpreted_as=interp))
        elif m_num:
            lhs_raw, op_raw, raw_num = m_num.groups()
            lhs = _L0_FIELD_ALIASES[lhs_raw.casefold()]
            num = int(raw_num) if "." not in raw_num else float(raw_num)
            rule = {"field": lhs, "operator": _L0_OP_LOOKUP[op_raw], "value": num}
            reason = "l0_numeric_threshold"
            if lhs_raw.casefold() == "rsi":
                assumptions.append(Assumption(source_text="RSI", interpreted_as="未指定 RSI 週期，採用 rsi14"))
            elif lhs_raw.casefold() == "atr":
                assumptions.append(Assumption(source_text="ATR", interpreted_as="未指定 ATR 週期，採用 atr14"))
            elif lhs_raw in _L0_TW_MA_ASSUMPTIONS:
                src, interp = _L0_TW_MA_ASSUMPTIONS[lhs_raw]
                assumptions.append(Assumption(source_text=src, interpreted_as=interp))
        elif m_btw:
            lhs_raw, lo_raw, hi_raw = m_btw.groups()
            lhs = _L0_FIELD_ALIASES[lhs_raw.casefold()]
            lo = int(lo_raw) if "." not in lo_raw else float(lo_raw)
            hi = int(hi_raw) if "." not in hi_raw else float(hi_raw)
            rule = {"field": lhs, "operator": "between", "value": [lo, hi]}
            reason = "l0_between_range"
            if lhs_raw.casefold() == "rsi":
                assumptions.append(Assumption(source_text="RSI", interpreted_as="未指定 RSI 週期，採用 rsi14"))

    if rule is None:
        return None
    try:
        validated = validated_rule(rule).model_dump(mode="json")
    except AIError:
        return None
    return validated, assumptions, reason


def _parse_bool_env(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    lowered = raw.strip().lower()
    if lowered in ("true", "1"):
        return True
    if lowered in ("false", "0"):
        return False
    raise AIError("invalid_config", f"{name} 設定無效，須為 true/false。", 503)


@dataclass(frozen=True)
class RoutingConfig:
    mode: Literal["off", "auto"] = "off"
    small_enabled: bool = False
    small_model: str = "qwen3:1.7b"
    large_model: str = "qwen3:4b-instruct"
    small_timeout: int = 15
    large_timeout: int = 60
    small_num_predict: int = 400
    large_num_predict: int = 700
    max_queue: int = 3
    queue_timeout: float = 15.0
    l1_max_chars: int = 40

    @classmethod
    def from_env(cls, base: OllamaConfig | None = None) -> "RoutingConfig":
        try:
            mode = os.getenv("OLLAMA_ROUTING_MODE", "off").strip().lower()
            if mode not in ("off", "auto"):
                raise ValueError("invalid mode")
            default_large = base.model if base is not None else os.getenv("OLLAMA_RULE_MODEL", "qwen3:4b-instruct").strip()
            default_large_timeout = base.timeout if base is not None else int(os.getenv("OLLAMA_RULE_TIMEOUT_SECONDS", "60"))
            cfg = cls(
                mode=mode,
                small_enabled=_parse_bool_env("OLLAMA_SMALL_ENABLED", False),
                small_model=os.getenv("OLLAMA_SMALL_MODEL", "qwen3:1.7b").strip(),
                large_model=os.getenv("OLLAMA_LARGE_MODEL", default_large).strip(),
                small_timeout=int(os.getenv("OLLAMA_SMALL_TIMEOUT_SECONDS", "15")),
                large_timeout=int(os.getenv("OLLAMA_LARGE_TIMEOUT_SECONDS", str(default_large_timeout))),
                small_num_predict=int(os.getenv("OLLAMA_SMALL_NUM_PREDICT", "400")),
                large_num_predict=int(os.getenv("OLLAMA_LARGE_NUM_PREDICT", "700")),
                max_queue=int(os.getenv("OLLAMA_ROUTING_MAX_QUEUE", "3")),
                queue_timeout=float(os.getenv("OLLAMA_ROUTING_QUEUE_TIMEOUT_SECONDS", "15")),
                l1_max_chars=int(os.getenv("OLLAMA_L1_MAX_CHARS", "40")),
            )
            if (not cfg.small_model or len(cfg.small_model) > 200
                    or not cfg.large_model or len(cfg.large_model) > 200
                    or not 1 <= cfg.small_timeout <= 300
                    or not 1 <= cfg.large_timeout <= 300
                    or not 64 <= cfg.small_num_predict <= 2048
                    or not 64 <= cfg.large_num_predict <= 2048
                    or not 0 <= cfg.max_queue <= 10
                    or not 0.1 <= cfg.queue_timeout <= 120
                    or not 10 <= cfg.l1_max_chars <= 200):
                raise ValueError("invalid bounds")
            return cfg
        except ValueError as exc:
            raise AIError("invalid_config", "Ollama 路由設定無效，請檢查 OLLAMA_ROUTING_* / OLLAMA_SMALL_*。", 503) from exc


@dataclass(frozen=True)
class RouteDecision:
    level: RouteLevel
    reason: str
    selected_model: str | None
    fallback_model: str | None


def classify_task(text: str, config: RoutingConfig, *, market_data: bool = False) -> RouteDecision:
    cleaned = (text or "").strip()
    if not cleaned:
        return RouteDecision("ASK", "empty_input", None, None)
    if _SIMPLE_L0_VALIDATED_HINT.fullmatch(cleaned):
        return RouteDecision("L0", "direct_symbol_lookup", None, None)
    if _ASK_PATTERNS.search(cleaned):
        return RouteDecision("ASK", "ambiguous_or_disallowed_intent", None, None)
    if try_parse_l0(cleaned, market_data=market_data) is not None:
        return RouteDecision("L0", "deterministic_single_condition", None, None)

    has_compound = bool(_COMPOUND_MARKERS.search(cleaned))
    clause_count = len([part for part in _CLAUSE_SEPARATORS.split(cleaned) if part.strip()])
    is_simple = (not market_data and not has_compound and clause_count <= 1 and len(cleaned) <= config.l1_max_chars)
    if is_simple:
        if config.mode == "auto" and config.small_enabled and config.small_model != config.large_model:
            return RouteDecision("L1", "simple_single_condition", config.small_model, config.large_model)
        return RouteDecision("L1", "simple_single_condition_large_default", config.large_model, None)
    return RouteDecision("L2", "compound_or_long_or_market_data", config.large_model, None)


class InferenceLimiter:
    """Single-concurrency, bounded FIFO queue for local Ollama calls."""

    def __init__(self, max_queue: int = 3, queue_timeout: float = 15.0):
        self.max_queue = max(0, int(max_queue))
        self.queue_timeout = float(queue_timeout)
        self._cond = Condition()
        self._active = False
        self._waiting = 0

    def snapshot(self) -> dict:
        with self._cond:
            return {"active": int(self._active), "waiting": self._waiting, "max_queue": self.max_queue}

    @contextmanager
    def acquire(self, *, cancel_event: Event | None = None, timeout: float | None = None, max_queue: int | None = None):
        limit = self.max_queue if max_queue is None else max(0, int(max_queue))
        wait_limit = self.queue_timeout if timeout is None else max(0.05, float(timeout))
        queued = False
        start = monotonic()
        with self._cond:
            if cancel_event is not None and cancel_event.is_set():
                raise AIError("ai_cancelled", "解析請求已取消。", 499)
            if self._active:
                if self._waiting >= limit:
                    raise AIError("ai_queue_full", "AI 推論佇列已滿，請稍後重試。", 429)
                self._waiting += 1
                queued = True
                deadline = start + wait_limit
                while self._active:
                    if cancel_event is not None and cancel_event.is_set():
                        self._waiting -= 1
                        raise AIError("ai_cancelled", "解析請求已取消。", 499)
                    remaining = deadline - monotonic()
                    if remaining <= 0:
                        self._waiting -= 1
                        raise AIError("ai_busy", "AI 推論等待逾時，請稍後重試。", 409)
                    self._cond.wait(timeout=min(remaining, 0.25))
                self._waiting -= 1
                queued = False
            self._active = True
        queue_wait_ms = round((monotonic() - start) * 1000)
        try:
            yield queue_wait_ms
        finally:
            with self._cond:
                if queued:
                    self._waiting = max(0, self._waiting - 1)
                self._active = False
                self._cond.notify()


class RoutingLog:
    """Bounded sanitized telemetry (never stores prompt text or secrets)."""

    def __init__(self, maxlen: int = 64):
        self._entries: deque[dict] = deque(maxlen=maxlen)

    def record(self, *, request_id: str, level: str, reason: str, model: str | None,
               fallback_used: bool, validation_status: str, elapsed_ms: int, queue_wait_ms: int = 0) -> dict:
        entry = {
            "request_id": request_id,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "route_level": level,
            "reason": reason,
            "model": model,
            "fallback_used": fallback_used,
            "validation_status": validation_status,
            "elapsed_ms": elapsed_ms,
            "queue_wait_ms": queue_wait_ms,
        }
        self._entries.append(entry)
        return entry

    def recent(self, limit: int = 20) -> list[dict]:
        items = list(self._entries)
        return items[-max(1, min(64, int(limit))):]


default_limiter = InferenceLimiter()
default_routing_log = RoutingLog()


def _client_for(base: OllamaConfig, model: str, timeout: int) -> OllamaClient:
    return OllamaClient(replace(base, model=model, timeout=timeout))


class _BoundedClient:
    """Wraps OllamaClient to inject model-specific num_predict without changing parse_rule."""

    def __init__(self, inner: OllamaClient, num_predict: int):
        self._inner = inner
        self.config = inner.config
        self._num_predict = num_predict

    def chat(self, messages: list[dict], schema: dict) -> str:
        return self._inner.chat(messages, schema, num_predict=self._num_predict)


def parse_rule_routed(
    payload: ParseRequest,
    base_config: OllamaConfig | None = None,
    *,
    routing_config: RoutingConfig | None = None,
    market_data: bool = False,
    limiter: InferenceLimiter | None = None,
    routing_log: RoutingLog | None = None,
    cancel_event: Event | None = None,
    client_factory=None,
) -> ParseResponse:
    """Route a rule parsing request via L0/L1/L2/ASK with single fallback & bounded queue."""
    start = perf_counter()
    req_id = uuid4().hex[:12]
    base = base_config if base_config is not None else OllamaConfig.from_env()
    rcfg = routing_config if routing_config is not None else RoutingConfig.from_env(base)
    lim = limiter if limiter is not None else default_limiter
    rlog = routing_log if routing_log is not None else default_routing_log
    make_client = client_factory or _client_for

    decision = classify_task(payload.text, rcfg, market_data=market_data)

    if decision.level == "L0" and decision.reason == "deterministic_single_condition":
        l0_result = try_parse_l0(payload.text, market_data=market_data)
        if l0_result is not None:
            rule, assumptions, l0_reason = l0_result
            elapsed = round((perf_counter() - start) * 1000)
            rlog.record(request_id=req_id, level="L0", reason=l0_reason, model="router-l0-deterministic",
                        fallback_used=False, validation_status="draft", elapsed_ms=elapsed)
            return ParseResponse(
                rule=rule,
                assumptions=assumptions,
                unresolved_conditions=[],
                original_text=payload.text,
                history_interval=payload.history_interval,
                model="router-l0-deterministic",
                prompt_version="router-l0-v1",
                status="draft",
                elapsed_ms=elapsed,
            )

    if decision.level in ("ASK", "L0"):
        elapsed = round((perf_counter() - start) * 1000)
        message = (
            "條件模糊、不完整或不支援（請補充明確欄位與數值門檻，且不支援下單或SQL）。"
            if decision.level == "ASK"
            else "此請求屬直接查詢（L0），不需呼叫語言模型，請使用行情／規則測試介面。"
        )
        rlog.record(request_id=req_id, level=decision.level, reason=decision.reason, model=None,
                    fallback_used=False, validation_status="needs_clarification", elapsed_ms=elapsed)
        return ParseResponse(
            rule=None,
            assumptions=[],
            unresolved_conditions=[message],
            original_text=payload.text,
            history_interval=payload.history_interval,
            model="router-no-llm",
            prompt_version="router-v1",
            status="needs_clarification",
            elapsed_ms=elapsed,
        )

    with lim.acquire(cancel_event=cancel_event, timeout=rcfg.queue_timeout, max_queue=rcfg.max_queue) as queue_wait_ms:
        is_small_attempt = decision.fallback_model is not None
        first_timeout = rcfg.small_timeout if is_small_attempt else rcfg.large_timeout
        first_predict = rcfg.small_num_predict if is_small_attempt else rcfg.large_num_predict
        fallback_used = False
        try:
            client = _BoundedClient(make_client(base, decision.selected_model, first_timeout), first_predict)
            result = parse_rule(payload, client, market_data=market_data)
            if is_small_attempt and result.status == "needs_clarification":
                # Give the larger model one chance before accepting clarification on non-ASK text.
                fallback_used = True
                large_client = _BoundedClient(make_client(base, decision.fallback_model, rcfg.large_timeout), rcfg.large_num_predict)
                result = parse_rule(payload, large_client, market_data=market_data)
            rlog.record(request_id=req_id, level=decision.level, reason=decision.reason,
                        model=result.model, fallback_used=fallback_used, validation_status=result.status,
                        elapsed_ms=round((perf_counter() - start) * 1000), queue_wait_ms=queue_wait_ms)
            return result
        except AIError as exc:
            if is_small_attempt and exc.code in _FALLBACK_CODES:
                fallback_used = True
                try:
                    large_client = _BoundedClient(make_client(base, decision.fallback_model, rcfg.large_timeout), rcfg.large_num_predict)
                    result = parse_rule(payload, large_client, market_data=market_data)
                    rlog.record(request_id=req_id, level=decision.level, reason=f"{decision.reason}:fallback:{exc.code}",
                                model=result.model, fallback_used=True, validation_status=result.status,
                                elapsed_ms=round((perf_counter() - start) * 1000), queue_wait_ms=queue_wait_ms)
                    return result
                except AIError as fallback_exc:
                    rlog.record(request_id=req_id, level=decision.level, reason=f"{decision.reason}:fallback_failed",
                                model=decision.fallback_model, fallback_used=True, validation_status=fallback_exc.code,
                                elapsed_ms=round((perf_counter() - start) * 1000), queue_wait_ms=queue_wait_ms)
                    raise fallback_exc
            rlog.record(request_id=req_id, level=decision.level, reason=decision.reason,
                        model=decision.selected_model, fallback_used=fallback_used, validation_status=exc.code,
                        elapsed_ms=round((perf_counter() - start) * 1000), queue_wait_ms=queue_wait_ms)
            raise
