import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from app.ai.ollama_client import OllamaConfig
from app.ai.preview_store import PreviewStore
from app.ai.strategy_editor import make_strategy_modify_preview
from app.schemas.saved_screener import SavedScreenerCreate, SavedScreenerUpdate
from app.services.saved_screener_store import SavedScreenerStore, StrategyDatabase
from app.v3_main import app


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


def _base_config(rule):
    return {
        "universe": {"kind": "symbols", "markets": [0, 1], "symbols": ["2330", "2454"]},
        "prefilter": {"min_price": 50, "min_volume": 500},
        "history_interval": "day",
        "candle_table": "candles",
        "history_bars": 240,
        "limit": 30,
        "rule": rule,
    }


class V3StrategyModifyTests(unittest.IsolatedAsyncioTestCase):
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
        self.enterContext(patch("app.ai.strategy_editor.modify_preview_store", self.pstore))
        self.enterContext(patch("app.api.v3_ai_actions.modify_preview_store", self.pstore))

    async def _seed_strategy(self, name, rule):
        status, saved = await _req(
            "POST",
            "/api/v1/screeners",
            {"name": name, "description": "V3.12 測試策略", "configuration": _base_config(rule)},
        )
        self.assertEqual(status, 201)
        return saved

    async def test_add_condition_preview_diff_confirm_once_and_preserve_settings(self):
        base_rule = {
            "logic": "AND",
            "rules": [
                {"field": "macd_golden_cross", "operator": "==", "value": True},
                {"field": "volume_ratio_20d", "operator": ">=", "value": 1.5},
            ],
        }
        async with app.router.lifespan_context(app):
            saved = await self._seed_strategy("放量金叉", base_rule)
            status, prev = await _req(
                "POST",
                f"/api/v1/ai/strategies/{saved['id']}/modify/preview",
                {"instruction": "再加上 RSI 不要超過 70"},
            )
            self.assertEqual(status, 200)
            self.assertEqual(prev["status"], "draft")
            self.assertEqual(prev["model"], "router-l0-deterministic")
            self.assertEqual(len(prev["diff"]["added"]), 1)
            self.assertEqual(prev["diff"]["added"][0]["field"], "rsi14")
            self.assertEqual(len(prev["diff"]["unchanged"]), 2)
            # Strategy not mutated before confirm.
            self.assertEqual((await _req("GET", f"/api/v1/screeners/{saved['id']}"))[1]["revision"], 1)

            confirm_body = {
                "preview_id": prev["preview_id"],
                "revision": prev["revision"],
                "confirmed": True,
                "assumptions_confirmed": True,
            }
            status, res = await _req("POST", "/api/v1/ai/strategies/modify/confirm", confirm_body)
            self.assertEqual(status, 200)
            self.assertTrue(res["updated"])
            self.assertEqual(res["strategy"]["id"], saved["id"])
            self.assertEqual(res["strategy"]["revision"], 2)
            self.assertEqual(len(res["strategy"]["configuration"]["rule"]["rules"]), 3)
            # Unspecified settings preserved verbatim.
            self.assertEqual(res["strategy"]["configuration"]["prefilter"]["min_price"], 50)
            self.assertEqual(res["strategy"]["configuration"]["limit"], 30)

            # Duplicate confirm rejected; revision increments only once.
            dup_status, _ = await _req("POST", "/api/v1/ai/strategies/modify/confirm", confirm_body)
            self.assertEqual(dup_status, 409)
            self.assertEqual((await _req("GET", f"/api/v1/screeners/{saved['id']}"))[1]["revision"], 2)

    async def test_delete_condition_relax_risk_and_preserve_nested_or(self):
        nested_rule = {
            "logic": "AND",
            "rules": [
                {
                    "logic": "OR",
                    "rules": [
                        {"field": "macd_golden_cross", "operator": "==", "value": True},
                        {"field": "kd_golden_cross", "operator": "==", "value": True},
                    ],
                },
                {"field": "volume_ratio_20d", "operator": ">=", "value": 1.5},
                {"field": "risk_score", "operator": "<=", "value": 60},
            ],
        }
        async with app.router.lifespan_context(app):
            saved = await self._seed_strategy("巢狀策略", nested_rule)

            # 1. Relax risk threshold (<= 60 -> <= 70) while preserving nested OR.
            status, prev = await _req(
                "POST",
                f"/api/v1/ai/strategies/{saved['id']}/modify/preview",
                {"instruction": "把風險放寬一點"},
            )
            self.assertEqual(status, 200)
            self.assertEqual(len(prev["diff"]["modified"]), 1)
            self.assertEqual(prev["diff"]["modified"][0]["after"]["value"], 70)
            self.assertEqual(prev["after_rule"]["rules"][0]["logic"], "OR")
            self.assertTrue(prev["assumptions"])
            status, res = await _req(
                "POST",
                "/api/v1/ai/strategies/modify/confirm",
                {
                    "preview_id": prev["preview_id"],
                    "revision": prev["revision"],
                    "confirmed": True,
                    "assumptions_confirmed": True,
                },
            )
            self.assertEqual(status, 200)
            self.assertEqual(res["strategy"]["revision"], 2)

            # 2. Delete specific condition (20日量比) while preserving nested OR.
            status, prev_del = await _req(
                "POST",
                f"/api/v1/ai/strategies/{saved['id']}/modify/preview",
                {"instruction": "刪除 20日量比"},
            )
            self.assertEqual(status, 200)
            self.assertEqual(len(prev_del["diff"]["removed"]), 1)
            self.assertEqual(prev_del["diff"]["removed"][0]["field"], "volume_ratio_20d")
            self.assertEqual(prev_del["after_rule"]["rules"][0]["logic"], "OR")
            status, res_del = await _req(
                "POST",
                "/api/v1/ai/strategies/modify/confirm",
                {
                    "preview_id": prev_del["preview_id"],
                    "revision": prev_del["revision"],
                    "confirmed": True,
                    "assumptions_confirmed": True,
                },
            )
            self.assertEqual(status, 200)
            self.assertEqual(res_del["strategy"]["revision"], 3)
            self.assertEqual(res_del["strategy"]["configuration"]["rule"]["rules"][0]["logic"], "OR")

    async def test_cancel_two_tab_conflict_empty_rule_and_ambiguity(self):
        single_rule = {"field": "risk_score", "operator": "<=", "value": 60}
        multi_rsi = {
            "logic": "AND",
            "rules": [
                {"field": "rsi6", "operator": "<=", "value": 70},
                {"field": "rsi14", "operator": "<=", "value": 65},
            ],
        }
        async with app.router.lifespan_context(app):
            # 1. Attempting to delete the only rule -> blocked (empty rule).
            s_one = await self._seed_strategy("單條件", single_rule)
            status, empty_prev = await _req(
                "POST",
                f"/api/v1/ai/strategies/{s_one['id']}/modify/preview",
                {"instruction": "刪除風險分數"},
            )
            self.assertEqual(status, 200)
            self.assertEqual(empty_prev["status"], "needs_clarification")
            self.assertIsNone(empty_prev["preview_id"])
            self.assertTrue(any("空規則" in msg for msg in empty_prev["unresolved_conditions"]))

            # 2. Ambiguous target matching 2 RSI rules -> asks for clarification.
            s_amb = await self._seed_strategy("雙RSI", multi_rsi)
            status, amb_prev = await _req(
                "POST",
                f"/api/v1/ai/strategies/{s_amb['id']}/modify/preview",
                {"instruction": "刪除 RSI"},
            )
            self.assertEqual(status, 200)
            self.assertEqual(amb_prev["status"], "needs_clarification")
            self.assertIsNone(amb_prev["preview_id"])

            # 3. Cancel invalidates preview and leaves strategy untouched.
            status, cancel_prev = await _req(
                "POST",
                f"/api/v1/ai/strategies/{s_one['id']}/modify/preview",
                {"instruction": "再加上股價高於MA20"},
            )
            self.assertEqual(status, 200)
            status, _ = await _req(
                "POST", "/api/v1/ai/strategies/modify/cancel", {"preview_id": cancel_prev["preview_id"]}
            )
            self.assertEqual(status, 200)
            confirm_after_cancel, _ = await _req(
                "POST",
                "/api/v1/ai/strategies/modify/confirm",
                {
                    "preview_id": cancel_prev["preview_id"],
                    "revision": cancel_prev["revision"],
                    "confirmed": True,
                    "assumptions_confirmed": True,
                },
            )
            self.assertEqual(confirm_after_cancel, 409)
            self.assertEqual((await _req("GET", f"/api/v1/screeners/{s_one['id']}"))[1]["revision"], 1)

            # 4. Two-tab conflict: Tab A previews rev 1, Tab B updates to rev 2,
            #    Tab A confirm returns 409 + refreshed_preview against rev 2.
            status, tab_a = await _req(
                "POST",
                f"/api/v1/ai/strategies/{s_one['id']}/modify/preview",
                {"instruction": "再加上股價高於MA20"},
            )
            self.assertEqual(status, 200)
            tab_b_cfg = _base_config(
                {
                    "logic": "AND",
                    "rules": [
                        {"field": "risk_score", "operator": "<=", "value": 55},
                        {"field": "kd_golden_cross", "operator": "==", "value": True},
                    ],
                }
            )
            put_status, tab_b = await _req(
                "PUT",
                f"/api/v1/screeners/{s_one['id']}",
                {"name": "單條件", "description": "Tab B 更新", "configuration": tab_b_cfg, "expected_revision": 1},
            )
            self.assertEqual(put_status, 200)
            self.assertEqual(tab_b["revision"], 2)

            conflict_status, conflict_body = await _req(
                "POST",
                "/api/v1/ai/strategies/modify/confirm",
                {
                    "preview_id": tab_a["preview_id"],
                    "revision": tab_a["revision"],
                    "confirmed": True,
                    "assumptions_confirmed": True,
                },
            )
            self.assertEqual(conflict_status, 409)
            detail = conflict_body["detail"]
            self.assertEqual(detail["code"], "strategy_revision_conflict")
            self.assertEqual(detail["current_revision"], 2)
            refreshed = detail["refreshed_preview"]
            self.assertEqual(refreshed["base_revision"], 2)
            self.assertEqual(refreshed["status"], "draft")
            # Confirming refreshed preview preserves Tab B's rules and applies Tab A's addition!
            ok_status, final = await _req(
                "POST",
                "/api/v1/ai/strategies/modify/confirm",
                {
                    "preview_id": refreshed["preview_id"],
                    "revision": refreshed["revision"],
                    "confirmed": True,
                    "assumptions_confirmed": True,
                },
            )
            self.assertEqual(ok_status, 200)
            self.assertEqual(final["strategy"]["revision"], 3)
            final_fields = {r["field"] for r in final["strategy"]["configuration"]["rule"]["rules"]}
            self.assertEqual(final_fields, {"risk_score", "kd_golden_cross", "price"})

    def test_complex_modify_falls_back_to_ollama_with_validation(self):
        store = SavedScreenerStore(StrategyDatabase(self.v3_path))
        saved = store.create(
            SavedScreenerCreate.model_validate(
                {
                    "name": "基礎策略",
                    "configuration": _base_config({"field": "price", "operator": ">", "value": {"field": "ma20"}}),
                }
            )
        )
        fake_client = Mock()
        fake_client.config = OllamaConfig(enabled=True, model="qwen3:4b-instruct", keep_alive="0")
        fake_client.chat.return_value = json.dumps(
            {
                "rule": {
                    "logic": "AND",
                    "rules": [
                        {"field": "price", "operator": ">", "value": {"field": "ma20"}},
                        {"field": "direction_score", "operator": ">=", "value": 70},
                    ],
                },
                "assumptions": [{"source_text": "比較強", "interpreted_as": "direction_score >= 70"}],
                "unresolved_conditions": [],
            },
            ensure_ascii=False,
        )
        prev = make_strategy_modify_preview(
            saved,
            "希望改成加上比較強的動能過濾",
            store=self.pstore,
            client_factory=lambda _: fake_client,
        )
        self.assertEqual(prev["status"], "draft")
        self.assertEqual(prev["model"], "qwen3:4b-instruct")
        self.assertEqual(len(prev["diff"]["added"]), 1)
        fake_client.chat.assert_called_once()
