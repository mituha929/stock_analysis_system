from time import perf_counter
import unicodedata

from pydantic import ValidationError

from app.ai.ollama_client import AIError, OllamaClient, strict_json
from app.ai.prompts import PROMPT_VERSION, build_messages
from app.ai.schemas import ParseRequest, ParseResponse, RuleDraft, generation_schema
from app.ai.validation import check_rule, reject, schema_errors
from app.rules.fields import MARKET_FIELDS
from app.rules.schemas import rule_fields
from app.rules.validation import issue


def _normalize_quote(value: str) -> str:
    return "".join(unicodedata.normalize("NFKC", value).split()).casefold()


def parse_rule(payload: ParseRequest, client: OllamaClient, *, market_data=False) -> ParseResponse:
    start = perf_counter()
    content = client.chat(build_messages(payload.text, payload.history_interval, market_data=market_data),
                          generation_schema(market_data))
    try:
        raw = strict_json(content)
    except (ValueError, RecursionError) as exc:
        raise AIError("invalid_json", "模型沒有輸出完整且唯一的 JSON 物件，請重試或簡化條件。", 502) from exc
    if isinstance(raw, dict) and raw.get("rule") is not None:
        check_rule(raw["rule"])
    try:
        draft = RuleDraft.model_validate(raw)
    except ValidationError as exc:
        reject(schema_errors(exc))
    if draft.rule is not None and not market_data and rule_fields(draft.rule) & MARKET_FIELDS.keys():
        reject([issue("unsupported_field", "/rule", "籌碼與基本面條件需使用私有規則草稿入口。")])
    # Never expose a partial executable tree if any requested condition is unresolved.
    normalized_input = _normalize_quote(payload.text)
    invalid_quotes = [issue("invalid_assumption", f"/assumptions/{i}/source_text", "假設引用文字不在原始輸入中。")
                      for i, item in enumerate(draft.assumptions)
                      if not _normalize_quote(item.source_text) or _normalize_quote(item.source_text) not in normalized_input]
    if invalid_quotes:
        raise AIError("invalid_assumption", "模型假設未正確引用原始文字，請重試或改寫條件。", 422, errors=invalid_quotes)
    if draft.unresolved_conditions:
        draft.rule = None
    return ParseResponse(
        **draft.model_dump(), original_text=payload.text, history_interval=payload.history_interval,
        model=client.config.model, prompt_version="p6-1" if market_data else PROMPT_VERSION,
        status="needs_clarification" if draft.rule is None else "draft",
        elapsed_ms=round((perf_counter() - start) * 1000),
    )
