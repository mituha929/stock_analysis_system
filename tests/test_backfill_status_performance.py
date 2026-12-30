import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date,datetime
from unittest.mock import Mock,patch

from app.services.backfill_status_cache import BackfillStatusCache
from app.services.incremental_candle_repository import MySQLCandleRepository
from app.services.mysql_instrument_repository import MySQLSettings
from app.services.backfill_control import BackfillControl
from app.api.routes import _resume_saved_backfill


class StatusCacheTests(unittest.TestCase):
    def setUp(self):
        day=patch("app.api.routes.trading_day_status",return_value=(True,"交易日"))
        day.start(); self.addCleanup(day.stop)

    def test_simultaneous_readers_share_one_loader_and_return_copies(self):
        cache=BackfillStatusCache()
        entered=threading.Event(); release=threading.Event()
        calls=[]
        def load():
            calls.append(1); entered.set(); release.wait(2)
            return {"count":7}
        with ThreadPoolExecutor(max_workers=3) as executor:
            futures=[executor.submit(cache.get,"key",load) for _ in range(3)]
            self.assertTrue(entered.wait(1)); release.set()
            values=[future.result(timeout=3)[0] for future in futures]
        self.assertEqual(len(calls),1)
        values[0]["count"]=0
        self.assertEqual(values[1]["count"],7)

    def test_peek_is_nonblocking_bounded_and_reports_errors(self):
        cache=BackfillStatusCache(max_entries=2)
        release=threading.Event()
        loader=Mock(side_effect=lambda: (release.wait(2) and {"value":1}))
        self.assertEqual(cache.peek("key",loader)[:3],(None,0.0,True))
        cache.peek("key",loader)
        release.set(); cache.pending.join()
        self.assertEqual(loader.call_count,1)
        self.assertEqual(cache.peek("key",loader)[0],{"value":1})
        bad=Mock(side_effect=RuntimeError("test database offline"))
        cache.peek("bad",bad); cache.pending.join()
        value,_,loading,error=cache.peek("bad",bad)
        self.assertIsNone(value); self.assertFalse(loading)
        self.assertEqual(error,"test database offline")
        bad.assert_called_once()
        self.assertIsInstance(cache.errors["bad"][1],str)

    def test_completed_entries_do_not_grow_without_bound(self):
        cache=BackfillStatusCache(max_entries=2)
        for index in range(10):
            cache.peek(index,lambda:index); cache.pending.join()
        self.assertEqual(len(cache.entries),2)

    def test_cache_only_peek_never_schedules_cold_or_expired_snapshot(self):
        clock = Mock(return_value=0.0)
        cache = BackfillStatusCache(clock=clock)
        loader = Mock(return_value={"count": 7})
        self.assertEqual(cache.peek("day", force=True), (None, 0.0, False, None))
        self.assertIsNone(cache.worker)

        cache.peek("day", loader)
        cache.pending.join()
        self.assertEqual(cache.peek("day"), ({"count": 7}, 0.0, False, None))
        clock.return_value = 61.0
        for _ in range(8):
            value, age, refreshing, error = cache.peek("day", force=True)
            self.assertEqual((value, age, refreshing, error), ({"count": 7}, 61.0, False, None))
            value["count"] = 0
        loader.assert_called_once()
        self.assertFalse(cache.loading)

    def test_normal_peek_only_recomputes_at_ttl_and_returns_previous_data_during_refresh(self):
        clock = Mock(return_value=0.0)
        cache = BackfillStatusCache(clock=clock)
        loader = Mock(return_value={"count": 1})
        cache.peek("day", loader)
        cache.pending.join()

        clock.return_value = 59.999
        self.assertEqual(cache.peek("day", loader), ({"count": 1}, 59.999, False, None))
        loader.assert_called_once()
        clock.return_value = 60.0
        loader.return_value = {"count": 2}
        self.assertEqual(cache.peek("day", loader), ({"count": 1}, 60.0, True, None))
        cache.pending.join()
        self.assertEqual(cache.peek("day"), ({"count": 2}, 0.0, False, None))
        self.assertEqual(loader.call_count, 2)

    def test_legacy_status_polling_amortizes_loader_work(self):
        clock = Mock(return_value=0.0)
        cache = BackfillStatusCache(clock=clock)
        loader = Mock(return_value=1)
        for timestamp in range(0, 181, 15):
            clock.return_value = float(timestamp)
            cache.peek("day", loader)
            cache.pending.join()
        self.assertEqual(loader.call_count, 4)

    def test_forced_refreshes_share_work_and_have_per_key_cooldown_after_completion(self):
        clock = Mock(return_value=10.0)
        cache = BackfillStatusCache(clock=clock)
        loader = Mock(return_value=1)
        cache.peek("day", loader, force=True)
        cache.pending.join()
        clock.return_value = 14.999
        for _ in range(8):
            self.assertEqual(cache.peek("day", loader, force=True), (1, 4.999, False, None))
        loader.assert_called_once()

        clock.return_value = 15.0
        entered, release = threading.Event(), threading.Event()

        def load_again():
            entered.set()
            self.assertTrue(release.wait(3))
            return 2

        loader.side_effect = load_again
        self.assertEqual(cache.peek("day", loader, force=True), (1, 5.0, True, None))
        try:
            self.assertTrue(entered.wait(2))
            with ThreadPoolExecutor(max_workers=4) as executor:
                calls = [executor.submit(cache.peek, "day", loader, True) for _ in range(12)]
                self.assertTrue(all(result.result(timeout=2) == (1, 5.0, True, None) for result in calls))
            clock.return_value = 25.0
        finally:
            release.set()
            cache.pending.join()
        self.assertEqual(cache.peek("day", loader, force=True), (2, 0.0, False, None))
        self.assertEqual(loader.call_count, 2)

    def test_timeout_keeps_previous_snapshot_and_retries_only_after_backoff_and_request(self):
        clock = Mock(return_value=0.0)
        cache = BackfillStatusCache(clock=clock)
        loader = Mock(side_effect=[1, TimeoutError("test SQL timeout"), 2])
        cache.peek("day", loader)
        cache.pending.join()
        clock.return_value = 60.0
        cache.peek("day", loader)
        cache.pending.join()
        self.assertEqual(cache.peek("day"), (1, 60.0, False, "test SQL timeout"))
        self.assertFalse(cache.loading)
        clock.return_value = 74.999
        self.assertEqual(cache.peek("day", loader, force=True), (1, 74.999, False, "test SQL timeout"))
        clock.return_value = 75.0
        self.assertEqual(cache.peek("day"), (1, 75.0, False, "test SQL timeout"))
        self.assertEqual(loader.call_count, 2)
        self.assertEqual(cache.peek("day", loader), (1, 75.0, True, "test SQL timeout"))
        cache.pending.join()
        self.assertEqual(cache.peek("day"), (2, 0.0, False, None))
        self.assertEqual(loader.call_count, 3)

    def test_distinct_keys_share_one_worker_and_limit_running_plus_queued_keys(self):
        cache = BackfillStatusCache(max_entries=2, clock=lambda: 0.0)
        entered, release = threading.Event(), threading.Event()

        def first_load():
            entered.set()
            self.assertTrue(release.wait(3))
            return {"market": "board"}

        first = Mock(side_effect=first_load)
        second = Mock(return_value={"market": "odd-lot"})
        rejected = Mock(return_value={"market": "third"})
        cache.peek("board", first)
        try:
            self.assertTrue(entered.wait(2))
            self.assertTrue(cache.peek("odd-lot", second)[2])
            self.assertEqual(cache.peek("other", rejected), (None, 0.0, False, None))
            self.assertEqual(cache.pending.qsize(), 1)
            second.assert_not_called()
            rejected.assert_not_called()
        finally:
            release.set()
            cache.pending.join()
        first.assert_called_once()
        second.assert_called_once()
        rejected.assert_not_called()
        self.assertEqual(cache.peek("board")[0], {"market": "board"})
        self.assertEqual(cache.peek("odd-lot")[0], {"market": "odd-lot"})

    def test_blocking_get_cannot_start_parallel_to_dashboard_refresh(self):
        cache = BackfillStatusCache(max_entries=2, clock=lambda: 0.0)
        entered, release = threading.Event(), threading.Event()
        getting, started_get = threading.Event(), threading.Event()

        def first_load():
            entered.set()
            self.assertTrue(release.wait(3))
            return 1

        def blocking_load():
            started_get.set()
            return 2

        def get():
            getting.set()
            return cache.get("week", blocking_load)

        cache.peek("day", first_load)
        with ThreadPoolExecutor(max_workers=1) as executor:
            result = executor.submit(get)
            try:
                self.assertTrue(entered.wait(2))
                self.assertTrue(getting.wait(2))
                self.assertFalse(started_get.wait(0.05))
            finally:
                release.set()
            self.assertEqual(result.result(timeout=2), (2, 0.0, False))
        cache.pending.join()

    def test_actual_dates_use_one_grouped_index_query(self):
        repo=MySQLCandleRepository(MySQLSettings("unused",3306,"test","test","test"))
        connection=Mock(); cursor=connection.cursor.return_value
        cursor.fetchall.side_effect=[[(0,"2330"),(1,"6488")],
            [("2330","day",datetime(2026,10,15)),("6488","day",datetime(2026,10,14)),("9999","day",datetime(2026,1,1))]]
        with patch.object(repo,"_connector"),patch.object(repo,"_connect_database",return_value=connection):
            dates=repo.actual_data_through([0,1],["day"],"candles","instruments")
        self.assertEqual(dates[(0,"day")],date(2026,10,15))
        self.assertEqual(dates[(1,"day")],date(2026,10,14))
        self.assertEqual(cursor.execute.call_count,2)
        self.assertIn("GROUP BY symbol,interval_code",cursor.execute.call_args.args[0])
        self.assertNotIn("SELECT i.market_no,MIN((SELECT",cursor.execute.call_args.args[0])

    def test_background_resume_rebuilds_missing_plan(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as folder,patch.dict("os.environ",{"CAPITAL_BACKFILL_CONTROL_DB":str(Path(folder)/"control.sqlite3")}):
            control=BackfillControl()
            control.request_resume({"markets":[0],"intervals":["day"]},1200)
            plan={"market_no":0,"interval":"day","end_date":date(2026,10,14)}
            with patch("app.api.routes._plan_stale_backfill",return_value=([],[plan],date(2026,10,14),"交易日")) as planner,patch("app.api.routes._run_stale_backfill_unlocked") as worker:
                _resume_saved_backfill(Mock(),[],1200)
            planner.assert_called_once_with([0],["day"],1200,True,
                owns_worker_lock=True,allow_non_trading_day=False)
            worker.assert_called_once()
            self.assertIsNone(control.snapshot()["resume_scope"])

    def test_concurrent_resume_requests_have_one_ticket(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as folder:
            control=BackfillControl(Path(folder)/"control.sqlite3")
            control.snapshot()
            with ThreadPoolExecutor(max_workers=2) as executor:
                results=list(executor.map(lambda _:control.request_resume({"markets":[0],"intervals":["day"]},1200),range(2)))
            self.assertEqual(sum(created for _,created in results),1)
            self.assertEqual(results[0][0]["resume_token"],results[1][0]["resume_token"])

    def test_recovery_keeps_a_resume_request_without_saved_plans(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from types import SimpleNamespace
        from app.services.backfill_control import BackfillRecovery
        with TemporaryDirectory() as folder,patch.dict("os.environ",{"CAPITAL_BACKFILL_CONTROL_DB":str(Path(folder)/"control.sqlite3")}):
            BackfillControl().request_resume({"markets":[0],"intervals":["day"]},1200)
            callback=Mock()
            recovery=BackfillRecovery(SimpleNamespace(quote_ready=True),callback,Mock())
            recovery.stop_event=Mock()
            recovery.stop_event.wait.side_effect=[False,True]
            with patch("app.services.taiwan_trading_calendar.trading_day_status",return_value=(True,"交易日")):
                recovery._run()
            callback.assert_called_once()
            self.assertEqual(callback.call_args.args[1],[])

    def test_background_resume_rechecks_holiday_before_planning(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as folder,patch.dict("os.environ",{"CAPITAL_BACKFILL_CONTROL_DB":str(Path(folder)/"control.sqlite3")}):
            control=BackfillControl()
            control.request_resume({"markets":[0],"intervals":["day"]},1200)
            with patch("app.api.routes.trading_day_status",return_value=(False,"休市日")),patch("app.api.routes._plan_stale_backfill") as planner:
                _resume_saved_backfill(Mock(),[],1200)
            planner.assert_not_called()
            self.assertEqual(control.snapshot()["state"],"waiting_trading_day")
            self.assertIsNotNone(control.snapshot()["resume_scope"])

    def test_planning_database_failure_is_visible_and_keeps_scope(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from app.services.mysql_instrument_repository import MySQLRepositoryError
        with TemporaryDirectory() as folder,patch.dict("os.environ",{"CAPITAL_BACKFILL_CONTROL_DB":str(Path(folder)/"control.sqlite3")}):
            control=BackfillControl()
            control.request_resume({"markets":[0],"intervals":["day"]},1200)
            with patch("app.api.routes.trading_day_status",return_value=(True,"交易日")),patch("app.api.routes._plan_stale_backfill",side_effect=MySQLRepositoryError("test offline")):
                _resume_saved_backfill(Mock(),[],1200)
            state=control.snapshot()
            self.assertEqual(state["state"],"paused")
            self.assertEqual(state["pause_kind"],"database")
            self.assertIn("test offline",state["pause_reason"])
            self.assertIsNotNone(state["resume_scope"])
