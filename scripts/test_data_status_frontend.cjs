// Headless behavior checks of the real page script; no network/browser/DLL.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");
const source = fs.readFileSync(path.join(__dirname, "../app/static/data-status.js"), "utf8");
const pageHtml = fs.readFileSync(path.join(__dirname, "../app/static/data-status.html"), "utf8");
const pageIds = new Set([...pageHtml.matchAll(/\bid="([^"]+)"/g)].map(([, id]) => id));
const response = (data, status = 200) => ({ ok: status < 400, status, json: async () => data });
const flush = () => new Promise(setImmediate);

function eventTarget() {
  const listeners = new Map();
  return {
    addEventListener(name, handler) {
      if (!listeners.has(name)) listeners.set(name, new Set());
      listeners.get(name).add(handler);
    },
    removeEventListener(name, handler) { listeners.get(name)?.delete(handler); },
    emit(name) { return Promise.all([...(listeners.get(name) || [])].map(handler => handler({ type: name }))); },
    listenerCount(name) { return listeners.get(name)?.size || 0; },
  };
}

function createPage({ hidden = false, control, controlHandler, script = source } = {}) {
  const elements = new Map();
  function element(id = "") {
    const attributes = new Map();
    let text = "";
    return { ...eventTarget(), id, value: ["markets", "intervals"].includes(id) ? "all" : id === "target-bars" ? "1200" : "1",
      get textContent() { return text + this.children.map(child => child.textContent).join(""); },
      set textContent(value) { text = String(value); this.children = []; },
      disabled: false, hidden: false, children: [],
      classList: { toggle() {} }, append(...children) { this.children.push(...children); },
      appendChild(child) { this.children.push(child); }, replaceChildren(...children) { text = ""; this.children = children; },
      get childElementCount() { return this.children.length; },
      setAttribute(name, value) { attributes.set(name, String(value)); },
      getAttribute(name) { return attributes.get(name) ?? null; } };
  }
  const calls = [];
  const pendingSummaries = [];
  const timers = new Map();
  let now = 0;
  let nextTimer = 0;
  const mock = { control: control ?? { control_version: 7, state: "paused", worker_active: false, pause_requested: true },
    controlHandler, prepareCount: 0, failPrepareAt: 0, holdFirstPrepare: false, releasePrepare: null,
    ignoreSummaryAbort: false, gapHandler: null };
  const $ = (id) => {
    assert(pageIds.has(id), `Missing element in data-status.html: ${id}`);
    if (!elements.has(id)) elements.set(id, element(id));
    return elements.get(id);
  };
  function timer(fn, ms, interval = null) {
    timers.set(++nextTimer, { fn, due: now + ms, interval });
    return nextTimer;
  }
  function pending(signal, queue, ignoreAbort = false) {
    return new Promise((resolve, reject) => {
      const abort = () => reject(new DOMException("Aborted", "AbortError"));
      if (!ignoreAbort) signal.addEventListener("abort", abort, { once: true });
      queue.push({ signal, finish(data, status) {
        signal.removeEventListener("abort", abort);
        resolve(response(data, status));
      } });
    });
  }
  const document = { ...eventTarget(), hidden, getElementById: $, createElement: () => element() };
  const context = vm.createContext({
    document,
    URLSearchParams, AbortController, Date, performance: { now: () => now },
    window: { ...eventTarget(), confirm: () => true, setInterval(fn, ms) { return timer(fn, ms, ms); },
      setTimeout: timer, clearTimeout(id) { timers.delete(id); } },
    fetch: async (url, options) => {
      calls.push({ url, options, at: now });
      if (url.startsWith("/api/v1/backfill/status")) return pending(options.signal, pendingSummaries, mock.ignoreSummaryAbort);
      if (url === "/api/v1/backfill/control") return mock.controlHandler ? mock.controlHandler(options, pending) : response(mock.control);
      if (url.startsWith("/api/v1/backfill/day-integrity")) return mock.gapHandler ? mock.gapHandler(options, pending) : response({ storage_ready: true, offset: 0, total: 0, items: [] });
      if (url.startsWith("/api/v1/backfill/resume")) {
        mock.control = { control_version: 7, state: "queued" };
        return response({ message: "已排入續跑", control: mock.control });
      }
      if (url.startsWith("/api/v1/backfill/pause")) {
        mock.control = { control_version: 7, state: "paused", pause_requested: true };
        return response({ message: "已請求暫停", control: mock.control });
      }
      if (url === "/api/v1/backfill/regrab-all") {
        mock.prepareCount += 1;
        if (mock.prepareCount === mock.failPrepareAt) throw new Error("模擬準備失敗");
        mock.control = {control_version:7,state:"preparing",preparation_pending:true,preparation_done:0,preparation_total:35};
        const result = response({ message: "完整重抓已受理；準備成功後直接開始", control: mock.control });
        if (mock.holdFirstPrepare && mock.prepareCount === 1) return new Promise((resolve) => { mock.releasePrepare = () => resolve(result); });
        return result;
      }
      throw new Error(`Unexpected request: ${url}`);
    },
  });
  vm.runInContext(script, context);
  async function advance(milliseconds) {
    const end = now + milliseconds;
    await flush();
    while (true) {
      const next = [...timers].sort((a, b) => a[1].due - b[1].due)[0];
      if (!next || next[1].due > end) break;
      const [id, { fn, due, interval }] = next;
      now = due;
      if (interval == null) timers.delete(id);
      else timers.get(id).due += interval;
      fn();
      await flush();
    }
    now = end;
  }
  return { $, elements, context, mock, calls, timers, advance, pendingSummaries, document,
    requests: (endpoint) => calls.filter(call => call.url.split("?")[0] === `/api/v1/backfill/${endpoint}`),
    async visibility(value) { document.hidden = value; await document.emit("visibilitychange"); await flush(); } };
}

function summary(overrides = {}) {
  return { items: [], generated_at: "2026-12-29T03:30:00Z", schedule_logs: [],
    database_query_seconds: 0.2, database_cache_hit: true, database_cache_age_seconds: 1, database_refreshing: false,
    schedule: { state: "disabled", enabled: false, intervals: [] }, ...overrides };
}

async function testPolling() {
  const scenarios = [
    ["paused", { control: { state: "paused", pause_requested: true } }, 13],
    ["idle", { control: { state: "idle" } }, 13],
    ["completed", { control: { state: "completed" } }, 13],
    ["running", { control: { state: "running", worker_active: true } }, 37],
    ["unknown", { control: {} }, 5],
    ["failed", { controlHandler: () => response({ detail: "離線" }, 503) }, 5],
    ["hidden", { hidden: true }, 0],
  ];
  const results = [];
  for (const [state, options, controls] of scenarios) {
    const page = createPage(options);
    await page.advance(180000);
    assert.equal(page.requests("status").length, 0, state);
    assert.equal(page.requests("day-integrity").length, 0, state);
    assert.equal(page.requests("control").length, controls, state);
    assert.equal(page.calls.some(call => call.options.method === "POST"), false, state);
    assert.equal(page.timers.size, state === "hidden" ? 0 : 1, state);
    if (state === "unknown" || state === "failed") {
      assert.deepEqual(page.requests("control").map(call => call.at), [0, 15000, 45000, 105000, 165000]);
      assert.match(page.$("worker-state").textContent, /未知/);
      assert.match(page.$("control-status").textContent, /讀取失敗/);
    }
    results.push({ state, seconds: 180, control: controls, status: 0 });
  }
  console.log("180-second polling counts:", JSON.stringify(results));
}

async function testManualSummary() {
  const page = createPage();
  const { $, pendingSummaries, requests } = page;
  await page.advance(0);
  assert.equal($('active-total').textContent, "—");
  assert.match($("status-rows").textContent, /尚未載入/);
  assert.equal($("reload").textContent, "載入市場摘要");
  let click = $("reload").emit("click");
  await $("reload").emit("click");
  assert.equal(requests("status").length, 1);
  assert.match(requests("status")[0].url, /refresh=true$/);
  assert.equal($("continue").disabled, false);
  assert.equal($("pause").disabled, false);
  pendingSummaries.shift().finish(summary({ database_cache_hit: false, database_refreshing: true }));
  await click;
  await $("reload").emit("click");
  assert.equal(requests("status").length, 1, "即使回應立即完成也要擋住快速重複點擊");
  assert.equal($("active-total").textContent, "—", "冷快取不可顯示假零筆");
  assert.match($("query-status").textContent, /尚未取得首次快照/);
  assert.equal($("reload").textContent, "查看摘要更新結果");
  await page.advance(180000);
  assert.equal(requests("status").length, 1, "背景快照建立中不可觸發額外 GET");
  click = $("reload").emit("click");
  assert.doesNotMatch(requests("status")[1].url, /refresh=true/, "只在使用者查看結果時，使用既有非強制 GET");
  pendingSummaries.shift().finish(summary());
  await click;
  assert.match($("query-status").textContent, /快照已就緒/);
  assert.doesNotMatch($("generated-at").textContent, /已滿 1 分鐘/);
  await page.advance(1000);
  click = $("reload").emit("click");
  pendingSummaries.shift().finish(summary({ database_error: "短暫失敗" }));
  await click;
  assert.match($("generated-at").textContent, /上次結果/);
  await page.advance(60000);
  assert.match($("generated-at").textContent, /已滿 1 分鐘/);

  click = $("reload").emit("click");
  const failed = pendingSummaries.shift();
  await page.advance(20000);
  await click;
  assert.equal(failed.signal.aborted, true);
  assert.match($("query-status").textContent, /要求逾時.*保留上次結果/);
  assert.match($("generated-at").textContent, /已滿 1 分鐘/);
  assert.equal(requests("status").length, 4);

  click = $("reload").emit("click");
  pendingSummaries.shift().finish(summary({ database_cache_hit: false, database_error: "資料庫離線" }));
  await click;
  assert.match($("query-status").textContent, /資料庫離線.*保留上次結果/);
  assert.match($("generated-at").textContent, /已滿 1 分鐘/);

  await page.advance(1000);
  page.mock.ignoreSummaryAbort = true;
  const obsolete = $("reload").emit("click");
  const old = pendingSummaries.shift();
  $("markets").value = "1";
  await $("markets").emit("change");
  $("intervals").value = "day";
  await $("intervals").emit("change");
  assert.equal(old.signal.aborted, true);
  assert.equal($("active-total").textContent, "—");
  assert.match($("day-gaps-status").textContent, /市場篩選已變更/);
  assert.equal(requests("status").length, 6, "快速切換篩選不可發出摘要查詢");
  click = $("reload").emit("click");
  assert.match(requests("status")[6].url, /markets=1&intervals=day/);
  pendingSummaries.shift().finish(summary({ database_cache_age_seconds: 20 }));
  await click;
  const currentTime = $("generated-at").textContent;
  old.finish(summary({ generated_at: "2026-01-01T00:00:00Z" }));
  await obsolete;
  assert.equal($("generated-at").textContent, currentTime, "舊篩選的遲到結果不可蓋掉目前畫面");
  $("markets").value = "all";
  $("intervals").value = "all";
  await $("intervals").emit("change");
  assert.match($("generated-at").textContent, /摘要快照.*已滿 1 分鐘/, "回到原篩選顯示上次快照");
  assert.equal(requests("status").length, 7);
  assert.equal(page.calls.some(call => call.options.method === "POST"), false, "手動摘要不能啟動或續跑抓取");
  console.log("Manual summary: cold, cached, stale, DB error, timeout, same-click debounce and changed-scope responses passed.");
}

async function testLifecycleAndActions() {
  const page = createPage();
  const { $, context, requests, pendingSummaries, document, mock } = page;
  await page.advance(0);
  const clicking = $("reload").emit("click");
  const summaryRead = pendingSummaries.shift();
  assert.equal($("continue").disabled, false, "慢查詢不能鎖住繼續按鈕");
  assert.equal($("pause").disabled, false);
  await Promise.all([$("continue").emit("click"), $("continue").emit("click")]);
  assert.equal(requests("resume").length, 1);
  assert.equal($("operation-status").textContent, "已排入續跑");
  assert.equal($("continue").disabled, false, "POST 完成後不能等待 SQL 才解除按鈕");
  assert.equal(requests("status").length, 1, "續跑不能自動載入摘要");
  await page.visibility(true);
  await clicking;
  assert.equal(summaryRead.signal.aborted, true);
  const controls = requests("control").length;
  await page.advance(180000);
  assert.equal(requests("control").length, controls);
  assert.equal(page.timers.size, 0);
  await page.visibility(false);
  assert.equal(requests("control").length, controls + 1);
  assert.equal(requests("status").length, 1);
  assert.equal($("operation-status").textContent, "已排入續跑");
  assert.match($("query-status").textContent, /尚未載入/);

  const pendingControl = [];
  mock.controlHandler = (options, hold) => hold(options.signal, pendingControl);
  await page.advance(15000);
  assert.equal(pendingControl.length, 1);
  await context.window.emit("pagehide");
  await flush();
  assert.equal(pendingControl[0].signal.aborted, true);
  assert.equal(page.timers.size, 0);
  assert.equal(document.listenerCount("visibilitychange"), 0);
  mock.controlHandler = null;
  await context.window.emit("pageshow");
  await context.window.emit("pageshow");
  await flush();
  assert.equal(document.listenerCount("visibilitychange"), 1);
  assert.equal(page.timers.size, 1);
  assert.equal(requests("status").length, 1);

  await $("pause").emit("click");
  assert.equal(requests("pause").length, 1);
  assert.match($("worker-state").textContent, /已暫停/);
  assert.equal(requests("status").length, 1);
  mock.gapHandler = () => response({ storage_ready:true, offset:0, total:250, items:[] });
  await $("day-gaps-load").emit("click");
  assert.equal(requests("day-integrity").length, 1);
  assert.equal($("day-gaps-next").disabled, false);
  const gapReads = [];
  mock.gapHandler = (options, hold) => hold(options.signal, gapReads);
  const gap = $("day-gaps-next").emit("click");
  assert.match(requests("day-integrity")[1].url, /offset=200/);
  await page.visibility(true);
  await gap;
  assert.equal(gapReads[0].signal.aborted, true);
  await page.visibility(false);
  assert.equal(requests("day-integrity").length, 2);

  const checks = [];
  mock.controlHandler = (options, hold) => hold(options.signal, checks);
  const regrab = $("prepare-all").emit("click");
  await page.visibility(true);
  await regrab;
  assert.equal(checks[0].signal.aborted, true);
  assert.equal(requests("regrab-all").length, 0, "離開頁面取消前置確認，不可送出重抓 POST");
  console.log("Lifecycle: hide and BFCache cancel pending reads, one timer on return, controls and gap paging remain manual.");
}

async function testProgressTransitions() {
  const running = { control_version: 7, state: "running", worker_active: true, current_symbol: "2330",
    current_market: 0, current_interval: "day", checkpoint: "2026-12-28" };
  const page = createPage({ control: running });
  await page.advance(0);
  assert.match(page.$("worker-detail").textContent, /2330.*2026-12-28/);
  page.mock.control = { ...running, current_symbol: "2454", checkpoint: "2026-12-29" };
  await page.advance(5000);
  assert.match(page.$("worker-detail").textContent, /2454.*2026-12-29/);
  await page.$("pause").emit("click");
  await flush();
  assert.match(page.$("worker-state").textContent, /已暫停/);
  const pausedRequests = page.requests("control").length;
  await page.advance(14999);
  assert.equal(page.requests("control").length, pausedRequests);
  await page.advance(1);
  assert.equal(page.requests("control").length, pausedRequests + 1);
  await page.$("continue").emit("click");
  await flush();
  assert.match(page.$("worker-state").textContent, /已排入續跑/);
  page.mock.control = running;
  await page.advance(15000);
  assert.match(page.$("worker-state").textContent, /執行中/);
  page.mock.controlHandler = () => response({ detail: "離線" }, 503);
  await page.advance(5000);
  assert.match(page.$("worker-state").textContent, /未知/);
  page.mock.controlHandler = null;
  await page.advance(15000);
  assert.match(page.$("worker-state").textContent, /執行中/);
  const recoveredRequests = page.requests("control").length;
  await page.advance(5000);
  assert.equal(page.requests("control").length, recoveredRequests + 1);
  assert.equal(page.requests("status").length, 0);
  console.log("Progress transitions: live checkpoint, pause, queued resume, recovery and poll cadence verified.");
}

async function main() {
  await testPolling();
  await testManualSummary();
  await testLifecycleAndActions();
  await testProgressTransitions();
  const { context, elements, calls, timers, mock } = createPage();
  await flush();
  assert.equal(vm.runInContext("formatFetchDuration(47.126)",context),"47.13 秒／檔");
  assert.equal(vm.runInContext("formatFetchDuration(0)",context),"0.00 秒／檔");
  assert.equal(vm.runInContext("formatFetchDuration(null)",context),"—");
  assert.equal(vm.runInContext("formatFetchDuration(undefined)",context),"—");
  context.exclusionWorker = {state:"running",current_symbol:"TSLQ",current_interval:"week",
    history_exclusions:[{symbol:"TSLQ",interval:"week",start_date:"2017-12-04",end_date:"2017-12-10"}]};
  vm.runInContext("renderWorker(exclusionWorker)",context);
  assert.match(elements.get("worker-detail").textContent,/已明確排除 TSLQ\/week 2017-12-04～2017-12-10/);
  assert.match(elements.get("worker-detail").textContent,/不寫入、不計入根數/);
  vm.runInContext('renderWorker({state:"running",current_symbol:"2330",history_exclusions:[]})',context);
  assert.doesNotMatch(elements.get("worker-detail").textContent,/已明確排除/);
  vm.runInContext('renderWorker({state:"waiting_backfill",day_first:true,priority_phase:"day",day_pending:3})',context);
  assert.match(elements.get("worker-detail").textContent,/日 K 正常抓取優先，待補齊留到所有週期正常抓取之後/);
  vm.runInContext('renderWorker({state:"running",day_first:true,priority_phase:"other"})',context);
  assert.match(elements.get("worker-detail").textContent,/其他週期正常抓取中，日 K 待補齊不阻擋/);
  vm.runInContext('renderWorker({state:"waiting_backfill",day_first:true,priority_phase:"recovery",day_pending:3})',context);
  assert.match(elements.get("worker-detail").textContent,/所選週期正常抓取輪已結束.*日 K 3 筆工作/);
  vm.runInContext('renderWorker({state:"waiting_review",pending_review:10,pending_review_symbols:1,pending_review_dates:10,pending_review_periods:2})',context);
  assert.match(elements.get("worker-detail").textContent,/待查 1 檔／10 個日期；另 2 個週月期間/);
  assert.doesNotMatch(elements.get("worker-detail").textContent,/10 檔/);
  vm.runInContext('renderWorker({day_integrity:{checked_symbols:1,complete_symbols:0,available_history_symbols:0,blocked_symbols:0,unresolved_symbols:1,unresolved_dates:10}})',context);
  assert.match(elements.get("worker-detail").textContent,/待查 1 檔／10 個日期/);
  assert.equal(vm.runInContext('formatDayGapCounts({blocked_symbols:0,unresolved_dates:10})',context),
    "待查商品數尚未統計／10 個日期","舊快照的排程 blocked 數不能冒充待查商品數");
  vm.runInContext('renderWorker({state:"running",day_integrity_scheduled:false,day_integrity_schedule_reason:"交易日，不執行完整驗收"})',context);
  assert.match(elements.get("day-maintenance-detail").textContent,/交易日，不執行完整驗收/);
  vm.runInContext('renderWorker({state:"waiting_backfill",worker_active:true,day_integrity_maintenance:{active:true,state:"running",as_of_date:"2026-10-23",day_integrity_checked:20,current_symbol:"2330",current_market:0}})',context);
  assert.match(elements.get("day-maintenance-detail").textContent,/休市日日 K 驗收：執行中/);
  assert.match(elements.get("day-maintenance-detail").textContent,/截止 2026-10-23；已檢查 20 檔/);
  assert.match(elements.get("day-maintenance-detail").textContent,/一般抓取計畫與斷點保留/);
  vm.runInContext('renderWorker({state:"completed",worker_active:false,day_integrity_maintenance:{active:true,state:"running"}})',context);
  assert.doesNotMatch(elements.get("day-maintenance-detail").textContent,/驗收：執行中/,
    "重開後的舊 active 旗標不能冒充正在執行");
  assert.equal(timers.size, 1, "休市日驗收顯示不新增輪詢");
  const item={market_no:0,market_name:"上市",interval:"60m",tracked_symbols:1,active_instruments:1,
    storage_ready:true,coverage_percent:100,job_counts:{pending:0,running:0,completed:1,failed:0,insufficient_history:0},
    average_fetch_seconds:47.126,average_fetch_sample_count:1};
  context.durationData={items:[item],generated_at:"2026-10-15T00:00:00Z",schedule_logs:[],schedule:{state:"disabled",enabled:false,intervals:[]}};
  vm.runInContext("render(durationData)",context);
  const marketRows = elements.get("status-rows");
  const row = marketRows.children[0];
  const details = (label) => {
    const entries = marketRows.children[1].children[0].children[0].children;
    return entries.find(group => group.children[0].textContent === label)?.children[1].textContent;
  };
  assert.equal(row.children.length, 10);
  assert.equal(details("平均抓取時間"), "47.13 秒／檔（樣本 1 檔）");
  const toggle = row.children[9].children[0];
  assert.equal(toggle.getAttribute("aria-expanded"), "false");
  await toggle.emit("click");
  assert.equal(toggle.getAttribute("aria-expanded"), "true");
  assert.equal(marketRows.children[1].hidden, false);
  delete item.average_fetch_seconds; delete item.average_fetch_sample_count;
  vm.runInContext("render(durationData)",context);
  assert.equal(details("平均抓取時間"), "—（樣本 0 檔）");
  item.job_counts.pending=4;
  item.pending_phases={latest:1,catchup:1,history:2,unknown:0};
  item.checked_through="2026-10-15";item.checked_symbols=1;
  item.data_missing_symbols=1;item.unfinished_symbols=1;
  item.data_through="2026-10-12";
  vm.runInContext("render(durationData)",context);
  const classified=marketRows.children[0];
  assert.equal(classified.children[4].textContent, "1");
  assert.deepEqual([details("長缺口等待"), details("歷史等待"), details("待分類")], ["1", "2", "0"]);
  assert.equal(details("無 K 線商品"), "1 檔");
  assert.equal(classified.children[7].textContent, "2026-10-12");
  assert.match(classified.children[7].title,/不代表已完成/);
  assert.match(classified.children[8].textContent,/2026-10-15/);
  elements.get("target-bars").value="";
  assert.equal(vm.runInContext('params(true).has("target_bars")',context),false,"留空不可偷送 1200 蓋過週月目標");
  elements.get("target-bars").value="700";
  assert.equal(vm.runInContext('params(true).get("target_bars")',context),"700");
  item.interval="week";item.target_bars=560;
  vm.runInContext("render(durationData)",context);
  assert.equal(marketRows.children[0].children[1].textContent, "week");
  item.interval="month";item.target_bars=100;
  vm.runInContext("render(durationData)",context);
  assert.equal(marketRows.children[0].children[1].textContent, "month");
  context.workerFixture={state:"waiting_backfill",deferred:2,current_symbol:"2330",current_market:0,
    current_interval:"day",queue_phase:"history",checkpoint:"2025-01-01",next_retry_at:"2026-10-15T15:00:00Z",
    group_plan:{oldest_checked_through:"2026-10-14",suspended_symbols:1,unknown_lagging_symbols:2},
    suspensions:{state:"partial"}};
  vm.runInContext("renderWorker(workerFixture)",context);
  assert.match(elements.get("worker-state").textContent,/慢速補齊等待中/);
  assert.match(elements.get("worker-detail").textContent,/較舊歷史補齊/);
  assert.match(elements.get("worker-detail").textContent,/不強迫全族群/);
  assert.match(elements.get("worker-detail").textContent,/不依過期名單跳過/);
  context.workerFixture.memory_samples=[{stage:"after_write_release",private_mb:2500,working_set_mb:2400,delta_mb:10,gc:false}];
  context.workerFixture.memory_resume_mb=3072;
  vm.runInContext("renderWorker(workerFixture)",context);
  assert.equal(elements.get("memory-rows").children.length,1);
  assert.match(elements.get("worker-memory").textContent,/3072/);

  context.workerFixture.pause_kind="memory";
  context.workerFixture.memory_resume_ready=false;
  vm.runInContext("renderWorker(workerFixture)",context);
  assert.match(elements.get("worker-memory").textContent,/尚未取得恢復觀察結果/);
  context.workerFixture.memory_observed_at="2026-10-18T00:00:00Z";
  vm.runInContext("renderWorker(workerFixture)",context);
  assert.match(elements.get("worker-memory").textContent,/記憶體恢復條件：尚未符合/);
  context.workerFixture.memory_resume_ready=true;
  context.workerFixture.pause_requested=true;
  const postsBeforeMemoryRender=calls.filter(call=>call.options.method==="POST").length;
  vm.runInContext("renderWorker(workerFixture)",context);
  assert.match(elements.get("worker-memory").textContent,/記憶體恢復條件：已符合/);
  assert.match(elements.get("worker-memory").textContent,/仍須符合交易日、群益連線及未手動暫停/);
  assert.match(elements.get("worker-state").textContent,/已請求安全暫停/);
  assert.equal(calls.filter(call=>call.options.method==="POST").length,postsBeforeMemoryRender,"記憶體顯示就緒不可自動 POST 續跑");

  const preparePosts = () => calls.filter(call => call.url === "/api/v1/backfill/regrab-all");
  const postCount = () => calls.filter(call => call.options.method === "POST").length;
  let before = calls.length;
  context.window.confirm = () => false;
  await vm.runInContext("prepareAllBackfill()",context);
  assert.equal(calls.length,before,"取消確認不能送出任何要求");
  context.window.confirm = () => true;
  mock.control = {control_version:5,state:"paused"};
  before=postCount();
  await vm.runInContext("prepareAllBackfill()",context);
  assert.equal(postCount(),before,"舊API不可把忽略 force 的增量準備當成完整重抓");
  assert.match(elements.get("operation-status").textContent,/尚未載入/);
  mock.control = {control_version:7,state:"running",worker_active:true};
  await vm.runInContext("prepareAllBackfill()",context);
  assert.equal(postCount(),before,"執行中的工作不得被重抓準備重設");
  assert.match(elements.get("operation-status").textContent,/安全暫停/);

  mock.control={control_version:7,state:"paused",worker_active:false,pause_requested:true};
  elements.get("markets").value="0";elements.get("intervals").value="day";elements.get("target-bars").value="777";
  mock.prepareCount=0;mock.holdFirstPrepare=true;
  const resumeCalls=calls.filter(call=>call.url.startsWith("/api/v1/backfill/resume")).length;
  const preparing=vm.runInContext("prepareAllBackfill()",context);
  await new Promise(setImmediate);
  assert.equal(elements.get("prepare-all").disabled,true);
  await vm.runInContext("prepareAllBackfill()",context);
  assert.equal(mock.prepareCount,1,"重複點擊不得再準備另一批");
  mock.releasePrepare(); await preparing;
  assert.equal(preparePosts().length,1);
  for (const call of preparePosts()) {
    assert.equal(call.url.includes("?"),false,"完整重抓依系統週期設定，不偷用篩選欄位");
    assert.equal(call.options.method,"POST");
  }
  assert.equal(calls.filter(call=>call.url.startsWith("/api/v1/backfill/resume")).length,resumeCalls,"由後端鎖內接續，前端不可額外送 resume");
  assert.match(elements.get("operation-status").textContent,/準備成功後直接開始/);
  assert.match(elements.get("worker-detail").textContent,/獨占工作鎖.*0\/35/);
  assert.equal(elements.get("prepare-all").disabled,false);
  mock.control={control_version:7,state:"paused",worker_active:false,pause_requested:true};
  mock.holdFirstPrepare=false;mock.prepareCount=0;mock.failPrepareAt=1;
  const beforeFailure=preparePosts().length;
  await vm.runInContext("prepareAllBackfill()",context);
  assert.equal(preparePosts().length-beforeFailure,1,"失敗後不可自動重送");
  assert.match(elements.get("operation-status").textContent,/未確認啟動.*模擬準備失敗/);
  assert.equal(calls.filter(call=>call.url.startsWith("/api/v1/backfill/resume")).length,resumeCalls);
  context.workerFixture.current_requery=true;
  vm.runInContext("renderWorker(workerFixture)",context);
  assert.match(elements.get("worker-detail").textContent,/完整範圍重抓/);
  context.workerFixture.current_requery=false;
  context.workerFixture.current_refresh=true;
  context.workerFixture.current_target_bars=10;
  vm.runInContext("renderWorker(workerFixture)",context);
  assert.match(elements.get("worker-detail").textContent,/日常最新根數回抓/);
  assert.match(elements.get("worker-detail").textContent,/本輪回抓目標 10/);
  context.scheduleFixture={enabled:true,state:"waiting",timezone:"Asia/Taipei",local_time:"18:30",
    markets:[0],intervals:["1m","5m","15m","60m","day","week","month"],target_bars:1200,
    target_bars_by_interval:{"1m":1200,"5m":1200,"15m":1200,"60m":1200,day:1200,week:560,month:100},
    refresh_bars_by_interval:{"1m":1200,"5m":240,"15m":60,"60m":20,day:10,week:5,month:2}};
  vm.runInContext("renderSchedule(scheduleFixture)",context);
  assert.match(elements.get("schedule-detail").textContent,/日常回抓目標/);
  assert.match(elements.get("schedule-detail").textContent,/1m:1200.*5m:240.*15m:60.*60m:20.*day:10.*week:5.*month:2/);
  assert.match(elements.get("schedule-detail").textContent,/初始化／重抓目標另計/);
  context.scheduleFixture.aggregate_week_month_from_day=true;
  vm.runInContext("renderSchedule(scheduleFixture)",context);
  assert.match(elements.get("schedule-detail").textContent,/每日由日K重算（含本週暫定）.*week:5/);
  assert.match(elements.get("schedule-detail").textContent,/每日由日K重算（含本月暫定）.*month:2/);
  assert.doesNotMatch(elements.get("schedule-detail").textContent,/每週最後交易日|每月最後交易日/);
  context.workerFixture.current_aggregate_from_day=true;
  context.workerFixture.source_window_start="2026-09-01";
  context.workerFixture.source_window_end="2026-10-20";
  vm.runInContext("renderWorker(workerFixture)",context);
  assert.match(elements.get("worker-detail").textContent,/完整日K範圍重算.*同期資料覆寫.*2026-09-01～2026-10-20/);
  const callsBeforeGapRender=calls.length;
  context.gapFixture={storage_ready:true,total:1,offset:0,summary:[{market_no:0,status:"unresolved",symbols:1,as_of_date:"2026-10-20"}],
    items:[{market_no:0,symbol:"2330",candle_date:"2026-10-19",status:"unresolved",reason:"missing_bar",attempt_count:2,next_retry_at:null}]};
  vm.runInContext('renderDayGaps(gapFixture)',context);
  assert.match(elements.get("day-gaps-status").textContent,/待核日期共 1 筆/);
  assert.equal(elements.get("day-gap-rows").children[0].children[2].textContent,"2026-10-19");
  assert.equal(elements.get("day-gap-rows").children[0].children[3].textContent,"待查證／補抓");
  context.gapFixture={storage_ready:false,items:[],total:0,offset:0};
  vm.runInContext('renderDayGaps(gapFixture)',context);
  assert.match(elements.get("day-gaps-status").textContent,/未檢查當成完整/);
  context.gapFixture={storage_ready:true,assessment_total:0,summary:[],items:[],assessments:[],total:0,offset:0};
  vm.runInContext('renderDayGaps(gapFixture)',context);
  assert.equal(elements.get("day-gap-rows").children.length,0);
  assert.match(elements.get("day-gaps-status").textContent,/尚未重新驗收，不代表資料完整/);
  assert.equal(calls.length,callsBeforeGapRender,"缺口顯示不可自動抓取、登入或排入新的輪詢");
  await flush();
  assert.equal(timers.size, 1);
  assert.equal(calls.filter(call => call.url.startsWith("/api/v1/backfill/status")).length, 0);
  console.log("Status checks passed: main columns, expandable history and statistics, distinct product/date counts, checked dates, memory telemetry and old API fallback.");
  console.log("Regrab-all checks passed: confirmation, version/active-worker guards, one backend orchestration, no duplicate clicks/retries, no frontend resume race.");
}

main().catch((error) => { console.error(error); process.exitCode = 1; });
