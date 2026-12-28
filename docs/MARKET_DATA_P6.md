# P6 籌碼與基本面選股及回測

P6 沿用 P5 的私有 API 開關、Bearer Token 與限流。設定 `CAPITAL_MARKET_DATA_API_ENABLED=true` 和 `CAPITAL_MARKET_DATA_API_TOKEN` 後，可在本機 Swagger UI 的「P6 籌碼選股與回測」操作。正式環境唯讀查詢 MySQL，驗證使用隔離 SQLite。

| 方法與路徑 | 用途 |
| --- | --- |
| `GET /api/v1/market-data/fields` | 查可用欄位、單位、運算子，以及可回測的欄位。 |
| `POST /api/v1/market-data/rule-draft` | 輸入 `text` 和可選的 `history_interval`，由設定的 Ollama 產生待確認的規則。模型只收到條件文字和欄位定義。 |
| `POST /api/v1/market-data/screen` | 用最新有效報表篩選指定股票，支援和完整日／週／月 K 的技術條件組合。每項資料附報表期別、版本和來源。 |
| `GET /api/v1/market-data/as-of` | 指定 `dataset`、`market`、`start`、`end`、含時區的 `as_of`。個股報表另填 `stock_code`，市場法人可指定 `scope`。回傳當時可得的報表版本。 |
| `POST /api/v1/market-data/backtest` | 對指定股票逐時點重播籌碼和基本面條件，回傳符合、未符合、資料不足及採用的版本。一次最多 200 組股票與時點。 |

選股使用現行股票主檔核對市場。嚴格回測由呼叫端指定股票與市場，並用已核實時點的個股報表確認歷史輸入。嚴格回測目前接受有版本的籌碼和基本面欄位，成果是選股判斷的重播，尚無交易撮合與報酬率。K 線技術條件可用於當前選股。

下列 JSON 可送到 `screen`。送到 `backtest` 時另加 `"as_of": ["2026-10-09T18:00:00+08:00", "2026-10-12T18:00:00+08:00"]`。

```json
{
  "market": "TWSE",
  "symbols": ["2330"],
  "rule": {"field": "revenue_yoy_percent", "operator": ">=", "value": 10}
}
```

三大法人個股欄位用股，個股資券餘額用張，市場法人買賣超用元，市場融資金額及營收用新台幣仟元。上櫃市場法人條件使用股票範圍。季報使用已核對的官方欄位，`basic_eps_ytd` 和 `operating_revenue_ytd_thousand_twd` 為年初累計。找不到值、單位不符或同一期別存在多個不同範圍的個股報表時，條件會取得未知值。

2026-11-20 已新增金融業等產業原始財報並入庫 20 個報表期別，但此欄位白名單仍採精確科目名稱。金控「淨收益」未對應一般業「營業收入」，銀行「資產總額」未對應 `total_assets_thousand_twd` 的「資產總計」，新式保險「基本每股盈餘」也尚未對應 `basic_eps_ytd`。這些條件會回未知值，需要按產業另定指標。各產業及個股覆蓋、融資金額缺期見[補充驗收](MARKET_DATA_SUPPLEMENT_ACCEPTANCE.md)。

當前選股及歷史重播都回傳實際採用的期別。日報回看最近 14 個日曆日，月營收與財報最多回看最近三個已結束的期別。指定時點必須有時區，回測陣列依時間排序。

## 核實報表可得時間

同一報表的各修訂版分開保存。嚴格查詢只採用 `available_at <= as_of` 的版本，並在同一期別選擇當時最新的可得版本。較晚的修訂即使成為目前有效版，也只會影響修訂可得時間之後的結果。

公告發布時間記入 `published_at`，完整報表版本的可得時間記入 `available_at`。只有能證明該版本完整內容的官方資料才能核實 `available_at`。季末日期、重大訊息時間、首次抓取及匯入時間分別保留，無法證明可得時間的版本不進入嚴格回測。歷史查詢也不採用現在的報表覆蓋狀態來推定當時覆蓋率。

查證完成後，在本機準備 JSON 陣列。每項填寫 `report_key`、`revision`、`raw_sha256`、含時區的 `available_at` 與官方 HTTPS `availability_url`。若也已核實公告發布時間，另外填寫 `published_at` 與 `announcement_url`。兩個網址可指向同一來源中各自有證據的頁面。命令會比對已保存報表的版本及原文雜湊，並將同批證據一起提交。現有歷史快取須逐版查證後才能提供嚴格結果。

```powershell
.\.venv\Scripts\python.exe -B -X utf8 -m scripts.record_market_data_availability --manifest availability.local.json
.\.venv\Scripts\python.exe -B -X utf8 -m scripts.record_market_data_availability --manifest availability.local.json --apply-mysql --confirm-database YOUR_DATABASE
```

第一條命令驗證清單格式與時間。第二條才核對 MySQL 中的確切版本並入庫。

## 2026-11-12 驗收

- 隔離 SQLite 重播同一期別的初版、已核實更正版和可得時間未知的新版。公告前及完整報表可得前均回傳資料不足，抵達可得時間後才採用該版。更正後才切換版本，未知時間的版本全程排除。
- 實測本機 `qwen3:4b-instruct` 能產生「月營收年增率至少 10%」以及「外資買賣超股數大於 0、收盤價高於 MA20」兩組待確認草稿。
- 以本機舊快取唯讀驗證 2330 的月營收可用於當前選股判斷。586 個快取報表版本的可得時間仍待核實。當天後續已建立正式 MySQL 報表表格並完成開放介面首批入庫，正式報表版本的可得時間仍須另行核實。
