"""Industry schemas survive parsing, storage and API reads without revenue aliases."""
from dataclasses import replace
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts.collect_market_history import Tables, financial_jobs, normalize_html
from scripts.market_data_financial import balance_totals, financial_schema
from scripts.market_data_openapi import open_data_plan
from scripts.market_data_store import MarketDataStore, sqlite_schema
from scripts.market_data_workflow import WORKFLOW_DDL
from scripts.stage_market_data import validated_rows
from app.services.market_data_queries import MarketDataQueries
from scripts.backfill_market_data_supplements import SupplementReader


class FinancialIndustryTests(unittest.TestCase):
    def test_archived_raw_path_retains_bytes_and_original_observation(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            with patch("scripts.backfill_market_data_supplements.DEFAULT_OUTPUT", folder / "history"):
                reader = SupplementReader(folder / "replay")
            reader.latest_quarter = "2026-Q3"
            source = {"http_status": 200, "cache_key": "fixture", "fetched_at": "2026-11-05T12:00:00+08:00"}
            with patch.object(reader.history, "read", return_value=(source, b"original")):
                actual, raw = reader.read(next(financial_jobs("2026-Q2")))
            self.assertEqual(actual["fetched_at"], source["fetched_at"])
            self.assertEqual(raw, (reader.folder / "raw/fixture.bin").read_bytes())
            self.assertTrue((reader.folder / "raw/fixture.json").is_file())

    def test_bank_facts_keep_source_labels_units_and_industry_in_api(self):
        base = next(j for j in financial_jobs("2026-Q2") if j.dataset == "balance")
        job = replace(base, segment="basi")
        parser = Tables()
        parser.feed("<h2>上市公司第二季資料</h2><table><tr>"
                    "<th>公司代號</th><th>公司名稱</th><th>存放央行及拆借銀行同業</th>"
                    "<th>資產總額</th><th>負債總額</th><th>權益總額</th>"
                    "<th>每股參考淨值</th></tr><tr><td>2801</td><td>銀行</td>"
                    "<td>5</td><td>1000</td><td>900</td><td>100</td><td>12.3</td></tr></table>")
        report = {"dataset": job.dataset, "market": job.market, "period": job.period,
                  "segment": job.segment, "source": {"sha256": "a" * 64, "source_url": job.url,
                  "fetched_at": "2026-11-19T16:00:00+08:00"}}
        normalize_html(job, report, parser)
        self.assertEqual(report["units"]["每股參考淨值"], "TWD/share")
        with sqlite3.connect(":memory:") as db:
            db.executescript(sqlite_schema() + sqlite_schema(WORKFLOW_DDL))
            store = MarketDataStore(db)
            store.import_report(job, report, Path("fixture"))
            row, = MarketDataQueries(db).current("balance", "2026-Q2", "2026-Q2", stock_code="2801")["data"]
            self.assertEqual(row["industry_schema"], "basi")
            self.assertEqual(row["values"]["資產總額"], "1000")
            self.assertNotIn("資產總計", row["values"])
        report["records"][0]["values"]["資產總額"] = "1010"
        with self.assertRaisesRegex(ValueError, "balance_equation_mismatch"):
            list(validated_rows(report))

    def test_insurance_ifrs_change_and_unnamed_financial_column(self):
        header = ["公司代號", "公司名稱", "保險服務結果", "基本每股盈餘"]
        self.assertEqual(financial_schema("income", header), "ins")
        job = replace(next(financial_jobs("2026-Q2")), segment="ins")
        parser = Tables()
        parser.feed("<h2>第二季</h2><table><tr>" + "".join(f"<th>{x}</th>" for x in header + [""])
                    + "</tr><tr><td>2816</td><td>保險</td><td>15</td><td>0.8</td><td>3</td></tr></table>")
        report = {}
        normalize_html(job, report, parser)
        self.assertEqual(report["units"]["基本每股盈餘"], "TWD/share")
        self.assertEqual(report["units"]["未命名欄位（原始第5欄）"], "unknown")
        self.assertNotIn("營業收入", report["records"][0]["values"])
        self.assertEqual(balance_totals({"資產總額": "10", "負債總額": "8", "權益總額": "2"}), ("10", "8", "2"))

    def test_schedule_keeps_dated_industry_reports_across_periods(self):
        planned = open_data_plan((job, True) for period in ["2026-Q1", "2026-Q2", "2026-Q3"]
                                 for job in financial_jobs(period))
        self.assertEqual(len(planned), 40)  # 4 latest ci feeds and 12 dated industry feeds per quarter.
        keys = {job.key for job, _ in planned}
        self.assertIn("income_TWSE_2026-Q3_fh", keys)
        self.assertIn("balance_TPEx_2026-Q1_bd", keys)
        self.assertEqual(len(keys), len(planned))
