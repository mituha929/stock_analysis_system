"""V3.15: Scheduled execution of saved screeners with NEW MATCH notifications.

Design guarantees:
- Persists schedules, baseline matched symbol sets, and run history inside
  V3-owned SQLite (`v3_strategies.sqlite3`), sharing the existing `notifications`
  table for atomic, deduplicated NEW MATCH delivery.
- Compares the FULL untruncated matched symbol set (unaffected by display `limit`
  or ranking order changes).
- First valid run establishes baseline (no spam); strategy revision or comparison
  scope change rebuilds baseline cleanly.
- Partial scans, timeouts, lock contention, DB errors, or all-stale runs preserve
  the previous baseline untouched and record clear reason.
- Single-symbol temporary missing/stale/error data retains previously matched
  symbols in baseline so transient gaps do not trigger false NEW MATCH alerts
  when data returns.
- Uses Asia/Taipei timezone and controllable clock for deterministic testing.
"""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import logging
from pathlib import Path
import re
import sqlite3
import threading
import time
from typing import Literal
from uuid import uuid4

from pydantic import Field, model_validator

from app.rules.schemas import StrictModel
from app.schemas.screener import ScreenerRequest
from app.services.mysql_instrument_repository import MySQLRepositoryError
from app.services.notification_service import initialize_notifications
from app.services.screener_quality import ScreenerQuality, TAIPEI
from app.services.screener_service import screen
from app.services.taiwan_trading_calendar import latest_trading_day_on_or_before

logger = logging.getLogger(__name__)
_TEMP_UNAVAILABLE_STATUSES = frozenset({
    "missing_data",
    "stale_data",
    "unverified_period",
    "insufficient_data",
    "analysis_error",
})


class ScheduleUpsertRequest(StrictModel):
    enabled: bool = Field(default=True, strict=True)
    schedule_mode: Literal["daily", "interval"] = "daily"
    run_time: str = Field(default="17:35", pattern=r"^([01]\d|2[0-3]):([0-5]\d)$")
    interval_minutes: int = Field(default=15, ge=5, le=1440, strict=True)
    require_fresh_day: bool = Field(default=True, strict=True)

    @model_validator(mode="after")
    def clean(self):
        self.run_time = self.run_time.strip()
        return self


class ScheduleEnabledRequest(StrictModel):
    enabled: bool = Field(strict=True)


def _taipei_now(clock) -> datetime:
    return datetime.fromtimestamp(clock(), timezone.utc).astimezone(TAIPEI)


def compute_next_run(schedule_mode: str, run_time: str, interval_minutes: int, now_taipei: datetime) -> datetime:
    if schedule_mode == "interval":
        return now_taipei + timedelta(minutes=interval_minutes)
    hh, mm = (int(part) for part in run_time.split(":"))
    candidate = now_taipei.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if candidate <= now_taipei:
        candidate = candidate + timedelta(days=1)
    # Advance to next Taiwan trading day (bounded loop).
    for _ in range(15):
        if latest_trading_day_on_or_before(candidate.date()) == candidate.date():
            return candidate
        candidate = candidate + timedelta(days=1)
    return candidate


def _baseline_signature(strategy: dict, schedule: dict) -> str:
    cfg = strategy["configuration"]
    universe_key = json.dumps(cfg.get("universe"), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return f"{strategy['id']}:rev{strategy['revision']}:{cfg.get('history_interval')}:{cfg.get('candle_table')}:{int(bool(schedule['require_fresh_day']))}:{universe_key}"


def _slot_key_for(schedule: dict, now_taipei: datetime, explicit_slot: str | None = None) -> str:
    if explicit_slot:
        return explicit_slot
    if schedule["schedule_mode"] == "daily":
        return f"daily:{now_taipei.date().isoformat()}:{schedule['run_time']}"
    bucket = int(now_taipei.timestamp() // (schedule["interval_minutes"] * 60))
    return f"interval:{schedule['interval_minutes']}m:{bucket}"


class ScheduledScreenerService:
    def __init__(
        self,
        db_path,
        strategy_store,
        *,
        scan_lock,
        repository_factory,
        watchlist_reader=None,
        clock=time.time,
        monotonic_clock=time.monotonic,
    ):
        self.path = str(db_path)
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self.strategy_store = strategy_store
        self.scan_lock = scan_lock
        self.repository_factory = repository_factory
        self.watchlist_reader = watchlist_reader
        self.clock = clock
        self.monotonic_clock = monotonic_clock
        self.stop_event = threading.Event()
        self.thread = None
        self._init_tables()

    def _connect(self):
        return sqlite3.connect(self.path, timeout=10)

    def _init_tables(self):
        with closing(self._connect()) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS alerts (id TEXT PRIMARY KEY, version INTEGER NOT NULL, data TEXT NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS alert_events (sequence INTEGER PRIMARY KEY AUTOINCREMENT, alert_id TEXT NOT NULL, data TEXT NOT NULL)""")
            initialize_notifications(db)
            db.execute("""CREATE TABLE IF NOT EXISTS screener_schedules (
                id TEXT PRIMARY KEY,
                strategy_id TEXT UNIQUE NOT NULL,
                enabled INTEGER NOT NULL,
                schedule_mode TEXT NOT NULL,
                run_time TEXT NOT NULL,
                interval_minutes INTEGER NOT NULL,
                require_fresh_day INTEGER NOT NULL,
                baseline_key TEXT,
                baseline_symbols_json TEXT,
                last_run_at TEXT,
                last_status TEXT,
                last_error TEXT,
                last_data_date TEXT,
                last_matched_count INTEGER,
                last_new_matches_json TEXT,
                next_run_at TEXT,
                last_slot_key TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS screener_schedule_runs (
                sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT UNIQUE NOT NULL,
                schedule_id TEXT NOT NULL,
                strategy_id TEXT NOT NULL,
                strategy_revision INTEGER,
                slot_key TEXT NOT NULL,
                status TEXT NOT NULL,
                is_baseline INTEGER NOT NULL,
                matched_count INTEGER,
                new_match_count INTEGER NOT NULL,
                new_matches_json TEXT NOT NULL,
                data_date TEXT,
                error TEXT,
                started_at TEXT NOT NULL,
                finished_at TEXT NOT NULL
            )""")
            db.execute("CREATE INDEX IF NOT EXISTS idx_sched_runs_strategy ON screener_schedule_runs(strategy_id, sequence)")

    @staticmethod
    def _decode(row) -> dict:
        if row is None:
            raise KeyError("schedule")
        return {
            "id": row[0],
            "strategy_id": row[1],
            "enabled": bool(row[2]),
            "schedule_mode": row[3],
            "run_time": row[4],
            "interval_minutes": row[5],
            "require_fresh_day": bool(row[6]),
            "baseline_key": row[7],
            "baseline_symbols": json.loads(row[8]) if row[8] is not None else None,
            "last_run_at": row[9],
            "last_status": row[10],
            "last_error": row[11],
            "last_data_date": row[12],
            "last_matched_count": row[13],
            "last_new_matches": json.loads(row[14]) if row[14] is not None else [],
            "next_run_at": row[15],
            "last_slot_key": row[16],
            "created_at": row[17],
            "updated_at": row[18],
        }

    def list(self) -> list[dict]:
        with closing(self._connect()) as db:
            rows = db.execute("SELECT * FROM screener_schedules ORDER BY created_at DESC, id").fetchall()
        return [self._decode(r) for r in rows]

    def get_by_strategy(self, strategy_id: str) -> dict:
        with closing(self._connect()) as db:
            return self._decode(
                db.execute("SELECT * FROM screener_schedules WHERE strategy_id=?", (strategy_id,)).fetchone()
            )

    def upsert(self, strategy_id: str, payload: ScheduleUpsertRequest) -> dict:
        # Ensure strategy exists before creating schedule.
        self.strategy_store.get(strategy_id)
        now_tp = _taipei_now(self.clock)
        now_iso = now_tp.isoformat()
        next_iso = compute_next_run(payload.schedule_mode, payload.run_time, payload.interval_minutes, now_tp).isoformat() if payload.enabled else None
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT * FROM screener_schedules WHERE strategy_id=?", (strategy_id,)).fetchone()
            if existing is None:
                sched_id = str(uuid4())
                db.execute(
                    """INSERT INTO screener_schedules VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        sched_id, strategy_id, int(payload.enabled), payload.schedule_mode, payload.run_time,
                        payload.interval_minutes, int(payload.require_fresh_day),
                        None, None, None, "idle", None, None, None, "[]", next_iso, None, now_iso, now_iso,
                    ),
                )
            else:
                prev = self._decode(existing)
                scope_changed = prev["require_fresh_day"] != payload.require_fresh_day
                baseline_key = None if scope_changed else prev["baseline_key"]
                baseline_json = None if scope_changed else existing[8]
                db.execute(
                    """UPDATE screener_schedules
                       SET enabled=?, schedule_mode=?, run_time=?, interval_minutes=?, require_fresh_day=?,
                           baseline_key=?, baseline_symbols_json=?, next_run_at=?, updated_at=?
                       WHERE strategy_id=?""",
                    (
                        int(payload.enabled), payload.schedule_mode, payload.run_time, payload.interval_minutes,
                        int(payload.require_fresh_day), baseline_key, baseline_json, next_iso, now_iso, strategy_id,
                    ),
                )
            row = db.execute("SELECT * FROM screener_schedules WHERE strategy_id=?", (strategy_id,)).fetchone()
        return self._decode(row)

    def set_enabled(self, strategy_id: str, enabled: bool) -> dict:
        now_tp = _taipei_now(self.clock)
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM screener_schedules WHERE strategy_id=?", (strategy_id,)).fetchone()
            if row is None:
                raise KeyError(strategy_id)
            sched = self._decode(row)
            next_iso = compute_next_run(sched["schedule_mode"], sched["run_time"], sched["interval_minutes"], now_tp).isoformat() if enabled else None
            db.execute(
                "UPDATE screener_schedules SET enabled=?, next_run_at=?, updated_at=? WHERE strategy_id=?",
                (int(enabled), next_iso, now_tp.isoformat(), strategy_id),
            )
            updated = db.execute("SELECT * FROM screener_schedules WHERE strategy_id=?", (strategy_id,)).fetchone()
        return self._decode(updated)

    def delete(self, strategy_id: str) -> None:
        with closing(self._connect()) as db, db:
            if not db.execute("DELETE FROM screener_schedules WHERE strategy_id=?", (strategy_id,)).rowcount:
                raise KeyError(strategy_id)

    def runs(self, strategy_id: str, limit: int = 20) -> list[dict]:
        with closing(self._connect()) as db:
            rows = db.execute(
                """SELECT run_id, schedule_id, strategy_id, strategy_revision, slot_key, status,
                          is_baseline, matched_count, new_match_count, new_matches_json, data_date,
                          error, started_at, finished_at
                   FROM screener_schedule_runs WHERE strategy_id=? ORDER BY sequence DESC LIMIT ?""",
                (strategy_id, max(1, min(100, int(limit)))),
            ).fetchall()
        return [
            {
                "run_id": r[0], "schedule_id": r[1], "strategy_id": r[2], "strategy_revision": r[3],
                "slot_key": r[4], "status": r[5], "is_baseline": bool(r[6]), "matched_count": r[7],
                "new_match_count": r[8], "new_matches": json.loads(r[9]), "data_date": r[10],
                "error": r[11], "started_at": r[12], "finished_at": r[13],
            }
            for r in rows
        ]

    def run_schedule(self, strategy_id: str, *, force: bool = False, slot_key: str | None = None) -> dict:
        sched = self.get_by_strategy(strategy_id)
        now_tp = _taipei_now(self.clock)
        started_iso = now_tp.isoformat()
        resolved_slot = _slot_key_for(sched, now_tp, slot_key)

        if not force and not sched["enabled"]:
            return {"status": "disabled", "new_matches": [], "schedule": sched}
        if not force and sched["last_slot_key"] == resolved_slot and sched["last_status"] in ("ok", "baseline_initialized"):
            return {"status": "already_ran_slot", "new_matches": [], "schedule": sched}

        # Verify strategy still exists.
        try:
            strategy = self.strategy_store.get(strategy_id)
        except KeyError:
            return self._record_non_comparable(
                sched, None, resolved_slot, "strategy_deleted",
                "對應的已儲存策略已遭刪除，已自動停用此排程。", started_iso, disable=True,
            )

        config = ScreenerRequest.model_validate(strategy["configuration"])
        quality_policy = None
        if config.history_interval in {"day", "week", "month"} and sched["require_fresh_day"]:
            quality_policy = ScreenerQuality(config.history_interval, now=now_tp)
            if quality_policy.before_ready_window:
                return self._record_non_comparable(
                    sched, strategy["revision"], resolved_slot, "deferred_not_ready",
                    f"今日日 K 尚未到就緒時間（{quality_policy.ready_time_label}），保留原基準待就緒後再比較。",
                    started_iso,
                )

        if not self.scan_lock.acquire(blocking=False):
            return self._record_non_comparable(
                sched, strategy["revision"], resolved_slot, "skipped_busy",
                "目前已有其他選股工作執行中，保留原基準並等待下一輪。", started_iso,
            )
        try:
            watchlist = None
            if config.universe.kind == "watchlist":
                if self.watchlist_reader is None:
                    return self._record_non_comparable(
                        sched, strategy["revision"], resolved_slot, "error",
                        "無法讀取自選股清單，保留原基準。", started_iso,
                    )
                watchlist = self.watchlist_reader()
            with self.repository_factory() as repo:
                result = screen(
                    config, repo, watchlist, clock=self.monotonic_clock,
                    quality_policy=quality_policy, include_all_matched_symbols=True,
                )
        except (MySQLRepositoryError, Exception) as exc:
            return self._record_non_comparable(
                sched, strategy["revision"], resolved_slot, "error",
                f"排程掃描失敗（保留原基準）：{exc}", started_iso,
            )
        finally:
            self.scan_lock.release()

        # Guard: partial scan / timeout is NOT comparable -> preserve previous baseline!
        if not result.get("complete"):
            return self._record_non_comparable(
                sched, strategy["revision"], resolved_slot, "skipped_partial",
                "掃描達到時間預算僅部分完成，結果無法與上次基準可靠比較，保留原基準。", started_iso,
            )

        # Guard: if universe was non-empty and EVERY processed stock was stale/unverified/missing, data is not ready!
        processed = result.get("processed_count", 0)
        excl = result.get("excluded_counts", {})
        stale_or_unverified = excl.get("stale_data", 0) + excl.get("unverified_period", 0)
        if processed > 0 and stale_or_unverified == processed:
            return self._record_non_comparable(
                sched, strategy["revision"], resolved_slot, "skipped_stale_data",
                "本次掃描範圍全數為過期或未確認完整資料，保留原基準且不發通知。", started_iso,
            )

        all_items = result.get("all_matched_items") or []
        by_symbol = {item["symbol"]: item for item in all_items}
        current_matched = set(by_symbol.keys())
        temp_unavailable = {
            item["symbol"] for item in result.get("excluded", [])
            if item.get("status") in _TEMP_UNAVAILABLE_STATUSES
        }

        data_date = None
        if quality_policy is not None:
            data_date = quality_policy.end.isoformat()
        elif all_items:
            latest_ts = max((item["latest_candle_at"] for item in all_items if item.get("latest_candle_at")), default=None)
            if latest_ts is not None:
                data_date = latest_ts.date().isoformat() if hasattr(latest_ts, "date") else str(latest_ts)[:10]

        sig = _baseline_signature(strategy, sched)
        finished_tp = _taipei_now(self.clock)
        finished_iso = finished_tp.isoformat()
        next_iso = compute_next_run(sched["schedule_mode"], sched["run_time"], sched["interval_minutes"], finished_tp).isoformat() if sched["enabled"] else None

        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            fresh_row = db.execute("SELECT * FROM screener_schedules WHERE strategy_id=?", (strategy_id,)).fetchone()
            if fresh_row is None:
                raise KeyError(strategy_id)
            fresh = self._decode(fresh_row)
            need_baseline = fresh["baseline_symbols"] is None or fresh["baseline_key"] != sig

            if need_baseline:
                new_matches = []
                next_baseline = sorted(current_matched)
                status = "baseline_initialized"
                is_baseline = True
            else:
                prev_baseline = set(fresh["baseline_symbols"])
                new_matches = sorted(current_matched - prev_baseline)
                # Keep previously matched symbols that are temporarily missing/stale data
                # so transient gaps never trigger a false NEW MATCH when data recovers.
                next_baseline = sorted(current_matched | (prev_baseline & temp_unavailable))
                status = "ok"
                is_baseline = False

            run_id = str(uuid4())
            now_epoch = self.clock()
            for sym in new_matches:
                info = by_symbol[sym]
                event_id = f"sched:{fresh['id']}:rev{strategy['revision']}:{resolved_slot}:{sym}"
                reasons = info.get("reasons") or []
                sym_name = info.get("name") or ""
                title = f"策略新符合 · {strategy['name']} · {sym}" + (f" {sym_name}" if sym_name else "")
                msg_parts = []
                if data_date:
                    msg_parts.append(f"資料日期 {data_date}")
                if reasons:
                    msg_parts.append("；".join(reasons[:4]))
                payload = {
                    "id": str(uuid4()),
                    "event_id": event_id,
                    "alert_id": None,
                    "schedule_id": fresh["id"],
                    "strategy_id": strategy_id,
                    "strategy_name": strategy["name"],
                    "strategy_revision": strategy["revision"],
                    "symbol": sym,
                    "title": title,
                    "message": "｜".join(msg_parts) or "策略排程掃描偵測到新符合股票。",
                    "created_at": finished_iso,
                    "data_date": data_date,
                    "kind": "scheduled_screener",
                    "result": {
                        "matched": True,
                        "reasons": reasons,
                        "data_date": data_date,
                        "strategy_id": strategy_id,
                        "strategy_revision": strategy["revision"],
                        "schedule_id": fresh["id"],
                    },
                }
                db.execute(
                    "INSERT OR IGNORE INTO notifications(id,event_id,payload,created_epoch,desktop_status) VALUES (?,?,?,?, 'pending')",
                    (payload["id"], event_id, json.dumps(payload, ensure_ascii=False), now_epoch),
                )

            db.execute(
                """UPDATE screener_schedules
                   SET baseline_key=?, baseline_symbols_json=?, last_run_at=?, last_status=?, last_error=NULL,
                       last_data_date=?, last_matched_count=?, last_new_matches_json=?, next_run_at=?,
                       last_slot_key=?, updated_at=?
                   WHERE strategy_id=?""",
                (
                    sig, json.dumps(next_baseline, ensure_ascii=False), finished_iso, status, data_date,
                    len(current_matched), json.dumps(new_matches, ensure_ascii=False), next_iso,
                    resolved_slot, finished_iso, strategy_id,
                ),
            )
            db.execute(
                """INSERT INTO screener_schedule_runs
                   (run_id, schedule_id, strategy_id, strategy_revision, slot_key, status, is_baseline,
                    matched_count, new_match_count, new_matches_json, data_date, error, started_at, finished_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    run_id, fresh["id"], strategy_id, strategy["revision"], resolved_slot, status,
                    int(is_baseline), len(current_matched), len(new_matches),
                    json.dumps(new_matches, ensure_ascii=False), data_date, None, started_iso, finished_iso,
                ),
            )
            updated = self._decode(
                db.execute("SELECT * FROM screener_schedules WHERE strategy_id=?", (strategy_id,)).fetchone()
            )
        return {
            "run_id": run_id,
            "status": status,
            "is_baseline": is_baseline,
            "matched_count": len(current_matched),
            "new_matches": new_matches,
            "data_date": data_date,
            "schedule": updated,
        }

    def _record_non_comparable(self, sched, strategy_revision, slot_key, status, error, started_iso, *, disable=False):
        finished_tp = _taipei_now(self.clock)
        finished_iso = finished_tp.isoformat()
        next_iso = (
            None if (disable or not sched["enabled"])
            else compute_next_run(sched["schedule_mode"], sched["run_time"], sched["interval_minutes"], finished_tp).isoformat()
        )
        run_id = str(uuid4())
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                """UPDATE screener_schedules
                   SET enabled=?, last_run_at=?, last_status=?, last_error=?, next_run_at=?, updated_at=?
                   WHERE strategy_id=?""",
                (0 if disable else int(sched["enabled"]), finished_iso, status, error, next_iso, finished_iso, sched["strategy_id"]),
            )
            db.execute(
                """INSERT INTO screener_schedule_runs
                   (run_id, schedule_id, strategy_id, strategy_revision, slot_key, status, is_baseline,
                    matched_count, new_match_count, new_matches_json, data_date, error, started_at, finished_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    run_id, sched["id"], sched["strategy_id"], strategy_revision, slot_key, status,
                    0, None, 0, "[]", None, error, started_iso, finished_iso,
                ),
            )
            updated = self._decode(
                db.execute("SELECT * FROM screener_schedules WHERE strategy_id=?", (sched["strategy_id"],)).fetchone()
            )
        return {"run_id": run_id, "status": status, "is_baseline": False, "new_matches": [], "error": error, "schedule": updated}

    def run_due(self) -> list[dict]:
        now_tp = _taipei_now(self.clock)
        results = []
        for sched in self.list():
            if self.stop_event.is_set():
                break
            if not sched["enabled"] or not sched["next_run_at"]:
                continue
            try:
                due_at = datetime.fromisoformat(sched["next_run_at"])
            except ValueError:
                continue
            if due_at <= now_tp:
                try:
                    results.append(self.run_schedule(sched["strategy_id"]))
                except Exception:
                    logger.exception("Scheduled screener failed: %s", sched["strategy_id"])
        return results

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.stop_event.clear()

        def work():
            while not self.stop_event.is_set():
                try:
                    self.run_due()
                except Exception:
                    logger.exception("Scheduled screener loop failed")
                self.stop_event.wait(15)

        self.thread = threading.Thread(target=work, name="scheduled-screener", daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join()
