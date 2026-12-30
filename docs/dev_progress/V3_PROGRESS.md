# 韭歐虧｜V3 開發進度與規格核對紀錄（Antigravity）

- 文件版本：V1.1（A0–A4 離線實作與回歸完成，待實機驗收）
- 更新時間：2026-12-30（Asia/Taipei）
- 負責代理：Antigravity（單一主代理循序作業，無子代理）
- 工作目錄：`C:\Users\mitutu\Desktop\股票分析\capital_api-antigravity`
- 規範依據：`COMMON_DEVELOPMENT_RULES.md`、`README_V3_ANTIGRAVITY.md`、`capital_api/AGENTS.md`

---

## 最近 checkpoint（A2 單股實測通過＋17:30 日K就緒切換＋A3 L0 確定性解析與 4B 假設修正）

- **更新時間**：2026-12-30 22:45（Asia/Taipei）
- **實機記憶體觀察（Win32 GlobalMemoryStatusEx，未跑 Ollama 時）**：
  - 實體 RAM：已用 **9.93 GB / 15.25 GB**（負載 65%，剩餘 **5.33 GB**）；系統提交（含分頁檔）：**18.41 GB / 45.25 GB**
  - `qwen3:4b-instruct` 單次推論占用約 **3.18 GB**（由 A2 實機報告確認，結束後立即卸載為 `[]`）
  - 評估：現行 16GB 跑 V3 + 基礎 V4（`4b-instruct` + `keep_alive=0` + L0 確定性解析 + 並發=1）**夠用但餘裕偏緊**；若未來要常駐模型或升級 7B/8B+ 模型則建議升 32GB
- **本輪新增完成項目（均屬 OWN 區，零改動 SHARED/PROTECTED）**：
  1. **A2 實機驗證已通過項目**：2454（聯發科）買進與賣出觀察於 2026-12-30 22:13 實測通過（`資料可用`、`已完成解讀`、`模型已卸載: 是`、`資料庫唯讀: 是`、`是否使用群益: 否`，證據存於 `output/diagnostics/single-stock-entry-20261230-221303.json` 與 `221317.json`）。
  2. **17:30 日 K 就緒時間＋改用昨日資料提示**：更新 `app/services/screener_quality.py`、`app/ai/{preview_schemas,preview_service,single_stock}.py`、`app/api/ai_rules.py` 與 `scripts/test_single_stock_entry_live.py`（預設 `CAPITAL_V3_DAY_READY_TIME=17:30`，17:30 前改用前一交易日，17:30 後未到齊則提示並支援明確 `use_previous_trading_day=true`）。
  3. **A3 實測處置與修正**：
     - 首次實測 `qwen3:1.7b` 僅 2/7（正常題 0/5），依規範**維持停用小模型預設導流**。
     - 於 `app/ai/router.py` 實作 **L0 確定性單條件解析**（支援股價/均線、RSI/分數/量比、成交量倍數、KD/MACD 交叉、between 區間，零 Ollama 呼叫、0 MB RAM，仍須預覽確認）。
     - 針對 `qwen3:4b-instruct` 多條件 AND 觸發 `invalid_assumption`，於 `app/ai/prompts.py` 補上全明確多條件範例（`assumptions: []`），並於 `app/ai/rule_parser.py` 比對引用原文時做 NFKC／空白／大小寫正規化（仍嚴格拒絕捏造詞彙）。
     - 更新 `scripts/benchmark_v3_ollama_models.py` 預設比較 `qwen3:4b-instruct` 與「A3 路由器（L0＋4B）」並印出拒絕原因。
- **本輪離線驗證結果**：
  - `run_worker_tests_offline.py`（6 模組：`test_ai_router`, `test_ai_rules`, `test_ai_rule_validation`, `test_ai_preview`, `test_single_stock_entry`, `test_v3_market_data`）：**PASS（93 tests in 1.622s, OK）**
  - `scripts/benchmark_v3_ollama_models.py` 編譯與預覽模式：**PASS**
- **2026-12-30 23:07 A3 實機基準複測結果（`benchmark_v3_ollama_models.py --allow-live-ollama`，`keep_alive=0`）**：
  - **`qwen3:4b-instruct` 直連**：**7/8 通過**，平均 **17,696 ms**（原失敗的 `multi_and` 已通過，規則 `price > ma20 AND volume_ratio_20d >= 1.5 AND risk_score <= 60` 完全正確；唯一未過為 `成交量比20日均量高2倍`，模型誤認 `volume_ratio_20d` 定義而要求釐清）。
  - **A3 路由器（L0 確定性解析＋`qwen3:4b-instruct`）**：**8/8 全數通過（100%）**，平均 **9,275 ms**（較直連省近一半耗時）：
    - `single_ma20`、`single_rsi`、`single_vol_ratio` 由 `router-l0-deterministic` 於 **0 ms** 通過（零模型呼叫、零 RAM 占用）。
    - `unsupported_profit` 由 `router-no-llm` 於 **0 ms** 攔截。
    - `multi_and`（23.6s）、`nested_or`（16.6s）、`vague_alias`（20.9s）、`unsupported_cost`（13.1s）由 `qwen3:4b-instruct` 全數正確解析或拒絕，全低於 30s 門檻。
- **2026-12-30 23:25 A1＋A4 實機驗證結果（8001 獨立暫存 SQLite＋唯讀正式 MySQL＋8000 運行中）**：
  - **A1 雙服務隔離**：8001 獨立啟動並查詢完畢期間，8000 `api_pid=15808`、`native_worker.pid=29920`、`started_at=2026-12-30T09:16:13+00:00`、`capital_status=connected`、`quote_ready=True`、`memory_protection_status=normal`（API 111.8 MB / Native Worker 315.8 MB），完全未中斷或重啟；且首次誤用正式 `CAPITAL_ALERT_DB` 時觸發 `handoff_alerts` 防呆錯誤（驗證配對保護生效）。
  - **A4 實機唯讀 MySQL 複合選股**：
    - `2330`（`price > ma20 AND revenue_yoy_percent >= 10`）：`matched=true`（`2175.0 > 2132.0`、`63.5285% >= 10%`），`inputs` 完整追溯 `period=2026-11`、`revision=1`、`unit=percent`、`source=revenue:TWSE:`、`institutional_market_scope=published`。
    - `2886`（`total_assets_thousand_twd == 0`）：`matched=false`、`status=insufficient_data`、`unknown_count=1`，未誤補 0。
  - 註：Windows PowerShell 5.1 `Invoke-RestMethod` 因 `application/json` 未顯式標註 `charset=utf-8` 出現終端機顯示亂碼（資料本體為正確 UTF-8；後續可選擇在 V3 JSON 回應加上 `charset=utf-8` 改善 PowerShell 5.1 顯示）。
- **2026-12-30 23:30 階段 A5 全量回歸與結案報告完成**：
  - 修復 `tests/test_alerts.py` 與 `tests/test_notifications.py` 的 `app.state.alerts_moved` 測試隔離問題（避免在已移轉目錄下誤回 410）。
  - 全量離線回歸 `run_worker_tests_offline.py`：**PASS（1,090 tests in 46.100s, OK）**。
  - 引導式 AI 離線回歸 `test_v3_guided_offline.py`：**PASS（150 tests in 2.627s, OK）**。
  - 檔案歸屬稽核：Modified 18 檔、Added 7 檔，**100% 屬 V3 OWN 區，SHARED 與 PROTECTED 零修改**。
  - 已產出正式驗收報告與維運手冊：`docs/dev_progress/V3_ACCEPTANCE.md`。
- **狀態**：`READY_FOR_REVIEW`（等待使用者人工審閱 `V3_ACCEPTANCE.md`、決定是否核准 V3 結案與 commit；未獲核准不啟動 V4 B0）。

---

## 前次 checkpoint（方式 B：A1–A4 離線實作與驗證完成）

- **分支 / HEAD / 原始基線**：
  - Worktree `capital_api-antigravity`：`v3-v4-baseline` @ `8538ba7b7d160dbe4992f4dcc7b4a58ea6572644`
  - 遠端 `origin/main` 與主目錄 `capital_api` (`main`)：`e9e7708cc1812e2a9f2b91ebf6e1f07b7d69e060`（僅 8 個 V1/V2 回補與 `/data-status` 檔案，與 V3 無契約衝突）
- **已核准模式與決策**：
  1. 方式 B：循序完成 A1–A4 所有隔離環境可完成之程式、測試與文件；所有實機／語意／結案關卡維持「待實機驗收／待核准」
  2. 工作目錄：維持 `capital_api-antigravity` 直接開始
  3. A3 模型：`qwen3:1.7b`（L1，**預設不導流**，須實測核准）＋ `qwen3:4b-instruct`（L2）
  4. A4 策略：**零修改 `SHARED` 檔案**，完全透過 V3 自有 Adapter 實作（`market_data_screening.py`、`market_data_p6.py`、`fields.py`、`main.py` 均未改動）
  5. 性能門檻（核准參考）：全市場 `<= 60s`、L1 `<= 15s`、L2 `<= 30s`（逾時 60s）、8001 常駐 `<= 512 MB`、推論並發 `1`／佇列上限 `3`
- **狀態**：`READY_FOR_REVIEW`（離線程式與測試 100% 通過；實機 MySQL／Ollama／8000+8001 雙服務驗收待使用者執行確認）
- **記憶體與硬碟量測**：
  - `app.v3_main:app` 匯入記憶體（未啟 uvicorn）：Working Set **51.4 MB**、Private **40.6 MB**（遠低於 512 MB 門檻）
  - 全部新增檔案總大小約 **74.3 KB**（含本進度檔 22 KB；零大型暫存、零背景程序殘留、零模型下載）
  - 預設 `OLLAMA_RULE_KEEP_ALIVE=0`（推論後立即卸載）、`RoutingLog` 僅存記憶體環狀緩衝（`maxlen=64`，不落盤、不含提示詞／秘密）、`InferenceLimiter` 並發 hard-capped `1`／佇列上限 `3`
- **完成項目及變更檔案（全數屬 OWN 區；`SHARED` 與 `PROTECTED` 零改動）**：
  - **修改（7 檔）**：
    - `app/services/v3_watchlist.py`（A1：補齊 `read_v1_watchlist` 處理 `HTTPError` 時明確 `close()`，避免重複錯誤時洩漏 socket/FD）
    - `tests/test_v3_standalone.py`（A1：新增 8000 失效／503 關閉連線、MySQL 失效 503、8000 斷線不影響 MySQL 選股、報價時間倒退保留基準、`handoff_alerts` 重複執行冪等測試）
    - `app/ai/rule_preview.py`（A2：於 `input_issues` 新增直接下單／自動交易／SQL 注入關鍵字阻擋）
    - `tests/test_ai_preview.py`（A2：新增下單／SQL 注入在呼叫模型與 DB 前即被阻擋之測試）
    - `app/ai/ollama_client.py`（A3：`OllamaClient.chat` 新增可選 `num_predict` 參數，預設維持 `700`，向下相容）
    - `app/api/ai_rules.py`（A3：新增唯讀 `GET /api/v1/ai/rules/routing` 與 `POST /api/v1/ai/rules/parse-routed`，保留既有 `/parse` 不變）
    - `app/v3_main.py`（A4：掛載 `v3_market_data_router` 與初始化 `V3CompositeStrategyStore`，OpenAPI 由 26 擴增至 34 路徑）
  - **新增（6 檔）**：
    - `app/ai/router.py`（A3：確定性 L0/L1/L2/ASK 分類器、小模型預設關閉 opt-in、最多一次升級大模型 fallback、`InferenceLimiter` 單並發有界佇列、支援取消與佇列滿 429、脫敏 `RoutingLog`）
    - `tests/test_ai_router.py`（A3：L0/ASK 零呼叫、L1/L2 分類、opt-in 保護、單次 fallback、雙失敗無無限重試、佇列滿／取消／序列化、log 有界脫敏與無效設定測試）
    - `scripts/benchmark_v3_ollama_models.py`（A3：供使用者手動實測 `qwen3:1.7b` vs `qwen3:4b-instruct` 品質與耗時，`keep_alive=0`，預設 dry-run）
    - `app/services/v3_market_data_adapter.py`（A4：重用既有 `MARKET_FIELDS`、`evaluate`、`feature_input`、`technical_inputs`，新增顯式 `institutional_market_scope` 隔離 `stocks`/`securities`/`published`、缺值／未對應金融科目回 `UNKNOWN` 不補 0、獨立 `v3_composite_strategies` 表不更動 `saved_screeners`）
    - `app/api/v3_market_data.py`（A4：掛於 `/api/v1/v3/market-data`，沿用 `authorize` Bearer Token 與每分鐘 60 次限流及唯讀 `mysql_reader`；含 `fields`、`rule-draft`、`screen`、`strategies` CRUD/run）
    - `tests/test_v3_market_data.py`（A4：涵蓋 `V3-A4-01`～`06` 複合選股、雙 `scope` 隔離、金融科目缺值不補 0、期別/版本/單位/來源可追溯、舊策略向下相容與 401/404 權限門檻）
- **驗證命令、結果（PASS / FAIL / SKIP）**：
  - `..\capital_api\.venv\Scripts\python.exe -B -X utf8 .\scripts\run_worker_tests_offline.py test_v3_standalone test_v3_market_data test_ai_router test_rules test_alerts test_notifications test_screener test_saved_screeners test_ai_rules test_ai_rule_validation test_ai_preview test_single_stock_entry test_market_data_api test_market_data_store test_market_data_workflow`
    - 結果：**PASS（195 tests in 10.480s, OK）**
  - `..\capital_api\.venv\Scripts\python.exe -B -X utf8 .\scripts\test_v3_guided_offline.py`
    - 結果：**PASS（150 tests in 2.537s, OK）**
  - `app.v3_main:app` 匯入記憶體與 OpenAPI 路徑檢查
    - 結果：**PASS（WS 51.4 MB / Private 40.6 MB；34 OpenAPI paths）**
  - 前端 JS 檢查（`node --check` 與 `test_v3_ai_frontend.cjs`）
    - 結果：**SKIP** — 執行環境無 `node.exe`（本次亦未改動任何 `.js`/`.html`/`.css` 檔案）
- **未驗證項目（待使用者實機驗收，不可標為 ACCEPTED）**：
  - A1 實機雙服務（8000 / 8001）啟停、PID 與回補進度不中斷核對、正式 SQLite 備份確認
  - A2 真實本機 Ollama（`qwen3:4b-instruct`）＋正式唯讀 MySQL 端到端選股與單股四意圖（買/賣/加/減）語意驗收
  - A3 `scripts/benchmark_v3_ollama_models.py --allow-live-ollama` 實測比較 `qwen3:1.7b` vs `qwen3:4b-instruct`（含冷／溫啟動延遲與 16GB RAM 峰值），核准後才開啟 `OLLAMA_ROUTING_MODE=auto` 與 `OLLAMA_SMALL_ENABLED=true`
  - A4 實機 MySQL 唯讀查詢 `/api/v1/v3/market-data/{fields,screen,strategies}`（需 `CAPITAL_MARKET_DATA_API_ENABLED=true` 與 Token）及 V3 前端頁面整合（本輪未動未經 `node` 檢查之 JS/HTML）
  - A5 完整 Gate V3 總驗收、全量離線測試、效能基準紀錄、`V3_ACCEPTANCE.md` 與 commit 核准
- **尚未提交的變更／資料異動狀態**：
  - 僅在 `capital_api-antigravity` 修改／新增上述 V3 OWN 檔案，**未執行 commit / push / merge**
  - 正式 MySQL、`capital_api/data/alerts.sqlite3`、`capital_api/data/v3_strategies.sqlite3`、8000 服務：**完全未異動**
- **A6 狀態**：`OUT_OF_SCOPE`（使用者已確認留待 V4）
- **下一步第一個具體動作**：使用者依交付之驗證指令執行實機檢查並回報結果，確認是否核准 A1–A4 進度與開啟 A5 結案驗收。

---

## 各階段狀態總表

| 階段 | 狀態 | 備註 |
| --- | --- | --- |
| A0 規格核對 | `ACCEPTED`（依使用者方式 B 核准推進） | 基線、檔案歸屬、風險、門檻已確認 |
| A1 獨立服務穩定與舊功能回歸 | `READY_FOR_REVIEW` | 離線邊界與回歸通過；待實機雙服務重啟與 SQLite 核對 |
| A2 AI 選股與單股觀察端到端 | `READY_FOR_REVIEW` | 離線與注入阻擋通過；待實機 Ollama＋唯讀 MySQL 語意驗收 |
| A3 Ollama 任務路由與資源保護 | `READY_FOR_REVIEW` | 路由器、有界佇列、脫敏 log 與測試通過；預設關閉小模型導流，待實測 1.7B vs 4B |
| A4 籌碼與基本面整合 | `READY_FOR_REVIEW` | V3 自有 Adapter／API／複合策略儲存通過離線測試（零改動 SHARED）；待實機 MySQL＋Token 驗證；前端介面尚未接上 |
| A5 整體驗收與交付 | `READY_FOR_REVIEW` | 全量 1,090 項離線回歸 `PASS`、`V3_ACCEPTANCE.md` 已完成；待使用者審閱與結案核准 |
| A6 持股／投資管理 | `OUT_OF_SCOPE` | 留待 V4 |
