"""V3.14: Save verified AI screening previews or confirmed execution snapshots.

Design guarantees:
- Independent bounded, expiring, single-use save tokens (`save_token_store`)
  keep scan execution strictly single-use while enabling saving from EITHER a
  valid preview OR a completed execution result.
- Invalidating / editing / replacing a preview automatically revokes its
  preview-level save token so stale settings can never be saved.
- Saved strategies persist full validated ScreenerRequest (universe, interval,
  candle_table, history_bars, prefilter, sort, limit, timeout, rule) and rerun
  with ZERO LLM calls across 8001 restarts.
"""
from copy import deepcopy
from threading import Lock
from typing import Literal

from pydantic import Field, field_validator, model_validator

from app.ai.ollama_client import AIError
from app.ai.preview_schemas import PreviewSettings
from app.ai.preview_store import PreviewStore
from app.rules.schemas import StrictModel
from app.schemas.saved_screener import SavedScreenerCreate
from app.schemas.screener import ScreenerRequest

save_token_store = PreviewStore(ttl=600, capacity=64)
_preview_links_lock = Lock()
_preview_to_save_token: dict[str, str] = {}


class SaveAIStrategyRequest(StrictModel):
    token_id: str = Field(min_length=16, max_length=128)
    revision: str = Field(min_length=32, max_length=64)
    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=2000)
    confirmed: Literal[True]

    @field_validator("confirmed", mode="before")
    @classmethod
    def explicit_bool(cls, value):
        if type(value) is not bool or value is not True:
            raise ValueError("必須明確以布林值 true 確認儲存策略")
        return value

    @model_validator(mode="after")
    def clean_text(self):
        self.name = self.name.strip()
        self.description = self.description.strip()
        if not self.name:
            raise ValueError("策略名稱不可空白")
        return self


def issue_save_token(
    configuration: dict,
    *,
    source_kind: Literal["preview", "execution"],
    original_text: str,
    preview_id: str | None = None,
    store: PreviewStore | None = None,
) -> dict:
    """Issue a single-use save token bound to a validated ScreenerRequest snapshot."""
    sstore = store or save_token_store
    validated = ScreenerRequest.model_validate(configuration).model_dump(mode="json")
    token_data = {
        "operation": "save_ai_screener",
        "source_kind": source_kind,
        "original_text": original_text,
        "configuration": validated,
    }
    issued = sstore.issue(token_data)
    if preview_id is not None:
        with _preview_links_lock:
            _preview_to_save_token[preview_id] = issued["preview_id"]
            if len(_preview_to_save_token) > 128:
                # Keep link map bounded alongside PreviewStore capacity.
                for old_key in list(_preview_to_save_token.keys())[:64]:
                    _preview_to_save_token.pop(old_key, None)
    return {
        "token_id": issued["preview_id"],
        "revision": issued["revision"],
        "expires_at": issued["expires_at"],
        "source_kind": source_kind,
    }


def revoke_save_token_for_preview(preview_id: str | None, *, store: PreviewStore | None = None) -> None:
    if not preview_id:
        return
    with _preview_links_lock:
        token_id = _preview_to_save_token.pop(preview_id, None)
    if token_id:
        (store or save_token_store).invalidate(token_id)


def build_screener_configuration_from_preview(data: dict) -> dict | None:
    if not data.get("rule") or data.get("unresolved_conditions") or data.get("intent"):
        return None
    settings = PreviewSettings.model_validate(data["settings"])
    return settings.screener(deepcopy(data["rule"])).model_dump(mode="json")


def save_ai_strategy(payload: SaveAIStrategyRequest, strategy_store, *, store: PreviewStore | None = None) -> dict:
    sstore = store or save_token_store
    data = sstore.read(payload.token_id, payload.revision, claim=True)
    if data.get("operation") != "save_ai_screener" or not data.get("configuration"):
        raise AIError("preview_changed", "此保存授權無效，請重新預覽後再儲存策略。", 409)
    create_payload = SavedScreenerCreate(
        name=payload.name,
        description=payload.description,
        configuration=ScreenerRequest.model_validate(data["configuration"]),
    )
    saved = strategy_store.create(create_payload)
    return {
        "saved": True,
        "strategy_type": "technical",
        "source_kind": data["source_kind"],
        "strategy": saved,
    }
