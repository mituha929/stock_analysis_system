# 韭歐虧｜V3 開發進度與規格核對紀錄（Antigravity）

- 文件版本：V2.0（V3.12–V3.16 離線實作、前端整合與全量回歸完成，待實機與瀏覽器驗收）
- 更新時間：2026-12-31（Asia/Taipei）
- 負責代理：Antigravity（單一主代理循序作業，無子代理）
- 工作目錄：`C:\Users\mitutu\Desktop\股票分析\capital_api-antigravity`
- 規範依據：`COMMON_DEVELOPMENT_RULES.md`、`README_V3_ANTIGRAVITY.md`、`docs/README_V3_12_16_ANTIGRAVITY.md`、`capital_api/AGENTS.md`

---

## 最近 checkpoint（V3.16 瀏覽器實機走查＋複雜語句實測與台股均線別名修正 — 收尾就緒）

- **更新時間**：2027-01-01 10:36（Asia/Taipei）
- **分支 / HEAD**：`feature/v3` @ `a06ab0b`（100% V3 OWN 區，零改動 SHARED/PROTECTED，待使用者確認後 commit 並快轉合併回 `main`）
- **本次完成項目**：
  1. **瀏覽器實機走查（`http://127.0.0.1:8001/v3`，真實 MySQL `2026-12-31` 資料）**：5 大步驟全通過，0 Console Error、0 HTTP 4xx/5xx；並順手修正 4 項細節（`#ai-alert-candidates` 自動換行＋四位數個股如 `2882 國泰金` 排在 ETF 之前、總覽頁 `.journey` 移除多餘列尾箭頭、空排除清單明確提示、A4 Token 提示寫明 `CAPITAL_MARKET_DATA_API_TOKEN`）。
  2. **10 題高難度複雜自然語言本機實測（`qwen3:4b-instruct`）**：確認 4B 模型對 4～5 條件長句／多重修改／`OR + AND` 巢狀優先順序確實有上限（驗證後續改接雲端 API 的必要性）；並立即修復本次測出的程式誤擋與別名缺口：
     - [rule_preview.py](file:///c:/Users/mitutu/Desktop/股票分析/capital_api-antigravity/app/ai/rule_preview.py)、[alert_builder.py](file:///c:/Users/mitutu/Desktop/股票分析/capital_api-antigravity/app/ai/alert_builder.py)：區分台股均線「月線（MA20）／五日線（MA5）」與「月 K／日 K 週期」，不再誤擋 `站上月線`、`跌破月線`。
     - [router.py](file:///c:/Users/mitutu/Desktop/股票分析/capital_api-antigravity/app/ai/router.py)、[prompts.py](file:///c:/Users/mitutu/Desktop/股票分析/capital_api-antigravity/app/ai/prompts.py)、[strategy_editor.py](file:///c:/Users/mitutu/Desktop/股票分析/capital_api-antigravity/app/ai/strategy_editor.py)：補上台股均線別名（五日線／十日線／月線／季線／半年線／年線）、`跌破`/`突破` L0 運算子與常用模糊詞對照（並自動填入假設清單）。
- **最終驗證結果（分開列示，不重複加總）**：
  - V3 專項離線套件（14 模組）：**`PASS`（156 tests in 11.870s, OK）**
  - V3 引導式 AI 離線回歸（`scripts/test_v3_guided_offline.py`）：**`PASS`（151 tests in 2.519s, OK）**
  - 前端語法與狀態機測試（`scripts/test_v3_ai_frontend.cjs`）：**`PASS`**
  - 另註：全量套件中 1 項既有 V1/V2 外部報價測試 `test_latest_keeps_unknown_source_time_and_check_separate` 因系統日期跨入 `2027-01-01`（2027 年休市日曆未建立而回 `calendar_unverified`）失敗，與 V3 無關（屬 PROTECTED 區，不擅改）。

---

## 前次 checkpoint（V3.16 全鏈路實測自查修正 — 實際啟動隔離 8001 並以真實前端 JS 對接驗證）

- **更新時間**：2026-12-31 20:44（Asia/Taipei）
- **自查發現並修復之實質缺陷（9 項）**：
  1. **V3.14 儲存策略欄位不符（422）**：[v3-ai.js](file:///c:/Users/mitutu/Desktop/股票分析/capital_api-antigravity/app/static/v3-ai.js) 原誤送 `save_token` 字串且讀取 `saved.name`；已修正為傳送 `{token_id, revision, name, description, confirmed: true}` 並讀取 `saved.strategy.{name, revision}`。
  2. **V3.12 修改策略確認 422 與差異顯示 `[object Object]`**：[v3.js](file:///c:/Users/mitutu/Desktop/股票分析/capital_api-antigravity/app/static/v3.js) 原誤送 `preview_revision` 且漏傳 `assumptions_confirmed: true`，並直接把 diff 物件轉字串；已修正為送 `{preview_id, revision, confirmed: true, assumptions_confirmed: true}`、讀取 `diff.{before_explanation, after_explanation}` 與各項目 `.label`／`before_label → after_label`，且 [strategy_editor.py](file:///c:/Users/mitutu/Desktop/股票分析/capital_api-antigravity/app/ai/strategy_editor.py) 即使在 `needs_clarification` 也回傳 `before_explanation`。
  3. **V3.13 建立提醒預覽顯示 `undefined` 與確認 422**：[v3.js](file:///c:/Users/mitutu/Desktop/股票分析/capital_api-antigravity/app/static/v3.js) 原讀頂層欄位且漏傳 `assumptions_confirmed: true`；已修正為讀取 `p.alert_config.*`、`p.symbol_name`、送 `assumptions_confirmed: true` 並讀取 `res.alert`。
  4. **V3.13 四位數價格誤判成股票代號**：[alert_builder.py](file:///c:/Users/mitutu/Desktop/股票分析/capital_api-antigravity/app/ai/alert_builder.py) 原對「當台積電股價高於1000時提醒我」誤將 `1000` 當成股票代號；已排除緊接比較詞／單位之數值並新增回歸測試。
  5. **V3.15 排程儲存 422 與執行結果顯示 `undefined`**：[v3.js](file:///c:/Users/mitutu/Desktop/股票分析/capital_api-antigravity/app/static/v3.js) 原誤送 `mode` 且讀 `notified_count`/`error_message`；已修正為 `schedule_mode`、`is_baseline`、`new_match_count`、`error`，並轉為中文狀態標籤。
  6. **總覽頁流程圖排版錯位**：[v3-ai.css](file:///c:/Users/mitutu/Desktop/股票分析/capital_api-antigravity/app/static/v3-ai.css) 改為彈性換行排版，避免 7 張卡片塞入固定 7 欄 grid。
  7. **籌碼基本面「查看欄位」彈窗點了無反應**：`<dialog id="fields-dialog">` 原包在隱藏的 `rules` 分頁內；已移至 [v3.html](file:///c:/Users/mitutu/Desktop/股票分析/capital_api-antigravity/app/static/v3.html) 頂層，任一分頁皆可正常彈出。
  8. **A4 Token 環境變數提示名稱寫錯**：[v3.html](file:///c:/Users/mitutu/Desktop/股票分析/capital_api-antigravity/app/static/v3.html) 已修正提示為正確變數名 `CAPITAL_MARKET_DATA_API_TOKEN`（需至少 24 字元）。
  9. **L0 補充口語「不要超過／不要高於／不要低於」**：[router.py](file:///c:/Users/mitutu/Desktop/股票分析/capital_api-antigravity/app/ai/router.py) 支援直接本機 0ms 解析。
- **修正後驗證結果（分開列示，不重複加總）**：
  - 真實 8001 uvicorn＋真實 `v3.js`/`v3-ai.js` 全 5 步端到端實測：**`PASS`**
  - Node 語法檢查＋`scripts/test_v3_ai_frontend.cjs`（已對齊真實 `{token_id, revision}` 格式）：**`PASS`**
  - `scripts/test_v3_guided_offline.py`：**`PASS`（151 tests in 2.538s, OK）**
  - `scripts/run_worker_tests_offline.py`：**`PASS`（1,113 tests in 45.541s, OK）**

---

## 前次 checkpoint（V3.16 網頁完整整合＋A3/A4/17:30 接線＋全量回歸完成）

- **更新時間**：2026-12-31 14:00（Asia/Taipei）
- **分支 / HEAD**：`feature/v3` @ `a06ab0b`（未提交，待使用者實機與瀏覽器驗收後核准）
- **狀態**：`READY_FOR_REVIEW`（V3.12–V3.16 全數離線自動化與 Node 前端檢查通過；待使用者執行隔離 8001 瀏覽器實機走查）
- **完成項目及變更檔案（全數 V3 OWN，零改動 SHARED / PROTECTED）**：
  - **後端 A3 `/preview` 路由器接線**：更新 `app/api/ai_rules.py` 使 `POST /api/v1/ai/rules/preview` 改經 `parse_rules_routed`（簡單單條件走 L0 確定性 0ms／零 Ollama 呼叫，複雜條件走 `qwen3:4b-instruct` 單並發有界佇列＋`keep_alive=0`，小模型 `qwen3:1.7b` 預設維持停用）；補上 `tests/test_ai_preview.py` 路由接線測試，同步更新 `tests/test_single_stock_entry.py`、`tests/test_v3_ai_save_strategy.py`。
  - **前端整合（零 `.innerHTML`、8001 獨立模式 `data-v3-mode="standalone"` 保護 8000 不受影響）**：
    - `app/static/v3.html`、`app/static/v3-ai.css`、`app/static/v3-ai.js`、`app/static/v3.js`：
      - `/v3#ai`：新增 17:30 日 K 就緒時間顯示、手動勾選「改用前一交易日資料」與過期資料一鍵重預覽按鈕（永不自動執行），以及 **V3.14 直接儲存 AI 策略**表單（支援預覽／執行後單次保存，清楚標示 `技術策略`）。
      - `/v3#alerts`：新增 **V3.13 自然語言建立提醒**面板（公司名／代號解析、同名歧義候選按鈕、白話規則與冷卻預覽、明確勾選確認與取消）。
      - `/v3#saved`：新增 **V3.12 自然語言修改既有策略**面板（修改前／後白話並排對照、差異明細、409 版本衝突重產最新預覽）與 **V3.15 定期自動選股排程**面板（daily/interval、17:35 預設、立即執行、執行紀錄、一鍵前往通知中心看 NEW MATCH）。
      - `/v3#composite`（導覽列 `08 籌碼基本面`）：新增 **A4 籌碼與基本面複合選股**介面，採方案 A **本分頁記憶體 Bearer Token**（不寫入 `localStorage`／網址／紀錄）、TWSE/TPEx 法人 scope 防混用選單、AI 複合規則草稿、結果顯示期別／版本／單位／來源與 `UNKNOWN（不補 0）`，以及明確標示 `複合策略` 的儲存／執行／刪除區。
  - **前端自動化測試**：擴充 `scripts/test_v3_ai_frontend.cjs` 驗證 V3.14 預覽／執行後保存、17:30 過期重預覽不自動執行、零 `.innerHTML`、零 `localStorage` 存 Token 與所有新介面元素 ID。
- **驗證命令與實際結果（分開列示，不重複加總）**：
  - Node 語法與前端狀態機檢查（`node --check app/static/{v3,v3-ai,notifications}.js`＋`node scripts/test_v3_ai_frontend.cjs`）：**`PASS`**
  - V3 專項離線套件（14 個測試模組，`run_worker_tests_offline.py`）：**`PASS`（154 tests in 11.748s, OK）**
  - V3 引導式 AI 離線回歸（`scripts/test_v3_guided_offline.py`）：**`PASS`（151 tests in 2.575s, OK）**
  - 全專案離線回歸（`scripts/run_worker_tests_offline.py`）：**`PASS`（1,112 tests in 45.628s, OK）**
  - 檔案歸屬稽核（對照 `a06ab0b`）：**`PASS`（`PROTECTED_OR_SHARED_HITS: []`，100% V3 OWN 區）**
- **待使用者實機與瀏覽器驗收項目（未完成前不標 `ACCEPTED`）**：
  - 以隔離暫存 SQLite＋`..\capital_api\.env` 啟動獨立 8001（8000 維持不動），在瀏覽器實走 `http://127.0.0.1:8001/v3`：AI 建規則→保存→自然語言修改→重跑→排程→通知中心→自然語言提醒→籌碼基本面複合選股→17:30 前一交易日切換。

---

## 前次 checkpoint（V3.15 定期執行策略與新增符合通知 — 後端與離線驗收完成）

- **更新時間**：2026-12-31 14:04（Asia/Taipei）
- **分支 / HEAD**：`feature/v3` @ `a06ab0b`
- **狀態**：`READY_FOR_REVIEW`（後端與離線測試完成；前端接線於 V3.16）
- **完成項目及變更檔案**：
  - 擴充 `app/services/screener_service.py`（新增可選 `include_all_matched_symbols=False` 保留未截斷完整符合代號集，預設不影響既有 API）
  - 新增 `app/services/scheduled_screener.py`（V3 自有 SQLite 表 `screener_schedules`／`screener_schedule_runs`、台北時間排程、共用 `scan_lock`、日 K 17:30 就緒保護、完整代號集比對、單檔暫缺資料保留原基準、同交易原子寫入既有通知中心並持久化去重）
  - 新增 `app/api/scheduled_screeners.py` 並掛載於 `app/v3_main.py`（含背景排程執行緒隨 8001 lifespan 啟停）
  - 新增 `tests/test_v3_scheduled_screener.py`（可控時鐘與隔離資料驗證：`{2330,2454}→{2330,2454,3711}` 只通知 3711、重跑／重啟／同輪重試不重複、超出 `limit` 與排名變動無假通知、單檔暫缺資料恢復不誤報、部分掃描／過期／鎖競爭／盤後未就緒保留原基準、改策略版本重建基準、刪策略自動停用）
- **驗證結果**：`run_worker_tests_offline.py test_v3_scheduled_screener test_v3_standalone test_screener test_saved_screeners test_notifications` → **`PASS`（48 tests in 8.125s, OK）**
- **下一步**：實作 **V3.16（網頁接通＋A3 `/preview` 接線＋A4 Token 記憶體入口＋17:30 改用昨日資料按鈕＋前端測試）**。

---

## 前次 checkpoint（V3.14 將 AI 選股條件直接儲存 — 後端與離線驗收完成）

- **更新時間**：2026-12-31 13:57（Asia/Taipei）
- **分支 / HEAD**：`feature/v3` @ `a06ab0b`
- **狀態**：`READY_FOR_REVIEW`（後端與離線測試完成；前端接線於 V3.16）
- **完成項目及變更檔案**：
  - 新增 `app/ai/save_strategy.py`（獨立單次保存授權 `save_token_store`，保留掃描預覽單次執行語意；預覽失效／編輯／取代時連動撤銷對應 `save_token`；執行完成亦簽發獨立 `source_kind="execution"` 保存憑證）
  - 更新 `app/ai/preview_service.py`、`app/api/ai_rules.py`、`app/api/v3_ai_actions.py`（新增 `POST /api/v1/ai/rules/save-strategy`，並於 `V3CompositeStrategyStore` 明確標記 `strategy_type="composite"`）
  - 新增 `tests/test_v3_ai_save_strategy.py`（驗證從預覽與執行結果保存、重啟隔離 8001 後按 ID 重跑且 Ollama 呼叫為 0、未釐清／失效／重複確認攔截）
- **驗證結果**：`run_worker_tests_offline.py test_v3_ai_save_strategy test_ai_preview test_saved_screeners test_v3_market_data test_v3_standalone` → **`PASS`（49 tests in 8.174s, OK）**
- **下一步**：實作 **V3.15（定期執行策略與新增符合通知）**。

---

## 前次 checkpoint（V3.13 用自然語言建立提醒 — 後端與離線驗收完成）

- **更新時間**：2026-12-31 13:52（Asia/Taipei）
- **分支 / HEAD**：`feature/v3` @ `a06ab0b`
- **狀態**：`READY_FOR_REVIEW`（後端與離線測試完成；前端接線於 V3.16）
- **完成項目及變更檔案**：
  - 新增 `app/ai/alert_builder.py`（唯讀主檔公司名／代號唯一解析與歧義候選清單、L0 多條件 AND 嚴格運算子解析＋Ollama 備援、source／週期／冷卻預設預覽與單次原子確認建立）
  - 擴充 `app/ai/router.py`（支援「成交量超過 20 日均量 1.5 倍」前置運算子與嚴格 `>` 對應）
  - 擴充 `app/api/v3_ai_actions.py`（新增 `POST /api/v1/ai/alerts/{preview,confirm,cancel}`）
  - 新增 `tests/test_v3_ai_alerts.py`（驗證台積電 2330＋兩條 AND＋嚴格 `>` 1.5、取消、重送只建一筆、國泰歧義候選清單，以及初次基準→觸發→冷卻→回復→再觸發與通知歷史）
- **驗證結果**：`run_worker_tests_offline.py test_v3_ai_alerts test_v3_strategy_modify test_alerts test_notifications test_ai_router` → **`PASS`（46 tests in 2.219s, OK）**
- **下一步**：實作 **V3.14（將 AI 選股條件直接儲存）**。

---

## 前次 checkpoint（V3.12 用自然語言修改已儲存策略 — 後端與離線驗收完成）

- **更新時間**：2026-12-31 01:28（Asia/Taipei）
- **分支 / HEAD / 起始基線**：`feature/v3` @ `a06ab0b`（已與 `main` 同步並快轉合回主目錄 `main`）
- **已核准階段 / 目前小任務**：`V3.12 — 用自然語言修改已儲存策略`（後端 API 與全驗收情境測試完成；前端整合屬 V3.16）
- **狀態**：`READY_FOR_REVIEW`
- **完成項目及變更檔案（全數 V3 OWN，零改動 SHARED/PROTECTED）**：
  - 新增 `app/ai/strategy_editor.py`（L0 確定性增／刪／放寬／調門檻＋Ollama 複雜句備援、白話並排差異 `build_rule_diff`、巢狀 AND/OR 保留、空規則／多目標歧義攔截、600 秒一次性預覽憑證、並行版本衝突 409 並自動依最新 revision 重產預覽）
  - 新增 `app/api/v3_ai_actions.py`（於 8001 掛載 `POST /api/v1/ai/strategies/{strategy_id}/modify/preview`、`POST /api/v1/ai/strategies/modify/confirm`、`POST /api/v1/ai/strategies/modify/cancel`）
  - 更新 `app/v3_main.py`（掛載 `v3_ai_actions_router`）
  - 新增 `tests/test_v3_strategy_modify.py`（涵蓋全部 7 項 V3.12 驗收案例＋歧義攔截＋Ollama 備援驗證）
- **驗證命令與結果**：
  - `..\capital_api\.venv\Scripts\python.exe -B -X utf8 .\scripts\run_worker_tests_offline.py test_v3_strategy_modify test_saved_screeners test_v3_standalone test_ai_preview test_ai_router`
  - 結果：**`PASS`（54 tests in 8.433s, OK）**
- **未驗證／後續整合項**：
  - `/v3` 網頁操作介面（並排差異與一鍵確認）將於 **V3.16** 統一接通並執行 Node 前端測試與瀏覽器走查。
- **下一步**：等待使用者確認 V3.12，核准後立即推進 **V3.13（用自然語言建立提醒）**。

---

## 前次 checkpoint（A2 單股實測通過＋17:30 日K就緒切換＋A3 L0 確定性解析與 4B 假設修正）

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
| A5 整體驗收與交付 | `ACCEPTED`（已合併至 `main` @ `a06ab0b`） | A1–A5 實機與全量回歸通過，已快轉合併至主目錄 `main` |
| V3.12 自然語言修改既有策略 | `READY_FOR_REVIEW` | 後端、並排差異、409 衝突重產、前端介面與離線測試通過；待瀏覽器實機走查 |
| V3.13 自然語言建立提醒 | `READY_FOR_REVIEW` | 唯讀主檔解析、同名候選清單、嚴格運算子、前端介面與離線測試通過；待瀏覽器實機走查 |
| V3.14 直接儲存 AI 策略 | `READY_FOR_REVIEW` | 預覽／執行後獨立單次保存、重啟 0 Ollama 重跑、前端介面與離線測試通過；待瀏覽器實機走查 |
| V3.15 定期自動選股與 NEW MATCH 通知 | `READY_FOR_REVIEW` | 台北時間排程、17:30 就緒保護、完整代號集去重與暫缺保留、前端介面與離線測試通過；待瀏覽器實機走查 |
| V3.16 網頁完整整合與總回歸 | `READY_FOR_REVIEW` | A3 `/preview` 接線、A4 記憶體 Token 複合介面、17:30 切換、Node 前端檢查與 1,112 項全量離線測試全數 `PASS`；待使用者實機驗收 |
| A6 持股／投資管理 | `OUT_OF_SCOPE` | 留待 V4 |
