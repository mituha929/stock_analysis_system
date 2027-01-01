from datetime import datetime, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from app.ai.preview_store import PreviewStore
from app.ai.schemas import ParseResponse
from app.services.alert_service import AlertService
from app.services.screener_quality import ScreenerQuality
from app.v3_main import app

NOW = datetime(2026, 10, 30, 10, tzinfo=timezone.utc)


async def _req(method, path, payload=None):
    body = json.dumps(payload).encode("utf-8") if payload is not None else b""
    messages = []

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(value):
        messages.append(value)

    await app(
        {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": method,
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "headers": [(b"host", b"127.0.0.1:8001"), (b"content-type", b"application/json")],
            "scheme": "http",
            "server": ("127.0.0.1", 8001),
            "client": ("127.0.0.1", 123),
            "root_path": "",
        },
        receive,
        send,
    )
    start = messages[0]
    raw = b"".join(v.get("body", b"") for v in messages[1:]).decode("utf-8")
    if raw and b"application/json" in dict(start["headers"]).get(b"content-type", b""):
        return start["status"], json.loads(raw)
    return start["status"], raw


def _fake_parsed():
    return ParseResponse(
        rule={
            "logic": "AND",
            "rules": [
                {"field": "price", "operator": ">", "value": {"field": "ma20"}},
                {"field": "rsi14", "operator": "<=", "value": 70},
            ],
        },
        assumptions=[],
        unresolved_conditions=[],
        original_text="股價高於MA20且RSI14不超過70",
        history_interval="day",
        model="fake-model",
        prompt_version="test",
        status="draft",
        elapsed_ms=1,
    )


class V3AISaveStrategyTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmpdir = Path(self.enterContext(TemporaryDirectory()))
        self.legacy_path = self.tmpdir / "alerts.sqlite3"
        self.v3_path = self.tmpdir / "v3.sqlite3"
        self.enterContext(
            patch.dict(
                "os.environ",
                {
                    "CAPITAL_ALERT_DB": str(self.legacy_path),
                    "CAPITAL_V3_STRATEGY_DB": str(self.v3_path),
                },
            )
        )
        self.pstore = PreviewStore()
        self.sstore = PreviewStore()
        for name in ("app.api.ai_rules.preview_store", "app.ai.preview_service.preview_store"):
            self.enterContext(patch(name, self.pstore))
        self.enterContext(patch("app.ai.save_strategy.save_token_store", self.sstore))
        self.enterContext(patch("app.services.screener_quality.ScreenerQuality._halt_evidence", return_value={}))
        for name in ("app.api.ai_rules.ScreenerQuality", "app.ai.preview_service.ScreenerQuality"):
            self.enterContext(patch(name, side_effect=lambda i, **kw: ScreenerQuality(i, NOW, **kw)))
        self.parse_mock = self.enterContext(patch("app.api.ai_rules.parse_rules_routed", return_value=_fake_parsed()))

    async def test_save_from_preview_restart_8001_and_rerun_with_zero_ollama_calls(self):
        settings = {
            "universe": {"kind": "symbols", "markets": [0, 1], "symbols": ["2330", "2454"]},
            "history_interval": "day",
            "candle_table": "candles",
            "history_bars": 240,
            "limit": 15,
        }
        with patch.object(AlertService, "start"):
            async with app.router.lifespan_context(app):
                status, prev = await _req(
                    "POST",
                    "/api/v1/ai/rules/preview",
                    {"text": "股價高於MA20且RSI14不超過70", "settings": settings},
                )
                self.assertEqual(status, 200)
                self.assertIsNotNone(prev["save_token"])
                save_body = {
                    "token_id": prev["save_token"]["token_id"],
                    "revision": prev["save_token"]["revision"],
                    "name": "AI－均線RSI選股",
                    "description": "由 V3.14 預覽直接儲存",
                    "confirmed": True,
                }
                status, saved_res = await _req("POST", "/api/v1/ai/rules/save-strategy", save_body)
                self.assertEqual(status, 201)
                self.assertEqual(saved_res["strategy_type"], "technical")
                strategy_id = saved_res["strategy"]["id"]
                self.assertEqual(saved_res["strategy"]["configuration"]["history_bars"], 240)
                self.assertEqual(saved_res["strategy"]["configuration"]["limit"], 15)

                # Duplicate save rejected (409).
                self.assertEqual((await _req("POST", "/api/v1/ai/rules/save-strategy", save_body))[0], 409)
                self.assertEqual((await _req("GET", "/api/v1/screeners"))[1]["total"], 1)

            # Simulate 8001 restart and rerun saved strategy by ID with ZERO LLM calls.
            self.parse_mock.reset_mock()
            with patch("app.ai.ollama_client.OllamaClient.chat", side_effect=AssertionError("must not call Ollama")):
                async with app.router.lifespan_context(app):
                    status, fetched = await _req("GET", f"/api/v1/screeners/{strategy_id}")
                    self.assertEqual(status, 200)
                    self.assertEqual(fetched["name"], "AI－均線RSI選股")
                    with patch("app.api.screener.ScreenerRepository"), patch(
                        "app.api.screener.screen", return_value={"complete": True, "items": [], "matched_count": 0}
                    ):
                        status, run_res = await _req("POST", f"/api/v1/screeners/{strategy_id}/run")
                    self.assertEqual(status, 200)
                    self.assertEqual(run_res["saved_screener"]["id"], strategy_id)
            self.parse_mock.assert_not_called()

    async def test_save_after_execution_invalidation_and_unresolved_guards(self):
        with patch.object(AlertService, "start"):
            async with app.router.lifespan_context(app):
                # 1. Unresolved preview produces no save_token.
                status, bad = await _req("POST", "/api/v1/ai/rules/preview", {"text": "找一定會賺錢的股票"})
                self.assertEqual(status, 200)
                self.assertEqual(bad["status"], "needs_clarification")
                self.assertIsNone(bad["save_token"])

                # 2. Invalidating preview revokes its save_token.
                status, prev = await _req("POST", "/api/v1/ai/rules/preview", {"text": "股價高於MA20且RSI14不超過70"})
                self.assertEqual(status, 200)
                old_token = prev["save_token"]
                await _req("POST", "/api/v1/ai/rules/preview/invalidate", {"preview_id": prev["preview_id"]})
                status, _ = await _req(
                    "POST",
                    "/api/v1/ai/rules/save-strategy",
                    {"token_id": old_token["token_id"], "revision": old_token["revision"], "name": "舊版", "confirmed": True},
                )
                self.assertEqual(status, 409)

                # 3. Execute consumes preview_id (single-use) AND issues fresh post-execution save_token.
                status, prev2 = await _req("POST", "/api/v1/ai/rules/preview", {"text": "股價高於MA20且RSI14不超過70"})
                self.assertEqual(status, 200)
                exec_body = {
                    "preview_id": prev2["preview_id"],
                    "revision": prev2["revision"],
                    "text": prev2["original_text"],
                    "settings": prev2["settings"],
                    "confirmed": True,
                    "assumptions_confirmed": True,
                }
                with patch("app.api.ai_rules.ScreenerRepository"), patch(
                    "app.api.ai_rules.screen", return_value={"complete": True, "items": [], "matched_count": 0}
                ):
                    status, exec_res = await _req("POST", "/api/v1/ai/rules/execute", exec_body)
                self.assertEqual(status, 200)
                self.assertIsNotNone(exec_res["save_token"])
                self.assertEqual(exec_res["save_token"]["source_kind"], "execution")
                # Original preview_id cannot be re-executed.
                self.assertEqual((await _req("POST", "/api/v1/ai/rules/execute", exec_body))[0], 409)
                # Preview save_token was revoked on execute; post-execution save_token works once!
                status, saved = await _req(
                    "POST",
                    "/api/v1/ai/rules/save-strategy",
                    {
                        "token_id": exec_res["save_token"]["token_id"],
                        "revision": exec_res["save_token"]["revision"],
                        "name": "執行後保存策略",
                        "confirmed": True,
                    },
                )
                self.assertEqual(status, 201)
                self.assertEqual(saved["source_kind"], "execution")
