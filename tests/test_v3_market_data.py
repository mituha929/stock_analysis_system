import asyncio
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from pydantic import ValidationError

from app.schemas.models import Candle
from app.services.saved_screener_store import SavedScreenerStore, StrategyDatabase
from app.schemas.saved_screener import SavedScreenerCreate
from app.services.v3_market_data_adapter import (
    V3CompositeScreenRequest,
    V3CompositeStrategyCreate,
    V3CompositeStrategyStore,
    screen_composite,
)
from app.v3_main import app

NOW = datetime(2026, 11, 20, 10, 0, tzinfo=timezone.utc)
TOKEN = "a" * 32


class FakeMarketRepo:
    def __init__(self, rows_by_key):
        self.rows_by_key = rows_by_key
        self.calls = []

    def current(self, dataset, start, end, *, stock_code=None, market=None, segment=None, page=(50, 0), as_of=None):
        self.calls.append((dataset, market, segment, stock_code))
        return {"data": list(self.rows_by_key.get((dataset, market, segment, stock_code), []))}


class FakeCandleRepo:
    def __init__(self, symbols, candles_by_symbol):
        self.symbols = symbols
        self.candles_by_symbol = candles_by_symbol

    def instruments(self, markets, category_nos, candle_table, symbols=None):
        allowed = set(symbols or self.symbols)
        return [{"symbol": s, "market_no": markets[0]} for s in self.symbols if s in allowed]

    def confirmed_candles(self, symbol, interval, table, limit, policy):
        bars = self.candles_by_symbol.get(symbol, [])
        return bars, {"raw_count": len(bars), "excluded_unverified_bars": 0, "latest_written_at": NOW}


def _make_candles(count=25, base=100.0):
    start = datetime(2026, 10, 15, 0, 0)
    return [
        Candle(timestamp=start + timedelta(days=i), open=base + i, high=base + i + 1,
               low=base + i - 1, close=base + i, volume=1000)
        for i in range(count)
    ]


def _evidence(period, rev=1, source_id="src", url="https://example.invalid/report", pub=None, avail=None):
    return {"period": period, "revision": rev, "source": {"id": source_id, "url": url},
            "published_at": pub, "available_at": avail}


async def _asgi_req(method, path, payload=None, headers=None):
    body = json.dumps(payload).encode() if payload is not None else b""
    hdrs = [(b"host", b"127.0.0.1:8001"), (b"content-type", b"application/json")]
    for k, v in (headers or {}).items():
        hdrs.append((k.lower().encode(), v.encode()))
    messages = []

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(value):
        messages.append(value)

    await app({"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
               "method": method, "path": path, "raw_path": path.encode(), "query_string": b"",
               "headers": hdrs, "scheme": "http", "server": ("127.0.0.1", 8001),
               "client": ("127.0.0.1", 123), "root_path": ""}, receive, send)
    start = messages[0]
    data = b"".join(v.get("body", b"") for v in messages[1:]).decode()
    if data and b"application/json" in dict(start["headers"]).get(b"content-type", b""):
        data = json.loads(data)
    return start["status"], data


class V3MarketDataIntegrationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmpdir = Path(self.enterContext(TemporaryDirectory()))
        self.legacy_path = self.tmpdir / "alerts.sqlite3"
        self.v3_path = self.tmpdir / "v3.sqlite3"
        self.enterContext(patch.dict("os.environ", {
            "CAPITAL_ALERT_DB": str(self.legacy_path),
            "CAPITAL_V3_STRATEGY_DB": str(self.v3_path),
            "CAPITAL_MARKET_DATA_API_ENABLED": "true",
            "CAPITAL_MARKET_DATA_API_TOKEN": TOKEN,
        }))

    def test_a4_01_composite_tech_with_institutional_revenue_and_margin(self):
        # 25 rising candles -> latest close=124 > ma20(114.5)
        candles = {"2330": _make_candles(25, 100.0)}
        crepo = FakeCandleRepo(["2330"], candles)
        mrepo = FakeMarketRepo({
            ("institutional_stock", "TWSE", None, "2330"): [{
                **_evidence("2026-11-19", rev=2, source_id="inst:TWSE"),
                "values": {"foreign_net_shares_excluding_foreign_dealers": "5000"},
                "unit": {"foreign_net_shares_excluding_foreign_dealers": "shares"},
            }],
            ("revenue", "TWSE", None, "2330"): [{
                **_evidence("2026-10", rev=1, source_id="rev:TWSE"),
                "values": {"yoy_percent": "12.50"},
                "unit": {"yoy_percent": "percent"},
            }],
            ("margin", "TWSE", None, "2330"): [{
                **_evidence("2026-11-19", rev=1, source_id="margin:TWSE"),
                "values": {"financing_balance": "1200"},
                "unit": {"financing_balance": "lots"},
            }],
        })
        cases = [
            {"logic": "AND", "rules": [
                {"field": "price", "operator": ">", "value": {"field": "ma20"}},
                {"field": "foreign_net_shares", "operator": ">", "value": 1000},
            ]},
            {"logic": "AND", "rules": [
                {"field": "price", "operator": ">", "value": {"field": "ma20"}},
                {"field": "revenue_yoy_percent", "operator": ">=", "value": 10},
            ]},
            {"logic": "AND", "rules": [
                {"field": "price", "operator": ">", "value": {"field": "ma20"}},
                {"field": "financing_balance_lots", "operator": "<=", "value": 2000},
            ]},
        ]
        with patch("app.services.screener_quality.ScreenerQuality.assess", return_value=(None, [], {})):
            for rule in cases:
                req = V3CompositeScreenRequest(market="TWSE", symbols=["2330"], rule=rule)
                res = screen_composite(req, mrepo, NOW, candle_repo=crepo)
                self.assertEqual(res["matched_count"], 1)
                item = res["results"][0]
                self.assertTrue(item["matched"])
                # A4-04 traceability check
                for inp in item["inputs"].values():
                    self.assertIn("period", inp)
                    self.assertIn("revision", inp)
                    self.assertIn("unit", inp)
                    self.assertIn("source", inp)

    def test_a4_02_tpex_market_institutional_scopes_isolated(self):
        mrepo = FakeMarketRepo({
            ("institutional_market", "TPEx", "stocks", None): [{
                **_evidence("2026-11-19", rev=1, source_id="inst_mkt:TPEx:stocks"),
                "institution_type": "三大法人合計*",
                "values": {"net_amount": "5000000"},
                "unit": {"net_amount": "TWD"},
            }],
            ("institutional_market", "TPEx", "securities", None): [{
                **_evidence("2026-11-19", rev=1, source_id="inst_mkt:TPEx:securities"),
                "institution_type": "三大法人合計*",
                "values": {"net_amount": "-1000000"},
                "unit": {"net_amount": "TWD"},
            }],
        })
        rule = {"field": "market_institutional_net_twd", "operator": ">", "value": 0}
        res_stocks = screen_composite(
            V3CompositeScreenRequest(market="TPEx", symbols=["8299"], rule=rule, institutional_market_scope="stocks"),
            mrepo, NOW,
        )
        res_sec = screen_composite(
            V3CompositeScreenRequest(market="TPEx", symbols=["8299"], rule=rule, institutional_market_scope="securities"),
            mrepo, NOW,
        )
        self.assertTrue(res_stocks["results"][0]["matched"])
        self.assertEqual(res_stocks["results"][0]["inputs"]["market_institutional_net_twd"]["scope"], "stocks")
        self.assertFalse(res_sec["results"][0]["matched"])
        self.assertEqual(res_sec["results"][0]["inputs"]["market_institutional_net_twd"]["scope"], "securities")

        # Invalid cross-market scope rejected
        with self.assertRaises(ValidationError):
            V3CompositeScreenRequest(market="TWSE", symbols=["2330"], rule=rule, institutional_market_scope="stocks")
        with self.assertRaises(ValidationError):
            V3CompositeScreenRequest(market="TPEx", symbols=["8299"], rule=rule, institutional_market_scope="published")

    def test_a4_03_missing_or_unmapped_report_returns_unknown_never_zero(self):
        # Financial bank/holding statement lacking general label "資產總計"
        mrepo = FakeMarketRepo({
            ("balance", "TWSE", None, "2886"): [{
                **_evidence("2026-Q3", rev=1, source_id="bal:TWSE:fh"),
                "values": {"資產總額": "4500000000"},
                "unit": {"資產總額": "TWD_thousand"},
            }],
        })
        req = V3CompositeScreenRequest(
            market="TWSE", symbols=["2886"],
            rule={"field": "total_assets_thousand_twd", "operator": "==", "value": 0},
        )
        res = screen_composite(req, mrepo, NOW)
        item = res["results"][0]
        self.assertFalse(item["matched"])
        self.assertEqual(item["status"], "insufficient_data")
        self.assertEqual(item["missing_market_fields"], ["total_assets_thousand_twd"])

    def test_a4_05_composite_strategy_persists_without_breaking_legacy_strategies(self):
        legacy_store = SavedScreenerStore(StrategyDatabase(self.v3_path))
        legacy_saved = legacy_store.create(SavedScreenerCreate.model_validate({
            "name": "legacy-tech",
            "configuration": {"rule": {"field": "price", "operator": ">", "value": 10}},
        }))
        comp_store = V3CompositeStrategyStore(self.v3_path)
        comp_saved = comp_store.create(V3CompositeStrategyCreate(
            name="comp-rev",
            configuration=V3CompositeScreenRequest(
                market="TPEx", symbols=["8299"],
                institutional_market_scope="securities",
                rule={"field": "market_institutional_net_twd", "operator": ">", "value": 0},
            ),
        ))
        # Reopen across simulated restart
        reopened_legacy = SavedScreenerStore(StrategyDatabase(self.v3_path))
        reopened_comp = V3CompositeStrategyStore(self.v3_path)
        self.assertEqual(reopened_legacy.get(legacy_saved["id"]), legacy_saved)
        loaded = reopened_comp.get(comp_saved["id"])
        self.assertEqual(loaded["configuration"]["institutional_market_scope"], "securities")
        self.assertEqual(reopened_comp.list()["total"], 1)

    async def test_a4_06_auth_and_disabled_gate(self):
        with patch.object(app.state, "alert_service", None, create=True):
            async with app.router.lifespan_context(app):
                # Missing token -> 401
                self.assertEqual((await _asgi_req("GET", "/api/v1/v3/market-data/fields"))[0], 401)
                # Valid token -> 200
                status, body = await _asgi_req(
                    "GET", "/api/v1/v3/market-data/fields",
                    headers={"Authorization": f"Bearer {TOKEN}"},
                )
                self.assertEqual(status, 200)
                self.assertEqual(body["institutional_market_scopes"]["TPEx"], ["stocks", "securities"])
                # Disabled flag -> 404
                with patch.dict("os.environ", {"CAPITAL_MARKET_DATA_API_ENABLED": "false"}):
                    status, _ = await _asgi_req(
                        "GET", "/api/v1/v3/market-data/fields",
                        headers={"Authorization": f"Bearer {TOKEN}"},
                    )
                    self.assertEqual(status, 404)
