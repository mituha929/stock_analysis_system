import asyncio
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch

from app.schemas.alerts import AlertCreate
from app.schemas.saved_screener import SavedScreenerCreate
from app.services.alert_service import AlertService
from app.services.notification_service import NotificationService
from app.services.saved_screener_store import SavedScreenerStore, StrategyDatabase
from app.services.v3_alert_handoff import handoff_alerts, legacy_alerts_retired
from app.v3_main import app


async def request(method, path, payload=None):
    body = json.dumps(payload).encode() if payload is not None else b""
    messages = []

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(value):
        messages.append(value)

    await app({"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
               "method": method, "path": path, "raw_path": path.encode(), "query_string": b"",
               "headers": [(b"host", b"127.0.0.1:8001"), (b"content-type", b"application/json")],
               "scheme": "http", "server": ("127.0.0.1", 8001), "client": ("127.0.0.1", 123),
               "root_path": ""}, receive, send)
    start = messages[0]
    data = b"".join(value.get("body", b"") for value in messages[1:]).decode()
    if data and b"application/json" in dict(start["headers"]).get(b"content-type", b""):
        data = json.loads(data)
    return start["status"], data


class StandaloneV3Tests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        self.legacy_path = directory / "alerts.sqlite3"
        self.v3_path = directory / "v3.sqlite3"
        self.enterContext(patch.dict("os.environ", {
            "CAPITAL_ALERT_DB": str(self.legacy_path),
            "CAPITAL_V3_STRATEGY_DB": str(self.v3_path),
        }))
        self.legacy = SavedScreenerStore(StrategyDatabase(self.legacy_path))

    async def test_historical_routes_do_not_start_or_expose_collection(self):
        async with app.router.lifespan_context(app):
            status, html = await request("GET", "/v3")
            self.assertEqual(status, 200)
            self.assertIn('data-v3-mode="standalone"', html)
            self.assertEqual((await request("GET", "/api/v1/health"))[1]["service"], "v3-strategy")
            paths = (await request("GET", "/openapi.json"))[1]["paths"]
            for path in ("/api/v1/screener/run", "/api/v1/screeners", "/api/v1/ai/rules/preview"):
                self.assertIn(path, paths)
            self.assertEqual(await request("GET", "/api/v1/alerts"), (200, []))
            self.assertEqual((await request("GET", "/api/v1/notifications"))[1]["items"], [])
            self.assertEqual((await request("GET", "/notifications"))[0], 200)
            self.assertEqual((await request("POST", "/api/v1/backfill/resume"))[0], 404)
            self.assertFalse(hasattr(app.state, "capital_service"))
            self.assertFalse(hasattr(app.state, "backfill_scheduler"))
            self.assertTrue(app.state.alert_service.thread.is_alive())
        self.assertFalse(app.state.alert_service.thread.is_alive())

    async def test_strategy_is_copied_once_and_kept_across_restart(self):
        saved = self.legacy.create(SavedScreenerCreate.model_validate({
            "name": "seed", "configuration": {"rule": {"field": "price", "operator": ">", "value": 10}},
        }))
        url = f"/api/v1/screeners/{saved['id']}"
        async with app.router.lifespan_context(app):
            self.assertEqual(await request("GET", url), (200, saved))
            status, response = await request("PUT", url, {"name": "new", "configuration": saved["configuration"],
                                                           "expected_revision": saved["revision"]})
            self.assertEqual(status, 200)
            self.assertEqual(response["revision"], 2)
        self.assertEqual(self.legacy.get(saved["id"]), saved)

        async with app.router.lifespan_context(app):
            self.assertEqual((await request("GET", url))[1]["name"], "new")
            self.assertEqual((await request("GET", "/api/v1/screeners"))[1]["total"], 1)

    async def test_watchlist_uses_read_only_adapter(self):
        with patch("app.v3_main.read_v1_watchlist", return_value=["2330"]) as read:
            async with app.router.lifespan_context(app):
                with patch("app.api.screener.ScreenerRepository"), patch("app.api.screener.screen", return_value={}) as scan:
                    status, _ = await request("POST", "/api/v1/screener/run", {"universe": {"kind": "watchlist"},
                        "rule": {"field": "price", "operator": ">", "value": 10}})
                self.assertEqual(status, 200)
                read.assert_called_once_with()
                self.assertEqual(scan.call_args.args[2], ["2330"])

    async def test_preserves_history_and_retires_legacy_writer_during_live_check(self):
        observed = False

        def evaluate(_):
            return {"key": str(observed), "data_at": 100, "result": {"status": "ok", "matched": observed}}

        legacy = AlertService(self.legacy_path, evaluate, clock=lambda: 100)
        original = legacy.create(AlertCreate(name="price", symbol="2330", rule={"field": "price", "operator": ">", "value": 10}))
        alert_id = original["id"]
        legacy.check(alert_id, force=True)
        observed = True
        event = legacy.check(alert_id, force=True)["event"]
        notifications = NotificationService(legacy)
        claim = notifications.claim()
        notifications.mark(claim["notification"]["id"], True)
        notifications.create_test()
        with legacy.connection() as db:
            db.execute("UPDATE sqlite_sequence SET seq=20 WHERE name='notifications'")
        expected = legacy.get(alert_id)
        history = notifications.list()
        with legacy.connection() as db:
            original_rows = db.execute("SELECT * FROM notifications ORDER BY sequence").fetchall()

        def migrate_during_evaluation(_):
            AlertService(self.v3_path, evaluate)
            handoff_alerts(self.v3_path, self.legacy_path)
            return evaluate(None)

        legacy.evaluator = migrate_during_evaluation
        self.assertEqual(legacy.check(alert_id, force=True)["skipped"], "concurrent_change")
        self.assertTrue(legacy_alerts_retired(self.legacy_path))
        self.assertFalse(legacy.get(alert_id)["config"]["enabled"])
        with self.assertRaisesRegex(sqlite3.IntegrityError, "moved to port 8001"):
            legacy.change(alert_id, enabled=True)
        with self.assertRaisesRegex(sqlite3.IntegrityError, "moved to port 8001"):
            notifications.claim()

        with patch.object(AlertService, "start"):
            async with app.router.lifespan_context(app):
                self.assertEqual(await request("GET", f"/api/v1/alerts/{alert_id}"), (200, expected))
                self.assertEqual(await request("GET", "/api/v1/alerts/events"), (200, [event]))
                self.assertEqual(await request("GET", "/api/v1/notifications"), (200, history))
                with app.state.alert_service.connection() as db:
                    self.assertEqual(db.execute("SELECT * FROM notifications ORDER BY sequence").fetchall(), original_rows)
                self.assertEqual((await request("POST", "/api/v1/notifications/test"))[0], 201)
            async with app.router.lifespan_context(app):
                latest = (await request("GET", "/api/v1/notifications"))[1]["items"]
                self.assertEqual(latest[0]["sequence"], 21)
                self.assertEqual(latest[1:], history["items"])

    def test_conflicting_destination_leaves_legacy_monitor_enabled(self):
        legacy = AlertService(self.legacy_path, lambda _: None)
        destination = AlertService(self.v3_path, lambda _: None)
        payload = AlertCreate(name="price", symbol="2330", rule={"field": "price", "operator": ">", "value": 10})
        original = legacy.create(payload)
        destination.create(payload)
        with self.assertRaisesRegex(RuntimeError, "已有提醒或通知"):
            handoff_alerts(self.v3_path, self.legacy_path)
        self.assertFalse(legacy_alerts_retired(self.legacy_path))
        self.assertEqual(legacy.get(original["id"]), original)
        self.assertTrue(legacy.create(payload)["config"]["enabled"])

    async def test_monitor_triggers_once_from_v1_http_and_persists_notification(self):
        quote_data = None
        requested = []

        class Feed(BaseHTTPRequestHandler):
            def do_GET(self):
                requested.append(self.path)
                if self.path != "/api/v1/quotes/2330" or quote_data is None:
                    self.send_error(404)
                    return
                body = json.dumps(quote_data).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), Feed) as feed:
            thread = Thread(target=feed.serve_forever, daemon=True)
            thread.start()
            try:
                with patch("app.services.v3_watchlist.V1_API_URL", f"http://127.0.0.1:{feed.server_port}/api/v1/"):
                    async with app.router.lifespan_context(app):
                        status, alert = await request("POST", "/api/v1/alerts", {
                            "name": "threshold", "symbol": "2330", "source": "quote", "check_interval_seconds": 1,
                            "rule": {"field": "price", "operator": ">", "value": 10},
                        })
                        self.assertEqual(status, 201)
                        alert_url = f"/api/v1/alerts/{alert['id']}"

                        async def wait_for(condition):
                            for _ in range(120):
                                _, current = await request("GET", alert_url)
                                if condition(current):
                                    return current
                                await asyncio.sleep(0.05)
                            self.fail(f"Background alert did not reach expected state: {current}")

                        await wait_for(lambda current: "尚無可用報價" in (current["last_error"] or ""))
                        quote_data = {"symbol": "2330", "price": 11, "updated_at": (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()}
                        await wait_for(lambda current: "報價已過期" in (current["last_error"] or ""))
                        quote_data = {"symbol": "2330", "price": 9, "updated_at": datetime.now(timezone.utc).isoformat()}
                        await wait_for(lambda current: current["last_match"] is False)
                        quote_data = {**quote_data, "price": 11, "updated_at": datetime.now(timezone.utc).isoformat()}
                        triggered = await wait_for(lambda current: current["trigger_count"] == 1)
                        await wait_for(lambda current: current["last_checked_at"] > triggered["last_checked_at"])
                        notes = (await request("GET", "/api/v1/notifications"))[1]
                        self.assertEqual(notes["unread_count"], 1)
                        self.assertEqual(len(notes["items"]), 1)
                        note = notes["items"][0]
                        self.assertEqual(note["alert_id"], alert["id"])
                        self.assertEqual(set(requested), {"/api/v1/quotes/2330"})
                        events = (await request("GET", "/api/v1/alerts/events"))[1]
                        self.assertEqual([event["id"] for event in events], [note["event_id"]])
                        claim = (await request("POST", "/api/v1/notifications/desktop/claim"))[1]
                        self.assertEqual(claim["notification"]["id"], note["id"])
                        self.assertEqual((await request("POST", f"/api/v1/notifications/{note['id']}/desktop-ack", {
                            "claim_token": claim["claim_token"], "status": "submitted",
                        }))[1], {"accepted": True})
                    async with app.router.lifespan_context(app):
                        self.assertEqual((await request("GET", "/api/v1/notifications"))[1]["items"][0]["desktop_status"], "submitted")
                        self.assertIsNone((await request("POST", "/api/v1/notifications/desktop/claim"))[1]["notification"])
            finally:
                await asyncio.to_thread(feed.shutdown)
                thread.join()
