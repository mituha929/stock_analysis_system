import json
import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from app.services.backfill_control import BackfillControl
from app.services import backfill_control_storage


class BackfillControlStorageTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.control = BackfillControl(Path(directory) / "control.sqlite3")
        self.legacy = {
            "state": "paused",
            "pause_requested": True,
            "checkpoint": "2026-12-23",
            "plans": [{"end_date": "2026-12-24", "allowed_ids": [11]}],
            "scheduled_daily_priority": {
                "id": "daily", "phase": "running",
                "old_plans": [
                    {"end_date": "2026-12-23", "allowed_ids": [4, 6], "summary": {"fresh_job_ids": [4, 6], "queued_jobs": 2}},
                    {"end_date": "2026-12-22", "allowed_ids": [1], "summary": {"fresh_job_ids": [1, 2]}},
                ],
            },
        }
        with self.control.connection() as connection:
            connection.execute("UPDATE control SET payload=? WHERE id=1", (json.dumps(self.legacy),))

    def test_first_progress_write_migrates_legacy_and_keeps_executable_scope(self):
        self.assertEqual(self.control.snapshot(), self.legacy)
        self.control.update_progress(current_symbol="0050")
        reopened = BackfillControl(self.control.path)
        progress = reopened.progress_snapshot()
        self.assertTrue(progress["pause_requested"])
        self.assertEqual(progress["checkpoint"], "2026-12-23")
        self.assertEqual(progress["current_symbol"], "0050")
        self.assertNotIn("plans", progress)
        self.assertNotIn("old_plans", progress["scheduled_daily_priority"])

        state = reopened.snapshot()
        self.assertEqual(state["plans"], self.legacy["plans"])
        old = state["scheduled_daily_priority"]["old_plans"]
        self.assertEqual(old[0], {"end_date": "2026-12-23", "allowed_ids": [4, 6], "summary": {"queued_jobs": 2}})
        self.assertEqual(old[1], self.legacy["scheduled_daily_priority"]["old_plans"][1])

    def test_progress_updates_do_not_access_plan_table_after_migration(self):
        self.control.update_progress(current_symbol="0050")
        with self.control.connection() as connection:
            seen = []
            connection.set_trace_callback(seen.append)
            connection.execute("BEGIN IMMEDIATE")
            backfill_control_storage.write_progress(connection, {"current_symbol": "2330"})
            connection.commit()
            backfill_control_storage.read_control(connection, include_plans=False)
        self.assertFalse(any("backfill_plan_sets" in sql for sql in seen), seen)
        self.assertEqual(self.control.snapshot()["current_symbol"], "2330")

    def test_migration_rollback_keeps_all_legacy_state(self):
        with patch.object(backfill_control_storage, "_write_payload", side_effect=sqlite3.OperationalError("write failed")):
            with self.assertRaises(sqlite3.OperationalError):
                self.control.update_progress(current_symbol="0050")
        self.assertEqual(BackfillControl(self.control.path).snapshot(), self.legacy)
        with self.control.connection() as connection:
            self.assertIsNone(connection.execute("SELECT name FROM sqlite_master WHERE name='backfill_plan_sets'").fetchone())


if __name__ == "__main__":
    unittest.main()
