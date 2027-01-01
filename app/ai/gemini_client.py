"""Gemini Developer API transport for technical rule previews."""
import json
import os
import re
from dataclasses import dataclass, field
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener

from app.ai.ollama_client import AIError, NoRedirect, strict_json


_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models"
_MAX_RESPONSE_BYTES = 256 * 1024
DEFAULT_MODEL = "gemini-3.5-flash-lite"


@dataclass(frozen=True)
class GeminiConfig:
    model: str
    api_key: str = field(repr=False)

    @classmethod
    def from_env(cls):
        model = os.getenv("GEMINI_MODEL", DEFAULT_MODEL).strip()
        key = os.getenv("GEMINI_API_KEY", "").strip()
        if not key:
            raise AIError("gemini_not_configured", "Gemini API 尚未設定。請聯絡管理者，或使用本機 Qwen 重試。", 503)
        if not re.fullmatch(r"gemini-[a-z0-9][a-z0-9.-]{0,79}", model):
            raise AIError("gemini_config_invalid", "Gemini 模型設定有誤。", 503)
        return cls(model, key)


def preview_schema():
    """Bound the cloud grammar without changing V3's authoritative rule validator."""
    leaf_ref = {"$ref": "#/$defs/Leaf"}
    defs = {
        "Leaf": {
            "type": "object", "required": ["field", "operator", "value"], "additionalProperties": False,
            "properties": {
                "field": {"type": "string"}, "operator": {"type": "string"},
                "value": {"anyOf": [
                    {"type": "number"}, {"type": "boolean"}, {"type": "string"},
                    {"type": "object", "required": ["field"], "additionalProperties": False,
                     "properties": {"field": {"type": "string"}}},
                    {"type": "array", "items": {"type": "number"}},
                ]},
            },
        }
    }
    child = leaf_ref
    for level in (1, 2):
        name = f"Group{level}"
        defs[name] = {
            "type": "object", "required": ["logic", "rules"], "additionalProperties": False,
            "properties": {
                "logic": {"type": "string", "enum": ["AND", "OR"]},
                "rules": {"type": "array", "items": child},
            },
        }
        child = {"anyOf": [leaf_ref, {"$ref": f"#/$defs/{name}"}]}
    return {
        "type": "object", "additionalProperties": False, "$defs": defs,
        "required": ["rule", "assumptions", "unresolved_conditions"],
        "properties": {
            "rule": {"anyOf": [leaf_ref, {"$ref": "#/$defs/Group2"}, {"type": "null"}]},
            "assumptions": {"type": "array", "items": {
                "type": "object", "required": ["source_text", "interpreted_as"], "additionalProperties": False,
                "properties": {"source_text": {"type": "string"}, "interpreted_as": {"type": "string"}},
            }},
            "unresolved_conditions": {"type": "array", "items": {"type": "string"}},
        },
    }


def _http_error(status):
    if status == 429:
        return AIError("gemini_rate_limited", "Gemini 已達用量限制，請稍後再試。", 429)
    if status in (400, 401, 403, 404):
        return AIError("gemini_request_rejected", "Gemini 拒絕本次請求，請聯絡管理者檢查設定。", 502)
    return AIError("gemini_unavailable", "Gemini 服務暫時無法使用。", 503)


class GeminiClient:
    def __init__(self, config: GeminiConfig):
        self.config = config

    def chat(self, messages, _schema, *, num_predict=700):
        system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
        system += "\nJSON 最多可包含兩層 AND／OR 群組。若無法在兩層內完整保留原意，請令 rule 為 null 並說明需要拆分的條件。"
        # Only the existing prompt, public field definitions and user-entered conditions go upstream.
        body = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [
                {"role": "model" if m["role"] == "assistant" else "user", "parts": [{"text": m["content"]}]}
                for m in messages if m["role"] != "system"
            ],
            "generationConfig": {
                "temperature": 0, "maxOutputTokens": num_predict,
                "responseMimeType": "application/json", "responseJsonSchema": preview_schema(),
                "thinkingConfig": {"thinkingLevel": "MINIMAL"},
            },
        }
        request = Request(
            f"{_ENDPOINT}/{self.config.model}:generateContent",
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json", "x-goog-api-key": self.config.api_key},
            method="POST",
        )
        try:
            with build_opener(NoRedirect()).open(request, timeout=30) as response:
                raw = response.read(_MAX_RESPONSE_BYTES + 1)
        except HTTPError as exc:
            raise _http_error(exc.code) from None
        except TimeoutError:
            raise AIError("gemini_timeout", "Gemini 解析逾時，請稍後再試。", 504) from None
        except URLError as exc:
            if isinstance(exc.reason, TimeoutError):
                raise AIError("gemini_timeout", "Gemini 解析逾時，請稍後再試。", 504) from None
            raise AIError("gemini_unavailable", "目前無法連線至 Gemini。", 503) from None
        except OSError:
            raise AIError("gemini_unavailable", "讀取 Gemini 回應失敗。", 503) from None

        try:
            if len(raw) > _MAX_RESPONSE_BYTES:
                raise ValueError("response too large")
            envelope = strict_json(raw.decode("utf-8"))
            candidate = envelope["candidates"][0]
            if candidate.get("finishReason") != "STOP":
                raise ValueError("incomplete generation")
            parts = candidate["content"]["parts"]
            if any(not part.get("thought") and not isinstance(part.get("text"), str) for part in parts):
                raise ValueError("non-text model output")
            text = "".join(part["text"] for part in parts if not part.get("thought"))
            if not text.strip():
                raise ValueError("empty generation")
        except (AttributeError, IndexError, KeyError, RecursionError, TypeError, ValueError):
            raise AIError("gemini_invalid_response", "Gemini 未回傳完整可驗證的規則，請重試或簡化條件。", 502) from None
        return text
