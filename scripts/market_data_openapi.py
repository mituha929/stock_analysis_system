"""Daily source selection and adapters for the exchanges' OpenAPI feeds."""
from dataclasses import replace
from decimal import Decimal
import json

from scripts.collect_market_history import Job, SECURITY_CODE, decode, margin_balance, number, official_day
from scripts.market_data_financial import INDUSTRIES, financial_schema, financial_unit

TWSE = "https://openapi.twse.com.tw/v1"
TPEX = "https://www.tpex.org.tw/openapi/v1"
ENDPOINTS = {
    ("institutional_stock", "TPEx"): TPEX + "/tpex_3insti_daily_trading",
    ("institutional_market", "TPEx"): TPEX + "/tpex_3insti_summary",
    ("margin", "TPEx"): TPEX + "/tpex_mainboard_margin_balance",
    ("margin_market", "TPEx"): TPEX + "/tpex_mainboard_margin_balance",
    ("revenue", "TWSE"): TWSE + "/opendata/t187ap05_L",
    ("revenue", "TPEx"): TPEX + "/mopsfin_t187ap05_O",
    ("income", "TWSE"): TWSE + "/opendata/t187ap06_L_ci",
    ("income", "TPEx"): TPEX + "/mopsfin_t187ap06_O_ci",
    ("balance", "TWSE"): TWSE + "/opendata/t187ap07_L_ci",
    ("balance", "TPEx"): TPEX + "/mopsfin_t187ap07_O_ci",
}
INSTITUTIONAL = {
    "foreign_net_shares_excluding_foreign_dealers": "Foreign Investors include Mainland Area Investors (Foreign Dealers excluded)-Difference",
    "investment_trust_net_shares": "SecuritiesInvestmentTrustCompanies-Difference",
    "dealer_net_shares": "Dealers-Difference",
}
MARGIN = {
    "financing_previous_balance": "MarginPurchaseBalancePreviousDay",
    "financing_balance": "MarginPurchaseBalance",
    "short_previous_balance": "ShortSaleBalancePreviousDay",
    "short_balance": "ShortSaleBalance",
}
REVENUE = {
    "revenue": "營業收入-當月營收",
    "previous_month_revenue": "營業收入-上月營收",
    "previous_year_same_month_revenue": "營業收入-去年當月營收",
    "mom_percent": "營業收入-上月比較增減(%)",
    "yoy_percent": "營業收入-去年同月增減(%)",
    "year_to_date_revenue": "累計營業收入-當月累計營收",
    "previous_year_to_date_revenue": "累計營業收入-去年累計營收",
    "year_to_date_yoy_percent": "累計營業收入-前期比較增減(%)",
}


def open_data_job(job):
    url = ENDPOINTS.get((job.dataset, job.market))
    if not url or (job.dataset == "margin_market" and job.segment == "amount"):
        return None
    segment = "stocks" if job.dataset == "institutional_market" else job.segment if job.dataset in {"income", "balance"} else ""
    if job.dataset in {"income", "balance"}:
        url = url.removesuffix("_ci") + "_" + (segment or "ci")
    return replace(job, url=url, parameters=None, segment=segment)


def is_open_data_job(job):
    candidate = open_data_job(job)
    return candidate is not None and candidate.url == job.url and job.parameters is None


def open_data_plan(plan):
    selected = {}
    for original, refresh in plan:
        if original.dataset == "margin_market" and original.market == "TPEx" and original.segment == "amount":
            selected[(original.dataset, original.market, original.period, original.segment)] = original, refresh
            continue
        if original.dataset in {"income", "balance"}:
            for schema in INDUSTRIES[original.market]:
                variant = replace(original, segment="" if schema == "ci" else schema)
                # Non-general industries use the dated MOPS report. The same
                # response carries all industries, including IFRS schema changes.
                job = open_data_job(variant) if schema == "ci" else variant
                key = job.dataset, job.market, job.segment, None if schema == "ci" else job.period
                if key not in selected or selected[key][0].period < job.period:
                    selected[key] = job, refresh
            continue
        # TWSE publishes stock details and market totals in dated website reports.
        if original.market == "TWSE" and original.dataset in {
            "institutional_stock", "institutional_market", "margin", "margin_market",
        }:
            selected[(original.dataset, original.market, original.period)] = original, refresh
            continue
        job = open_data_job(original)
        if job:
            key = job.dataset, job.market, None
            if key not in selected or selected[key][0].period < job.period:
                selected[key] = (job, refresh)
    return list(selected.values())


def expected_period(job, rows):
    if job.dataset == "revenue":
        def parse(row):
            value = row["資料年月"]
            if len(value) != 5:
                raise ValueError("openapi_invalid_revenue_month")
            return f"{int(value[:3]) + 1911:04d}-{int(value[3:]):02d}"
    elif job.dataset in {"income", "balance"}:
        def parse(row):
            year = row["Year"] if "Year" in row else row["年度"]
            quarter = row["Season"] if "Season" in row else row["季別"]
            return f"{int(year) + 1911:04d}-Q{int(quarter)}"
    else:
        def parse(row):
            return official_day(row["Date"])
    periods = {parse(row) for row in rows}
    if periods != {job.period}:
        raise ValueError("openapi_period_mismatch: " + ", ".join(sorted(periods)[:4]))


def stock_records(rows, fields, dataset):
    records = []
    for row in rows:
        code = row.get("公司代號", row.get("SecuritiesCompanyCode"))
        name = row.get("公司名稱", row.get("CompanyName"))
        if not isinstance(code, str) or not SECURITY_CODE.fullmatch(code) or not isinstance(name, str) or not name.strip():
            raise ValueError("openapi_invalid_security")
        values = {key: number(row[label]) for key, label in fields.items()}
        if dataset == "revenue":
            for key, value in values.items():
                if value is not None and key.endswith("percent"):
                    values[key] = format(Decimal(value).quantize(Decimal("0.000000000001")), "f")
        records.append({"stock_code": code, "name": name.strip(), "values": values, "note": row.get("備註")})
    if len({row["stock_code"] for row in records}) != len(records):
        raise ValueError("openapi_duplicate_security")
    return records


def normalize_open_data(job: Job, source, raw):
    rows = json.loads(decode(raw, source.get("content_type", "")))
    if not isinstance(rows, list) or not rows or any(not isinstance(row, dict) for row in rows):
        raise ValueError("openapi_empty_or_invalid_report")
    expected_period(job, rows)
    dataset = job.dataset
    report = {
        "status": "verified", "dataset": dataset, "market": job.market, "period": job.period,
        "segment": job.segment, "source": source, "period_provenance": "OpenAPI report period fields",
    }
    if dataset == "institutional_market":
        fields = {"buy_amount": "PurchaseAmount", "sell_amount": "SaleAmount", "net_amount": "Net"}
        records = [{"institution_type": row["Investor"].strip(),
                    "values": {key: number(row[label]) for key, label in fields.items()}} for row in rows]
        required = {"外資及陸資合計", "投信", "自營商合計"}
        if not required <= {row["institution_type"] for row in records} or len(records) != 8:
            raise ValueError("openapi_institutional_market_scope_changed")
        units = dict.fromkeys(fields, "TWD")
    elif dataset == "margin_market":
        detail = stock_records(rows, MARGIN, "margin")
        records = []
        for measure, prior, current in (
            ("financing_lots", "financing_previous_balance", "financing_balance"),
            ("short_lots", "short_previous_balance", "short_balance"),
        ):
            totals = []
            for field in (prior, current):
                amounts = [row["values"][field] for row in detail]
                if any(value is None or not value.isdecimal() for value in amounts):
                    raise ValueError("openapi_unusable_margin_stock_balance")
                totals.append(str(sum(map(int, amounts))))
            records.append(margin_balance(measure, *totals, "lots"))
        report["constituents"] = [row["stock_code"] for row in detail]
        report["value_basis"] = "sum_of_published_stock_balances"
        units = {row["measure"]: "lots" for row in records}
    else:
        if dataset == "institutional_stock":
            fields, units = INSTITUTIONAL, dict.fromkeys(INSTITUTIONAL, "shares")
        elif dataset == "margin":
            fields, units = MARGIN, dict.fromkeys(MARGIN, "lots")
        elif dataset == "revenue":
            fields = REVENUE
            units = {key: "percent" if key.endswith("percent") else "TWD_thousand" for key in fields}
            report["value_basis"] = "monthly; year_to_date fields separately identified"
        else:
            identifiers = {"Date", "出表日期", "Year", "年度", "Season", "季別",
                           "SecuritiesCompanyCode", "CompanyName", "公司代號", "公司名稱", "產業別"}
            facts = rows[0].keys() - identifiers
            schema = job.segment or "ci"
            header = ["公司代號", "公司名稱", *facts]
            required = ({"營業收入", "基本每股盈餘（元）"} if dataset == "income" else
                        {"資產總計", "負債總計", "權益總計"})
            schema_valid = required <= facts if schema == "ci" else financial_schema(dataset, header) == schema
            if not schema_valid or any(row.keys() != rows[0].keys() for row in rows):
                raise ValueError("openapi_financial_schema_changed")
            fields = {key: key for key in sorted(facts)}
            units = {key: financial_unit(key) for key in fields}
            report["value_basis"] = "year_to_date" if dataset == "income" else "point_in_time"
            report["industry_schema"] = schema
        records = stock_records(rows, fields, dataset)
    return report | {"records": records, "record_count": len(records), "units": units}
