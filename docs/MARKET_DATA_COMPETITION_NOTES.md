# 玉山 AI 競賽籌碼資料串接補充

本文記錄 2026-11-16 初次複核及後續補充，時間為台北時間。涵蓋 anti 提出的八項問題。API、DB 欄位與現行排程見[籌碼與基本面串接 README](README_MARKET_DATA_INTEGRATION.md)。

後續已將上市大盤的三大法人及融資融券納入既有排程，由證交所的帶日期網站報表分別取得。交易日 18:00 首查、20:00 補查、22:00 核對當日及前 5 個交易日。2026-11-17 已核對正式 MySQL，上市、上櫃的個股及大盤籌碼均已補到 09/16 至 11/16 共 39 個交易日，另外各有 60 個月營收與各 20 季的一般業損益表、資產負債表。下文的缺期是初次複核的狀態，最新期別及範圍以[串接 README](README_MARKET_DATA_INTEGRATION.md#1-目前可串接的範圍)為準。

## 正式庫與當日排程

唯讀 MySQL 查到 18 份有效報表、11,155 筆有效版明細，含歷史修訂為 36 個快照版本。18 筆 checkpoint 都是 `promoted`、`coverage_verified=0`，36 版的 `published_at` 與 `available_at` 都為 `NULL`。11/16 約 22:00 的排程更新當天四份上櫃籌碼。

| 資料 | 已核對的範圍 |
| --- | --- |
| 上櫃籌碼 | 11/12、11/13、11/16。11/16 個股法人 908 列、市場法人 8 列、個股資券 923 列、市場資券 2 列。 |
| 上市籌碼 | 正式庫沒有有效的 TWSE 個股或市場法人、資券報表。2330 也沒有個股法人或資券明細。 |
| 10 月營收 | 上市 1,076 列、上櫃 897 列。 |
| 2026-Q3 一般業季報 | 上市 1,001 家、上櫃 841 家，各有損益表及資產負債表。 |

競賽「上市 1 檔、上櫃 49 檔、營收 139/150」為 anti 端回報，本工作區沒有競賽 150 檔清單。「上市 1 檔」無法由有效 TWSE 籌碼報表重現，需核對決策端的資料來源、市場映射和快取。競賽驗收應以 `market + stock_code` 加上資料集、期別逐檔交叉比對，分開計數有明細列與有指定欄位值。

## 4. 上市籌碼來源與接入步驟

11/16 向官方查當日報表，證交所網站的三個 JSON 端點都回 `stat=OK` 與 `date=20261116`。同日的證交所 OpenAPI 規格列有 `MI_MARGN`，未列 `T86`、`BFI82U`。網站報表與 OpenAPI 目錄是兩套介面。

| 資料 | 已驗證的官方入口 | 11/16 驗證 |
| --- | --- | --- |
| 上市個股法人 | `www.twse.com.tw/rwd/zh/fund/T86?date=YYYYMMDD&selectType=ALLBUT0999&response=json` | 1,352 列來源明細，回應自帶日期。 |
| 上市市場法人 | `www.twse.com.tw/rwd/zh/fund/BFI82U?dayDate=YYYYMMDD&type=day&response=json` | 6 列來源明細，回應自帶日期。 |
| 上市個股與市場資券 | `www.twse.com.tw/rwd/zh/marginTrading/MI_MARGN?date=YYYYMMDD&selectType=ALL&response=json` | 有日期，1,309 列個股與 3 列市場信用交易統計。 |
| 上市個股資券 OpenAPI | `openapi.twse.com.tw/v1/exchangeReport/MI_MARGN` | 1,309 列個股，有前日及今日餘額。無交易日期欄及市場信用交易統計。 |

官方入口見 [TWSE OpenAPI 規格](https://openapi.twse.com.tw/v1/swagger.json) · [個股法人](https://www.twse.com.tw/zh/trading/foreign/t86.html) · [市場法人](https://www.twse.com.tw/zh/trading/foreign/bfi82u.html) · [融資融券](https://www.twse.com.tw/zh/trading/margin/mi-margn.html)

初次複核時，Windows 任務的 `--open-data` 清單只納入上櫃籌碼。11/19 已將帶日期的證交所網站 JSON 納入上市個股與大盤四類籌碼，並補齊上市個股缺少的 11/17、11/18。下列網站模式另供自訂來源及覆蓋清單使用。[抓取與解析](../scripts/collect_market_history.py) · [來源設定](../scripts/market_data_openapi.py)

1. **來源允許清單**是在抓取主機上自備的 JSON。依資料來源確認使用範圍後，把來源 ID 寫入，例如 `output/market_data_manifests/approved_sources.local.json`，路徑可自訂，傳給 `--approved-sources`。尾端冒號表示空範圍。這個檔案是程式的抓取設定。
2. **覆蓋清單**用第 6 節格式準備，傳給 `--coverage`。**交易日曆**也要涵蓋補跑日期。本機既有 `data/stock_market_holidays.json` 截至 10/26，直接用它預覽 11/16 的網站來源會報 `trading_calendar_coverage_required`。開放介面模式有獨立的年度日曆更新。網站來源可用已核實年度快照執行 `manage_stock_market_holidays build --as-of 2026-11-16` 重建預設合併檔，或指定一份已更新的合併日曆。[休市名單管理](../scripts/manage_stock_market_holidays.py)
3. 上市個股與大盤一起跑時，先用下方預覽確認四種上市工作。實際補跑在預覽參數後加入 `--run --live --approved-sources <來源清單> --coverage <覆蓋清單> --interval 1 --apply-mysql --confirm-database capital_stock_analysis`。只補上市大盤時可加 `--open-data`，走既有排程來源與固定分類檢查。
4. 既有**歷史快取**位於 `tests/output/history_20261105/`，含 `jobs.json`、`raw/<請求鍵>.json`、`raw/<請求鍵>.bin`。上市個股／市場法人與個股資券各有 38 個交易日（09/07–11/04）。`--run` 離線重播預設寫 SQLite，正式回填另需 MySQL 選項。11/05 起的上市大盤已由可按日查詢的網站報表補入；個股報表可用相同日期範圍另核對。[離線分段回填](implementation_plan.md#p4-已驗證快取的分段回填)

```json
[
  "institutional_stock:TWSE:",
  "institutional_market:TWSE:published",
  "margin:TWSE:",
  "margin_market:TWSE:"
]
```

下例的第一個命令會更新本機日曆檔及日曆報告。第二個命令只預覽。若已有涵蓋該日的合併檔，可跳過第一個命令並指定現有路徑。

```powershell
.\.venv\Scripts\python.exe -B -X utf8 -m scripts.manage_stock_market_holidays build --as-of 2026-11-16
$calendar = '.\data\stock_market_holidays.json'
.\.venv\Scripts\python.exe -B -X utf8 -m scripts.run_market_data manual --group daily --period 2026-11-16 --market TWSE --calendar $calendar
```

## 5. 報表可得時間

目前是**人工核對證據，另用工具批次登錄**。每日抓取保存 `first_seen_at`、`imported_at`、來源、原文與雜湊。交易日期、出表日、抓取時間各有用途。日常排程沒有為每個版本驗證官方公告時刻的步驟，`published_at`、`available_at` 因此保持未知。嚴格 `/as-of` 會排除未核實版本，目前回空；嚴格 `/backtest` 會回資料不足。

1. 在 MySQL 找 `report_key + revision + raw_sha256` 對應的原文。
2. 取得能證明該完整版本可得時間的官方證據，於 `availability.local.json` 每個版本填入 `report_key`、`revision`、`raw_sha256`、具時區的 `available_at`、官方 HTTPS `availability_url`。另有公告發布證據時，成對填 `published_at` 與 `announcement_url`。
3. 工具預覽驗證格式，正式登錄核對該版雜湊及時間衝突。工具驗證網址格式，官方內容與時間的證明需要人工核對。[登錄命令與規則](MARKET_DATA_P6.md#核實報表可得時間)

如競賽接受從「本系統首次可證明觀測到完整原文」起重播，可以另定即時擷取的時間證據規則，再自動登錄。以此口徑，11/16 晚間才取得的版本，只能自其可證明的觀測時刻起使用。過去首次觀測前的公告時間仍須有證據。這項自動登錄尚未上線。

## 6. 覆蓋清單與 is_complete

`--coverage` 接收 JSON 物件，鍵是 `report_key`，值為該日、該市場和範圍應有的非空、無重複字串陣列。個股報表用股票代號，市場法人用官方列標籤。以下只示意格式，正式檔要填完整的官方報表預期列。

```json
{
  "institutional_stock_TWSE_2026-11-16": ["2330", "2317", "2454"],
  "institutional_market_TWSE_2026-11-16": ["投信", "合計"],
  "margin_TWSE_2026-11-16": ["2330", "2317", "2454"]
}
```

- 正式清單依官方報表適用範圍與當日資格建立。例如個股資券適用有信用交易資格的標的。以獨立名單或已核對官方報表建立預期列，才能檢查匯入是否漏列。
- 程式檢查所有預期列均存在，允許來源額外列。程式無法從清單辨識其是否代表全市場。日報缺必要列時記 `pending`；季報可先入庫有效部分。上市市場資券用固定三項，上櫃市場資券張數沿用同日上櫃個股資券名單，另接的上櫃金額用固定 `financing_amount`。
- `is_complete=true` 要求覆蓋清單通過且 checkpoint 接受雜湊等於有效快照雜湊。正式報表按官方應有列核對，競賽 150 檔另算覆蓋率。`is_complete=false` 的報表可含有值的資料，使用時保留狀態、期別和來源。[覆蓋驗證實作](../scripts/market_data_workflow.py)

## 7. 市場融資金額與券資比

2026-11-20 更新：上櫃金額已納入正式 `--open-data` 排程並寫入 MySQL，涵蓋 10/5～11/19 共 31 個交易日；9/16～10/2 的 11 日仍缺每日金額來源。下文「本次僅讀取驗證」為 11/16 當時狀態。金融業季報也已新增入庫，期別、個股最新季缺值、現行選股欄位限制及可重跑命令見[補充驗收](MARKET_DATA_SUPPLEMENT_ACCEPTANCE.md)。

11/16 上櫃 923 列資券彙總得融資 **2,119,010 張**與融券 **39,209 張**，`value_basis=sum_of_published_stock_balances`。兩項張數與櫃買中心看板相符。看板 `https://info.tpex.org.tw/api/mktInfo` 回傳的同日 `marginPurchaseValue` 是 **167,733,050 千元**，本次僅讀取驗證，正式庫仍只有張數。

現有上櫃金額解析讀 `marginPurchaseValue`。看板只有 `MM/DD`，所以需要近期、帶完整日期的官方個股資券報表，再雙重核對同日融資及融券張數。成功存為 `margin_market`、`scope=amount`、`measure=financing_amount`、`unit=TWD_thousand`，`previous_balance` 可空。網站模式的允許清單須含 `margin_market:TPEx:amount` 和 `margin_market:TPEx:`，覆蓋清單須有同日 `margin_TPEx_YYYY-MM-DD`。上市對應金額取自有日期的 `MI_MARGN` 網站報表「信用交易統計」。[上櫃金額驗證程式](../scripts/stage_market_data.py) · [櫃買市場訊息中心](https://info.tpex.org.tw/IIH/zh/) · [證交所信用交易統計](https://www.twse.com.tw/exchangeReport/MI_MARGN?date=20261116&response=html)

券資比若由 anti 端計算，使用同市場、日期與口徑的 `融券餘額張數 / 融資餘額張數 × 100%`。分母為零或任一缺值時回未知。信用交易維持率需要信用帳戶或適用的官方彙總，現行報表沒有這項欄位。

## 8. 法人分類與單位

| 串接欄位 | 定義 |
| --- | --- |
| `foreign_net_shares_excluding_foreign_dealers` | 外資及陸資淨股數，排除外資自營商。P6 的 `foreign_net_shares` 直接讀同欄。 |
| `investment_trust_net_shares` | 個股投信淨股數。 |
| `dealer_net_shares` | 取官方個股自營商合計，包含自行買賣與避險。官方附註指出外資自營商交易已計入自營商，另列供辨識，加總時避免重複計入。個股子分類保存於來源原文。 |
| `institutional_market` | 保留官方分類及合計，單位元。三大法人總淨額用 TPEx `stocks` 的 `三大法人合計*` 或 TWSE `published` 的 `合計`。外資金額須指定外資列及是否含外資自營商。 |

11/16 上櫃 OpenAPI 原文的 908 列都符合「外陸資排除外資自營商＋投信＋自營商」等於官方三大法人合計股數。該日外資自營商均為零，其計入口徑以官方附註為準。個股股數與市場金額有各自的來源和範圍。D-Plan 證據應保留資料集、市場、交易日、官方列名、單位、來源及版本或取得時間。[上市個股原始欄位](https://www.twse.com.tw/fund/T86?date=20261113&response=html) · [上市市場報表附註](https://www.twse.com.tw/fund/BFI82U?response=html&type=day) · [上櫃合計口徑](https://www.tpex.org.tw/zh-tw/mainboard/trading/major-institutional/detail/day.html)

## 1–3. fundaiagent 的決策介面

工作區未包含 `fundaiagent` 的 `agent_llm.py`、`validator.py` 及 `data_loader.py`。以下依 anti 轉述釐清介面，實際輸出與控制流程仍須在決策端驗證。

1. **external_macro 結構。** 若 Prompt 只示範 `null`，應明定欄位與個別證據。外資現貨與三大法人現貨各自記錄。建議內部保留 `TWD`。現有鍵 `foreign_net_buy_billion_ntd` 的 `billion` 通常是十億，中文「億」是 1 億。沿用該鍵前請確認程式除數和顯示單位。由程式按每項指標驗證日期、範圍、數值、來源後生成對應證據，避免單一缺值影響其餘已核實指標。
2. **正文驗證。** 測試三大法人與外資、買超與賣超、空單與淨空單，以及 `100,870`、`億`、`萬口` 等格式。正則只辨識候選數字，還要核對日、市場、期貨契約、方向和單位。期貨空單總量、淨空單、交易量是不同指標。`O5` 及 `S5/S6/S7` 的觸發方式需以該端實際測試確認。
3. **融資融券。** 決策端可用本庫的個股／市場餘額、單位及期別。融資增減採同交易日、同一來源與衡量的 `balance - previous_balance`，缺前值就保持未知。券資比用第 7 節公式，維持率需另有來源。

`market_data_*` 目前未提供外資臺股期貨未平倉與美元匯率。期貨應核對期交所的契約與法人類別；匯率可核對央行公布的銀行間收盤價，單位為新台幣／美元。Gemini 聯網可協助定位原始報表，來源可核對到的內容決定該筆是否可作證據。[期交所三大法人](https://www.taifex.com.tw/cht/3/futContractsDateExcel) · [央行每日匯率](https://www.cbc.gov.tw/tw/lp-645-1-1-60.html)
