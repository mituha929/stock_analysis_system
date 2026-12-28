"""Bounded, resumable industry statements and TPEx financing-amount backfill.

Use --run for an isolated SQLite replay first. Production requires --apply-mysql
and the exact database name. Raw responses and every batch result are retained.
"""
import argparse
from collections import Counter
from contextlib import closing
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path
import sqlite3

from scripts.collect_market_history import DEFAULT_OUTPUT, PROJECT, TAIPEI, Reader, chip_jobs, financial_jobs, quarter_periods, save_json
from scripts.import_market_data import connect_mysql
from scripts.market_data_calendar import official_calendar
from scripts.market_data_financial import INDUSTRIES
from scripts.market_data_store import MarketDataStore, sqlite_schema
from scripts.market_data_workflow import WORKFLOW_DDL, run_jobs, source_id, trading_days, workflow_lock
from scripts.run_market_data import read_json


class SupplementReader:
    def __init__(self, cache):
        self.current = Reader(cache, interval=1, retry_transient_errors=True)
        self.history = Reader(DEFAULT_OUTPUT, offline=True)
        self.folder = cache

    def read(self, job):
        # Archived older statements already contain every industry's table.
        if job.dataset in {"income", "balance"}:
            source, raw = self.history.read(job)
            if source.get("http_status") == 200 and job.period != self.latest_quarter:
                # verify_report records a path under reader.folder; retain the
                # actual historical bytes there, with their original observation.
                name = source["cache_key"]
                (self.folder / "raw" / f"{name}.bin").write_bytes(raw)
                save_json(self.folder / "raw" / f"{name}.json", source)
                return source, raw
        return self.current.read(job)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kind", choices=("financial", "margin-amount"))
    parser.add_argument("--start", required=True)
    parser.add_argument("--end", required=True)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--run", action="store_true")
    parser.add_argument("--apply-mysql", action="store_true")
    parser.add_argument("--confirm-database")
    args = parser.parse_args()
    if args.apply_mysql and (not args.run or args.confirm_database != "capital_stock_analysis"):
        parser.error("production requires --run --confirm-database capital_stock_analysis")
    if args.kind == "financial":
        end_year, end_quarter = map(int, args.end.split("-Q"))
        periods = [p for p in quarter_periods(args.end) if args.start <= p <= args.end]
        if not periods or periods[0] != args.start or not 1 <= end_quarter <= 4:
            parser.error("financial bounds must be at most 20 quarters in YYYY-QN format")
        quarter_end_month = end_quarter * 3
        if date(end_year, quarter_end_month, 1) >= datetime.now(TAIPEI).date().replace(day=1):
            parser.error("financial end quarter must have ended")
        jobs = [replace(base, segment=schema) for period in periods for base in financial_jobs(period)
                for schema in INDUSTRIES[base.market] if schema != "ci"]
    else:
        first, last = date.fromisoformat(args.start), date.fromisoformat(args.end)
        if not 0 <= (last - first).days <= 93 or last > datetime.now(TAIPEI).date():
            parser.error("daily bounds must be ordered, at most 93 days, and not in the future")
        calendar = read_json(PROJECT / "data/stock_market_holidays.json")
        calendar = official_calendar(datetime.now(TAIPEI).date(), calendar, refresh=False)
        days, cursor = [], last
        while cursor >= first:
            day = trading_days(calendar, cursor, 1)[0]
            if day < args.start:
                break
            days.append(day)
            cursor = date.fromisoformat(day) - timedelta(days=1)
        jobs = [next(job for job in chip_jobs(day, include_board=True) if job.segment == "amount")
                for day in sorted(days)]
    if not args.run:
        print({"planned": len(jobs), "first": jobs[0].key, "last": jobs[-1].key})
        return 0
    args.cache.mkdir(parents=True, exist_ok=True)
    reader = SupplementReader(args.cache)
    reader.latest_quarter = args.end if args.kind == "financial" else None
    target = args.confirm_database if args.apply_mysql else args.cache / "supplements.sqlite3"
    connection = connect_mysql(target) if args.apply_mysql else sqlite3.connect(target)
    totals, failures = Counter(), []
    with closing(connection):
        if not args.apply_mysql:
            connection.executescript(sqlite_schema() + sqlite_schema(WORKFLOW_DDL))
        store = MarketDataStore(connection, mysql=args.apply_mysql)
        with workflow_lock(store, target):
            for offset in range(0, len(jobs), 50):
                batch = jobs[offset:offset + 50]
                result = run_jobs(store, reader, batch, live=True, accept_partial=True,
                                  approved={source_id(job) for job in batch} | {"margin_market:TPEx:"})
                save_json(args.cache / f"{result['run_id']}.json", result)
                for item in result["results"]:
                    totals[item["status"]] += 1
                    if item["status"] not in {"promoted", "unchanged", "archived"}:
                        failures.append(item)
                print({"processed": offset + len(result["results"]), "planned": len(jobs),
                       "status": dict(totals)}, flush=True)
                if any(item["status"] == "database_error" or "checkpoint_error" in item for item in result["results"]):
                    break
    summary = {"database": args.confirm_database if args.apply_mysql else str(target), "kind": args.kind,
               "start": args.start, "end": args.end, "planned": len(jobs), "status": dict(totals),
               "failures": failures}
    save_json(args.cache / f"{args.kind}_{'mysql' if args.apply_mysql else 'sqlite'}_summary.json", summary)
    print(summary, flush=True)
    return 2 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
