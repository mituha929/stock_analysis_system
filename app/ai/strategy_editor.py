"""V3.12: Natural-language modification of saved screener strategies.

Design guarantees:
- Loads current saved strategy (id, revision, full configuration) without
  mutating any unspecified setting (universe, prefilter, interval, sort, etc.).
- Supports deterministic L0 add / delete / threshold adjustment (0 LLM calls,
  0 MB RAM) and falls back to local Ollama under the bounded single-concurrency
  InferenceLimiter for complex phrasing.
- Preserves nested AND/OR grouping; rejects empty resulting rules and ambiguous
  multi-target edits (status='needs_clarification', preview_id=None).
- Produces a plain-Chinese side-by-side diff (before vs after, added/removed/
  modified/unchanged) bound to a single-use expiring preview token.
- Confirm re-validates full ScreenerRequest and updates via expected_revision.
  On concurrent modification (StrategyConflict), returns HTTP 409 along with a
  freshly generated preview against the latest revision.
"""
from copy import deepcopy
import json
import re
from time import perf_counter
from typing import Literal
import unicodedata

from pydantic import Field, ValidationError, field_validator, model_validator

from app.ai.ollama_client import AIError, OllamaClient, OllamaConfig, strict_json
from app.ai.preview_store import PreviewStore
from app.ai.router import (
    InferenceLimiter,
    RoutingConfig,
    RoutingLog,
    default_limiter,
    default_routing_log,
    try_parse_l0,
)
from app.ai.rule_parser import _normalize_quote
from app.ai.rule_preview import explain_rule, field_label, OPS, TRENDS
from app.ai.schemas import Assumption, RuleDraft, generation_schema
from app.ai.validation import check_rule, reject, schema_errors, validated_rule
from app.rules.fields import FIELDS, MARKET_FIELDS, OPERATORS, available_fields
from app.rules.schemas import StrictModel, rule_fields
from app.rules.validation import issue
from app.schemas.saved_screener import SavedScreenerUpdate
from app.schemas.screener import ScreenerRequest
from app.services.saved_screener_store import StrategyConflict

modify_preview_store = PreviewStore(ttl=600, capacity=64)

_DISALLOWED_MODIFY = re.compile(
    r"下單|委託買|委託賣|自動交易|執行\s*SQL|DROP\s+TABLE|DELETE\s+FROM|import\s+os",
    re.I,
)
_ADD_PREFIX = re.compile(r"^(?:請|幫我)?(?:再|也)?(?:加上|新增|多加|加入|補上|增加)\s*(.+)$")
_DEL_PREFIX = re.compile(r"^(?:請|幫我)?(?:刪除|刪掉|移除|去掉|拿掉|取消)\s*(.+?)(?:這個條件|這條條件|的條件|條件)?$")
_RELAX_RISK = re.compile(r"^(?:請|幫我)?(?:把|將)?(?:風險分數|風險門檻|風險)(?:條件)?(?:稍微|再)?放寬(?:一點|一些)?$")
_TIGHTEN_RISK = re.compile(r"^(?:請|幫我)?(?:把|將)?(?:風險分數|風險門檻|風險)(?:條件)?(?:稍微|再)?(?:收緊|嚴格|調低)(?:一點|一些)?$")
_SET_THRESHOLD = re.compile(
    r"^(?:請|幫我)?(?:把|將)?([A-Za-z0-9_\u4e00-\u9fff]+?)(?:的)?(?:門檻|條件|數值|值)?(?:改成|改為|調整為|調成|設為|設成|放寬到|放寬至|收緊到|收緊至|降到|降至|提高到|提高至)\s*"
    r"(大於等於|不低於|至少|>=|小於等於|不高於|不超過|最多|<=|高於|大於|超過|>|低於|小於|<|等於|==|不等於|!=)?\s*(-?\d+(?:\.\d+)?)(?:倍|%|元|分)?$"
)
_OP_TEXT_TO_SYMBOL = {
    "大於等於": ">=", "不低於": ">=", "至少": ">=", ">=": ">=",
    "小於等於": "<=", "不高於": "<=", "不超過": "<=", "最多": "<=", "<=": "<=",
    "高於": ">", "大於": ">", "超過": ">", ">": ">",
    "低於": "<", "小於": "<", "<": "<",
    "等於": "==", "==": "==", "不等於": "!=", "!=": "!=",
}

# Maps user target phrases (lowercased NFKC) to matching rule field families.
_TARGET_FIELD_GROUPS: dict[str, set[str]] = {
    "rsi": {"rsi6", "rsi12", "rsi14"},
    "rsi6": {"rsi6"}, "rsi12": {"rsi12"}, "rsi14": {"rsi14"},
    "macd": {"macd_golden_cross", "macd_death_cross", "macd_dif", "macd_signal", "macd_histogram"},
    "macd黃金交叉": {"macd_golden_cross"}, "macd死亡交叉": {"macd_death_cross"},
    "kd": {"kd_golden_cross", "kd_death_cross", "kd_k", "kd_d"},
    "kd黃金交叉": {"kd_golden_cross"}, "kd死亡交叉": {"kd_death_cross"},
    "量比": {"volume_ratio_5d", "volume_ratio_20d"},
    "成交量倍數": {"volume_ratio_5d", "volume_ratio_20d"},
    "5日量比": {"volume_ratio_5d"}, "20日量比": {"volume_ratio_20d"},
    "volume_ratio_5d": {"volume_ratio_5d"}, "volume_ratio_20d": {"volume_ratio_20d"},
    "風險": {"risk_score"}, "風險分數": {"risk_score"}, "risk_score": {"risk_score"},
    "方向": {"direction_score"}, "方向分數": {"direction_score"}, "direction_score": {"direction_score"},
    "趨勢分數": {"trend_score"}, "動能分數": {"momentum_score"},
    "量價分數": {"volume_score"}, "結構分數": {"structure_score"},
    "ma": {"ma5", "ma10", "ma20", "ma60", "ma120", "ma240"},
    "均線": {"ma5", "ma10", "ma20", "ma60", "ma120", "ma240"},
    "五日線": {"ma5"}, "5日線": {"ma5"}, "十日線": {"ma10"}, "10日線": {"ma10"},
    "月線": {"ma20"}, "季線": {"ma60"}, "半年線": {"ma120"}, "年線": {"ma240"},
    "ma5": {"ma5"}, "ma10": {"ma10"}, "ma20": {"ma20"}, "ma60": {"ma60"}, "ma120": {"ma120"}, "ma240": {"ma240"},
    "ema12": {"ema12"}, "ema26": {"ema26"},
    "股價": {"price"}, "收盤價": {"price"}, "price": {"price"},
    "adx": {"adx"}, "atr": {"atr14"}, "atr14": {"atr14"}, "roc12": {"roc12"},
    "漲跌幅": {"change_percent"},
    "突破20日高點": {"breakout_20d_high"}, "跌破20日低點": {"breakdown_20d_low"},
}


class StrategyModifyPreviewRequest(StrictModel):
    instruction: str = Field(min_length=1, max_length=2000, strict=True)
    expected_revision: int | None = Field(default=None, ge=1, strict=True)
    replaces: str | None = Field(default=None, max_length=128)

    @model_validator(mode="after")
    def clean_instruction(self):
        self.instruction = self.instruction.strip()
        if not self.instruction:
            raise ValueError("修改指令不可空白")
        return self


class StrategyModifyConfirmRequest(StrictModel):
    preview_id: str = Field(min_length=16, max_length=128)
    revision: str = Field(min_length=32, max_length=64)
    confirmed: Literal[True]
    assumptions_confirmed: Literal[True]

    @field_validator("confirmed", "assumptions_confirmed", mode="before")
    @classmethod
    def explicit_bool(cls, value):
        if type(value) is not bool or value is not True:
            raise ValueError("必須明確以布林值 true 確認修改與假設")
        return value


class StrategyModifyCancelRequest(StrictModel):
    preview_id: str = Field(min_length=16, max_length=128)


def _safe_explain_rule(raw: dict, interval: str, path: str = "/rule") -> dict:
    """Explain rule safely for both D/W/M and minute intervals."""
    if interval in {"day", "week", "month"}:
        return explain_rule(raw, interval, path)
    if "logic" in raw:
        return {
            "kind": "group",
            "path": path,
            "logic": raw["logic"],
            "label": "全部符合（AND）" if raw["logic"] == "AND" else "任一符合（OR）",
            "children": [_safe_explain_rule(c, interval, f"{path}/rules/{i}") for i, c in enumerate(raw["rules"])],
        }
    field, op, value = raw["field"], raw["operator"], raw["value"]
    if isinstance(value, dict):
        vlabel = value["field"]
    elif type(value) is bool:
        vlabel = "成立" if value else "不成立"
    elif isinstance(value, str):
        vlabel = TRENDS.get(value, value)
    elif isinstance(value, list):
        vlabel = f"{value[0]:g}～{value[1]:g}（含兩端）"
    else:
        vlabel = f"{value:g}"
    op_label = "介於" if op == "between" else OPS.get(op, op)
    return {
        "kind": "rule",
        "path": path,
        "field": field,
        "operator": op,
        "value": value,
        "label": f"{field}（{interval}） {op_label} {vlabel}",
    }


def _flatten_leaves(node: dict, path: str = "/rule", parent_logic: str | None = None) -> list[dict]:
    if "logic" in node:
        out = []
        for idx, child in enumerate(node["rules"]):
            out.extend(_flatten_leaves(child, f"{path}/rules/{idx}", node["logic"]))
        return out
    return [{"path": path, "parent_logic": parent_logic, "leaf": node}]


def _leaf_signature(leaf: dict) -> str:
    return json.dumps(leaf, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _describe_leaf(leaf: dict, interval: str) -> str:
    return _safe_explain_rule(leaf, interval)["label"]


def build_rule_diff(before_rule: dict, after_rule: dict, interval: str) -> dict:
    """Build side-by-side plain-Chinese diff (added / removed / modified / unchanged)."""
    before_items = _flatten_leaves(before_rule)
    after_items = _flatten_leaves(after_rule)

    remaining_after = list(range(len(after_items)))
    matched_before = set()
    unchanged = []

    # 1. Exact matches first.
    for bi, b in enumerate(before_items):
        bsig = _leaf_signature(b["leaf"])
        for ai in list(remaining_after):
            if _leaf_signature(after_items[ai]["leaf"]) == bsig:
                matched_before.add(bi)
                remaining_after.remove(ai)
                unchanged.append({
                    "field": b["leaf"]["field"],
                    "label": _describe_leaf(b["leaf"], interval),
                    "before_path": b["path"],
                    "after_path": after_items[ai]["path"],
                })
                break

    # 2. Same-field threshold/operator modifications.
    modified = []
    still_before = [bi for bi in range(len(before_items)) if bi not in matched_before]
    for bi in list(still_before):
        b = before_items[bi]
        bfield = b["leaf"]["field"]
        for ai in list(remaining_after):
            a = after_items[ai]
            if a["leaf"]["field"] == bfield:
                still_before.remove(bi)
                remaining_after.remove(ai)
                modified.append({
                    "field": bfield,
                    "before": b["leaf"],
                    "after": a["leaf"],
                    "before_label": _describe_leaf(b["leaf"], interval),
                    "after_label": _describe_leaf(a["leaf"], interval),
                    "before_path": b["path"],
                    "after_path": a["path"],
                })
                break

    removed = [{
        "field": before_items[bi]["leaf"]["field"],
        "rule": before_items[bi]["leaf"],
        "label": _describe_leaf(before_items[bi]["leaf"], interval),
        "before_path": before_items[bi]["path"],
    } for bi in still_before]

    added = [{
        "field": after_items[ai]["leaf"]["field"],
        "rule": after_items[ai]["leaf"],
        "label": _describe_leaf(after_items[ai]["leaf"], interval),
        "after_path": after_items[ai]["path"],
    } for ai in remaining_after]

    return {
        "has_changes": bool(added or removed or modified) or _leaf_signature(before_rule) != _leaf_signature(after_rule),
        "added": added,
        "removed": removed,
        "modified": modified,
        "unchanged": unchanged,
        "before_explanation": _safe_explain_rule(before_rule, interval),
        "after_explanation": _safe_explain_rule(after_rule, interval),
    }


def _find_matching_leaves(node: dict, field_set: set[str], path: tuple[int, ...] = ()) -> list[tuple[tuple[int, ...], dict]]:
    if "logic" in node:
        matches = []
        for idx, child in enumerate(node["rules"]):
            matches.extend(_find_matching_leaves(child, field_set, (*path, idx)))
        return matches
    referenced = {node["field"]}
    if isinstance(node.get("value"), dict) and "field" in node["value"]:
        referenced.add(node["value"]["field"])
    if referenced & field_set:
        return [(path, node)]
    return []


def _delete_at_path(node: dict, target_path: tuple[int, ...]) -> dict | None:
    if not target_path:
        return None
    if "logic" not in node:
        return node
    idx, *rest = target_path
    new_children = []
    for i, child in enumerate(node["rules"]):
        if i == idx:
            updated = _delete_at_path(child, tuple(rest))
            if updated is not None:
                new_children.append(updated)
        else:
            new_children.append(deepcopy(child))
    if not new_children:
        return None
    if len(new_children) == 1:
        return new_children[0]
    return {"logic": node["logic"], "rules": new_children}


def _replace_at_path(node: dict, target_path: tuple[int, ...], replacement: dict) -> dict:
    if not target_path:
        return deepcopy(replacement)
    idx, *rest = target_path
    new_children = []
    for i, child in enumerate(node["rules"]):
        if i == idx:
            new_children.append(_replace_at_path(child, tuple(rest), replacement))
        else:
            new_children.append(deepcopy(child))
    return {"logic": node["logic"], "rules": new_children}


def _try_modify_rule_l0(original_rule: dict, instruction: str):
    """Deterministic zero-LLM strategy modification for clear add/delete/threshold commands.

    Returns:
      - None if the instruction is complex and should be handled by Ollama.
      - dict(rule=..., assumptions=..., unresolved_conditions=..., model=...)
        when deterministically resolved or deterministically blocked (empty/ambiguous).
    """
    cleaned = unicodedata.normalize("NFKC", instruction).strip()
    if _DISALLOWED_MODIFY.search(cleaned):
        return {
            "rule": None,
            "assumptions": [],
            "unresolved_conditions": ["本系統僅提供策略規則修改預覽，不支援真實下單、自動交易或執行 SQL。"],
            "model": "router-no-llm",
        }

    # 1. Add a single condition ("再加上 RSI 不要超過 70")
    m_add = _ADD_PREFIX.fullmatch(cleaned)
    if m_add:
        cond_text = m_add.group(1).strip().replace("不要超過", "不超過").replace("不要高於", "不高於").replace("不要低於", "不低於")
        parsed_l0 = try_parse_l0(cond_text, market_data=False)
        if parsed_l0 is not None:
            new_leaf, assumptions, _ = parsed_l0
            if original_rule.get("logic") == "AND":
                updated = {"logic": "AND", "rules": [*deepcopy(original_rule["rules"]), new_leaf]}
            else:
                updated = {"logic": "AND", "rules": [deepcopy(original_rule), new_leaf]}
            return {
                "rule": validated_rule(updated).model_dump(mode="json"),
                "assumptions": [a.model_dump(mode="json") for a in assumptions],
                "unresolved_conditions": [],
                "model": "router-l0-deterministic",
            }

    # 2. Delete a specific condition ("刪除 RSI", "移除 MACD 黃金交叉")
    m_del = _DEL_PREFIX.fullmatch(cleaned)
    if m_del:
        target_key = "".join(m_del.group(1).split()).casefold()
        field_set = _TARGET_FIELD_GROUPS.get(target_key)
        if field_set is not None:
            matches = _find_matching_leaves(original_rule, field_set)
            if len(matches) == 0:
                return {
                    "rule": None,
                    "assumptions": [],
                    "unresolved_conditions": [f"目前策略中找不到符合「{m_del.group(1).strip()}」的條件，未進行修改。"],
                    "model": "router-l0-deterministic",
                }
            if len(matches) > 1:
                return {
                    "rule": None,
                    "assumptions": [],
                    "unresolved_conditions": [f"「{m_del.group(1).strip()}」可對應目前策略中的 {len(matches)} 條條件，請明確指定欄位名稱後重新送出。"],
                    "model": "router-l0-deterministic",
                }
            target_path, _ = matches[0]
            updated = _delete_at_path(original_rule, target_path)
            if updated is None:
                return {
                    "rule": None,
                    "assumptions": [],
                    "unresolved_conditions": ["刪除這條條件後策略將變成空規則，無法套用；策略至少須保留一條有效條件。"],
                    "model": "router-l0-deterministic",
                }
            return {
                "rule": validated_rule(updated).model_dump(mode="json"),
                "assumptions": [],
                "unresolved_conditions": [],
                "model": "router-l0-deterministic",
            }

    # 3. Relax or tighten risk threshold ("把風險放寬一點")
    m_relax = _RELAX_RISK.fullmatch(cleaned)
    m_tighten = None if m_relax else _TIGHTEN_RISK.fullmatch(cleaned)
    if m_relax or m_tighten:
        matches = _find_matching_leaves(original_rule, {"risk_score"})
        if len(matches) == 0:
            return {
                "rule": None,
                "assumptions": [],
                "unresolved_conditions": ["目前策略尚未包含風險分數（risk_score）條件，請先指定明確條件。"],
                "model": "router-l0-deterministic",
            }
        if len(matches) > 1:
            return {
                "rule": None,
                "assumptions": [],
                "unresolved_conditions": [f"目前策略包含 {len(matches)} 條風險分數條件，請明確指定要調整哪一條與目標數值。"],
                "model": "router-l0-deterministic",
            }
        target_path, leaf = matches[0]
        if leaf["operator"] in ("<=", "<") and isinstance(leaf["value"], (int, float)) and type(leaf["value"]) is not bool:
            old_val = leaf["value"]
            delta = 10 if m_relax else -10
            new_val = max(0, min(100, old_val + delta))
            if new_val == old_val:
                return {
                    "rule": None,
                    "assumptions": [],
                    "unresolved_conditions": [f"風險分數門檻目前為 {old_val:g}，已達邊界無法再調整。"],
                    "model": "router-l0-deterministic",
                }
            new_leaf = {**leaf, "value": new_val}
            updated = _replace_at_path(original_rule, target_path, new_leaf)
            action_word = "放寬" if m_relax else "收緊"
            return {
                "rule": validated_rule(updated).model_dump(mode="json"),
                "assumptions": [
                    Assumption(
                        source_text=cleaned[:200],
                        interpreted_as=f"將 risk_score 門檻由 {old_val:g} {action_word} 10 分至 {new_val:g}",
                    ).model_dump(mode="json")
                ],
                "unresolved_conditions": [],
                "model": "router-l0-deterministic",
            }

    # 4. Explicit threshold change ("把風險分數改成 <= 70" / "把量比調成 2 倍")
    m_set = _SET_THRESHOLD.fullmatch(cleaned)
    if m_set:
        target_raw, op_raw, num_raw = m_set.groups()
        field_set = _TARGET_FIELD_GROUPS.get("".join(target_raw.split()).casefold())
        if field_set is not None:
            matches = _find_matching_leaves(original_rule, field_set)
            if len(matches) == 0:
                return {
                    "rule": None,
                    "assumptions": [],
                    "unresolved_conditions": [f"目前策略中找不到符合「{target_raw}」的條件，請改用新增條件。"],
                    "model": "router-l0-deterministic",
                }
            if len(matches) > 1:
                return {
                    "rule": None,
                    "assumptions": [],
                    "unresolved_conditions": [f"「{target_raw}」可對應目前策略中的 {len(matches)} 條條件，請明確指定要修改哪一條。"],
                    "model": "router-l0-deterministic",
                }
            target_path, leaf = matches[0]
            new_op = _OP_TEXT_TO_SYMBOL[op_raw] if op_raw else leaf["operator"]
            num = int(num_raw) if "." not in num_raw else float(num_raw)
            new_leaf = {**leaf, "operator": new_op, "value": num}
            try:
                updated = validated_rule(_replace_at_path(original_rule, target_path, new_leaf)).model_dump(mode="json")
            except AIError as exc:
                return {
                    "rule": None,
                    "assumptions": [],
                    "unresolved_conditions": [f"修改後的門檻不合法：{exc}"],
                    "model": "router-l0-deterministic",
                }
            return {
                "rule": updated,
                "assumptions": [],
                "unresolved_conditions": [],
                "model": "router-l0-deterministic",
            }

    return None


def build_modify_messages(original_rule: dict, instruction: str, interval: str) -> list[dict]:
    registry = {
        "fields": available_fields(False),
        "numeric_operators": OPERATORS,
        "boolean_string_operators": ["==", "!="],
        "trend_values": list(TRENDS.keys()),
    }
    system = (
        "你是台股選股策略修改器。依「原規則 JSON」與「使用者修改指令」輸出修改後的完整規則 JSON 草稿。\n"
        "輸出必須只有 JSON，包含 rule、assumptions、unresolved_conditions 三個欄位。\n"
        "原則：\n"
        "1. 保留未要求修改的所有條件與原本的 AND/OR 巢狀分組。\n"
        "2. 支援新增條件、刪除指定條件、調整門檻；只能使用登錄表中的欄位與運算子。\n"
        "3. 若刪除會導致沒有任何條件（空規則），必須令 rule=null 並在 unresolved_conditions 說明原因。\n"
        "4. 若指令可對應多條條件且語意不明、或包含不支援功能（下單、SQL、新聞、持股成本），令 rule=null 並要求釐清。\n"
        "5. 模糊詞（如放寬一點）若提出建議門檻，必須記入 assumptions 且 source_text 逐字引用指令原文。\n"
        "欄位登錄表：\n" + json.dumps(registry, ensure_ascii=False, separators=(",", ":"))
    )
    user_payload = {
        "history_interval": interval,
        "current_rule": original_rule,
        "instruction": instruction,
    }
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
    ]


def _modify_via_ollama(original_rule: dict, instruction: str, interval: str, *,
                       client_factory=None, limiter: InferenceLimiter | None = None,
                       routing_log: RoutingLog | None = None) -> dict:
    start = perf_counter()
    base = OllamaConfig.from_env()
    rcfg = RoutingConfig.from_env(base)
    lim = limiter if limiter is not None else default_limiter
    rlog = routing_log if routing_log is not None else default_routing_log

    with lim.acquire(timeout=rcfg.queue_timeout, max_queue=rcfg.max_queue) as queue_wait_ms:
        client = (client_factory(base) if client_factory is not None else OllamaClient(base))
        content = client.chat(build_modify_messages(original_rule, instruction, interval), generation_schema(False))
        try:
            raw = strict_json(content)
        except (ValueError, RecursionError) as exc:
            raise AIError("invalid_json", "模型沒有輸出完整且唯一的 JSON 物件，請重試或簡化修改指令。", 502) from exc
        if isinstance(raw, dict) and raw.get("rule") is not None:
            check_rule(raw["rule"])
        try:
            draft = RuleDraft.model_validate(raw)
        except ValidationError as exc:
            reject(schema_errors(exc))
        if draft.rule is not None and rule_fields(draft.rule) & MARKET_FIELDS.keys():
            reject([issue("unsupported_field", "/rule", "此策略修改入口僅支援既有技術指標欄位。")])
        norm_inst = _normalize_quote(instruction)
        invalid_quotes = [
            issue("invalid_assumption", f"/assumptions/{i}/source_text", "假設引用文字不在修改指令中。")
            for i, item in enumerate(draft.assumptions)
            if not _normalize_quote(item.source_text) or _normalize_quote(item.source_text) not in norm_inst
        ]
        if invalid_quotes:
            raise AIError("invalid_assumption", "模型假設未正確引用修改指令原文，請重試或改寫指令。", 422, errors=invalid_quotes)
        if draft.unresolved_conditions:
            draft.rule = None
        elapsed = round((perf_counter() - start) * 1000)
        rlog.record(
            request_id="mod-" + str(elapsed),
            level="L2",
            reason="strategy_modify_llm",
            model=client.config.model,
            fallback_used=False,
            validation_status="draft" if draft.rule is not None else "needs_clarification",
            elapsed_ms=elapsed,
            queue_wait_ms=queue_wait_ms,
        )
        return {
            "rule": draft.rule.model_dump(mode="json") if draft.rule is not None else None,
            "assumptions": [a.model_dump(mode="json") for a in draft.assumptions],
            "unresolved_conditions": list(draft.unresolved_conditions),
            "model": client.config.model,
        }


def make_strategy_modify_preview(
    strategy: dict,
    instruction: str,
    *,
    replaces: str | None = None,
    store: PreviewStore | None = None,
    client_factory=None,
    limiter: InferenceLimiter | None = None,
    routing_log: RoutingLog | None = None,
) -> dict:
    pstore = store or modify_preview_store
    if replaces:
        pstore.invalidate(replaces)

    before_config = deepcopy(strategy["configuration"])
    before_rule = deepcopy(before_config["rule"])
    interval = before_config.get("history_interval", "day")

    draft = _try_modify_rule_l0(before_rule, instruction)
    if draft is None:
        draft = _modify_via_ollama(
            before_rule, instruction, interval,
            client_factory=client_factory, limiter=limiter, routing_log=routing_log,
        )

    after_rule = draft["rule"]
    unresolved = list(dict.fromkeys(draft["unresolved_conditions"]))
    diff = None
    after_config = None
    if after_rule is not None and not unresolved:
        after_rule = validated_rule(after_rule).model_dump(mode="json")
        after_config = {**before_config, "rule": after_rule}
        # Validate full ScreenerRequest before issuing preview.
        after_config = ScreenerRequest.model_validate(after_config).model_dump(mode="json")
        diff = build_rule_diff(before_rule, after_rule, interval)
        if not diff["has_changes"]:
            unresolved.append("修改後的規則與目前策略完全相同，無需套用更新。")
            after_rule = None
            after_config = None

    data = {
        "operation": "modify_saved_screener",
        "strategy_id": strategy["id"],
        "strategy_name": strategy["name"],
        "strategy_description": strategy["description"],
        "base_revision": strategy["revision"],
        "instruction": instruction,
        "before_configuration": before_config,
        "after_configuration": after_config,
        "before_rule": before_rule,
        "after_rule": after_rule,
        "before_explanation": _safe_explain_rule(before_rule, interval),
        "after_explanation": diff["after_explanation"] if diff else None,
        "assumptions": draft["assumptions"],
        "unresolved_conditions": unresolved,
        "model": draft["model"],
        "diff": diff,
    }

    response = deepcopy(data)
    response["status"] = "draft" if after_rule is not None else "needs_clarification"
    response["requires_confirmation"] = True
    response["warnings"] = [
        "請核對修改前後的白話條件與假設，確認後才會更新策略版本（revision + 1）。",
        "修改只更新策略條件，不影響已儲存行情或提醒設定。",
    ]
    if after_rule is not None:
        response.update(pstore.issue(data))
    else:
        response.update(preview_id=None, revision=None, expires_at=None)
    return response


def confirm_strategy_modify(
    payload: StrategyModifyConfirmRequest,
    strategy_store,
    *,
    store: PreviewStore | None = None,
    client_factory=None,
    limiter: InferenceLimiter | None = None,
    routing_log: RoutingLog | None = None,
) -> dict:
    pstore = store or modify_preview_store
    # Atomically claim preview so duplicate/concurrent confirms write at most once.
    data = pstore.read(payload.preview_id, payload.revision, claim=True)
    if data.get("operation") != "modify_saved_screener" or not data.get("after_configuration"):
        raise AIError("preview_changed", "此預覽不是有效的策略修改預覽，請重新產生。", 409)

    validated_config = ScreenerRequest.model_validate(data["after_configuration"])
    update_payload = SavedScreenerUpdate(
        name=data["strategy_name"],
        description=data["strategy_description"],
        configuration=validated_config,
        expected_revision=data["base_revision"],
    )
    try:
        updated = strategy_store.update(data["strategy_id"], update_payload)
    except StrategyConflict as exc:
        # Strategy changed elsewhere (e.g. another browser tab): refresh preview against latest revision.
        latest = strategy_store.get(data["strategy_id"])
        refreshed = make_strategy_modify_preview(
            latest,
            data["instruction"],
            store=pstore,
            client_factory=client_factory,
            limiter=limiter,
            routing_log=routing_log,
        )
        raise AIError(
            "strategy_revision_conflict",
            f"策略已被其他分頁或操作更新至版本 {latest['revision']}（原預覽為版本 {data['base_revision']}），已依最新策略重新產生預覽，請重新確認。",
            409,
            errors=[{"current_revision": latest["revision"], "refreshed_preview": refreshed}],
        ) from exc

    return {
        "updated": True,
        "strategy": updated,
        "previous_revision": data["base_revision"],
        "diff": data["diff"],
        "assumptions": data["assumptions"],
    }
