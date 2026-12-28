"""Cross-day resume must not reopen completed work or enlarge saved ranges."""
from datetime import date, timedelta
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from app.services.backfill_engine import BackfillRunner
from app.services.trading_suspensions import SuspensionCalendar
from test_incremental_backfill import FakeControl, plan
from test_batch_candle_planning import BatchFake, batch_job
from test_daily_refresh import RefreshFake, rows

END = date(2026, 11, 20)


class BackfillCrossDayResumeTests(unittest.TestCase):
    def runner(self, repository=None, fetch=None):
        runner = BackfillRunner(SimpleNamespace(fetch_historical_candles=fetch or Mock()),
                                repository or BatchFake([]), FakeControl())
        runner.suspensions = SuspensionCalendar()
        runner.suspension_day = date.today()
        return runner

    def scope(self, interval="day", **changes):
        item = batch_job(interval=interval, end=END)
        return dict(plan(item), batch_v2=True, instrument_table="instruments", target_bars=1200,
                    planned_on="2026-11-20", planner_version=3, **changes)

    def test_saved_all_markets_and_periods_never_replan_after_midnight(self):
        for market in (0, 1, 4, 5, 6):
            for interval in ("day", "1m", "5m", "15m", "60m", "week", "month"):
                with self.subTest(market=market, interval=interval):
                    runner = self.runner()
                    scope = self.scope(interval, force=True, force_completed_refresh=True, fresh_daily=True,
                                       allowed_ids=[7, 8], refresh_bars=10)
                    scope["market_no"] = market
                    if interval in {"week", "month"}:
                        scope.update(aggregate_from_day=True, planner_version=4)
                    runner.plans = [scope]
                    with patch("app.services.backfill_engine.completed_end", side_effect=AssertionError("range changed")), \
                         patch("app.services.backfill_engine.daily_aggregate_end", side_effect=AssertionError("range changed")):
                        runner.prepare_group(scope)
                    self.assertEqual(runner.repository.planned, [])
                    self.assertEqual(scope["end_date"], END)
                    self.assertEqual(scope["planned_on"], "2026-11-20")
                    self.assertEqual(scope["allowed_ids"], [7, 8])
                    self.assertFalse(scope["force"])
                    self.assertNotIn("force_completed_refresh", scope)
                    self.assertNotIn("fresh_daily", scope)

    def test_first_unplanned_group_keeps_saved_end_and_consumes_force_once(self):
        runner = self.runner()
        scope = self.scope(force=True, force_completed_refresh=True, fresh_daily=True)
        scope.update(planned_on=None, planner_version=None)
        runner.plans = [scope]
        real = runner.repository.plan_batch
        runner.repository.plan_batch = Mock(side_effect=real)
        with patch("app.services.backfill_engine.completed_end", side_effect=AssertionError("must keep end")):
            runner.prepare_group(scope)
            runner.prepare_group(scope)
        runner.repository.plan_batch.assert_called_once()
        call = runner.repository.plan_batch.call_args
        self.assertEqual(call.args[2], END)
        self.assertTrue(call.kwargs["force"])
        self.assertTrue(call.kwargs["force_completed_refresh"])
        self.assertTrue(call.kwargs["fresh_daily"])
        self.assertFalse(scope["force"])
        self.assertNotIn("force_completed_refresh", scope)

    def test_new_daily_plan_can_explicitly_refresh_a_newer_end(self):
        runner = self.runner()
        newer = END + timedelta(days=3)
        scope = self.scope(force_completed_refresh=True)
        scope.update(planned_on=None, end_date=newer)
        runner.plans = [scope]
        real = runner.repository.plan_batch
        runner.repository.plan_batch = Mock(side_effect=real)
        runner.prepare_group(scope)
        self.assertEqual(runner.repository.plan_batch.call_args.args[2], newer)
        self.assertTrue(runner.repository.plan_batch.call_args.kwargs["force_completed_refresh"])

    def test_legacy_planner_upgrade_does_not_reapply_old_force_flags(self):
        runner = self.runner()
        scope = self.scope(force=True, force_completed_refresh=True, fresh_daily=True)
        scope["planner_version"] = 2
        runner.plans = [scope]
        real = runner.repository.plan_batch
        runner.repository.plan_batch = Mock(side_effect=real)
        runner.prepare_group(scope)
        kwargs = runner.repository.plan_batch.call_args.kwargs
        self.assertFalse(kwargs["force"])
        self.assertNotIn("force_completed_refresh", kwargs)
        self.assertNotIn("fresh_daily", kwargs)
        self.assertEqual(scope["end_date"], END)

    def test_missing_end_legacy_plan_resolves_completed_end_once(self):
        runner = self.runner()
        scope = self.scope()
        scope.update(planned_on=None, end_date=None)
        runner.plans = [scope]
        with patch("app.services.backfill_engine.completed_end", return_value=END) as resolve:
            runner.prepare_group(scope)
            runner.prepare_group(scope)
        resolve.assert_called_once()
        self.assertEqual(scope["end_date"], END)

    @patch.object(BackfillRunner, "memory_check", return_value=False)
    def test_partial_work_resumes_cursor_without_fetching_completed_stock(self, _memory):
        done = batch_job("2330", end=END, status="completed", mode="refresh", received_count=100, target_bars=100)
        pending = batch_job("2317", interval="1m", end=END, mode="refresh", received_count=20,
                            target_bars=100, next_date=END-timedelta(days=1), history_floor=END-timedelta(days=30))
        pending["id"] = 2
        repo = RefreshFake([done, pending])
        fetch = Mock(return_value=rows(END-timedelta(days=1), 80))
        runner = self.runner(repo, fetch)
        scopes = [self.scope(refresh_bars=100, force_completed_refresh=True),
                  self.scope("1m", refresh_bars=100, force_completed_refresh=True)]
        scopes[1]["job_table"] = pending["job_table"]
        result = runner.run(scopes)
        self.assertEqual(repo.planned, [])
        fetch.assert_called_once()
        self.assertEqual(fetch.call_args.args[0], "2317")
        self.assertEqual(fetch.call_args.args[3], END-timedelta(days=1))
        self.assertEqual(pending["received_count"], 100)
        self.assertEqual(done["status"], "completed")
        self.assertEqual(result["completed"], 1)

    @patch.object(BackfillRunner, "memory_check", return_value=False)
    def test_config_changes_do_not_invalidate_prepared_goal_on_resume(self, _memory):
        runner = self.runner()
        scope = self.scope("week", target_source="config")
        scope["target_bars"] = 560
        with patch.dict("os.environ", {"CAPITAL_DAILY_BACKFILL_TARGETS": "week:600"}):
            runner.run([scope])
        self.assertEqual(scope["target_bars"], 560)
        self.assertEqual(scope["planned_on"], "2026-11-20")
        self.assertEqual(runner.repository.planned, [])


if __name__ == "__main__":
    unittest.main()
