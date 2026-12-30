# 韭歐虧｜V3 整體驗收報告與維運手冊（階段 A5）

- 報告版本：V1.0
- 產生日期：2026-12-30（Asia/Taipei）
- 目標主機：MSI Cubi Z AI（Ryzen 7 255／DDR5 16GB／Kingston NV3 1TB／Windows 11）
- 開發工作區：`C:\Users\mitutu\Desktop\股票分析\capital_api-antigravity`
- 分支與起始基線：`v3-v4-baseline` @ `8538ba7b7d160dbe4992f4dcc7b4a58ea6572644`（遠端 `origin/main` 最新為 `e9e7708`，僅含 8 個 V1/V2 SSD 寫入優化檔，與 V3 無契約衝突）
- 執行代理：Antigravity（單一主代理循序完成，未使用子代理或並行 Agent）
- 當前狀態：**`READY_FOR_REVIEW`**（等待使用者人工審閱與核准結案／commit；未執行 commit、push 或正式部署）

---

## 1. 變更範圍與邊界稽核

- **V1/V2 保護區（PROTECTED）**：**0 檔修改**（群益 DLL/COM、8000 回補排程、`app/indicators/`、`app/signals/` 均未動用）。
- **共同依賴（SHARED）**：**0 檔修改**（`app/main.py`、`app/rules/fields.py`、`app/api/market_data_p6.py`、`app/services/market_data_screening.py`、`requirements.txt`、`sql/*` 均未改動）。
- **V3 自有區（OWN）變更清單**：
  - **修改（18 檔）**：
    - `app/services/v3_watchlist.py`（A1：補齊 `read_v1_watchlist` 處理 `HTTPError` 明確 `close()`）
    - `app/ai/rule_preview.py`（A2：新增下單／自動交易／SQL 注入前置攔截）
    - `app/services/screener_quality.py`、`app/ai/preview_schemas.py`、`app/ai/preview_service.py`、`app/ai/single_stock.py`、`app/api/ai_rules.py`（A2/A3：新增可設定 17:30 日 K 就緒時間、17:30 前改用前一交易日、17:30 後未到齊提示與明確 `use_previous_trading_day` 選擇；新增 `/api/v1/ai/rules/routing` 與 `/parse-routed`）
    - `app/ai/ollama_client.py`、`app/ai/prompts.py`、`app/ai/rule_parser.py`（A3：支援可選 `num_predict`、補上明確多條件 `assumptions: []` 範例、假設原詞比對忽略純空白／全半形／大小寫差異且維持捏造攔截）
    - `app/v3_main.py`（A4：掛載 `v3_market_data_router` 與 `V3CompositeStrategyStore`，OpenAPI 由 26 條擴增至 34 條）
    - `scripts/test_single_stock_entry_live.py`、`scripts/test_v3_ai_frontend.cjs`（繁體中文終端輸出、`--env-file`、`--use-previous-day`、自動建立診斷目錄）
    - `tests/test_v3_standalone.py`、`tests/test_ai_preview.py`、`tests/test_single_stock_entry.py`、`tests/test_alerts.py`、`tests/test_notifications.py`（A1–A3 新測試與修復 `alerts_moved` 狀態隔離）
  - **新增（7 檔）**：
    - `app/ai/router.py`（A3：確定性 `L0/L1/L2/ASK` 路由器、L0 單條件確定性解析、小模型 opt-in 保護、單次升級大模型、`InferenceLimiter` 並發 1／佇列 3／取消與 429 保護、64 筆記憶體環狀脫敏 log）
    - `app/services/v3_market_data_adapter.py`、`app/api/v3_market_data.py`（A4：V3 自有 P6 整合 Adapter、市場法人 `scope` 隔離、缺值／未對應金融科目保留 `UNKNOWN` 不補 0、獨立 `v3_composite_strategies` 表、沿用 Bearer Token 與每分鐘 60 次限流）
    - `scripts/benchmark_v3_ollama_models.py`（A3 模型與路由器中文實測比較腳本）
    - `tests/test_ai_router.py`、`tests/test_v3_market_data.py`
    - `docs/dev_progress/V3_PROGRESS.md`、`docs/dev_progress/V3_ACCEPTANCE.md`
- **敏感與暫存檔檢查**：無任何密碼、Token、憑證、`.env` 或正式 SQLite 被納入追蹤；診斷報告與測試 SQLite 均位於 `.gitignore` 規則範圍內（`/output/`、`*.sqlite3*`、`/data/*`）。

---

## 2. 測試命令與實際結果

> 下列前兩組離線測試套件有部分測試模組重疊，依規範**不任意加總測試數量**。

| 測試項目 | 環境類型 | 執行命令（於 `capital_api-antigravity`） | 結果 | 實際數量／耗時 |
| --- | --- | --- | --- | --- |
| **全量 V1/V2/V3/P6 離線回歸** | 離線隔離（封鎖 MySQL 與群益 COM） | `..\capital_api\.venv\Scripts\python.exe -B -X utf8 .\scripts\run_worker_tests_offline.py` | **`PASS`** | **1,090 項**（46.100 秒） |
| **V3 引導式 AI 離線套件** | 離線隔離 | `..\capital_api\.venv\Scripts\python.exe -B -X utf8 .\scripts\test_v3_guided_offline.py` | **`PASS`** | **150 項**（2.627 秒） |
| **A1 雙服務隔離與防呆實測** | 實機（8000 運行中＋8001 暫存 SQLite） | 啟動 8001 並比對 8000 `/api/v1/health` | **`PASS`** | 8000 `api_pid=15808`、`native_worker.pid=29920`、`connected` 全程未中斷；誤配正式 DB 時 `handoff_alerts` 成功擋下 |
| **A2 單股買進／賣出實機端到端** | 實機（唯讀正式 MySQL＋本機 `qwen3:4b-instruct`） | `test_single_stock_entry_live.py --allow-live-read --env-file ..\capital_api\.env`（買進與 `--intent sell`） | **`PASS`** | 2/2 通過；證據：`output/diagnostics/single-stock-entry-20261230-221303.json`、`221317.json`；模型自動卸載為 `[]` |
| **A3 模型與路由器實機比較** | 實機（本機 Ollama，`keep_alive=0`） | `benchmark_v3_ollama_models.py --allow-live-ollama` | **`PASS`** | 路由器（L0＋`4b-instruct`）**8/8（100%）**，平均 **9.28 秒**（L0/ASK 0 ms）；`4b-instruct` 直連 7/8（17.70 秒）；首輪 `qwen3:1.7b` 2/7（正常題 0/5）維持停用 |
| **A4 複合選股與缺科目不補 0 實機測試** | 實機（8001＋唯讀正式 MySQL＋Token） | `POST /api/v1/v3/market-data/screen`（`2330`、`2886`） | **`PASS`**（後端） | `2330` 符合（收盤 2175 > MA20 2132、2026-11 月營收年增 63.53% >= 10%，保留期別/版本/單位/來源）；`2886` 缺 `total_assets_thousand_twd` 回 `insufficient_data` 不補 0 |
| **前端 JS 語法與狀態機檢查** | 離線（需 Node.js） | `node --check` 與 `node .\scripts\test_v3_ai_frontend.cjs` | **`SKIP`** | 0 項（本機未安裝 `node.exe`；本輪未改動任何 `.js`/`.html`/`.css` 檔案） |
| **全市場 8001 掃描壓測與桌面彈窗** | 實機高負載／瀏覽器 OS 權限 | — | **未執行** | 尚未於 8001 實測 2,540 檔全市場掃描耗時與 Windows 系統彈窗（僅 2026-09-15 歷史基準 ~32.7 秒） |

---

## 3. 實測效能與 16GB 資源紀錄

| 量測項目 | 實測數值 | 量測條件與限制說明 |
| --- | --- | --- |
| `app.v3_main:app` 模組匯入占用 | Working Set **51.4 MB**／Private **40.6 MB** | 僅為單純 Python 匯入靜態基準，**非**啟動 uvicorn 或全市場掃描／推論時的高負載峰值 |
| 主機整體記憶體（2026-12-30 22:41，未載入 Ollama） | 已用 **9.93 GB / 15.25 GB**（65%，剩餘 **5.33 GB**）；提交 **18.41 GB / 45.25 GB** | Win32 `GlobalMemoryStatusEx` 實測；16GB 含內顯共享 |
| `qwen3:4b-instruct` 推論占用與卸載 | 載入約 **3.18 GB**（`3,180,247,121` bytes）；結束後 `/api/ps` 歸零 `[]` | 由 A2 實機報告確認；須維持 `OLLAMA_RULE_KEEP_ALIVE=0` 與並發上限 `1` |
| 8000 服務記憶體（於 8001 運作期間） | API **111.8 MB** Private／Native Worker **315.8 MB** Private | `memory_protection_status: normal`，遠低於 2048 MB 警示與 4096 MB 停止門檻 |
| A3 解析延遲（`keep_alive=0` 含冷啟動） | L0 單條件／ASK：**0 ms**；L2 `4b-instruct`：**13.1～23.6 秒**；8 題平均：**9.28 秒** | 均低於核准之 L2 `<= 30 秒`（逾時 60 秒）門檻 |

---

## 4. 服務啟停、備份與回滾 SOP

### 4.1 雙服務獨立啟停（正式目錄 `capital_api`）
- **8000（V1/V2 行情與回補，Codex 維護）**：`.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000`
- **8001（V3 規則、策略、AI、提醒、通知、複合 API）**：
  ```powershell
  cd C:\Users\mitutu\Desktop\股票分析\capital_api
  .\.venv\Scripts\python.exe -m uvicorn app.v3_main:app --host 127.0.0.1 --port 8001
  ```
  - 選用環境變數：
    - `CAPITAL_V3_DAY_READY_TIME=17:30`（預設，盤後更新前自動改用前一交易日）
    - `CAPITAL_MARKET_DATA_API_ENABLED=true` 與 `CAPITAL_MARKET_DATA_API_TOKEN=<>=24字元>`（啟用 A4 私有 API）
    - `OLLAMA_ROUTING_MODE=off`、`OLLAMA_SMALL_ENABLED=false`（預設安全值，不啟用不達標之 1.7B 模型）
    - `OLLAMA_RULE_KEEP_ALIVE=0`（預設，推論後立即釋放 3.18 GB RAM）
  - 重啟 8001 時僅停止 8001 視窗（`Ctrl+C`），**不可停止或重啟 8000**。

### 4.2 SQLite 備份與回復
1. **備份（任何切換或升級前必做）**：
   ```powershell
   $ts = Get-Date -Format 'yyyyMMdd-HHmmss'
   Copy-Item C:\Users\mitutu\Desktop\股票分析\capital_api\data\alerts.sqlite3 "C:\Users\mitutu\Desktop\股票分析\capital_api\data\alerts.sqlite3.bak-$ts"
   Copy-Item C:\Users\mitutu\Desktop\股票分析\capital_api\data\v3_strategies.sqlite3 "C:\Users\mitutu\Desktop\股票分析\capital_api\data\v3_strategies.sqlite3.bak-$ts"
   ```
2. **回復**：先停止 8001（`Ctrl+C`），將備份檔複製覆蓋回原路徑，再重新啟動 8001 確認 `GET http://127.0.0.1:8001/api/v1/screeners` 與 `/api/v1/alerts` 資料筆數一致。

### 4.3 程式碼回滾方式
- 合併前（目前狀態）：正式 `capital_api` 完全未受影響；若欲放棄 `capital_api-antigravity` 修改，僅需在該 worktree 檢查差異並還原即可。
- 合併後若需回滾：在 `capital_api`（`main` 分支）以 `git revert <v3-commit-sha>` 建立反向提交（保留完整 Git 歷史，禁止 `reset --hard` 或 `force push`），再重啟 8001。

---

## 5. 已知限制與 Gate V3 核對清單

| Gate V3 條件 | 目前狀態 | 說明 |
| --- | --- | --- |
| A0 計畫確認與 A1–A5 驗收 | `READY_FOR_REVIEW` | A0–A4 離線與核心實機皆已實測；A5 報告已就緒待核准 |
| 已有功能未重寫／未回歸失效 | **已達成** | 全量 1,090 項離線回歸 `PASS`；0 改動 V1/V2/SHARED |
| 8000 / 8001 隔離與端到端模型／資料實測 | **已達成** | 8000 PID 15808/29920 全程不中斷；2454 買賣與 2330/2886 實機 MySQL＋Ollama 通過 |
| AI 分流實測可用且不執行錯誤條件 | **已達成** | A3 路由器（L0＋`4b-instruct`）8/8 滿分；`1.7b` 維持預設停用 |
| 技術＋籌碼／基本面複合選股驗收 | **後端已達成／前端未整合** | 後端 API 離線＋實機 `PASS`；`/v3` 網頁介面尚未加入籌碼／基本面頁籤與「改用昨日資料」按鈕 |
| 未實測與限制透明揭露 | **已達成** | 已列明：Node.js 前端檢查 `SKIP`、A4 前端未整合、8001 全市場高負載壓測未重跑、8001 未掛 Cloudflare Access（僅限本機 loopback）、A6 標為 `OUT_OF_SCOPE`（留待 V4） |
| 正式資料／排程／帳號安全未遭未核准變更 | **已達成** | 零改動正式 MySQL、正式 SQLite、Windows 排程與 `.env` |
| 使用者核准 V3 結案與 commit | **待使用者核准** | 核准後再同步 `e9e7708`、commit 並合回 `main`；通過後才可啟動 V4 B0 |

---

## 6. 使用者核准結案後的 Git 整合指令（供核准後於本機 PowerShell 執行）

> 請務必先停掉測試 8001 並刪除暫存檔，核准本驗收報告後再手動執行：

```powershell
# 1. 清理測試暫存檔
cd C:\Users\mitutu\Desktop\股票分析\capital_api-antigravity
Remove-Item .\tmp_v3_test.sqlite3, .\tmp_legacy_alerts_test.sqlite3, .\data\alerts.sqlite3 -ErrorAction SilentlyContinue

# 2. 建立 feature/v3 分支並提交已審閱的 V3 變更（先確認 git status 與 git diff --stat）
git checkout -b feature/v3
git status -sb
git add app/ai/ app/api/ai_rules.py app/api/v3_market_data.py app/services/screener_quality.py app/services/v3_market_data_adapter.py app/services/v3_watchlist.py app/v3_main.py scripts/benchmark_v3_ollama_models.py scripts/test_single_stock_entry_live.py scripts/test_v3_ai_frontend.cjs tests/test_ai_preview.py tests/test_ai_router.py tests/test_alerts.py tests/test_notifications.py tests/test_single_stock_entry.py tests/test_v3_market_data.py tests/test_v3_standalone.py docs/dev_progress/V3_PROGRESS.md docs/dev_progress/V3_ACCEPTANCE.md
git diff --cached --stat
git commit -m "Complete V3 standalone hardening, AI router L0/4B, and P6 adapter (A1-A5)"

# 3. 同步最新 main (e9e7708) 並重跑全量離線回歸
git merge main
..\capital_api\.venv\Scripts\python.exe -B -X utf8 .\scripts\run_worker_tests_offline.py

# 4. 全數通過後，回主目錄合併至 main（推送到 GitHub 需另行確認）
cd C:\Users\mitutu\Desktop\股票分析\capital_api
git status -sb
git merge --ff-only feature/v3
```
