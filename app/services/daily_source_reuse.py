"""Committed evidence for reusing daily candles within one backfill run."""

from datetime import datetime, time, timedelta
from decimal import Decimal

from app.schemas.models import Candle
from app.services.candle_validation import CandleDataError
from app.services.daily_candle_aggregation import TAIPEI, normalized_daily
from app.services.taiwan_trading_calendar import trading_day_status


def missing_trading_ranges(first, last, covered):
    """Coalesce missing sessions across holidays, but never across a covered session."""
    start = end = None
    for offset in range((last - first).days + 1):
        day = first + timedelta(days=offset)
        if not trading_day_status(day)[0]:
            continue
        if day not in covered:
            start = start or day
            end = day
        elif start is not None:
            yield start, end
            start = end = None
    if start is not None:
        yield start, end


def _reusable_dates(candles):
    if not candles:
        return []
    dates = [bar.timestamp.date() for bar in candles]
    try:
        rows = normalized_daily(candles, min(dates), max(dates))
    except (ValueError, CandleDataError):
        # A daily job may store a row that fails the stricter aggregate policy.
        # Leave this response unconfirmed so aggregate processing fetches it again.
        return []
    return [bar.timestamp.date() for bar in rows
            if all(Decimal(str(price)).normalize().as_tuple().exponent >= -6
                   for price in (bar.open, bar.high, bar.low, bar.close))]


class DailySourceReuse:
    def ensure_daily_source_reuse(self):
        with self.transaction() as cursor:
            cursor.execute("""CREATE TABLE IF NOT EXISTS candle_daily_source_reuse (
                candle_table VARCHAR(64) NOT NULL, market_no SMALLINT NOT NULL,
                symbol VARCHAR(32) NOT NULL, candle_time DATETIME NOT NULL,
                run_id BIGINT UNSIGNED NOT NULL, source_job_id BIGINT UNSIGNED NOT NULL,
                source_interval VARCHAR(8) NOT NULL, fetched_at DATETIME(6) NOT NULL,
                PRIMARY KEY(candle_table,market_no,symbol,candle_time),
                KEY idx_daily_source_reuse_expiry(fetched_at)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE utf8mb4_unicode_ci""")
            # Expire only reuse evidence. An old resumed run can fetch again.
            cursor.execute("DELETE FROM candle_daily_source_reuse "
                           "WHERE fetched_at < UTC_TIMESTAMP(6) - INTERVAL 30 DAY LIMIT 10000")

    def _record_daily_source(self, cursor, job, candles, now):
        run_id = job.get("daily_source_run_id")
        if not run_id:
            return
        evidence = [(job["candle_table"], job["market_no"], job["symbol"], datetime.combine(day, time.min),
                     run_id, job["id"], job["interval_code"], now) for day in _reusable_dates(candles)]
        if evidence:
            cursor.executemany("""INSERT INTO candle_daily_source_reuse
                (candle_table,market_no,symbol,candle_time,run_id,source_job_id,source_interval,fetched_at)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s) ON DUPLICATE KEY UPDATE
                run_id=VALUES(run_id),source_job_id=VALUES(source_job_id),
                source_interval=VALUES(source_interval),fetched_at=VALUES(fetched_at)""", evidence)

    def load_daily_source(self, job, first, last):
        table = self._validate_table_name(job["candle_table"])
        jobs = self._validate_table_name(job["job_table"])
        with self.transaction() as cursor:
            cursor.execute(f"""SELECT c.candle_time,c.open_price,c.high_price,c.low_price,c.close_price,c.volume
                FROM candle_daily_source_reuse r
                JOIN `{table}` c ON c.symbol=r.symbol AND c.interval_code='day'
                    AND c.candle_time=r.candle_time AND c.fetched_at=r.fetched_at AND c.source='capital_history'
                LEFT JOIN `{jobs}` j ON r.source_interval='day' AND j.id=r.source_job_id
                    AND j.market_no=r.market_no AND j.symbol=r.symbol AND j.interval_code='day'
                    AND j.started_at <= r.fetched_at AND j.completed_at >= r.fetched_at
                WHERE r.candle_table=%s AND r.market_no=%s AND r.symbol=%s AND r.run_id=%s
                    AND r.candle_time >= %s AND r.candle_time < %s
                    AND (r.source_interval IN ('week','month') OR j.status='completed')""",
                (table, job["market_no"], job["symbol"], job["daily_source_run_id"], first, last + timedelta(days=1)))
            return [Candle(timestamp=stamp.replace(tzinfo=TAIPEI), open=o, high=h, low=l, close=c, volume=v)
                    for stamp, o, h, l, c, v in cursor.fetchall()]
