# 融資金額與各產業季報補充驗收

2026-11-20 台北時間複核。正式庫 `capital_stock_analysis`；最小測試使用隔離 SQLite。本文區分報表期別、個股有值及歷史時點證據。

## 1. 最小測試與正式回補

最小測試先取得官方原文，驗證後才寫 SQLite。10/5 上櫃市場融資金額為 `224173355` 千元，11/18 為 `157222849` 千元。兩日都與有完整日期的官方個股報表核對融資、融券總張數，再以官方看板的 `marginPurchaseValue` 取金額。官方前端標示「融資金額餘額(仟元)」。9/16 看板沒有該日，明確拒收。不能用個股張數乘當天股價推算融資本金。

官方來源：[市場訊息中心](https://info.tpex.org.tw/IIH/zh/)、[看板資料](https://info.tpex.org.tw/api/mktInfo)、[有完整日期的資券餘額表](https://www.tpex.org.tw/zh-tw/mainboard/trading/margin-trading/transactions.html)。另查[信用交易餘額概況表](https://www.tpex.org.tw/zh-tw/mainboard/trading/margin-trading/highlight.html)，其欄位是「本月平均融資餘額(元)」，不可替代每日餘額。

| 正式 MySQL 項目 | 驗收結果 |
| --- | --- |
| 上櫃市場融資金額 | 2026-10-05～11-19，31 個交易日。`segment=amount`、`measure=financing_amount`、`balance_unit=TWD_thousand`。來源未提供前日金額，`previous_balance=NULL`。 |
| 舊日金額缺期 | 09/16、09/17、09/18、09/21、09/22、09/23、09/24、09/29、09/30、10/01、10/02，共 11 日。來源窗口外且尚無核實的官方每日歷史金額來源，進度列為 `pending`。同日張數資料不受影響。 |
| 新增產業季報 | 240 個市場／產業／報表／期別組合，2021-Q4～2026-Q3，共 20 季；現行有效版新增產業公司列合計 1,656 筆，財報科目另外存。 |
| 最新金控限制 | 2026-Q3 官方彙總目前僅 `2886 兆豐金`；其他金控例如 `2881` 只有 19 季，最新 2026-Q2。期別存在不代表每家公司都已公布或被官方彙總收錄。 |

歷史補抓保留原始取得時間。此次 228 個舊期報表首次成為有效版；最新 12 個產業報表已在 11/19 的新版排程入庫，因此此次較早取得的測試原文存為歷史版本，沒有覆蓋較新的正式版。

最小測試及完整批次日誌位於本機 `tests/output/market_data_p345/probes/industry_min_b97757f9f05949e9b759683dfc61ad30/`：`minimum_test.json`、`financial_mysql_summary.json`、`margin-amount_mysql_summary.json`、各批 UUID JSON 與 `raw/`。原文及測試資料留在本機，文件不含連線憑證。

## 2. 金融業資料與 API

使用 MOPS 的 `ajax_t163sb04`（損益）、`ajax_t163sb05`（資產負債）歷史彙總。一般業沿用既有空 `segment`；新增產業以分類碼獨立分段，避免與舊資料重複計算。無須新增資料表或修改 SQL 欄位。

| 市場 | `industry_schema` | 產業 | 2026-Q3 每種報表的公司數 |
| --- | --- | --- | ---: |
| TWSE | `basi` | 銀行 | 10 |
| TWSE | `bd` | 證券期貨 | 3 |
| TWSE | `fh` | 金融控股 | 1 |
| TWSE | `ins` | 保險 | 5 |
| TWSE | `mim` | 異業 | 4 |
| TPEx | `bd` | 證券期貨 | 7 |

目前 TPEx 其他金融產業 OpenAPI 回傳空公司代號／空年季的占位列，不能當成公司資料入庫。實際官方歷史彙總只有一般業與證券期貨表，按其適用範圍處理。

`market_data_financial_statements.industry_schema` 保存類型；`market_data_financial_facts.source_label/amount/unit` 保存原科目、精確小數及逐欄單位。金額用千元、EPS 用元／股、股數用股。來源空白欄名以原始欄位序號保存，單位 `unknown`；不自創科目意義。銀行和金控的 `資產總額/負債總額/權益總額` 也會驗證會計恆等式，容許原表千元四捨五入差 2 千元，超過拒收。

P5 介面沿用 `GET /api/v1/stocks/{code}/financials?year=2026&quarter=3&statement=income_statement&market=TWSE`，仍需既有 Bearer Token。回應包含 `industry_schema`、`period_type`、`values` 及逐科目 `unit`。既有 dashboard 介面會讀到新增的公司與期別，不需要新增路由。正式運行中的以下本機查詢均 HTTP 200：

```text
/api/local/dashboard/market-data/2801?dataset=balance   -> 2026-Q3 / basi / 59 科目
/api/local/dashboard/market-data/2886?dataset=income    -> 2026-Q3 / fh / 20 科目
/api/local/dashboard/market-data/5864?dataset=income    -> 2026-Q3 / bd / 20 科目
```

跨產業會影響選股解讀。金控「淨收益」、銀行「利息淨收益」、證券業「收益」及一般業「營業收入」有不同意義，不能只統一欄名就排序。現有 P6/Ollama 仍只接受欄位白名單；`operating_revenue_ytd_thousand_twd` 精確讀「營業收入」，`basic_eps_ytd` 精確讀「基本每股盈餘（元）」，資產條件讀「資產總計」。新式保險表的「基本每股盈餘」以及銀行「資產總額」目前不會自動套入這些欄位，會取得未知值。新增原始財報與新增可執行選股因子是兩個獨立驗收項目；各產業專屬因子後續需明定計算及比較口徑。

## 3. 每日排程與正式載入

實際 Windows 任務 `Capital Market Data Reports` 使用 `scripts/Invoke-MarketDataTask.ps1`，執行本機 `.venv` 的 `-m scripts.run_market_data scheduled --run --live --apply-mysql --confirm-database capital_stock_analysis --open-data --interval 1 --limit 50`。仍採 09/18/20/21/22 時，各 :00/:05/:10 的 15 個觸發點；09 時補前一交易日，18 時首查，20 時補查，22 時核對當日及前五個交易日。上櫃融資金額納入這些籌碼工作。年度開休市日曆不變。

各產業季報在原有公告窗口每日 21 時檢查，含週末；Q3 預設至 12/1 補查。單一期別共 16 個報表工作，月初重查三季共 40 個工作，均小於批次上限 50；22 時日報計畫為 34 個工作。:05/:10 是補處理工作清單；同一時段已嘗試的工作會跳過，不能當作保證每份再試三遍。

11/19 的實際 21 時排程（`06b665a9-3f3d-4f60-9c97-ac2a8e725b61`）已寫入最新各產業報表，22 時（`75f5f54a-40e6-4704-83d5-47dd181b97cb`）已寫入 11/19 上櫃融資金額及前五日，日誌在 `tests/output/market_data_p345/mysql_runs/`。11/20 01 時左右再讀正式庫和實際 dashboard API 核對成功。註冊任務最近執行 11/19 22:10，結果碼 0，下次 11/20 09:00。排程每次啟動新 Python 程序，讀取目前檔案；本次沒有變更 API 路由或前端，因此既有 FastAPI 已能直接查到新資料。Windows 任務仍是 `Interactive`：電腦開機且執行帳號有登入工作階段才會運行。

驗證狀態：程式已修改；來源最小測試與相關 42 項回歸測試通過；正式 MySQL 與實際運行 API 已驗證；註冊排程已實際使用新版來源。此次沒有重新做手機登入／操作驗收，也未更動 Cloudflare 登入設定。舊日融資金額缺口及個別公司最新季缺值仍未完成。

## 4. 可重跑命令

於專案根目錄先確認 `--cache` 指向此次已保存原文的目錄。預設只預覽，加 `--run` 寫隔離 SQLite；正式執行再加 `--apply-mysql --confirm-database capital_stock_analysis`。歷史季報優先重播原有快取，最新指定季使用該目錄的來源快取或依需求取得官方回應。每次最多 20 季或 93 個日曆日，每批 50 份；請求間隔 1 秒。快取固定保存取得當時的看板窗口，要重新取得最新來源時使用新目錄。

```powershell
$cache = '.\tests\output\market_data_p345\probes\industry_min_b97757f9f05949e9b759683dfc61ad30'
.\.venv\Scripts\python.exe -B -X utf8 -m scripts.backfill_market_data_supplements financial --start 2021-Q4 --end 2026-Q3 --cache $cache
.\.venv\Scripts\python.exe -B -X utf8 -m scripts.backfill_market_data_supplements margin-amount --start 2026-09-16 --end 2026-11-18 --cache $cache
```

已存在的內容依雜湊去重，較舊原文可保存為歷史版本；不會覆蓋較新的有效版。失敗明確記錄，不把空回應當成休市或補 0。明細仍應聯結 `series.current_revision` 讀有效版。

## 5. 回測時點範例與尚待實作

以下數字及日期是說明用假設，並非實際公司資料：

1. 某公司 2024-Q3 涵蓋 2024/1/1～9/30，11/14 20:30 首次公告累計 EPS 2.00 元。
2. 12/2 更正 EPS 為 1.80 元；2026/11/20 才補抓到這份更正版。
3. 僅憑報表標示 `2024-Q3` 或今日入庫時間，無法證明 2024/11/15 當時的內容。11/15 的回測若讀 1.80，就使用了後續更正資訊；要讀當時 2.00，必須找到那一版的完整原文與時間證據。
4. 若只保有 2026/11/20 首次成功取得的證據，可在明定「本系統首次觀測」口徑並完成證據登錄後，從該觀測時刻起使用 1.80；無法據此開放 2024 年的回測。若另有完整版本及 2024/12/2 可得證據，才可把該更正版的可得時間核實到當時。

正式 `/as-of` 與 `/backtest` 目前仍依已登錄的 `available_at` 篩選，未登錄會回資料不足；本次沒有將歷史公告時間或可得時間自動補值。日常首次觀測的自動證據登錄尚未上線。設計時應在完整回應取得、驗證及原文持久保存後記錄完成時間，綁定來源、雜湊與版本；現有 `fetched_at` 在請求開始前填寫，不能直接當成完成觀測的證據。交易日期也不能預設成當日 18:00 公開。
