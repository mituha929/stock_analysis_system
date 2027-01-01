import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from app.ai.preview_store import PreviewStore
from app.services.alert_service import AlertService
from app.v3_main import app

SAMPLE_INSTRUMENTS = [
    {"symbol": "2330", "name": "台積電", "market_no": 0},
    {"symbol": "2454", "name": "聯發科", "market_no": 0},
    {"symbol": "2882", "name": "國泰金", "market_no": 0},
    {"symbol": "2501", "name": "國泰建", "market_no": 0},
]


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


class V3AIAlertTests(unittest.IsolatedAsyncioTestCase):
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
        self.enterContext(patch("app.ai.alert_builder.alert_preview_store", self.pstore))
        self.enterContext(patch("app.api.v3_ai_actions.alert_preview_store", self.pstore))
        self.enterContext(patch("app.api.v3_ai_actions._load_active_instruments", return_value=SAMPLE_INSTRUMENTS))

    async def test_tsmc_preview_strict_gt_cancel_single_create_and_lifecycle(self):
        text = "當台積電 MACD 黃金交叉，而且成交量超過 20 日均量 1.5 倍時提醒我"
        with patch.object(AlertService, "start"):
            async with app.router.lifespan_context(app):
                # 1. Preview resolves 台積電 -> 2330, AND of 2 rules, strict > 1.5.
                status, prev = await _req("POST", "/api/v1/ai/alerts/preview", {"text": text})
                self.assertEqual(status, 200)
                self.assertEqual(prev["status"], "draft")
                self.assertEqual(prev["symbol"], "2330")
                self.assertEqual(prev["symbol_name"], "台積電")
                cfg = prev["alert_config"]
                self.assertEqual(cfg["symbol"], "2330")
                self.assertEqual(cfg["source"], "mysql")
                self.assertEqual(cfg["history_interval"], "day")
                self.assertEqual(cfg["rule"], {
                    "logic": "AND",
                    "rules": [
                        {"field": "macd_golden_cross", "operator": "==", "value": True},
                        {"field": "volume_ratio_20d", "operator": ">", "value": 1.5},
                    ],
                })

                # 2. Cancel leaves alert list empty and blocks confirm.
                self.assertEqual((await _req("POST", "/api/v1/ai/alerts/cancel", {"preview_id": prev["preview_id"]}))[0], 200)
                self.assertEqual((await _req("GET", "/api/v1/alerts"))[1], [])
                self.assertEqual(
                    (await _req("POST", "/api/v1/ai/alerts/confirm", {
                        "preview_id": prev["preview_id"], "revision": prev["revision"],
                        "confirmed": True, "assumptions_confirmed": True,
                    }))[0],
                    409,
                )

                # 3. Fresh preview -> confirm creates 1 alert; re-sending confirm returns 409.
                status, prev2 = await _req("POST", "/api/v1/ai/alerts/preview", {"text": text, "cooldown_seconds": 60})
                self.assertEqual(status, 200)
                confirm_body = {
                    "preview_id": prev2["preview_id"], "revision": prev2["revision"],
                    "confirmed": True, "assumptions_confirmed": True,
                }
                status, created = await _req("POST", "/api/v1/ai/alerts/confirm", confirm_body)
                self.assertEqual(status, 201)
                self.assertTrue(created["created"])
                alert_id = created["alert"]["id"]
                self.assertEqual((await _req("POST", "/api/v1/ai/alerts/confirm", confirm_body))[0], 409)
                self.assertEqual(len((await _req("GET", "/api/v1/alerts"))[1]), 1)

                # 4. Isolated lifecycle: baseline -> trigger -> repeat true -> reset/false -> retrigger -> notification history.
                clock = [1000.0]
                obs = [False]
                step = [1]

                def fake_eval(_alert):
                    step[0] += 1
                    return {
                        "key": f"k:{step[0]}:{obs[0]}",
                        "data_at": clock[0],
                        "result": {
                            "status": "matched" if obs[0] else "not_matched",
                            "matched": obs[0],
                            "reasons": ["MACD 黃金交叉且量比 > 1.5"] if obs[0] else [],
                        },
                    }

                svc = app.state.alert_service
                svc.clock = lambda: clock[0]
                svc.evaluator = fake_eval

                # Initial baseline (False): no event.
                r1 = svc.check(alert_id, force=True)
                self.assertIsNone(r1["event"])
                self.assertEqual(r1["alert"]["state"], "WAITING")

                # First False -> True: triggers 1st event + notification.
                clock[0] = 1010.0
                obs[0] = True
                r2 = svc.check(alert_id, force=True)
                self.assertIsNotNone(r2["event"])
                self.assertEqual(r2["alert"]["state"], "TRIGGERED")

                # Repeated True during cooldown: no duplicate notification.
                clock[0] = 1020.0
                r3 = svc.check(alert_id, force=True)
                self.assertIsNone(r3["event"])
                self.assertEqual(r3["alert"]["state"], "COOLDOWN")

                # After cooldown, still True -> enters RESET (still no duplicate).
                clock[0] = 1100.0
                r4 = svc.check(alert_id, force=True)
                self.assertIsNone(r4["event"])
                self.assertEqual(r4["alert"]["state"], "RESET")

                # Drops to False -> returns to WAITING.
                clock[0] = 1110.0
                obs[0] = False
                r5 = svc.check(alert_id, force=True)
                self.assertIsNone(r5["event"])
                self.assertEqual(r5["alert"]["state"], "WAITING")

                # Next False -> True -> triggers 2nd event + notification.
                clock[0] = 1120.0
                obs[0] = True
                r6 = svc.check(alert_id, force=True)
                self.assertIsNotNone(r6["event"])
                self.assertEqual(r6["alert"]["trigger_count"], 2)

                status, notes = await _req("GET", "/api/v1/notifications")
                self.assertEqual(status, 200)
                self.assertEqual(notes["unread_count"], 2)
                self.assertEqual(len(notes["items"]), 2)
                self.assertTrue(all(item["symbol"] == "2330" for item in notes["items"]))

    async def test_ambiguous_company_name_returns_candidates_until_disambiguated(self):
        with patch.object(AlertService, "start"):
            async with app.router.lifespan_context(app):
                status, prev = await _req("POST", "/api/v1/ai/alerts/preview", {"text": "當國泰股價高於MA20時提醒我"})
                self.assertEqual(status, 200)
                self.assertEqual(prev["status"], "needs_clarification")
                self.assertIsNone(prev["preview_id"])
                cand_syms = {c["symbol"] for c in prev["candidates"]}
                self.assertEqual(cand_syms, {"2882", "2501"})

                # Disambiguated with explicit symbol succeeds.
                status, prev_ok = await _req(
                    "POST",
                    "/api/v1/ai/alerts/preview",
                    {"text": "當國泰股價高於MA20時提醒我", "symbol": "2882"},
                )
                self.assertEqual(status, 200)
                self.assertEqual(prev_ok["status"], "draft")
                self.assertEqual(prev_ok["symbol"], "2882")

    async def test_four_digit_price_threshold_not_misread_as_symbol(self):
        with patch.object(AlertService, "start"):
            async with app.router.lifespan_context(app):
                status, prev = await _req("POST", "/api/v1/ai/alerts/preview", {"text": "當台積電股價高於1000時提醒我"})
                self.assertEqual(status, 200, prev)
                self.assertEqual(prev["status"], "draft")
                self.assertEqual(prev["symbol"], "2330")
                self.assertEqual(prev["alert_config"]["rule"], {"field": "price", "operator": ">", "value": 1000})

    async def test_monthly_ma_alias_stays_day_interval(self):
        with patch.object(AlertService, "start"):
            async with app.router.lifespan_context(app):
                status, prev = await _req("POST", "/api/v1/ai/alerts/preview", {"text": "當台積電股價跌破月線時提醒我"})
                self.assertEqual(status, 200, prev)
                self.assertEqual(prev["status"], "draft")
                self.assertEqual(prev["symbol"], "2330")
                self.assertEqual(prev["alert_config"]["history_interval"], "day")
                self.assertEqual(prev["alert_config"]["rule"], {"field": "price", "operator": "<", "value": {"field": "ma20"}})
