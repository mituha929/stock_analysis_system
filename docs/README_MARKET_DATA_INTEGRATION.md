# 籌碼與基本面串接 README

交接對象為 anti 與玉山 AI 競賽串接端。時間採台北時間（UTC+08:00），除非欄位明示 UTC。初版交接於 2026-11-13。11/16 的 MySQL、官方報表、資料口徑及 anti 回饋複核見[玉山 AI 競賽串接補充](MARKET_DATA_COMPETITION_NOTES.md)。

## 1. 目前可串接的範圍

資料由臺灣證券交易所（TWSE，上市）及櫃買中心（TPEx，上櫃）提供。Windows 排程獨立抓取、驗證並寫入 MySQL；FastAPI 提供唯讀報表、選股與歷史時點查詢。競賽前端可透過 anti 的後端呼叫私有 API，由後端保存 Bearer Token。

| 資料 | 上市 TWSE 日常排程 | 上櫃 TPEx 日常排程 |
| --- | --- | --- |
| 個股三大法人 | `T86` 個股淨買賣超股數 | 個股淨買賣超股數 |
| 市場三大法人 | `BFI82U`，`published` 範圍，買進、賣出、淨額 | `stocks` 範圍，買進、賣出、淨額 |
| 個股融資融券 | `MI_MARGN` 前日與當日資券餘額 | 前日與當日資券餘額 |
| 市場融資融券 | `MI_MARGN` 的信用交易統計，含融資與融券交易單位及融資金額（千元） | 張數依個股餘額加總；金額由官方看板另取，`segment=amount`，千元，已接入排程 |
| 月營收 | 上市公開彙總 | 上櫃公開彙總 |
| 損益表、資產負債表 | 一般業 `ci`、銀行 `basi`、證券期貨 `bd`、金控 `fh`、保險 `ins`、異業 `mim` | 一般業 `ci`、證券期貨 `bd`，依目前官方報表適用範圍 |

目前 Windows 排程使用 `--open-data`。上市個股及市場法人、資券採用可指定交易日的證交所網站 JSON。上櫃籌碼、月營收和一般業季報的 OpenAPI 只提供最新一期。其他產業季報使用可指定年季的 MOPS 官方彙總，保留官方科目。上櫃融資金額由官方看板取得，需與有完整日期的同日官方資券張數交叉核對。所有來源須核實期別才會入庫。API 歷史查詢讀取已入庫版本。

**2026-11-20 補充驗收：**新增產業的損益及資產負債均涵蓋 2021-Q4～2026-Q3 的 20 個報表期別。2026-Q3 金控目前僅兆豐金有資料，富邦金等其餘金控仍只有至 2026-Q2，不能把期別到齊當成公司全數到齊。上櫃融資金額涵蓋 2026-10-05～11-19 共 31 日；原範圍 09/16～10/02 的 11 個交易日尚缺每日金額來源。正式庫、排程、實際 dashboard API、原文及缺期紀錄見[補充驗收](MARKET_DATA_SUPPLEMENT_ACCEPTANCE.md)。以下 11/13、11/16 數量保留為當時快照。

2026-11-13 初版交接時，以唯讀 SQL 查到 10 份有效報表，共 5,750 筆報表明細列，季報科目另外存放。下表為 11/12 約 23:11 入庫的首批資料。11/16 複核為 18 份有效報表、11,155 筆有效版明細。當時均無已核實的完整覆蓋及報表可得時間。[11/16 複核明細](MARKET_DATA_COMPETITION_NOTES.md#正式庫與當日排程)

| 首批入庫期別 | 上市 TWSE 明細列 | 上櫃 TPEx 明細列 |
| --- | ---: | ---: |
| 個股三大法人 2026-11-12 | — | 898 |
| 市場三大法人 2026-11-12 | — | 8 |
| 個股融資融券 2026-11-12 | — | 921 |
| 市場融資融券 2026-11-12 | — | 2 |
| 月營收 2026-10 | 1,076 | 897 |
| 損益表 2026-Q3 | 532 | 442 |
| 資產負債表 2026-Q3 | 532 | 442 |

2026-11-17 00:51（台北時間）逐期核對正式 MySQL，以下區間均已入庫。

| 資料 | 核對區間 | 上市 TWSE | 上櫃 TPEx |
| --- | --- | ---: | ---: |
| 個股與市場三大法人、個股與市場融資融券 | 2026-09-16 至 2026-11-16 | 四類各 39 個交易日 | 四類各 39 個交易日 |
| 月營收 | 2021-11 至 2026-10 | 60 個月 | 60 個月 |
| 損益表、資產負債表 | 2021-Q4 至 2026-Q3 | 兩類各 20 季 | 兩類各 20 季 |

上述區間共 630 份有效報表及 364,625 筆明細，財報科目另存。歷史月營收按來源保留本國與外國分段，最新 2026-10 為 OpenAPI 彙總。上市大盤 78 份報表通過固定分類覆蓋驗證；其餘報表的期別均已到齊，`is_complete` 仍依各報表既有的覆蓋核對。上櫃市場資券當時為張數，季報當時為一般業；新增範圍見上方 11/20 補充。快照的可得時間仍需另外核實。

11/13 初版交接檢查時，`http://127.0.0.1:8000/api/v1/market-data/fields` 回傳 HTTP 404。下列路由是程式已提供的合約，部署須取得含 P6 和開放介面排程的版本並啟用私有 API。排程直接寫 MySQL，部署時請分開驗證 API 與資料入庫。

## 2. MySQL 資料庫與欄位

- 正式資料庫 schema 為 `capital_stock_analysis`，由 `MYSQL_DATABASE` 指定。連線設定為 `MYSQL_HOST`、`MYSQL_PORT`、`MYSQL_USER`、`MYSQL_PASSWORD`，由執行端的本機 `.env` 或部署祕密管理提供。
- 新建環境先由管理者建立 schema，再依序執行 [MySQL 報表表格](../sql/market_data_p2_mysql.sql)及[排程進度表](../sql/market_data_p3_mysql.sql)。報表表格使用 InnoDB、`utf8mb4`、`utf8mb4_bin`。原專案的商品主檔和 K 線表需要另外初始化與填入資料，P6 當前選股會用商品主檔確認市場與有效代號。
- 測試使用 SQLite，預設為 `tests/output/market_data_p345/workflow.sqlite3`，以 TEXT 保存小數精度。私有 API 和 `/dashboard` 的報表均讀取正式 MySQL 的有效版本。Dashboard 支援本機同源存取，外部網域需依[Cloudflare Access 設定](CLOUDFLARE_DASHBOARD_ACCESS.md)完成登入驗證。盤後指數使用群益 API。
- 下表的表名均包含實際前綴。所有明細以 `report_key + revision` 對應同一報表版本。

### 報表識別、原文與排程

| 實際表名 | 鍵與欄位 |
| --- | --- |
| `market_data_sources` | 主鍵 `source_id`。`origin` 為來源站點，`license_status` 為授權審核狀態，預設 `pending`。 |
| `market_data_series` | 主鍵 `report_key`，`source_id` 連來源。`dataset, market, period, segment` 為唯一組合。`current_revision` 指向目前有效版，可能為 `NULL`。 |
| `market_data_snapshots` | 主鍵 `report_key, revision`，同報表 `raw_sha256` 唯一。`raw_path` 為服務主機原文路徑，`source_metadata` 是 JSON，保存來源網址、欄位、單位、驗證資訊與可得時間證據（如有）。`first_seen_at` 為首次取得，`imported_at` 為入庫，`published_at` 為已核實公告時間，`available_at` 為已核實完整版本的可得時間。`row_count` 為該版本報表明細列數，季報以公司列計。 |
| `market_data_ingestion_runs` | 主鍵 `run_id, report_key`。`raw_sha256`、`finished_at`、`status`、`row_count`、`flagged_rows`、`error_code` 記錄單次報表處理結果。 |
| `market_data_checkpoints` | 主鍵 `report_key`，`dataset, market, period, segment` 亦唯一。`last_status`、`last_attempt_at`、`last_error` 記錄最近嘗試，`last_success_at` 記錄最近成功，`accepted_raw_sha256` 指向接受的內容，`coverage_verified` 表示覆蓋清單核驗結果。 |

### 明細表與單位

| 資料集與實際表名 | 明細識別與欄位 |
| --- | --- |
| `institutional_stock` → `market_data_institutional_stock_daily` | `stock_code` 是版本內主鍵的一部分，`stock_name` 為公司名。`foreign_net_shares_excluding_foreign_dealers` 外資及陸資淨額（排除外資自營商）、`investment_trust_net_shares` 投信淨額、`dealer_net_shares` 自營商淨額，單位 `shares`（股）。 |
| `institutional_market` → `market_data_institutional_market_daily` | 以 `institution_type` 區分法人或合計列。`buy_amount`、`sell_amount`、`net_amount` 為官方買進、賣出及淨額，單位 `TWD`（元）。`net_difference_flag` 和 `net_difference_twd` 記錄差額。 |
| `margin` → `market_data_margin_stock_daily` | `stock_code`、`stock_name`。`financing_previous_balance`、`financing_balance` 是前日及當日融資餘額，`short_previous_balance`、`short_balance` 為前日及當日融券餘額，單位 `lots`（張）。 |
| `margin_market` → `market_data_margin_market_daily` | 以 `measure` 區分 `financing_lots`、`short_lots`、`financing_amount`。`previous_balance`、`balance` 是前日及當日餘額，`balance_unit` 為 `lots`、`trading_units`（上市官方統計）或 `TWD_thousand`。上櫃金額另存 `segment=amount`，官方看板只提供當日餘額，該列 `previous_balance=NULL`；不可當成 0。 |
| `revenue` → `market_data_revenue_monthly` | `stock_code`、`stock_name`。`revenue`、`previous_month_revenue`、`previous_year_same_month_revenue`、`year_to_date_revenue`、`previous_year_to_date_revenue` 分別為本月、上月、去年同月、本年累計、去年同期累計，單位 `TWD_thousand`。`mom_percent`、`yoy_percent`、`year_to_date_yoy_percent` 分別為月增率、年增率、累計年增率，單位 `percent`。`source_note` 為原始備註，`consolidation_scope` 未核實時為 `NULL`。 |
| `income`、`balance` → `market_data_financial_statements` | 表頭包含 `stock_code`、`stock_name`、`fiscal_year`、`fiscal_quarter`、`statement_type`、`industry_schema`、`consolidation_scope`、`period_type`。`industry_schema` 為 `ci/basi/bd/fh/ins/mim`，一般業沿用空 `segment`，其他產業 `segment` 等於分類碼。`consolidation_scope` 未核實時為 `NULL`。損益表為 `income_statement`／`year_to_date`，資產負債表為 `balance_sheet`／`point_in_time`。 |
| 季報科目 → `market_data_financial_facts` | 以 `report_key, revision, stock_code, source_label` 識別科目。`source_label` 保留官方原始欄名，`standard_code` 尚未對應時為 `NULL`。`amount` 為科目值，`unit` 逐項保存 `TWD_thousand`、`TWD/share`（每股金額）或 `shares`（股數）。官方空白表頭以「未命名欄位（原始第N欄）」保留原始位置，單位為 `unknown`，不供數值選股使用。 |

### 讀取與轉換

- 金額、數量和比率採 `DECIMAL(38,12)`。JSON 業務數值用十進位字串，可能帶尾端零，例如 `"10.250000000000"`。計算請用 Decimal 或同等十進位型別。`percent` 的 `10.25` 代表 10.25%，`TWD_thousand` 乘 1,000 後才是元。`null` 保留為未知。
- 交易日 `YYYY-MM-DD`、營收 `YYYY-MM`、季報 `YYYY-Qn`，均為西元期別。時間戳存為 UTC `DATETIME(6)`，API 回 ISO 8601。股票代號用字串，例如 `"0050"`。
- `scope` 是資料來源的統計範圍，來自 DB 的 `segment`。上櫃法人有 `stocks`、`securities`；上市法人用 `published`。上櫃市場資券的 `amount` 屬額外來源。月營收在 OpenAPI 模式以 `segment=''` 保存單一彙總，舊匯入可能另有 `0` 本國、`1` 外國的分段；同月同股重疊時先核對來源與範圍。
- 市場法人差額為 `buy_amount - sell_amount - net_amount`。官方淨額原樣保存，非零差額的絕對值在 10 元以內（含 10 元）時標記 `net_difference_flag=1`，零差額為 `0`；超過 10 元的報表無法通過檢核。法人合計列與分類列可能同時出現，讀取指定分類或合計列，避免重複加總。
- Q3 損益和基本 EPS 是 1～9 月累計；資產與負債是 9 月底餘額。跨季比較時保留 `period_type`。API 季報的 `values` 和 `unit` 以原始科目名稱為鍵。
- 同一報表同雜湊重跑時沿用既有版本。較新的報表若掉了原有效版已有的公司列，會保留原有效版供查詢。`is_complete=true` 需要進度表的覆蓋驗證通過，且其接受雜湊與查到的版本一致；它與有值、資料新鮮度、歷史可得時間是不同指標。

需要直接核對 MySQL 時，依 `report_key + current_revision` 讀有效版。以下是上櫃市場法人查詢範例。

```sql
SELECT s.market, s.period, s.segment, s.current_revision,
       d.institution_type, d.buy_amount, d.sell_amount, d.net_amount,
       d.net_difference_flag, d.net_difference_twd,
       p.published_at, p.available_at, p.imported_at
FROM market_data_series AS s
JOIN market_data_snapshots AS p
  ON p.report_key = s.report_key AND p.revision = s.current_revision
JOIN market_data_institutional_market_daily AS d
  ON d.report_key = p.report_key AND d.revision = p.revision
WHERE s.dataset = 'institutional_market'
  AND s.market = 'TPEx' AND s.segment = 'stocks'
  AND s.period = '2026-11-12'
ORDER BY d.institution_type;
```

## 3. 私有 API 合約

### 啟用與首次驗收

在提供 API 的環境注入下列設定。Token 必須至少 24 字元，由部署端產生並私下交付給 anti 後端。修改後重啟 FastAPI，路由在應用程式啟動時掛載。P5 報表、`fields`、`screen`、`as-of`、`backtest` 可獨立於 Ollama 使用；只有 `rule-draft` 需要可用的 Ollama 模型。另有需要時依 [Ollama 設定](V3_AI_RULES.md) 設定 `OLLAMA_ENABLED`、`OLLAMA_BASE_URL`、`OLLAMA_RULE_MODEL`。

```dotenv
CAPITAL_MARKET_DATA_API_ENABLED=true
CAPITAL_MARKET_DATA_API_TOKEN=<用部署祕密取代>
MYSQL_HOST=127.0.0.1
MYSQL_PORT=3306
MYSQL_USER=<資料庫帳號>
MYSQL_PASSWORD=<資料庫密碼>
MYSQL_DATABASE=capital_stock_analysis
```

專案啟動與套件安裝見[根目錄 README](../README.md#本機安裝與啟動)。同機基址可用 `http://127.0.0.1:8000`；跨機由部署端提供受存取控制的 HTTPS 基址。anti 後端在環境中注入 `MARKET_DATA_API_BASE_URL` 與 `CAPITAL_MARKET_DATA_API_TOKEN`，再執行下列 PowerShell。所有請求都帶 `Authorization: Bearer <token>`。

```powershell
$base = $env:MARKET_DATA_API_BASE_URL.TrimEnd('/')
$headers = @{ Authorization = "Bearer $env:CAPITAL_MARKET_DATA_API_TOKEN" }
Invoke-RestMethod "$base/api/v1/market-data/fields" -Headers $headers
Invoke-RestMethod "$base/api/v1/data/status?limit=50" -Headers $headers
Invoke-RestMethod "$base/api/v1/stocks/2330/revenue?market=TWSE&months=1&through=2026-10" -Headers $headers
```

### 報表與狀態

| 方法與完整路徑 | 查詢參數與結果 |
| --- | --- |
| `GET /api/v1/stocks/{code}/institutional` | `start`、`end` 必填，`market` 選填。個股三大法人股數。 |
| `GET /api/v1/markets/{market}/institutional` | `start`、`end` 必填。TPEx 必填 `scope=stocks` 或 `scope=securities`；TWSE 可省略 `scope`，或使用 `published`。 |
| `GET /api/v1/stocks/{code}/margin` | `start`、`end` 必填，`market` 選填。個股融資、融券餘額。 |
| `GET /api/v1/markets/{market}/margin` | `start`、`end` 必填。以回傳的 `measure` 和 `unit` 分辨張數與金額。 |
| `GET /api/v1/stocks/{code}/revenue` | `months` 預設 12、範圍 1–60；`through=YYYY-MM` 指定最後一月；可選 `market`。省略 `through` 時從該股最近入庫月往回查，查無任何入庫月份時以台北時間的上個月為末月。 |
| `GET /api/v1/stocks/{code}/financials` | 必填 `year`（西元）、`quarter`（1–4）、`statement=income_statement` 或 `balance_sheet`；可選 `market`。 |
| `GET /api/v1/data/status` | 回傳報表級進度，含 `dataset`、`market`、`period`、`scope`、`status`、`last_attempt_at`、`last_success_at`、`revision`、`is_complete`。以成功時間及期別判斷新鮮度。 |

- `market` 接受 `TWSE`、`TPEx` 或 `TPEX`，回應以 `TPEx` 表示上櫃。省略個股查詢的 `market` 時會查符合代號的資料；串接已知市場的股票時可傳入市場，以免跨掛牌時期混用。代號可為 4–6 位數字，或 5 位數字接一個大寫英文字母。
- 日報 `start`、`end` 皆為 `YYYY-MM-DD`，含起訖，最多 366 個日曆日。這是查詢上限。實際涵蓋期別以入庫資料為準。
- 以上 GET 報表及狀態支援 `limit`（預設 50、最大 100）、`offset`（預設 0、最大 5,000），以 `next_offset` 繼續分頁。先按期別由新到舊排；同一期別可能有多筆分類、範圍或衡量方式。
- 報表 JSON 外層有 `data`、`period: {start, end}`、`source`（來源陣列）、`unit`（當頁同單位映射時提供）、`published_at`、`last_updated_at`、`is_complete` 和分頁。每筆有 `market`、`period`、`scope`、`revision`、`source: {id, url}`、`unit`、`values`、`published_at`、`available_at`、`last_updated_at`、`is_complete`，以及明細識別欄位。報表更新時間是入庫時間。空陣列是有效的 HTTP 200，應顯示該條件無資料。

下列為上櫃市場法人單筆回應示意，數字為範例。

```json
{
  "market": "TPEx",
  "period": "2026-11-12",
  "scope": "stocks",
  "revision": 1,
  "institution_type": "投信",
  "values": {"buy_amount": "3200", "sell_amount": "1500", "net_amount": "1699"},
  "unit": {"buy_amount": "TWD", "sell_amount": "TWD", "net_amount": "TWD"},
  "net_difference_flag": true,
  "net_difference_twd": "1",
  "source": {"id": "institutional_market:TPEx:stocks", "url": "https://www.tpex.org.tw/openapi/v1/tpex_3insti_summary"},
  "published_at": null,
  "available_at": null,
  "last_updated_at": "2026-11-12T15:11:00+00:00",
  "is_complete": false
}
```

### P6 選股與時點查詢

| 方法與完整路徑 | 輸入與回傳 |
| --- | --- |
| `GET /api/v1/market-data/fields` | 欄位、型別、單位、運算子及 `backtest_fields`。anti 可用它產生欄位選單及驗證規則。 |
| `POST /api/v1/market-data/rule-draft` | JSON 傳 `text` 及可選 `history_interval`。回傳規則草稿或待澄清內容，`requires_confirmation=true`。Ollama 接收條件文字與欄位定義，確認後由呼叫端另送 `screen`。 |
| `POST /api/v1/market-data/screen` | JSON 必填 `market`、`symbols`（1–100 個）與 `rule`，規則至少用一個籌碼或基本面欄位。技術條件可選 `history_interval` 為 `day`、`week` 或 `month`，`history_bars` 預設 360、範圍 2–600，`candle_table` 只接受 `candles`。回傳 `matched_count`、`results[]`，附每股判斷與籌碼基本面輸入證據。 |
| `GET /api/v1/market-data/as-of` | 必填 `dataset`、`market`、帶時區的 `as_of`、`start`、`end`。個股資料必填 `stock_code`；市場資料按市場查。市場法人可傳對應 `scope`，省略時 TPEx 用 `stocks`、TWSE 用 `published`；上櫃市場資券可指定 `amount`。支援相同分頁，範圍上限為 366 日、60 月或 20 季。 |
| `POST /api/v1/market-data/backtest` | 在 `market`、`symbols`、`rule` 外加 `as_of` 陣列，1–60 個嚴格遞增的過去時點，每次最多 200 個股票與時點組合。只接受籌碼和基本面欄位，且至少一個個股欄位。回傳 `decision_count`、`matched_count`、`insufficient_data_count` 及逐時點、逐股判斷。 |

P6 規則欄位與原始報表欄名各自使用獨立名稱。可用 `/fields` 取得欄位、型別與運算子，或對照[欄位映射](../app/rules/fields.py)。

| 規則使用的資料 | 規則欄位 |
| --- | --- |
| 個股法人（股） | `foreign_net_shares`、`investment_trust_net_shares`、`dealer_net_shares` |
| 個股資券餘額（張） | `financing_balance_lots`、`short_balance_lots` |
| 市場法人淨額（元）、市場融資金額（千元） | `market_institutional_net_twd`、`market_financing_thousand_twd` |
| 月營收（千元）、年增率（%） | `monthly_revenue_thousand_twd`、`revenue_yoy_percent` |
| 累計營業收入（千元）、累計基本 EPS（元／股） | `operating_revenue_ytd_thousand_twd`、`basic_eps_ytd` |
| 期末總資產及總負債（千元） | `total_assets_thousand_twd`、`total_liabilities_thousand_twd` |

用月營收年增率測試 `screen`。這項可使用首批上市月營收資料。

```powershell
$rule = @{
    market = 'TWSE'
    symbols = @('2330')
    rule = @{ field = 'revenue_yoy_percent'; operator = '>='; value = 10 }
} | ConvertTo-Json -Depth 8
Invoke-RestMethod "$base/api/v1/market-data/screen" -Method Post -Headers $headers -ContentType 'application/json' -Body $rule
```

`screen` 以指定市場的有效商品主檔核對股票。合用技術欄位時，既有 K 線服務須提供可用的完整日／週／月 K。日報查最近 14 個日曆日，月營收與季報各回看最近 3 個已結束的期別，實際採用期別記在 `inputs`。上櫃 `market_financing_thousand_twd` 需金額來源，現有張數資料無法填入該欄。UI 可依 `status` 顯示符合、不符合、資料不足或代號不在指定市場，保留 `missing_market_fields` 與 `inputs` 供除錯。

嚴格時點查詢採 `available_at <= as_of` 的版本，未核實可得時間的資料會被排除。`as_of` 不可在未來，URL 中時區的 `+` 需編碼為 `%2B`，或直接使用 UTC `Z`。季末、公告日期、首次抓取與入庫時間各有不同意義。只有核實完整報表版本可得時間後，才透過[證據登錄流程](MARKET_DATA_P6.md#核實報表可得時間)寫入。歷史重播回傳規則判斷，交易成交與報酬計算需由競賽端另行處理。

### HTTP 狀態處理

| HTTP | anti 後端處理 |
| --- | --- |
| `200` | 正常處理。查無報表時保留 `data: []`；結果中的未知欄位保留 `null`。 |
| `401` | 核對 Bearer Token 與部署環境。 |
| `404` | 核對基址、路徑、部署版本及 API 開關。 |
| `409` | P6 規則解析、選股或重播有工作進行中，稍後再送。 |
| `422` | 核對市場、期別、規則、範圍、時區或分頁參數。 |
| `429` | 私有 API 每程序共用每分鐘 60 次額度，按 `Retry-After`（目前 60 秒）等待。 |
| `503` | 檢查 API Token 設定、MySQL 或 Ollama（規則草稿）。草稿呼叫也可能遇到模型錯誤或逾時。 |

P5 當前報表和最近營收期別查詢有約 5 秒的程序內快取，回應帶 `Cache-Control: private, no-store`。API 端使用唯讀查詢。可另配最小權限資料庫帳號；P6 當前選股若共用該帳號，需要能讀商品主檔，混合技術欄位時也需要 K 線與品質檢查所用表格。

## 4. Windows 每日抓取排程

任務名稱為 `Capital Market Data Reports`。本機檢查為 `Ready`、`Interactive`、15 個每日觸發點，執行帳號需有登入工作階段。觸發時間是台北時間，來源資料實際發布時間由交易所決定。任務透過 Python 檢查是否在適用的日子與時段，並獨立寫入 MySQL。

| 台北觸發時間 | 適用日期與工作 |
| --- | --- |
| 09:00、09:05、09:10 | 交易日，補查上一交易日未完成的籌碼。最新介面已改為其他期別時會拒收。 |
| 18:00、18:05、18:10 | 交易日，盤後查當日籌碼。 |
| 20:00、20:05、20:10 | 交易日繼續查尚未完成的當日籌碼。每月 1–15 日及最後一個**日曆日**查上月營收，含例假日。月底查更正，現行 OpenAPI 只取最新候選月份。 |
| 21:00、21:05、21:10 | 季報公告窗口每日查各適用產業損益表與資產負債表，含例假日。目前單一期別共 16 個產業報表工作。 |
| 22:00、22:05、22:10 | 交易日重查當日籌碼，上市個股與市場法人、資券另查前 5 個交易日的更正。上櫃 OpenAPI 每個資料集只選最新候選期別。 |

- 季報窗口由季末隔天起，至截止日隔天再查一次。程式預設 Q1、Q3 季末加 60 天，Q2 為 8/31，Q4 為次年 3/31。遇週末或設定的申報休假日順延，可用日曆的 `financial_deadlines` 覆寫；2026-Q3 的預設檢查到 2026-12-01。這些是市場抓取窗口，個別公司的申報日以來源公告為準。
- 每小時的 :05、:10 是額外觸發點。已有相同報表的同小時嘗試紀錄時會跳過，暫時性網路錯誤或 5xx 由抓取程式做有退避的有限重試，未完成者可由下一時段接續。單一任務避免重疊，資料抓取請求間隔至少 1 秒。收到 401、403、429 或判定為封鎖頁時停用該主機的後續抓取，檢查阻擋紀錄再處理。
- 交易日以證交所年度開休市資料、已審核快照與臨時休市補充資料判定。開放日曆成功抓取後快取 24 小時。缺少年份或交易日仍待核對時，日報延後並記錄原因。[年度開休市 API](https://openapi.twse.com.tw/v1/holidaySchedule/holidaySchedule)

在新環境先預覽排程。從專案根目錄執行，確認輸出後加 `-Install` 才會註冊。同名任務已存在時，先確認既有任務設定。

```powershell
.\scripts\Register-MarketDataTask.ps1 -OpenData -Calendar .\data\stock_market_holidays.json -Database capital_stock_analysis -Interval 1
Get-ScheduledTaskInfo -TaskName 'Capital Market Data Reports' |
    Select-Object LastRunTime, NextRunTime, LastTaskResult
Get-Content .\output\market_data_task\latest.log -Tail 20
```

補查最新仍可取得的報表，可先移除下例中的 `--run --live --apply-mysql --confirm-database capital_stock_analysis` 預覽工作，再執行正式命令。下例指定首批上櫃日期以展示參數格式，實際補跑請換成官方目前仍供應的期別。歷史匯入與來源清單範例見[排程與手動補跑](implementation_plan.md#p3-排程與手動補跑)。

```powershell
.\.venv\Scripts\python.exe -B -X utf8 -m scripts.run_market_data manual --group daily --period 2026-11-12 --market TPEx --open-data --interval 1 --run --live --apply-mysql --confirm-database capital_stock_analysis
```

`output/market_data_task/latest.log` 是最後一次排程輸出。個別報表結果保存在 `tests/output/market_data_p345/mysql_runs/<run_id>.json`，原文位於 `tests/output/market_data_p345/live/<run>/raw/`。排程 exit 0 也可能是該時段沒有工作；以 `selected_reports`、`pending_or_errors`、`deferred` 和 `GET /api/v1/data/status` 核對。原文用於追溯版本與雜湊，隨正式備份一起保管。

## 5. 競賽接入順序與交付內容

1. 取得含本 README 的程式版本與 SQL，確認部署環境能讀取有資料的 MySQL。若由競賽方獨立部署，空資料庫要先執行 DDL 並準備匯入資料或啟用自己的排程。
2. 在受控網路啟用私有 API，將基址及 Token 交給 anti 後端。在 Swagger `/docs` 或呼叫 `fields`、`data/status` 驗證路由及資料庫，再用 2330 的 2026-10 月營收確認一筆有值的資料。
3. UI 顯示市場、期別、單位與資料狀態。上櫃市場法人查 `scope=stocks`；以 `measure` 區分市場資券張數和金額。對 `null`、`data: []`、`is_complete: false`、資料時間過舊給明確提示。
4. 選股結果保留 `inputs` 的期別、來源與版本。若要做競賽歷史驗證，先以 `as-of` 檢查當時有已核實版本，再執行 `backtest`。首批資料可用於即時查詢驗收，歷史覆蓋依已登錄證據累積。
5. Token、MySQL 密碼、本機 `.env`、資料庫備份與官方原文快取由部署端保管。競賽需展示來源資料時，保留 API 的 `source` 和期別，公開展示或再散布前依各來源的授權條款確認。籌碼與基本面報表來源、群益大盤指數和個股 K 線使用不同抓取程序，可有不同更新時點。[TWSE OpenAPI](https://openapi.twse.com.tw/) · [TPEx OpenAPI](https://www.tpex.org.tw/openapi/) · [政府資料開放授權條款](https://data.gov.tw/license)
