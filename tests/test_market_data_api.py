"""P5 ASGI authorization, pagination and exact values with isolated SQLite."""
import asyncio
from contextlib import nullcontext
from datetime import date, datetime
import json
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlencode

from fastapi import FastAPI

from app.ai.ollama_client import OllamaConfig
from app.api import dashboard_market_data, market_data, market_data_p6
from app.schemas.models import Candle
from app.services.capital_dll_quote_service import CapitalApiError
from app.services.taiwan_market_indices import IndexSnapshots
from app.services.market_data_queries import MarketDataQueries
from scripts.collect_market_history import daily_jobs, financial_jobs, revenue_jobs
from scripts.market_data_store import MarketDataStore, sqlite_schema
from scripts.market_data_workflow import WORKFLOW_DDL
from scripts.record_market_data_availability import AvailabilityProof, record_proofs

TOKEN = "market-data-fixture-token-for-test"


async def request(app, url, *, token=TOKEN, method="GET", client="test", extra_headers=(), payload=None):
    path, _, query = url.partition("?")
    messages = []

    async def receive():
        body = json.dumps(payload).encode() if payload is not None else b""
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(message):
        messages.append(message)

    headers = [(b"authorization", f"Bearer {token}".encode())] if token else []
    if payload is not None:
        headers.append((b"content-type", b"application/json"))
    headers.extend(extra_headers)
    await app({
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method,
        "path": path, "raw_path": path.encode(), "query_string": query.encode(), "headers": headers,
        "scheme": "http", "server": ("test", 80), "client": (client, 123), "root_path": "",
    }, receive, send)
    status = next(message["status"] for message in messages if message["type"] == "http.response.start")
    body = b"".join(message.get("body", b"") for message in messages if message["type"] == "http.response.body")
    return status, json.loads(body)


class MarketDataP6Tests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:", check_same_thread=False)
        self.addCleanup(self.db.close)
        self.db.executescript(sqlite_schema() + sqlite_schema(WORKFLOW_DDL))
        self.store = MarketDataStore(self.db)
        self.repo = MarketDataQueries(self.db)
        self.job = next(revenue_jobs("2026-09"))
        self.app = FastAPI()
        self.app.include_router(market_data_p6.router)
        market_data.recent_requests.clear()
        self.addCleanup(market_data.recent_requests.clear)
        env = patch.dict("os.environ", {"CAPITAL_MARKET_DATA_API_ENABLED": "true",
                                        "CAPITAL_MARKET_DATA_API_TOKEN": TOKEN})
        env.start()
        self.addCleanup(env.stop)
        reader = patch.object(market_data_p6, "mysql_reader", side_effect=lambda: nullcontext(self.repo))
        reader.start()
        self.addCleanup(reader.stop)

    def add_revision(self, digest, growth, seen):
        job = self.job
        values = dict.fromkeys(("revenue", "previous_month_revenue", "previous_year_same_month_revenue",
                                "mom_percent", "yoy_percent", "year_to_date_revenue",
                                "previous_year_to_date_revenue", "year_to_date_yoy_percent"), "100")
        values["yoy_percent"] = growth
        return self.store.import_report(job, {
            "dataset": job.dataset, "market": job.market, "period": job.period, "segment": job.segment,
            "source": {"source_url": job.url, "sha256": digest * 64, "fetched_at": seen},
            "records": [{"stock_code": "2330", "name": "測試", "values": values}],
            "units": dict.fromkeys(values, "TWD_thousand") | {"yoy_percent": "percent"},
        }, Path("fixture"))["revision"]

    def proof(self, revision, digest, available, announced=None):
        return AvailabilityProof(report_key=self.job.key, revision=revision, raw_sha256=digest * 64,
                                 available_at=available, availability_url=self.job.url, published_at=announced,
                                 announcement_url="https://mops.twse.com.tw/" if announced else None)

    def call(self, route, payload=None, token=TOKEN):
        return asyncio.run(request(self.app, "/api/v1/market-data/" + route, token=token,
                                   method="POST" if payload is not None else "GET", payload=payload))

    def test_as_of_and_backtest_use_the_proven_version_only(self):
        first = self.add_revision("a", "20", "2026-11-05T17:00:00+08:00")
        corrected = self.add_revision("b", "-10", "2026-11-06T17:00:00+08:00")
        self.add_revision("c", "90", "2026-11-07T17:00:00+08:00")
        proofs = [self.proof(first, "a", "2026-10-09T20:00:00+08:00", "2026-10-09T12:00:00+08:00"),
                  self.proof(corrected, "b", "2026-10-20T18:00:00+08:00")]
        self.assertEqual(record_proofs(self.store, proofs), 2)
        self.assertEqual(record_proofs(self.store, proofs), 0)
        dates = ["2026-10-09T11:59:00+08:00", "2026-10-09T19:59:00+08:00",
                 "2026-10-09T12:00:00Z", "2026-10-20T18:00:00+08:00", "2026-11-10T21:00:00+08:00"]
        payload = {"symbols": ["2330"], "market": "TWSE", "as_of": dates,
                   "rule": {"field": "revenue_yoy_percent", "operator": ">", "value": 0}}
        self.assertEqual(self.call("backtest", payload, token=None)[0], 401)
        status, report = self.call("backtest", payload)
        self.assertEqual(status, 200)
        decisions = [point["results"][0] for point in report["results"]]
        self.assertEqual([row["status"] for row in decisions],
                         ["insufficient_data", "insufficient_data", "matched", "not_matched", "not_matched"])
        self.assertEqual([row["inputs"]["revenue_yoy_percent"]["revision"] for row in decisions[2:]], [1, 2, 2])
        self.assertEqual(self.repo.current("revenue", "2026-09", "2026-09")["data"][0]["revision"], 3)

        url = "as-of?" + urlencode({"dataset": "revenue", "market": "TWSE", "stock_code": "2330",
                                   "as_of": dates[2], "start": "2026-09", "end": "2026-09"})
        _, report = self.call(url)
        row, = report["data"]
        self.assertEqual((row["published_at"], row["available_at"]),
                         ("2026-10-09T04:00:00+00:00", "2026-10-09T12:00:00+00:00"))
        self.assertIsNone(row["last_updated_at"])

    def test_proof_is_tied_to_exact_version_and_batch_is_atomic(self):
        first = self.add_revision("a", "20", "2026-11-05T17:00:00+08:00")
        second = self.add_revision("b", "10", "2026-11-06T17:00:00+08:00")
        with self.assertRaisesRegex(ValueError, "version_mismatch"):
            record_proofs(self.store, [self.proof(first, "a", "2026-10-09T20:00:00+08:00"),
                                       self.proof(second, "a", "2026-10-10T20:00:00+08:00")])
        self.assertEqual(self.db.execute("SELECT COUNT(available_at) FROM market_data_snapshots").fetchone()[0], 0)
        with self.assertRaisesRegex(ValueError, "precedes_report_period_end"):
            record_proofs(self.store, [self.proof(first, "a", "2026-09-30T20:00:00+08:00")])

    def test_ollama_returns_draft_and_current_screen_combines_with_price(self):
        self.add_revision("a", "20", "2026-11-05T17:00:00+08:00")
        rule = {"logic": "AND", "rules": [
            {"field": "revenue_yoy_percent", "operator": ">=", "value": 10},
            {"field": "price", "operator": ">", "value": 100},
        ]}
        client = Mock(config=OllamaConfig())
        client.chat.return_value = json.dumps({"rule": rule, "assumptions": [], "unresolved_conditions": []})
        with patch.object(market_data_p6, "OllamaClient", return_value=client):
            status, result = self.call("rule-draft", {"text": "月營收年增至少10%，股價大於100"})
        self.assertEqual((status, result["requires_confirmation"], result["rule"]), (200, True, rule))
        messages, schema = client.chat.call_args.args
        self.assertIn("revenue_yoy_percent", messages[0]["content"])
        self.assertIn("revenue_yoy_percent", schema["$defs"]["Rule"]["properties"]["field"]["enum"])
        candle_repo = Mock()
        candle_repo.instruments.return_value = [{"symbol": "2330"}]
        candles = [Candle(timestamp=datetime.fromisoformat(f"2026-11-{day:02d}T00:00:00+08:00"),
                          open=110, high=125, low=100, close=120, volume=100)
                   for day in (9, 10)]
        candle_repo.confirmed_candles.return_value = (candles, {"raw_count": 2})
        args = {"symbols": ["2330"], "market": "TWSE", "rule": result["rule"]}
        clock = Mock(wraps=datetime)
        clock.now.return_value = datetime.fromisoformat("2026-11-10T21:00:00+08:00")
        with patch.object(market_data_p6, "datetime", clock), \
                patch.object(market_data_p6, "ScreenerRepository", return_value=nullcontext(candle_repo)), \
                patch.object(market_data_p6, "MarketDataQueries", return_value=self.repo):
            status, screened = self.call("screen", args)
        self.assertEqual(status, 200)
        row, = screened["results"]
        self.assertTrue(row["matched"])
        self.assertEqual(self.call("backtest", args | {"as_of": ["2026-11-10T21:00:00+08:00"]})[0], 422)


class MarketDataAPITests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:", check_same_thread=False)
        self.addCleanup(self.db.close)
        self.db.executescript(sqlite_schema() + sqlite_schema(WORKFLOW_DDL))
        self.store = MarketDataStore(self.db)
        self.app = FastAPI()
        self.app.include_router(market_data.router)
        self.app.dependency_overrides[market_data.repository] = lambda: MarketDataQueries(self.db)
        self.addCleanup(market_data.recent_requests.clear)
        market_data.recent_requests.clear()
        env = patch.dict("os.environ", {"CAPITAL_MARKET_DATA_API_ENABLED": "true", "CAPITAL_MARKET_DATA_API_TOKEN": TOKEN})
        env.start()
        self.addCleanup(env.stop)

    def add_report(self, job, records, units, digest, *, value_basis=None, fetched="2026-11-05T13:00:00+08:00"):
        self.store.import_report(job, {
            "dataset": job.dataset, "market": job.market, "period": job.period, "segment": job.segment,
            "source": {"source_url": job.url, "sha256": digest * 64, "fetched_at": fetched},
            "units": units, "records": records, "value_basis": value_basis,
        }, Path("internal-file.bin"))

    def get(self, url, **kwargs):
        return asyncio.run(request(self.app, url, **kwargs))

    def test_authorization_validation_and_rate_limit(self):
        url = "/api/v1/data/status"
        self.assertEqual(self.get(url, token=None)[0], 401)
        with patch.dict("os.environ", {"CAPITAL_MARKET_DATA_API_ENABLED": "false"}):
            self.assertEqual(self.get(url)[0], 404)
        self.assertEqual(self.get(url, method="POST")[0], 405)
        self.assertEqual(self.get(url + "?limit=101")[0], 422)
        for _ in range(59):
            self.assertEqual(self.get(url)[0], 200)
        self.assertEqual(self.get(url)[0], 429)

    def test_market_scope_flags_and_pagination(self):
        jobs = [job for job in daily_jobs("2026-10-07")
                if job.market == "TPEx" and job.dataset == "institutional_market"]
        units = dict.fromkeys(("buy_amount", "sell_amount", "net_amount"), "TWD")
        for job, digest, net in zip(jobs, ("a", "b"), ("69", "70")):
            self.add_report(job, [
                {"institution_type": kind, "values": {"buy_amount": "100", "sell_amount": "30", "net_amount": net}}
                for kind in ("投信", "外資")
            ], units, digest)
        base = "/api/v1/markets/TPEX/institutional?start=2026-10-07&end=2026-10-07"
        self.assertEqual(self.get(base)[0], 422)
        status, page = self.get(base + "&scope=securities&limit=1")
        self.assertEqual(status, 200)
        self.assertEqual(page["next_offset"], 1)
        row = page["data"][0]
        self.assertEqual((row["values"]["net_amount"], row["net_difference_flag"], row["net_difference_twd"]),
                         ("69", True, "1"))
        self.assertFalse(row["is_complete"])
        self.assertNotIn("internal-file", json.dumps(page))
        _, page2 = self.get(base + "&scope=securities&limit=1&offset=1")
        self.assertNotEqual(page2["data"][0]["institution_type"], row["institution_type"])
        _, stocks = self.get(base + "&scope=stocks")
        self.assertEqual(stocks["data"][0]["values"]["net_amount"], "70")

    def test_revenue_financial_and_remaining_stock_routes(self):
        code = "0050"
        daily = {j.dataset: j for j in daily_jobs("2026-11-04") if j.market == "TWSE"}
        for dataset, values, unit in (
            ("institutional_stock", {"foreign_net_shares_excluding_foreign_dealers": "-3",
             "investment_trust_net_shares": "0", "dealer_net_shares": "2"}, "shares"),
            ("margin", {"financing_previous_balance": "10", "financing_balance": "11",
             "short_previous_balance": "1", "short_balance": "0"}, "lots"),
        ):
            self.add_report(daily[dataset], [{"stock_code": code, "name": "測試", "values": values}],
                            dict.fromkeys(values, unit), "c")
        revenue = next(revenue_jobs("2026-09"))
        values = dict.fromkeys(("revenue", "previous_month_revenue", "previous_year_same_month_revenue",
                                "mom_percent", "yoy_percent", "year_to_date_revenue",
                                "previous_year_to_date_revenue", "year_to_date_yoy_percent"))
        values["revenue"] = "9007199254740993"
        self.add_report(revenue, [{"stock_code": code, "name": "測試", "values": values}],
                        dict.fromkeys(values, "TWD_thousand"), "d")
        statement = next(financial_jobs("2026-Q3"))
        facts = {"營業收入": "9007199254740993", "基本每股盈餘（元）": "1.25"}
        self.add_report(statement, [{"stock_code": code, "name": "測試", "values": facts}],
                        {"營業收入": "TWD_thousand", "基本每股盈餘（元）": "TWD/share"}, "e", value_basis="year_to_date")
        base = f"/api/v1/stocks/{code}"
        day_query = "?start=2026-11-04&end=2026-11-04"
        for path in ("/institutional" + day_query, "/margin" + day_query, "/revenue?months=1",
                     "/financials?year=2026&quarter=3&statement=income_statement"):
            status, page = self.get(base + path)
            self.assertEqual(status, 200)
            self.assertEqual(page["data"][0]["stock_code"], code)
            self.assertIsNone(page["data"][0]["published_at"])
        self.assertEqual(page["data"][0]["values"], facts)
        self.assertEqual(page["data"][0]["unit"]["基本每股盈餘（元）"], "TWD/share")
        self.assertEqual(self.get(base + "/margin?start=2020-01-01&end=2026-11-04")[0], 422)

    def test_dashboard_reads_latest_reports_and_preserves_local_scope(self):
        jobs = [job for job in daily_jobs("2026-10-07")
                if job.market == "TPEx" and job.dataset == "institutional_market"]
        units = dict.fromkeys(("buy_amount", "sell_amount", "net_amount"), "TWD")
        for job, digest, net in zip(jobs, ("a", "b"), ("69", "70")):
            self.add_report(job, [
                {"institution_type": "投信", "values": {"buy_amount": "100", "sell_amount": "30", "net_amount": net}}
            ], units, digest)
        stock_values = dict.fromkeys(("foreign_net_shares_excluding_foreign_dealers",
                                     "investment_trust_net_shares", "dealer_net_shares"), "10")
        for date, market in (("2026-10-06", "TPEx"), ("2026-10-07", "TWSE")):
            job = next(job for job in daily_jobs(date)
                       if job.market == market and job.dataset == "institutional_stock")
            self.add_report(job, [{"stock_code": "1234", "name": "測試", "values": stock_values}],
                            dict.fromkeys(stock_values, "shares"), "c")
        self.app.include_router(dashboard_market_data.router)
        url = "/api/local/dashboard/market-summary/TPEx?dataset=institutional_market"
        local = [(b"host", b"127.0.0.1:8000")]
        with patch.object(dashboard_market_data, "mysql_reader",
                          side_effect=lambda: nullcontext(MarketDataQueries(self.db))) as reader:
            self.assertEqual(self.get(url, client="192.0.2.1", extra_headers=local, token=None)[0], 403)
            self.assertEqual(self.get(url, client="127.0.0.1", token=None,
                                      extra_headers=local + [(b"sec-fetch-site", b"cross-site")])[0], 403)
            self.assertEqual(self.get(url, client="127.0.0.1", token=None,
                                      extra_headers=local + [(b"x-forwarded-for", b"192.0.2.1")])[0], 403)
            reader.assert_not_called()
            request = {"client": "127.0.0.1", "extra_headers": local, "token": None}
            status, securities = self.get(url + "&scope=securities", **request)
            self.assertEqual((status, securities["periods"]), (200, ["2026-10-07"]))
            self.assertTrue(securities["data"][0]["net_difference_flag"])
            _, stocks = self.get(url + "&scope=stocks", **request)
            self.assertFalse(stocks["data"][0]["net_difference_flag"])
            stock_url = "/api/local/dashboard/market-data/1234"
            status, stock = self.get(stock_url, **request)
            self.assertEqual((status, stock["market"], stock["periods"]),
                             (200, "TWSE", ["2026-10-07", "2026-10-06"]))
            _, older = self.get(stock_url + "?period=2026-10-06", **request)
            self.assertEqual(older["market"], "TPEx")
            job = next(job for job in daily_jobs("2026-10-08")
                       if job.market == "TWSE" and job.dataset == "institutional_stock")
            self.add_report(job, [{"stock_code": "1234", "name": "測試", "values": stock_values}],
                            dict.fromkeys(stock_values, "shares"), "d")
            _, fresh = self.get(stock_url, **request)
            self.assertEqual(fresh["period"], "2026-10-08")

    def test_index_view_requests_capital_daily_candles_for_both_markets(self):
        self.app.include_router(dashboard_market_data.router)
        self.app.state.capital_dll_async_lock = asyncio.Lock()
        capital = Mock()
        self.app.state.index_snapshots = IndexSnapshots(capital)
        local = {"client": "127.0.0.1", "extra_headers": [(b"host", b"127.0.0.1:8000")]}
        end = date(2026, 11, 10)
        capital.fetch_historical_candles.return_value = [
            Candle(timestamp=datetime.fromisoformat(f"2026-11-{day:02d}T00:00:00+08:00"),
                   open=325.41, high=338.52, low=320.00, close=close, volume=123)
            for day, close in ((10, 332.97), (9, 321.97))
        ]
        for market, symbol in (("TWSE", "TSEA"), ("TPEx", "OTCA")):
            with self.subTest(market=market):
                url = f"/api/local/dashboard/market-summary/{market}"
                with patch("app.services.taiwan_market_indices.daily_aggregate_end", return_value=end):
                    status, result = self.get(url, **local)
                    _, older = self.get(url + "?period=2026-11-09", **local)
                capital.fetch_historical_candles.assert_called_once_with(symbol, "day", date(2026, 10, 11), end)
                capital.fetch_historical_candles.reset_mock()
                self.assertEqual((status, result["symbol"], result["source"], result["period"]),
                                 (200, symbol, "群益 API", "2026-11-10"))
                self.assertEqual(result["data"][0]["values"],
                                 {"open": "325.41", "high": "338.52", "low": "320.00", "close": "332.97", "change": "11.00"})
                self.assertIsNone(older["data"][0]["values"]["change"])

        capital.fetch_historical_candles.side_effect = CapitalApiError("offline")
        with patch("app.services.taiwan_market_indices.daily_aggregate_end", return_value=date(2026, 11, 11)):
            url = "/api/local/dashboard/market-summary/TWSE"
            _, stale = self.get(url, **local)
            self.assertTrue(stale["stale"])
            self.assertEqual(stale["period"], "2026-11-10")
            self.app.state.index_snapshots = IndexSnapshots(capital)
            self.assertEqual(self.get(url, **local)[0], 503)
