"""Date-aware priority handoff and honest per-run counters."""
from datetime import date, datetime
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import json
import os
import threading
import unittest
from unittest.mock import Mock, patch

from app.api.routes import BACKFILL_WORKER_LOCK, run_scheduled_backfill, _run_scheduled_backfill_owned, _run_stale_backfill_unlocked
from app.services.backfill_control import BackfillControl
from app.services.backfill_engine import BackfillRunner
from app.services.backfill_scheduler import DailyBackfillConfig, DailyBackfillScheduler
from app.services.backfill_run_progress import log_counts
from app.services.mysql_instrument_repository import MySQLCandleRepository, MySQLSettings
from test_incremental_backfill import FakeControl, FakeRepository, job, plan, candle


class ScopedRepository(FakeRepository):
    def claim_incremental_job(self, scope, owner):
        for item in self.items:
            if (item["status"] == "pending" and item["market_no"] == scope["market_no"]
                    and item["interval_code"] == scope["interval"]):
                item.update(status="running", owner_token=owner)
                return item


class DailyHandoffTests(unittest.TestCase):
    def setUp(self):
        folder=self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict(os.environ,{"CAPITAL_BACKFILL_CONTROL_DB":str(Path(folder)/"control.sqlite3")}))
        self.control=BackfillControl();self.capital=SimpleNamespace(quote_ready=True)
        self.old=dict(market_no=0,interval="1m",end_date="2026-11-20",planned_on="2026-11-20",job_table="candle_backfill_jobs",run_id=1)
        self.daily=dict(market_no=0,interval="day",end_date="2026-11-23",planned_on="2026-11-23",job_table="candle_backfill_jobs",run_id=2)
        self.control.update(state="running",plans=[self.daily],normal_round_complete=False,pause_requested=False,
            scheduled_daily_priority=dict(id="old",phase="running",settings={"as_of_date":"2026-11-23"},old_plans=[self.old],old_manual_run=False))

    def test_new_day_can_preempt_old_daily_and_restore_both_scopes(self):
        state,created=self.control.request_scheduled_priority({"as_of_date":"2026-11-24"})
        self.assertTrue(created);self.assertTrue(state["pause_requested"])
        token=state["scheduled_daily_priority"]["id"]
        self.assertFalse(self.control.finish_scheduled_priority("old"))
        self.assertTrue(self.control.start_scheduled_priority(token))
        saved=self.control.snapshot();self.assertEqual([p["run_id"] for p in saved["scheduled_daily_priority"]["old_plans"]],[1,2])
        self.assertTrue(self.control.start_scheduled_daily(token,{"run_id":3}))
        self.control.update(plans=[dict(self.daily,run_id=3,end_date="2026-11-24")],state="completed",normal_round_complete=True)
        self.assertTrue(self.control.finish_scheduled_priority(token))
        self.assertEqual([p["run_id"] for p in self.control.snapshot()["plans"]],[3,1,2])
        self.assertTrue(all(p.get("fixed_range") for p in self.control.snapshot()["plans"][1:]))
        self.assertNotIn("old_plans", self.control.snapshot()["scheduled_daily_priority"])

    def test_same_or_older_day_does_not_interrupt_or_create_duplicates(self):
        for day in ("2026-11-23","2026-11-20"):
            saved,created=self.control.request_scheduled_priority({"as_of_date":day})
            self.assertFalse(created);self.assertFalse(saved["pause_requested"])
            self.assertEqual(saved["scheduled_daily_priority"]["id"],"old")

    def test_same_day_callback_does_not_rebuild_when_worker_is_idle(self):
        config=replace(DailyBackfillConfig.from_env(),as_of_date=date(2026,11,23))
        with patch("app.api.routes._run_scheduled_backfill_owned") as start:
            state,_=run_scheduled_backfill(self.capital,config,scheduled_due=True)
        self.assertEqual(state,"queued");start.assert_not_called()

    def test_saved_handoff_survives_reopening_control(self):
        saved,_=self.control.request_scheduled_priority({"as_of_date":"2026-11-24"})
        reopened=BackfillControl()
        self.assertTrue(reopened.start_scheduled_priority(saved["scheduled_daily_priority"]["id"]))
        self.assertEqual([p["run_id"] for p in reopened.snapshot()["scheduled_daily_priority"]["old_plans"]],[1,2])

    def test_user_pause_at_ready_stage_is_not_overridden_by_new_date(self):
        saved,_=self.control.request_scheduled_priority({"as_of_date":"2026-11-24"})
        self.control.start_scheduled_priority(saved["scheduled_daily_priority"]["id"])
        self.control.pause(True)
        _,created=self.control.request_scheduled_priority({"as_of_date":"2026-11-25"})
        self.assertFalse(created)

    def test_newest_waiting_request_wins_and_keeps_flat_backlog(self):
        self.control.request_scheduled_priority({"as_of_date":"2026-11-24"})
        self.control.update(state="paused",pause_kind="manual")  # Old worker reached its safe boundary.
        state,created=self.control.request_scheduled_priority({"as_of_date":"2026-11-25"})
        self.assertTrue(created)
        self.assertTrue(self.control.start_scheduled_priority(state["scheduled_daily_priority"]["id"]))
        task=self.control.snapshot()["scheduled_daily_priority"]
        self.assertEqual(task["settings"]["as_of_date"],"2026-11-25")
        self.assertEqual(len(task["old_plans"]),2)

    def test_database_failure_blocks_switch_and_preserves_backlog(self):
        state,_=self.control.request_scheduled_priority({"as_of_date":"2026-11-24"})
        self.control.update(state="paused",pause_kind="database")
        self.assertFalse(self.control.start_scheduled_priority(state["scheduled_daily_priority"]["id"]))
        saved=self.control.snapshot()
        self.assertEqual(saved["plans"],[self.daily])
        self.assertEqual(saved["scheduled_daily_priority"]["inherited_plans"],[self.old])

    def test_late_old_callback_cannot_start_a_new_run(self):
        self.control.request_scheduled_priority({"as_of_date":"2026-11-24"})
        with patch("app.api.routes.MySQLCandleRepository") as repository:
            result=_run_scheduled_backfill_owned(self.capital,DailyBackfillConfig.from_env(),scheduled_token="old")
        self.assertEqual(result[0],"queued");repository.assert_not_called()

    def test_retry_retains_previous_trade_date_across_midnight(self):
        calls=[]
        def callback(config):
            calls.append(config.as_of_date)
            return ("waiting_worker","busy") if len(calls)==1 else ("queued","accepted")
        scheduler=DailyBackfillScheduler(replace(DailyBackfillConfig.from_env(),enabled=True),callback)
        first=scheduler._timezone.localize(datetime(2026,11,24,23,59,55))
        second=scheduler._timezone.localize(datetime(2026,11,25,0,0,10))
        with patch.object(scheduler,"_select_intervals",return_value=(("day",),"test",{})):
            scheduler._tick(first);scheduler._tick(second)
        self.assertEqual(calls,[date(2026,11,24),date(2026,11,24)])

    def test_committed_window_precedes_switch_when_old_job_is_daily(self):
        day=date(2026,11,23);item=job(interval="day",start=day,end=day)
        repo=FakeRepository([item]);entered=threading.Event();release=threading.Event()
        def fetch(*args,**kwargs):entered.set();release.wait(5);return [candle(day)]
        worker=BackfillRunner(SimpleNamespace(fetch_historical_candles=fetch),repo,self.control)
        worker.memory_check=lambda:False
        def run():
            with BACKFILL_WORKER_LOCK:worker.run([dict(plan(item),run_id=2)])
        thread=threading.Thread(target=run);thread.start()
        try:
            self.assertTrue(entered.wait(5))
            config=replace(DailyBackfillConfig.from_env(),as_of_date=date(2026,11,24))
            with patch("app.api.routes._run_scheduled_backfill_owned") as start:
                state,_=run_scheduled_backfill(self.capital,config,scheduled_due=True)
                self.assertEqual(state,"queued");start.assert_not_called()
                release.set();thread.join(5)
                self.assertFalse(thread.is_alive());self.assertEqual(len(repo.rows),1)
                self.assertEqual(self.control.snapshot()["scheduled_daily_priority"]["phase"],"waiting_stop")
        finally:release.set();thread.join(5)


@patch.object(BackfillRunner,"memory_check",return_value=False)
class DailyCounterTests(unittest.TestCase):
    def test_resumed_mixed_logs_are_written_to_their_own_run_ids(self,_memory):
        scopes=[dict(plan(job()),batch_v2=True,run_id=i,counter_version=2,planned_jobs=4) for i in (10,11)]
        result=dict(processed=99,completed=98,failed=1,insufficient_history=0,deferred=0,
            run_statistics={"10":dict(processed=2,completed=2,failed=0,insufficient_history=0,queued_jobs=4),
                            "11":dict(processed=3,completed=2,failed=1,insufficient_history=0,queued_jobs=4)})
        with patch("app.api.routes.BackfillRunner") as runner, patch("app.api.routes.MySQLCandleRepository") as repository:
            runner.return_value.run.return_value=result
            _run_stale_backfill_unlocked(SimpleNamespace(),scopes,1200)
        calls=repository.return_value.update_daily_backfill_run.call_args_list
        self.assertEqual([c.args[0] for c in calls],[10,11])
        self.assertEqual([c.kwargs["processed_jobs"] for c in calls],[2,3])

    def test_new_run_does_not_inherit_million_old_results(self,_memory):
        day=date(2026,11,20);item=job(interval="day",start=day,end=day)
        control=FakeControl();control.update(processed=1000000,completed=999000,state="running")
        scope=dict(plan(item),run_id=7,counter_version=2,planned_jobs=1)
        repo=FakeRepository([item]);vendor=SimpleNamespace(fetch_historical_candles=Mock(return_value=[candle(day)]))
        result=BackfillRunner(vendor,repo,control).run([scope])
        self.assertEqual(result["processed"],1)
        self.assertEqual(log_counts(result,7),dict(processed_jobs=1,completed_jobs=1,insufficient_jobs=0,failed_jobs=0,queued_jobs=1))

    def test_mixed_restored_runs_keep_separate_results(self,_memory):
        day=date(2026,11,20)
        first=job(interval="day",start=day,end=day);second=job(interval="1m",start=day,end=day,job_id=2)
        scopes=[dict(plan(first),run_id=10,counter_version=2,planned_jobs=1),dict(plan(second),run_id=11,counter_version=2,planned_jobs=1)]
        control=FakeControl();control.update(run_statistics={"10":dict(processed=3,completed=2,failed=1,insufficient_history=0)})
        result=BackfillRunner(SimpleNamespace(fetch_historical_candles=Mock(return_value=[candle(day)])),ScopedRepository([first,second]),control).run(scopes)
        self.assertEqual(log_counts(result,10)["processed_jobs"],4)
        self.assertEqual(log_counts(result,11)["processed_jobs"],1)
        self.assertEqual(log_counts(result,11)["completed_jobs"],1)

    def test_resume_uses_saved_run_counters_even_if_global_count_differs(self,_memory):
        control=FakeControl();control.update(processed=888888,state="paused",run_statistics={"5":dict(processed=6,completed=4,failed=1,insufficient_history=1)})
        scope=dict(plan(job()),run_id=5,counter_version=2,planned_jobs=8)
        result=BackfillRunner(SimpleNamespace(fetch_historical_candles=Mock()),FakeRepository([]),control).run([scope])
        self.assertEqual(result["processed"],6)
        self.assertEqual(log_counts(result,5)["completed_jobs"],4)


class LogCounterMetadataTests(unittest.TestCase):
    def test_old_and_new_logs_use_explicit_counter_scope_without_rewriting_values(self):
        repo=MySQLCandleRepository(MySQLSettings("localhost",3306,"test","test","test"))
        connection=Mock();cursor=connection.cursor.return_value
        cursor.fetchone.return_value={"exists":1}
        cursor.fetchall.return_value=[dict(id=i,processed_jobs=1000000,configuration_json=config)
            for i,config in enumerate(('{}','{"counter_version":2}','invalid',None))]
        with patch.object(repo,"_connector"),patch.object(repo,"_connect_database",return_value=connection):
            rows=repo.list_daily_backfill_runs()
        self.assertEqual([r['counter_scope'] for r in rows],['legacy_cumulative','run_attempts','legacy_cumulative','legacy_cumulative'])
        self.assertTrue(all(r['processed_jobs']==1000000 and 'configuration_json' not in r for r in rows))


if __name__=="__main__":unittest.main()
