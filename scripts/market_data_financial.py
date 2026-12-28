"""Industry-specific MOPS statement schemas; labels retain their source meaning."""

INDUSTRIES = {
    "TWSE": ("ci", "basi", "bd", "fh", "ins", "mim"),
    "TPEx": ("ci", "bd"),
}
INDUSTRY_NAMES = {"ci": "一般業", "basi": "銀行業", "bd": "證券期貨業",
                  "fh": "金融控股業", "ins": "保險業", "mim": "異業"}


def financial_schema(dataset, header):
    fields = set(header)
    if not {"公司代號", "公司名稱"} <= fields:
        return None
    if dataset == "income":
        signatures = {
            "ci": {"營業毛利（毛損）", "營業收入"},
            "basi": {"利息淨收益", "利息以外淨損益"},
            "bd": {"收益", "支出及費用"},
            "fh": {"利息淨收益", "利息以外淨收益", "淨收益"},
            "mim": {"收入", "支出"},
        }
        matches = [name for name, required in signatures.items() if required <= fields]
        if "保險服務結果" in fields or {"營業收入", "營業成本", "繼續營業單位稅前純益（純損）"} <= fields:
            matches.append("ins")
    else:
        signatures = {
            "ci": {"流動資產", "保留盈餘", "權益總計", "歸屬於母公司業主之權益合計"},
            "basi": {"存放央行及拆借銀行同業", "資產總額"},
            "bd": {"保留盈餘（或累積虧損）", "歸屬於母公司業主權益合計"},
            "fh": {"存放央行及拆借金融同業", "資產總額"},
            "ins": {"分離帳戶保險商品資產", "資產總計"},
            "mim": {"流動資產", "權益總額", "保留盈餘"},
        }
        matches = [name for name, required in signatures.items() if required <= fields]
    if len(matches) > 1:
        raise ValueError("ambiguous_financial_industry_schema")
    return matches[0] if matches else None


def financial_unit(label):
    if not label:
        return "unknown"
    return "shares" if "股數" in label else "TWD/share" if "每股" in label else "TWD_thousand"


def balance_totals(values):
    # Source labels differ, but these pairs denote the same accounting totals.
    return tuple(values.get(label, values.get(alternate)) for label, alternate in (
        ("資產總計", "資產總額"), ("負債總計", "負債總額"), ("權益總計", "權益總額"),
    ))
