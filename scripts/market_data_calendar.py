"""Use the TWSE annual open-data feed and locally reviewed closure notices."""
from datetime import datetime, timedelta
import json
import time
from urllib.request import Request, urlopen

from app.services.stock_market_holidays import (
    LIMIT_BYTES, MANUAL_PATH, SNAPSHOT_PATH, SUPPLEMENTS_PATH, build_calendar, load_json, load_manual,
    parse_annual, save_json,
)
from scripts.collect_market_history import PROJECT, REQUEST_INTERVAL, TAIPEI, official_day

ANNUAL_OPENAPI = "https://openapi.twse.com.tw/v1/holidaySchedule/holidaySchedule"
ANNUAL_CACHE = PROJECT / "data" / "market_data_annual_openapi.json"


def parse_open_calendar(rows):
    if not isinstance(rows, list) or not rows:
        raise ValueError("openapi_calendar_empty")
    days = [official_day(row["Date"]) for row in rows]
    year = int(days[0][:4])
    return parse_annual({
        "stat": "ok", "fields": ["日期", "名稱", "說明"], "queryYear": year,
        "date": f"{year}0101", "title": f"{year - 1911} 年市場開休市日期",
        "total": len(rows),
        "data": [[day, row["Name"], row["Description"]] for day, row in zip(days, rows)],
    }, year, ANNUAL_OPENAPI)


def official_calendar(day, base, *, refresh=False, cache_path=ANNUAL_CACHE, snapshot_path=SNAPSHOT_PATH):
    reviewed = load_json(snapshot_path) if snapshot_path.is_file() else {"years": {}}
    cache = json.loads(cache_path.read_text(encoding="utf-8")) if cache_path.is_file() else {"years": {}}
    if not isinstance(cache, dict) or cache.get("version", 1) != 1 or not isinstance(cache.get("years"), dict):
        raise ValueError("invalid_openapi_calendar_cache")
    cache["version"] = 1
    now = datetime.now(TAIPEI)
    checked_at = cache.get("checked_at")
    if refresh and (not checked_at or now - datetime.fromisoformat(checked_at) >= timedelta(hours=24)):
        try:
            request = Request(ANNUAL_OPENAPI, headers={"Accept": "application/json"})
            with urlopen(request, timeout=12) as response:
                body = response.read(LIMIT_BYTES + 1)
            if len(body) > LIMIT_BYTES:
                raise ValueError("openapi_calendar_too_large")
            parsed = parse_open_calendar(json.loads(body))
            cache["years"][str(parsed["year"])] = parsed
            cache["checked_at"] = now.isoformat()
            save_json(cache_path, cache)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            # A failed request cannot erase a previously verified annual list.
            base = base | {"annual_calendar_refresh_error": type(exc).__name__}
        finally:
            time.sleep(REQUEST_INTERVAL)
    merged = {"years": reviewed["years"] | cache["years"]}
    result = build_calendar(merged, load_json(SUPPLEMENTS_PATH), load_manual(MANUAL_PATH), day, years=1)
    options = {key: base[key] for key in ("financial_deadlines", "filing_closed_dates", "annual_calendar_refresh_error")
               if key in base}
    return result | options
