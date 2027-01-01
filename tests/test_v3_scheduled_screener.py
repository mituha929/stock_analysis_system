from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
import unittest
from unittest.mock import patch

from app.schemas.models import Candle
from app.schemas.saved_screener import SavedScreenerCreate, SavedScreenerUpdate
from app.services.alert_service import AlertService
from app.services.notification_service import NotificationService
from app.services.saved_screener_store import SavedScreenerStore, StrategyDatabase
from app.services.scheduled_screener import ScheduleUpsertRequest, ScheduledScreenerService
from app.services.screener_quality import ScreenerQuality
from app.services.taiwan_trading_calendar import latest_trading_day_on_or_before

READY_EPOCH = datetime(2026, 10, 30, 10, 0, tzinfo=timezone.utc).timestamp()  # 18:00 Taipei


def _bars(close_price, *, day=datetime(2026, 10, 30), written=datetime(2026, 10, 30, 10, 0, tzinfo=timezone.utc)):
    dates = []
    d = day.date()
    while len(dates) < 25:
        d = latest_trading_day_on_or_before(d)
        dates.append(d)
        d -= timedelta(days=1)
    rows = [
        Candle(timestamp=datetime.combine(dt, datetime.min.time()), open=close_price, high=close_price + 1,
               low=close_price - 1, close=close_price, volume=1000)
        for dt in reversed(dates)
    ]
    return rows, {"raw_count": len(rows), "excluded_unverified_bars": 0, "latest_written_at": written}


class FakeRepo:
    def __init__(self, state):
        self.state = state  # dict[symbol] -> (rows, metadata) or None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def instruments(self, markets, category_nos, candle_table, symbols=None):
        names = {"2330": "台積電", "2454": "聯發科", "3711": "日月光投控", "2317": "鴻海"}
        return [
            {"market_no": 0, "symbol": sym, "name": names.get(sym, sym), "category_no": 24, "category_name": "半導體"}
            for sym in sorted(self.state.keys())
            if symbols is None or sym in symbols
        ]

    def confirmed_candles(self, symbol, interval, table, limit, policy):
        entry = self.state.get(symbol)
        if entry is None:
            return [], {"raw_count": 0, "excluded_unverified_bars": 0, "latest_written_at": None}
        return entry

    def candles(self, symbol, interval, table, limit):
        entry = self.state.get(symbol)
        if entry is None:
            return [], None
        rows, meta = entry
        return rows[-limit:], meta["latest_written_at"]


class V3ScheduledScreenerTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = Path(self.enterContext(TemporaryDirectory()))
        self.db_path = self.tmpdir / "v3.sqlite3"
        self.store = SavedScreenerStore(StrategyDatabase(self.db_path))
        self.alerts = AlertService(self.db_path, lambda _: None, clock=lambda: self.now[0])
        self.notifs = NotificationService(self.alerts)
        self.lock = Lock()
        self.now = [READY_EPOCH]
        self.enterContext(patch.object(ScreenerQuality, "_halt_evidence", return_value={}))

    def _create_strategy(self, symbols=("2330", "2454", "3711"), limit=20, threshold=100, interval="day"):
        return self.store.create(
            SavedScreenerCreate.model_validate({
                "name": "放量突破策略",
                "configuration": {
                    "universe": {"kind": "symbols", "markets": [0], "symbols": list(symbols)},
                    "history_interval": interval,
                    "candle_table": "candles",
                    "history_bars": 30,
                    "limit": limit,
                    "rule": {"field": "price", "operator": ">=", "value": threshold},
                },
            })
        )

    def _make_svc(self, repo_state, monotonic_clock=None):
        return ScheduledScreenerService(
            self.db_path,
            self.store,
            scan_lock=self.lock,
            repository_factory=lambda: FakeRepo(repo_state),
            clock=lambda: self.now[0],
            monotonic_clock=monotonic_clock or (lambda: 0.0),
        )

    def test_baseline_new_match_dedup_restart_and_limit_independence(self):
        # Limit=1 intentionally smaller than matched set size (2 -> 3) to verify full-set diffing!
        strat = self._create_strategy(symbols=("2330", "2454", "3711"), limit=1, threshold=100)
        state = {"2330": _bars(120), "2454": _bars(110), "3711": _bars(80)}
        svc = self._make_svc(state)
        svc.upsert(strat["id"], ScheduleUpsertRequest(enabled=True, schedule_mode="daily", run_time="17:35"))

        # Run 1: baseline {2330, 2454} -> 0 notifications.
        r1 = svc.run_schedule(strat["id"], force=True, slot_key="slot-1")
        self.assertEqual(r1["status"], "baseline_initialized")
        self.assertEqual(r1["new_matches"], [])
        self.assertEqual(r1["schedule"]["baseline_symbols"], ["2330", "2454"])
        self.assertEqual(self.notifs.list()["unread_count"], 0)

        # Run 2: ranking swaps (2454 > 2330) + 3711 newly matches -> ONLY 3711 notified!
        state["2454"] = _bars(150)
        state["3711"] = _bars(130)
        r2 = svc.run_schedule(strat["id"], force=True, slot_key="slot-2")
        self.assertEqual(r2["status"], "ok")
        self.assertEqual(r2["new_matches"], ["3711"])
        notes = self.notifs.list()["items"]
        self.assertEqual(len(notes), 1)
        self.assertEqual(notes[0]["symbol"], "3711")
        self.assertEqual(notes[0]["kind"], "scheduled_screener")
        self.assertIn("放量突破策略", notes[0]["title"])
        self.assertEqual(notes[0]["data_date"], "2026-10-30")

        # Same matched set re-run, same-slot retry, AND restarted service -> ZERO extra notifications.
        r3 = svc.run_schedule(strat["id"], force=True, slot_key="slot-2")
        self.assertEqual(r3["new_matches"], [])
        restarted = self._make_svc(state)
        r4 = restarted.run_schedule(strat["id"], force=True, slot_key="slot-3")
        self.assertEqual(r4["new_matches"], [])
        self.assertEqual(len(self.notifs.list()["items"]), 1)

    def test_transient_missing_data_does_not_cause_false_new_match_on_recovery(self):
        strat = self._create_strategy(symbols=("2330", "2454"), threshold=100)
        state = {"2330": _bars(120), "2454": _bars(110)}
        svc = self._make_svc(state)
        svc.upsert(strat["id"], ScheduleUpsertRequest(enabled=True, schedule_mode="daily", run_time="17:35"))

        # Baseline: {2330, 2454}
        svc.run_schedule(strat["id"], force=True, slot_key="s1")

        # Run 2: 2454 temporarily missing data -> retained in baseline, no notification.
        state["2454"] = None
        r2 = svc.run_schedule(strat["id"], force=True, slot_key="s2")
        self.assertEqual(r2["new_matches"], [])
        self.assertEqual(r2["schedule"]["baseline_symbols"], ["2330", "2454"])

        # Run 3: 2454 data recovers and still matches -> NOT falsely treated as NEW MATCH!
        state["2454"] = _bars(115)
        r3 = svc.run_schedule(strat["id"], force=True, slot_key="s3")
        self.assertEqual(r3["new_matches"], [])
        self.assertEqual(len(self.notifs.list()["items"]), 0)

    def test_partial_stale_busy_pre_ready_and_revision_change_guards(self):
        strat = self._create_strategy(symbols=("2330", "2454"), threshold=100)
        state = {"2330": _bars(120), "2454": _bars(80)}
        svc = self._make_svc(state)
        svc.upsert(strat["id"], ScheduleUpsertRequest(enabled=True, schedule_mode="daily", run_time="17:35"))
        svc.run_schedule(strat["id"], force=True, slot_key="init")

        # 1. Scan lock contention -> skipped_busy, baseline preserved.
        with self.lock:
            r_busy = svc.run_schedule(strat["id"], force=True, slot_key="busy")
        self.assertEqual(r_busy["status"], "skipped_busy")
        self.assertEqual(r_busy["schedule"]["baseline_symbols"], ["2330"])

        # 2. Partial scan (timeout exceeded) -> skipped_partial, baseline preserved.
        ticks = iter([0.0, 0.0, 999.0, 999.0])
        svc_timeout = self._make_svc(state, monotonic_clock=lambda: next(ticks, 999.0))
        r_partial = svc_timeout.run_schedule(strat["id"], force=True, slot_key="partial")
        self.assertEqual(r_partial["status"], "skipped_partial")
        self.assertEqual(r_partial["schedule"]["baseline_symbols"], ["2330"])

        # 3. All stale data -> skipped_stale_data, baseline preserved.
        stale_state = {
            "2330": _bars(120, day=datetime(2026, 10, 29)),
            "2454": _bars(120, day=datetime(2026, 10, 29)),
        }
        r_stale = self._make_svc(stale_state).run_schedule(strat["id"], force=True, slot_key="stale")
        self.assertEqual(r_stale["status"], "skipped_stale_data")
        self.assertEqual(r_stale["schedule"]["baseline_symbols"], ["2330"])

        # 4. Pre-17:30 daily post-close window (15:00 Taipei) -> deferred_not_ready, baseline preserved.
        self.now[0] = datetime(2026, 10, 30, 7, 0, tzinfo=timezone.utc).timestamp()  # 15:00 Taipei
        r_defer = svc.run_schedule(strat["id"], force=True, slot_key="pre-ready")
        self.assertEqual(r_defer["status"], "deferred_not_ready")
        self.now[0] = READY_EPOCH

        # 5. Strategy revision update -> rebuilds baseline cleanly (no false notification).
        cfg = dict(strat["configuration"])
        cfg["rule"] = {"field": "price", "operator": ">=", "value": 50}
        self.store.update(
            strat["id"],
            SavedScreenerUpdate.model_validate({
                "name": strat["name"], "description": "rev2", "configuration": cfg, "expected_revision": 1,
            }),
        )
        r_rev = svc.run_schedule(strat["id"], force=True, slot_key="rev2")
        self.assertEqual(r_rev["status"], "baseline_initialized")
        self.assertEqual(r_rev["new_matches"], [])
        self.assertEqual(r_rev["schedule"]["baseline_symbols"], ["2330", "2454"])
        self.assertEqual(len(self.notifs.list()["items"]), 0)

        # 6. Deleting strategy disables schedule safely.
        self.store.delete(strat["id"])
        r_del = svc.run_schedule(strat["id"], force=True, slot_key="deleted")
        self.assertEqual(r_del["status"], "strategy_deleted")
        self.assertFalse(r_del["schedule"]["enabled"])
