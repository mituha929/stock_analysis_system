"""Single field registry for validation, discovery and V2 adaptation."""

SERIES = {
    **{f"ma{p}": ("ma", f"ma{p}") for p in (5, 10, 20, 60, 120, 240)},
    **{f"ema{p}": ("ema", f"ema{p}") for p in (12, 26)},
    **{f"rsi{p}": ("rsi", f"rsi{p}") for p in (6, 12, 14)},
    "macd_dif": ("macd", "dif"), "macd_signal": ("macd", "signal"),
    "macd_histogram": ("macd", "histogram"),
    "kd_k": ("kd", "k"), "kd_d": ("kd", "d"),
    "adx": ("dmi_adx", "adx"), "atr14": ("atr", "atr14"),
    "roc12": ("roc", "roc12"),
    "bollinger_upper": ("bollinger", "upper"),
    "bollinger_middle": ("bollinger", "middle"),
    "bollinger_lower": ("bollinger", "lower"),
    "volume_ratio_5d": ("volume", "ratio_5"),
    "volume_ratio_20d": ("volume", "ratio_20"),
    "volume_ma5": ("volume", "volume_ma5"),
    "volume_ma20": ("volume", "volume_ma20"), "obv": ("volume", "obv"),
}
SCORES = ("trend_score", "momentum_score", "volume_score", "structure_score", "direction_score", "risk_score")
BOOLEANS = ("macd_golden_cross", "macd_death_cross", "kd_golden_cross", "kd_death_cross", "breakout_20d_high", "breakdown_20d_low")
FIELDS = {name: "number" for name in (*SERIES, *SCORES, "price", "volume", "change_percent")}
FIELDS.update({name: "boolean" for name in BOOLEANS})
FIELDS["trend"] = "string"
# Field -> dataset, source field and unit. Financial labels are exact official
# labels and keep the distinction between year-to-date and period-end figures.
MARKET_FIELDS = {
    "foreign_net_shares": ("institutional_stock", "foreign_net_shares_excluding_foreign_dealers", "shares"),
    "investment_trust_net_shares": ("institutional_stock", "investment_trust_net_shares", "shares"),
    "dealer_net_shares": ("institutional_stock", "dealer_net_shares", "shares"),
    "financing_balance_lots": ("margin", "financing_balance", "lots"),
    "short_balance_lots": ("margin", "short_balance", "lots"),
    "market_institutional_net_twd": ("institutional_market", "net_amount", "TWD"),
    "market_financing_thousand_twd": ("margin_market", "balance", "TWD_thousand"),
    "monthly_revenue_thousand_twd": ("revenue", "revenue", "TWD_thousand"),
    "revenue_yoy_percent": ("revenue", "yoy_percent", "percent"),
    "operating_revenue_ytd_thousand_twd": ("income", "營業收入", "TWD_thousand"),
    "basic_eps_ytd": ("income", "基本每股盈餘（元）", "TWD/share"),
    "total_assets_thousand_twd": ("balance", "資產總計", "TWD_thousand"),
    "total_liabilities_thousand_twd": ("balance", "負債總計", "TWD_thousand"),
}
ALL_FIELDS = FIELDS | dict.fromkeys(MARKET_FIELDS, "number")
TRENDS = ("strong_bullish", "bullish", "neutral", "bearish", "strong_bearish")
OPERATORS = (">", ">=", "<", "<=", "==", "!=", "between", "cross_above", "cross_below")

# Bounds apply to literal thresholds, not to stored market observations.
# MACD, ROC, change_percent, OBV and Bollinger bands can legitimately be negative.
BOUNDS = {name: (0, 100) for name in (*SCORES, "rsi6", "rsi12", "rsi14", "kd_k", "kd_d", "adx")}
BOUNDS.update({name: (0, None) for name in (
    "price", "volume", "atr14", "volume_ratio_5d", "volume_ratio_20d",
    "volume_ma5", "volume_ma20", *(name for name in SERIES if name.startswith(("ma", "ema")) and not name.startswith("macd")),
)})


def field_operators(name):
    if name in MARKET_FIELDS:
        return OPERATORS[:-2]
    return OPERATORS if FIELDS[name] == "number" else ("==", "!=")


def compatible_field(left, right):
    if left in MARKET_FIELDS or right in MARKET_FIELDS:
        return (left in MARKET_FIELDS and right in MARKET_FIELDS
                and MARKET_FIELDS[left][2] == MARKET_FIELDS[right][2])
    return FIELDS[left] == FIELDS[right]


def available_fields(market_data=False):
    return ALL_FIELDS if market_data else FIELDS


def field_metadata(market_data=False):
    return [{"field": name, "type": kind, "operators": list(field_operators(name)),
             "minimum": BOUNDS.get(name, (None, None))[0],
             "maximum": BOUNDS.get(name, (None, None))[1],
             **({"dataset": MARKET_FIELDS[name][0], "source_field": MARKET_FIELDS[name][1],
                 "unit": MARKET_FIELDS[name][2]} if name in MARKET_FIELDS else {})}
            for name, kind in available_fields(market_data).items()]
