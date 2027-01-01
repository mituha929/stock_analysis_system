"use strict";

const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
const standaloneMode = document.body.dataset.v3Mode === "standalone";
const state = { fields: [], alerts: [], notifications: [], screeners: [], schedulesById: {}, compositeStrategies: [], deleteId: null };
let desktopBusy = false;
let compositeBearerToken = "";
const aiAlertState = { preview: null, busy: false };
const aiModifyState = { strategy: null, preview: null, busy: false };
const scheduleState = { strategy: null, busy: false };

const PRESETS = {
  price_ma20: { field: "price", operator: ">", value: { field: "ma20" } },
  cross_ma20: { field: "price", operator: "cross_above", value: { field: "ma20" } },
  score: { combinator: "and", rules: [
    { field: "direction_score", operator: ">=", value: 65 },
    { field: "risk_score", operator: "<=", value: 60 },
  ] },
  volume: { combinator: "and", rules: [
    { field: "volume_ratio_20d", operator: ">=", value: 1.5 },
    { field: "rsi14", operator: "<=", value: 70 },
  ] },
};

function formatJSON(value) { return JSON.stringify(value, null, 2); }
function parseJSON(text, label = "Rule JSON") {
  try { return JSON.parse(text); }
  catch (error) { throw new Error(`${label} 格式錯誤：${error.message}`); }
}
function asNumber(value) { return value === "" ? null : Number(value); }
function fmtNumber(value) {
  return value === null || value === undefined ? "—" : new Intl.NumberFormat("zh-TW", { maximumFractionDigits: 2 }).format(value);
}
function fmtTime(value) {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? String(value) : new Intl.DateTimeFormat("zh-TW", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false }).format(date);
}
function splitValues(value) { return value.split(/[,，\s]+/).map(item => item.trim()).filter(Boolean); }

function node(tag, className, textValue) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (textValue !== undefined) element.textContent = textValue;
  return element;
}
function append(parent, ...children) { children.filter(Boolean).forEach(child => parent.append(child)); return parent; }
function button(textValue, className, action, dataset = {}) {
  const element = node("button", className, textValue);
  element.type = "button";
  element.dataset.action = action;
  Object.assign(element.dataset, dataset);
  return element;
}

function toast(message, tone = "ok") {
  const element = $("#toast");
  element.textContent = message;
  element.className = `toast show ${tone}`;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => { element.className = "toast"; }, 3500);
}

function errorText(error) {
  if (error instanceof Error) return error.message;
  return String(error || "發生未知錯誤");
}

async function api(path, options = {}) {
  const config = { ...options, headers: { ...(options.headers || {}) } };
  if (config.body && typeof config.body !== "string") {
    config.headers["Content-Type"] = "application/json";
    config.body = JSON.stringify(config.body);
  }
  const response = await fetch(path, config);
  const text = await response.text();
  let payload = null;
  if (text) {
    try { payload = JSON.parse(text); } catch { payload = text; }
  }
  if (!response.ok) {
    const detail = payload?.detail;
    const message = Array.isArray(detail)
      ? detail.map(item => `${(item.loc || []).slice(1).join(".")}：${item.msg}`).join("；")
      : (detail && typeof detail === "object" && detail.message)
        ? detail.message
        : detail || (typeof payload === "string" ? payload : `HTTP ${response.status}`);
    const err = new Error(message);
    err.status = response.status;
    err.detail = detail;
    throw err;
  }
  return payload;
}

function activity(action, status, detail) {
  const records = JSON.parse(sessionStorage.getItem("v3-activity") || "[]");
  records.unshift({ action, status, detail, at: new Date().toISOString() });
  sessionStorage.setItem("v3-activity", JSON.stringify(records.slice(0, 30)));
  renderActivity();
}

function renderActivity() {
  const target = $("#activity-log");
  const records = JSON.parse(sessionStorage.getItem("v3-activity") || "[]");
  target.replaceChildren();
  if (!records.length) { target.append(node("p", "empty", "尚無操作紀錄。")); return; }
  records.forEach(record => {
    const row = node("div", "activity-row");
    append(row,
      node("span", `activity-dot ${record.status}`),
      append(node("div"), node("b", "", record.action), node("p", "", record.detail)),
      node("time", "", fmtTime(record.at)),
    );
    target.append(row);
  });
}

const TITLES = {
  overview: "V3 功能總覽", rules: "規則測試", alerts: "提醒監控",
  notifications: "通知紀錄", screener: "選股與排序", saved: "儲存策略",
  ai: "AI 選股：預覽與確認", composite: "籌碼與基本面複合選股",
};
function showView(view, updateHash = true) {
  if (!TITLES[view] || (view === "composite" && !standaloneMode)) view = "overview";
  $$(".view").forEach(section => section.classList.toggle("active", section.dataset.page === view));
  $$(".nav-item").forEach(item => item.classList.toggle("active", item.dataset.view === view));
  $("#page-title").textContent = TITLES[view];
  if (updateHash) history.replaceState(null, "", `#${view}`);
  window.scrollTo({ top: 0, behavior: "smooth" });
  if (view === "alerts") loadAlerts();
  if (view === "notifications") loadNotifications();
  if (view === "saved") loadSaved();
  if (view === "composite" && compositeBearerToken) loadCompositeStrategies(true);
}

function setBadge(element, status, textValue) {
  element.className = `status-badge ${status}`;
  element.textContent = textValue;
}

function renderRuleResult(result) {
  const target = $("#rule-summary");
  target.replaceChildren();
  const tone = result.status === "matched" ? "matched" : result.status === "insufficient_data" ? "unknown" : "not-matched";
  setBadge($("#rule-badge"), tone, result.status === "matched" ? "符合" : result.status === "insufficient_data" ? "資料不足" : "不符合");
  const stats = node("div", "result-stats");
  [["股票", `${result.symbol} ${result.name || ""}`], ["符合條件", `${result.matched_count}/${result.total_rules}`], ["K 線筆數", result.candle_count], ["資料日期", fmtTime(result.latest_candle_at)]].forEach(([label, value]) => {
    append(stats, append(node("div"), node("small", "", label), node("strong", "", String(value ?? "—"))));
  });
  target.append(stats);
  const list = node("div", "reason-list");
  (result.details || []).forEach(detail => {
    const item = node("div", `reason ${detail.status || (detail.matched ? "matched" : "not-matched")}`);
    append(item, node("b", "", detail.reason || detail.path), node("small", "", `實際 ${fmtNumber(detail.actual)} · 比較值 ${fmtNumber(detail.expected)}`));
    list.append(item);
  });
  if (!(result.details || []).length) list.append(node("p", "empty", "API 未回傳規則明細。"));
  target.append(list);
  (result.warnings || []).forEach(value => target.append(node("p", "warning", value)));
}

async function runRuleTest(event) {
  event.preventDefault();
  const submit = event.submitter;
  submit.disabled = true;
  setBadge($("#rule-badge"), "working", "執行中");
  try {
    const symbol = $("#rule-symbol").value.trim().toUpperCase();
    const payload = { rule: parseJSON($("#rule-json").value), history_interval: $("#rule-interval").value, candle_table: $("#rule-table").value };
    const result = await api(`/api/v1/rules/test/${encodeURIComponent(symbol)}`, { method: "POST", body: payload });
    $("#rule-raw").textContent = formatJSON(result);
    renderRuleResult(result);
    activity("單股規則測試", "ok", `${symbol}：${result.status}，符合 ${result.matched_count}/${result.total_rules}`);
    toast("單股規則測試完成");
  } catch (error) {
    setBadge($("#rule-badge"), "error", "錯誤");
    $("#rule-summary").textContent = errorText(error);
    $("#rule-raw").textContent = errorText(error);
    activity("單股規則測試", "error", errorText(error));
    toast(errorText(error), "error");
  } finally { submit.disabled = false; }
}

async function loadFields(openDialog = false) {
  try {
    const result = await api("/api/v1/rules/fields");
    state.fields = result.fields || [];
    $("#metric-fields").textContent = state.fields.length;
    const target = $("#fields-list");
    target.replaceChildren();
    state.fields.forEach(field => {
      const card = node("article", "field-card");
      append(card, node("b", "", field.field), node("small", "", `${field.type} · ${field.operators.join("  ")}`));
      target.append(card);
    });
    if (openDialog) $("#fields-dialog").showModal();
    return result;
  } catch (error) { if (openDialog) toast(errorText(error), "error"); throw error; }
}

function alertPayload() {
  return {
    name: $("#alert-name").value.trim(), symbol: $("#alert-symbol").value.trim().toUpperCase(),
    source: $("#alert-source").value, enabled: true,
    check_interval_seconds: Number($("#alert-interval").value), cooldown_seconds: Number($("#alert-cooldown").value),
    quote_max_age_seconds: 60, history_interval: "day", candle_table: "candles",
    rule: parseJSON($("#alert-rule-json").value),
  };
}

function alertStateText(alert) {
  if (!alert.config.enabled) return "已停用";
  return ({ WAITING: "等待觸發", TRIGGERED: "已觸發", COOLDOWN: "冷卻中", RESET: "等待重置" })[alert.state] || alert.state;
}

function renderAlerts() {
  const target = $("#alerts-list");
  target.replaceChildren();
  if (!state.alerts.length) { target.append(node("p", "empty panel", "目前沒有提醒。可用左側表單建立第一個提醒。")); return; }
  state.alerts.forEach(alert => {
    const config = alert.config;
    const card = node("article", "panel item-card alert-card");
    const title = append(node("div", "item-title"), node("span", `state-light ${alert.config.enabled ? alert.state.toLowerCase() : "disabled"}`), append(node("div"), node("h3", "", config.name), node("p", "", `${config.symbol} · ${config.source.toUpperCase()} · 每 ${config.check_interval_seconds} 秒`)));
    const status = node("span", "status-badge idle", alertStateText(alert));
    const meta = node("div", "item-meta");
    [["最近檢查", fmtTime(alert.last_checked_at)], ["最近觸發", fmtTime(alert.last_triggered_at)], ["觸發次數", alert.trigger_count], ["上次判斷", alert.last_result?.status || "尚未建立基準"]].forEach(([label, value]) => append(meta, append(node("div"), node("small", "", label), node("b", "", String(value)) )));
    const actions = append(node("div", "item-actions"),
      button("立即檢查", "primary small", "check-alert", { id: alert.id }),
      button("清除基準", "secondary small", "reset-alert", { id: alert.id }),
      button(config.enabled ? "停用" : "啟用", "secondary small", "toggle-alert", { id: alert.id, enabled: String(!config.enabled) }),
      button("刪除", "danger-link", "delete-alert", { id: alert.id }),
    );
    append(card, append(node("div", "item-header"), title, status), meta);
    if (alert.last_error) card.append(node("p", "error-box", alert.last_error));
    if (alert.last_result?.reasons?.length) card.append(node("p", "reason-line", alert.last_result.reasons.join("；")));
    card.append(actions);
    target.append(card);
  });
}

async function loadAlerts(silent = false) {
  try {
    state.alerts = await api("/api/v1/alerts");
    renderAlerts();
    $("#metric-alerts").textContent = state.alerts.filter(item => item.config.enabled).length;
  } catch (error) { if (!silent) toast(errorText(error), "error"); }
}

async function createAlert(event) {
  event.preventDefault();
  const submit = event.submitter;
  submit.disabled = true;
  try {
    const result = await api("/api/v1/alerts", { method: "POST", body: alertPayload() });
    $("#alert-raw").textContent = formatJSON(result);
    activity("建立提醒", "ok", `${result.config.symbol} · ${result.config.name}`);
    toast("提醒已建立，正在等待第一次基準檢查");
    await loadAlerts(true);
  } catch (error) { $("#alert-raw").textContent = errorText(error); activity("建立提醒", "error", errorText(error)); toast(errorText(error), "error"); }
  finally { submit.disabled = false; }
}

async function handleAlertAction(event) {
  const trigger = event.target.closest("[data-action]");
  if (!trigger) return;
  const { action, id } = trigger.dataset;
  if (!["check-alert", "reset-alert", "toggle-alert", "delete-alert"].includes(action)) return;
  const current = state.alerts.find(item => item.id === id);
  if (action === "delete-alert" && !window.confirm(`確定刪除提醒「${current?.config.name || id}」？`)) return;
  trigger.disabled = true;
  try {
    let result;
    if (action === "check-alert") result = await api(`/api/v1/alerts/${id}/check`, { method: "POST" });
    if (action === "reset-alert") result = await api(`/api/v1/alerts/${id}/reset`, { method: "POST" });
    if (action === "toggle-alert") result = await api(`/api/v1/alerts/${id}/enabled`, { method: "PATCH", body: { enabled: trigger.dataset.enabled === "true" } });
    if (action === "delete-alert") result = await api(`/api/v1/alerts/${id}`, { method: "DELETE" });
    $("#alert-raw").textContent = result ? formatJSON(result) : "HTTP 204 · 已刪除";
    const labels = { "check-alert": "立即檢查提醒", "reset-alert": "清除提醒基準", "toggle-alert": "切換提醒狀態", "delete-alert": "刪除提醒" };
    activity(labels[action], "ok", current?.config.name || id);
    toast(`${labels[action]}完成`);
    await Promise.all([loadAlerts(true), loadNotifications(true)]);
  } catch (error) { $("#alert-raw").textContent = errorText(error); activity("提醒操作", "error", errorText(error)); toast(errorText(error), "error"); }
  finally { trigger.disabled = false; }
}

function renderNotifications() {
  const target = $("#v3-notification-list");
  target.replaceChildren();
  $("#notification-count").textContent = state.notifications.length;
  $("#notification-updated").textContent = new Date().toLocaleTimeString("zh-TW", { hour12: false });
  if (!state.notifications.length) { target.append(node("p", "empty panel", "沒有符合篩選條件的通知。")); return; }
  state.notifications.forEach(item => {
    const card = node("article", `panel notification-card ${item.read ? "read" : "unread"}`);
    const icon = node("span", `notification-kind ${item.kind}`, item.kind === "test" ? "測" : item.kind === "scheduled_screener" ? "排" : "警");
    const body = append(node("div", "notification-body"), append(node("div", "notification-heading"), node("h3", "", item.title), node("time", "", fmtTime(item.created_at))), node("p", "", item.message), node("small", "", `${item.read ? "已讀" : "未讀"} · 系統通知 ${item.desktop_status || "—"}`));
    const toggle = button(item.read ? "標為未讀" : "標為已讀", "secondary small", "toggle-notification", { id: item.id, read: String(!item.read) });
    append(card, icon, body, toggle);
    target.append(card);
  });
}

async function loadNotifications(silent = false) {
  try {
    const unread = $("#only-unread")?.checked || false;
    const result = await api(`/api/v1/notifications?limit=30&unread_only=${unread}`);
    state.notifications = result.items || [];
    $("#notification-unread").textContent = result.unread_count;
    $("#metric-notifications").textContent = result.unread_count;
    renderNotifications();
    return result;
  } catch (error) { if (!silent) toast(errorText(error), "error"); throw error; }
}

function desktopSupported() { return "Notification" in window && window.isSecureContext; }
function desktopEnabled() { try { return localStorage.getItem("capital-desktop-notifications") === "true"; } catch { return false; } }
function updateDesktopStatus(message = "") {
  const target = $("#desktop-status");
  if (!target) return;
  const enabled = desktopEnabled();
  if (message) target.textContent = message;
  else if (!desktopSupported()) target.textContent = "此瀏覽器不支援系統通知，請使用 Chrome 或 Edge。";
  else if (Notification.permission === "denied") target.textContent = "瀏覽器已封鎖通知，請在網站權限中允許。";
  else if (enabled && Notification.permission === "granted") target.textContent = "已啟用：新未讀提醒會嘗試顯示 Windows 通知。";
  else target.textContent = "尚未啟用系統通知；網頁內通知仍會正常保存。";
  $("#desktop-enable").disabled = !desktopSupported();
}
async function dispatchDesktop() {
  if (desktopBusy || !desktopEnabled() || !desktopSupported() || Notification.permission !== "granted") return;
  desktopBusy = true;
  try {
    const claim = await api("/api/v1/notifications/desktop/claim", { method: "POST" });
    if (!claim.notification) return;
    const notification = claim.notification;
    let status = "submitted", error = null;
    try {
      const popup = new Notification(notification.title, { body: notification.message.slice(0, 400), tag: notification.id });
      popup.onclick = () => { window.focus(); popup.close(); showView("notifications"); };
    } catch (exception) { status = "failed"; error = String(exception.message).slice(0, 500); }
    await api(`/api/v1/notifications/${notification.id}/desktop-ack`, { method: "POST", body: { claim_token: claim.claim_token, status, error } });
    await loadNotifications(true);
    updateDesktopStatus(status === "submitted" ? "已提交一則系統通知；相同通知不會再次領取。" : `系統通知提交失敗：${error}`);
  } catch (error) { updateDesktopStatus(`系統通知連線失敗：${errorText(error)}`); }
  finally { desktopBusy = false; }
}

async function notificationAction(event) {
  const trigger = event.target.closest('[data-action="toggle-notification"]');
  if (!trigger) return;
  try {
    await api(`/api/v1/notifications/${trigger.dataset.id}/read`, { method: "PATCH", body: { read: trigger.dataset.read === "true" } });
    activity("更新通知狀態", "ok", trigger.dataset.read === "true" ? "標為已讀" : "標為未讀");
    await loadNotifications(true);
  } catch (error) { toast(errorText(error), "error"); }
}

function buildScreenerConfiguration() {
  const kind = $("#universe-kind").value;
  const markets = $$('[name="market"]:checked').map(input => Number(input.value));
  const universe = { kind, markets, symbols: kind === "symbols" ? splitValues($("#universe-symbols").value).map(value => value.toUpperCase()) : [], category_nos: splitValues($("#category-nos").value).map(Number) };
  const prefilter = {};
  const minPrice = asNumber($("#min-price").value), minVolume = asNumber($("#min-volume").value);
  if (minPrice !== null) prefilter.min_price = minPrice;
  if (minVolume !== null) prefilter.min_volume = minVolume;
  return {
    universe, prefilter, history_interval: "day", candle_table: "candles", history_bars: 360,
    rule: parseJSON($("#screen-rule-json").value), limit: Number($("#screen-limit").value), timeout_seconds: Number($("#screen-timeout").value),
    sort: [{ field: "matched_count", direction: "desc" }, { field: "direction_score", direction: "desc" }, { field: "risk_score", direction: "asc" }],
  };
}

function renderScreenRows(table, items, withVolume = true) {
  const tbody = $("tbody", table);
  tbody.replaceChildren();
  (items || []).forEach(item => {
    const row = document.createElement("tr");
    const values = withVolume
      ? [item.rank, `${item.symbol} ${item.name || ""}`, fmtNumber(item.price), fmtNumber(item.volume), fmtNumber(item.direction_score), fmtNumber(item.risk_score), `${item.matched_count}/${item.total_rules}`, fmtTime(item.latest_candle_at)]
      : [item.rank, `${item.symbol} ${item.name || ""}`, fmtNumber(item.price), fmtNumber(item.direction_score), fmtNumber(item.risk_score), (item.reasons || []).join("；")];
    values.forEach(value => row.append(node("td", "", String(value ?? "—"))));
    tbody.append(row);
  });
}

function renderScreenResult(result, prefix = "screen") {
  const badge = $(`#${prefix}-badge`);
  setBadge(badge, result.complete ? "matched" : "unknown", result.complete ? "掃描完成" : "部分完成");
  const summary = $(`#${prefix}-summary`);
  summary.replaceChildren();
  const stats = node("div", "result-stats");
  [["範圍", result.universe_count], ["已處理", result.processed_count], ["符合", result.matched_count], ["回傳", result.returned_count], ["耗時", `${result.elapsed_seconds ?? "—"} 秒`]].forEach(([label, value]) => append(stats, append(node("div"), node("small", "", label), node("strong", "", String(value ?? "—")))));
  summary.append(stats);
  if (!result.complete) summary.append(node("p", "warning", `掃描尚未完成，剩餘 ${(result.remaining_symbols || []).length} 檔。`));
  (result.warnings || []).forEach(value => summary.append(node("p", "warning", value)));
  const table = prefix === "screen" ? $("#screen-table") : $("#saved-table");
  table.classList.toggle("hidden", !(result.items || []).length);
  renderScreenRows(table, result.items, prefix === "screen");
}

async function runScreener(event) {
  event.preventDefault();
  const submit = event.submitter;
  submit.disabled = true;
  $("#screen-progress").classList.remove("hidden");
  setBadge($("#screen-badge"), "working", "掃描中");
  try {
    const result = await api("/api/v1/screener/run", { method: "POST", body: buildScreenerConfiguration() });
    $("#screen-raw").textContent = formatJSON(result);
    renderScreenResult(result);
    activity("執行選股", "ok", `處理 ${result.processed_count}/${result.universe_count}，符合 ${result.matched_count}`);
    toast("選股掃描完成");
  } catch (error) {
    setBadge($("#screen-badge"), "error", "錯誤");
    $("#screen-summary").textContent = errorText(error);
    $("#screen-raw").textContent = errorText(error);
    activity("執行選股", "error", errorText(error)); toast(errorText(error), "error");
  } finally { submit.disabled = false; $("#screen-progress").classList.add("hidden"); }
}

function applyConfiguration(config) {
  $("#universe-kind").value = config.universe.kind;
  $("#universe-symbols").value = (config.universe.symbols || []).join(",");
  $$('[name="market"]').forEach(input => { input.checked = (config.universe.markets || []).includes(Number(input.value)); });
  $("#category-nos").value = (config.universe.category_nos || []).join(",");
  $("#min-price").value = config.prefilter?.min_price ?? "";
  $("#min-volume").value = config.prefilter?.min_volume ?? "";
  $("#screen-limit").value = config.limit;
  $("#screen-timeout").value = config.timeout_seconds;
  $("#screen-rule-json").value = formatJSON(config.rule);
  updateUniverseForm();
}

function renderSaved() {
  const target = $("#saved-list");
  target.replaceChildren();
  if (!state.screeners.length) { target.append(node("p", "empty panel", "目前沒有儲存策略。先在「選股與排序」或「AI 選股」建立並儲存策略。")); return; }
  state.screeners.forEach(item => {
    const universe = item.configuration.universe;
    const scope = universe.kind === "symbols" ? universe.symbols.join(", ") : universe.kind === "watchlist" ? "目前自選股" : `市場 ${universe.markets.join(", ")}`;
    const card = node("article", "panel item-card saved-card");
    const heading = node("h3");
    append(heading, node("span", "type-badge", "技術策略"), document.createTextNode(item.name));
    const title = append(node("div"), heading, node("p", "", item.description || "沒有說明"));
    const version = node("span", "revision", `rev ${item.revision}`);
    const meta = append(node("div", "item-meta"), append(node("div"), node("small", "", "股票範圍"), node("b", "", scope)), append(node("div"), node("small", "", "最多回傳"), node("b", "", String(item.configuration.limit))), append(node("div"), node("small", "", "更新時間"), node("b", "", fmtTime(item.updated_at))));
    const actions = append(node("div", "item-actions"),
      button("執行策略", "primary small", "run-saved", { id: item.id }),
      button("載入選股頁", "secondary small", "load-saved", { id: item.id }),
      button("編輯", "secondary small", "edit-saved", { id: item.id }),
      standaloneMode ? button("AI 自然語言修改", "secondary small", "ai-modify-saved", { id: item.id }) : null,
      standaloneMode ? button("設定定期排程", "secondary small", "schedule-saved", { id: item.id }) : null,
      button("刪除", "danger-link", "delete-saved", { id: item.id }),
    );
    append(card, append(node("div", "item-header"), title, version), meta);
    if (standaloneMode) {
      const sched = state.schedulesById[item.id];
      if (sched) {
        const schedStatusLabels = {
          idle: "尚未執行", baseline_initialized: "已建立基準", ok: "正常完成",
          deferred_not_ready: "等待盤後資料就緒", skipped_busy: "掃描忙碌略過",
          skipped_partial: "部分掃描（保留原基準）", skipped_stale: "資料未到齊（保留原基準）",
          strategy_deleted: "策略已刪除（已停用）", error: "執行錯誤",
        };
        const modeText = sched.schedule_mode === "daily" ? `每日 ${sched.run_time}` : `每 ${sched.interval_minutes} 分鐘`;
        const statusText = `最近狀態：${schedStatusLabels[sched.last_status] || sched.last_status || "尚未執行"}`;
        const newText = Array.isArray(sched.last_new_matches) ? ` · 新符合 ${sched.last_new_matches.length} 檔` : "";
        const nextText = sched.next_run_at ? ` · 下次 ${fmtTime(sched.next_run_at)}` : "";
        card.append(node("p", `schedule-line ${sched.enabled ? "" : "off"}`, `排程：${sched.enabled ? "已啟用" : "已停用"} · ${modeText} · ${statusText}${newText}${nextText}`));
      }
    }
    card.append(actions);
    target.append(card);
  });
}

async function loadSaved(silent = false) {
  try {
    const result = await api("/api/v1/screeners?limit=100&offset=0");
    state.screeners = result.items || [];
    $("#metric-saved").textContent = result.total;
    if (standaloneMode) {
      try {
        const schedRes = await api("/api/v1/scheduled-screeners");
        state.schedulesById = Object.fromEntries((schedRes.items || []).map(s => [s.strategy_id, s]));
      } catch { state.schedulesById = {}; }
    }
    renderSaved();
    return result;
  } catch (error) { if (!silent) toast(errorText(error), "error"); throw error; }
}

function resetSavedForm() {
  $("#saved-form").reset(); $("#saved-id").value = ""; $("#saved-revision").value = "";
  $("#cancel-edit").classList.add("hidden"); $("#save-button-label").textContent = "儲存目前選股設定";
}

async function saveScreener(event) {
  event.preventDefault();
  const id = $("#saved-id").value;
  const body = { name: $("#saved-name").value.trim(), description: $("#saved-description").value.trim(), configuration: buildScreenerConfiguration() };
  if (id) body.expected_revision = Number($("#saved-revision").value);
  event.submitter.disabled = true;
  try {
    const result = await api(id ? `/api/v1/screeners/${id}` : "/api/v1/screeners", { method: id ? "PUT" : "POST", body });
    activity(id ? "更新儲存策略" : "建立儲存策略", "ok", `${result.name} · rev ${result.revision}`);
    toast(id ? "策略已更新" : "策略已儲存");
    resetSavedForm(); await loadSaved(true);
  } catch (error) { activity("儲存策略", "error", errorText(error)); toast(errorText(error), "error"); }
  finally { event.submitter.disabled = false; }
}

async function savedAction(event) {
  const trigger = event.target.closest("[data-action]");
  if (!trigger || !["run-saved", "load-saved", "edit-saved", "delete-saved", "ai-modify-saved", "schedule-saved"].includes(trigger.dataset.action)) return;
  const item = state.screeners.find(value => value.id === trigger.dataset.id);
  if (!item) return;
  if (trigger.dataset.action === "ai-modify-saved") { openAiModifyPanel(item); return; }
  if (trigger.dataset.action === "schedule-saved") { openSchedulePanel(item); return; }
  if (trigger.dataset.action === "load-saved") { applyConfiguration(item.configuration); showView("screener"); toast("策略設定已載入選股頁"); return; }
  if (trigger.dataset.action === "edit-saved") {
    applyConfiguration(item.configuration);
    $("#saved-id").value = item.id; $("#saved-revision").value = item.revision; $("#saved-name").value = item.name; $("#saved-description").value = item.description;
    $("#cancel-edit").classList.remove("hidden"); $("#save-button-label").textContent = "更新策略"; window.scrollTo({ top: 0, behavior: "smooth" }); return;
  }
  if (trigger.dataset.action === "delete-saved") {
    state.deleteId = item.id; $("#delete-name").textContent = item.name; $("#confirm-dialog").showModal(); return;
  }
  trigger.disabled = true;
  $("#saved-run-result").classList.remove("hidden");
  setBadge($("#saved-run-badge"), "working", "執行中");
  try {
    const result = await api(`/api/v1/screeners/${item.id}/run`, { method: "POST" });
    renderScreenResult(result, "saved-run");
    activity("執行儲存策略", "ok", `${item.name}：符合 ${result.matched_count}`); toast("儲存策略執行完成");
  } catch (error) { setBadge($("#saved-run-badge"), "error", "錯誤"); $("#saved-run-summary").textContent = errorText(error); activity("執行儲存策略", "error", errorText(error)); toast(errorText(error), "error"); }
  finally { trigger.disabled = false; }
}

async function deleteSaved() {
  if (!state.deleteId) return;
  const current = state.screeners.find(item => item.id === state.deleteId);
  $("#confirm-delete").disabled = true;
  try {
    await api(`/api/v1/screeners/${state.deleteId}`, { method: "DELETE" });
    activity("刪除儲存策略", "ok", current?.name || state.deleteId); toast("策略已刪除");
    $("#confirm-dialog").close(); state.deleteId = null; await loadSaved(true);
  } catch (error) { toast(errorText(error), "error"); }
  finally { $("#confirm-delete").disabled = false; }
}

function updateUniverseForm() {
  const symbols = $("#universe-symbols");
  symbols.disabled = $("#universe-kind").value !== "symbols";
}

async function refreshOverview() {
  const tasks = [api("/api/v1/health"), loadFields(false), loadSaved(true), loadAlerts(true), loadNotifications(true)];
  const results = await Promise.allSettled(tasks);
  const health = results[0];
  const online = health.status === "fulfilled";
  $("#api-dot").className = `dot ${online ? "ok" : "error"}`;
  $("#api-status").textContent = online ? "API 連線正常" : "API 無法連線";
  if (!online) toast("API 無法連線，請確認服務是否啟動", "error");
}

function renderExplainTree(tree, parent) {
  if (!tree) return;
  const box = node("div", tree.kind === "group" ? "ai-rule-group" : "ai-rule-leaf");
  box.append(node(tree.kind === "group" ? "strong" : "p", "", tree.label || ""));
  (tree.children || []).forEach(child => renderExplainTree(child, box));
  parent.append(box);
}

/* ---------- V3.13 Natural-language alert creation ---------- */
function invalidateAiAlertPreview(statusMsg = "") {
  const oldId = aiAlertState.preview?.preview_id;
  aiAlertState.preview = null;
  if (oldId) api("/api/v1/ai/alerts/cancel", { method: "POST", body: { preview_id: oldId } }).catch(() => {});
  if ($("#ai-alert-confirm-check")) $("#ai-alert-confirm-check").checked = false;
  if ($("#ai-alert-confirm-btn")) $("#ai-alert-confirm-btn").disabled = true;
  if ($("#ai-alert-preview-box")) $("#ai-alert-preview-box").classList.add("hidden");
  if (statusMsg && $("#ai-alert-status")) $("#ai-alert-status").textContent = statusMsg;
}

function updateAiAlertButtons() {
  const p = aiAlertState.preview;
  const canConfirm = Boolean(p && p.status === "draft" && p.preview_id && $("#ai-alert-confirm-check")?.checked && !aiAlertState.busy);
  if ($("#ai-alert-confirm-btn")) $("#ai-alert-confirm-btn").disabled = !canConfirm;
  if ($("#ai-alert-preview-btn")) $("#ai-alert-preview-btn").disabled = aiAlertState.busy;
}

function renderAiAlertPreview(p) {
  const box = $("#ai-alert-preview-box");
  box.classList.remove("hidden");
  const cfg = p.alert_config || {};
  const srcLabel = cfg.source === "quote" ? "即時報價快取（quote）" : "MySQL 日 K（mysql）";
  const cooldownText = cfg.cooldown_seconds ?? ($("#ai-alert-cooldown")?.value || 300);
  const checkText = cfg.check_interval_seconds ?? 60;
  $("#ai-alert-meta").textContent = p.symbol
    ? `標的：${p.symbol} ${p.symbol_name || ""}｜名稱：${cfg.name || "未命名"}｜來源：${srcLabel}｜每 ${checkText} 秒檢查｜冷卻 ${cooldownText} 秒`
    : `尚未鎖定單一股票代號｜冷卻 ${cooldownText} 秒`;
  const candBox = $("#ai-alert-candidates");
  candBox.replaceChildren();
  (p.candidates || []).forEach(c => {
    const btn = node("button", "secondary small", `選擇 ${c.symbol} ${c.name || ""}`);
    btn.type = "button";
    btn.addEventListener("click", () => {
      $("#ai-alert-symbol").value = c.symbol;
      previewAiAlert();
    });
    candBox.append(btn);
  });
  const unres = $("#ai-alert-unresolved");
  unres.replaceChildren();
  (p.unresolved_conditions || []).forEach(msg => unres.append(node("p", "error-box", msg)));
  const exp = $("#ai-alert-explanation");
  exp.replaceChildren();
  if (p.explanation) renderExplainTree(p.explanation, exp);
  const assum = $("#ai-alert-assumptions");
  assum.replaceChildren();
  (p.assumptions || []).forEach(a => assum.append(node("li", "", `「${a.source_text}」→ ${a.interpreted_as}`)));
  if (!(p.assumptions || []).length) assum.append(node("li", "", "無額外模型假設；仍請核對條件語意。"));
  const warns = $("#ai-alert-warnings");
  warns.replaceChildren();
  (p.warnings || []).forEach(w => warns.append(node("p", "warning", w)));
  $("#ai-alert-confirm-check").checked = false;
  $("#ai-alert-status").textContent = p.status === "draft"
    ? "請核對股票代號、規則與冷卻秒數，勾選確認後再建立提醒。"
    : "仍有未解決項目或同名歧義，請先選擇候選股票或調整文字。";
  updateAiAlertButtons();
}

async function previewAiAlert(event) {
  if (event) event.preventDefault();
  if (aiAlertState.busy) return;
  const text = ($("#ai-alert-text")?.value || "").trim();
  if (!text) { toast("請輸入自然語言提醒條件", "error"); return; }
  const oldId = aiAlertState.preview?.preview_id || null;
  aiAlertState.busy = true; updateAiAlertButtons();
  $("#ai-alert-status").textContent = "解析提醒條件並查詢商品主檔中（不建立提醒）…";
  try {
    const body = {
      text,
      cooldown_seconds: Number($("#ai-alert-cooldown")?.value || 300),
      replaces: oldId,
    };
    const sym = ($("#ai-alert-symbol")?.value || "").trim().toUpperCase();
    const nm = ($("#ai-alert-name")?.value || "").trim();
    if (sym) body.symbol = sym;
    if (nm) body.name = nm;
    const p = await api("/api/v1/ai/alerts/preview", { method: "POST", body });
    aiAlertState.preview = p;
    renderAiAlertPreview(p);
  } catch (error) {
    aiAlertState.preview = null;
    $("#ai-alert-status").textContent = `解析失敗：${errorText(error)}`;
    toast(errorText(error), "error");
  } finally {
    aiAlertState.busy = false; updateAiAlertButtons();
  }
}

async function confirmAiAlert() {
  const p = aiAlertState.preview;
  if (!p?.preview_id || aiAlertState.busy || !$("#ai-alert-confirm-check")?.checked) return;
  aiAlertState.busy = true; updateAiAlertButtons();
  $("#ai-alert-status").textContent = "正在建立提醒…";
  try {
    const res = await api("/api/v1/ai/alerts/confirm", {
      method: "POST",
      body: { preview_id: p.preview_id, revision: p.revision, confirmed: true, assumptions_confirmed: true },
    });
    const created = res.alert || res;
    aiAlertState.preview = null;
    $("#ai-alert-preview-box").classList.add("hidden");
    $("#ai-alert-status").textContent = `已建立提醒「${created.config.name}」（${created.config.symbol}），等待首次基準檢查。`;
    $("#alert-raw").textContent = formatJSON(res);
    activity("AI 建立提醒", "ok", `${created.config.symbol} · ${created.config.name}`);
    toast("AI 提醒已建立");
    await loadAlerts(true);
  } catch (error) {
    aiAlertState.preview = null;
    $("#ai-alert-status").textContent = `建立失敗：${errorText(error)}`;
    toast(errorText(error), "error");
  } finally {
    aiAlertState.busy = false; updateAiAlertButtons();
  }
}

/* ---------- V3.12 Natural-language strategy modification ---------- */
function invalidateAiModifyPreview(statusMsg = "") {
  const oldId = aiModifyState.preview?.preview_id;
  aiModifyState.preview = null;
  if (oldId) api("/api/v1/ai/strategies/modify/cancel", { method: "POST", body: { preview_id: oldId } }).catch(() => {});
  if ($("#ai-modify-confirm-check")) $("#ai-modify-confirm-check").checked = false;
  if ($("#ai-modify-confirm-btn")) $("#ai-modify-confirm-btn").disabled = true;
  if ($("#ai-modify-preview-box")) $("#ai-modify-preview-box").classList.add("hidden");
  if (statusMsg && $("#ai-modify-status")) $("#ai-modify-status").textContent = statusMsg;
}

function updateAiModifyButtons() {
  const p = aiModifyState.preview;
  const canConfirm = Boolean(p && p.status === "draft" && p.preview_id && $("#ai-modify-confirm-check")?.checked && !aiModifyState.busy);
  if ($("#ai-modify-confirm-btn")) $("#ai-modify-confirm-btn").disabled = !canConfirm;
  if ($("#ai-modify-preview-btn")) $("#ai-modify-preview-btn").disabled = aiModifyState.busy;
}

function openAiModifyPanel(item) {
  invalidateAiModifyPreview();
  aiModifyState.strategy = item;
  $("#ai-modify-panel").classList.remove("hidden");
  $("#ai-modify-target").textContent = `目標策略：${item.name}（ID: ${item.id.slice(0, 8)}… · 目前版本 rev ${item.revision}）`;
  $("#ai-modify-instruction").value = "";
  $("#ai-modify-status").textContent = "請輸入修改指令並先產生修改前／後對照預覽；確認前不會更新策略。";
  $("#ai-modify-panel").scrollIntoView({ behavior: "smooth", block: "start" });
}

function renderAiModifyPreview(p, conflictNotice = "") {
  const box = $("#ai-modify-preview-box");
  box.classList.remove("hidden");
  const unres = $("#ai-modify-unresolved");
  unres.replaceChildren();
  if (conflictNotice) unres.append(node("p", "warning", conflictNotice));
  (p.unresolved_conditions || []).forEach(msg => unres.append(node("p", "error-box", msg)));
  const beforeEl = $("#ai-modify-before"), afterEl = $("#ai-modify-after");
  beforeEl.replaceChildren(); afterEl.replaceChildren();
  const diff = p.diff || {};
  const beforeExp = p.before_explanation || diff.before_explanation;
  const afterExp = p.after_explanation || diff.after_explanation;
  if (beforeExp) renderExplainTree(beforeExp, beforeEl);
  if (afterExp) renderExplainTree(afterExp, afterEl);
  else afterEl.append(node("p", "empty", "本次無法套用修改，原策略未變更。"));
  const diffList = $("#ai-modify-diff-list");
  diffList.replaceChildren();
  (diff.added || []).forEach(x => diffList.append(node("li", "diff-added", `＋ 新增：${typeof x === "string" ? x : x.label}`)));
  (diff.removed || []).forEach(x => diffList.append(node("li", "diff-removed", `－ 移除：${typeof x === "string" ? x : x.label}`)));
  (diff.modified || []).forEach(x => diffList.append(node("li", "diff-modified", `✎ 修改：${x.before_label || x.before} → ${x.after_label || x.after}`)));
  (diff.unchanged || []).forEach(x => diffList.append(node("li", "diff-unchanged", `＝ 維持不變：${typeof x === "string" ? x : x.label}`)));
  if (!diffList.children.length) diffList.append(node("li", "", "沒有條件變更。"));
  const assum = $("#ai-modify-assumptions");
  assum.replaceChildren();
  (p.assumptions || []).forEach(a => assum.append(node("li", "", `「${a.source_text}」→ ${a.interpreted_as}`)));
  if (!(p.assumptions || []).length) assum.append(node("li", "", "無額外模型假設。"));
  const warns = $("#ai-modify-warnings");
  warns.replaceChildren();
  (p.warnings || []).forEach(w => warns.append(node("p", "warning", w)));
  $("#ai-modify-confirm-check").checked = false;
  $("#ai-modify-status").textContent = p.status === "draft"
    ? `已產生基於 rev ${p.base_revision} 的修改預覽；核對差異並勾選確認後才會更新策略。`
    : "修改指令仍有未解決項目，無法直接套用。";
  updateAiModifyButtons();
}

async function previewAiModify(event) {
  event.preventDefault();
  if (!aiModifyState.strategy || aiModifyState.busy) return;
  const instruction = ($("#ai-modify-instruction").value || "").trim();
  if (!instruction) { toast("請輸入修改指令", "error"); return; }
  const oldId = aiModifyState.preview?.preview_id || null;
  aiModifyState.busy = true; updateAiModifyButtons();
  $("#ai-modify-status").textContent = "正在解析修改指令並比對修改前／後差異…";
  try {
    const p = await api(`/api/v1/ai/strategies/${aiModifyState.strategy.id}/modify/preview`, {
      method: "POST",
      body: { instruction, expected_revision: aiModifyState.strategy.revision, replaces: oldId },
    });
    aiModifyState.preview = p;
    renderAiModifyPreview(p);
  } catch (error) {
    if (error.status === 409 && error.detail?.refreshed_preview) {
      const rp = error.detail.refreshed_preview;
      aiModifyState.strategy = { ...aiModifyState.strategy, revision: error.detail.current_revision };
      aiModifyState.preview = rp;
      $("#ai-modify-target").textContent = `目標策略：${aiModifyState.strategy.name}（最新 rev ${aiModifyState.strategy.revision}）`;
      renderAiModifyPreview(rp, errorText(error));
      toast("策略版本已變更，已依最新內容重算預覽", "error");
    } else {
      aiModifyState.preview = null;
      $("#ai-modify-status").textContent = `修改預覽失敗：${errorText(error)}`;
      toast(errorText(error), "error");
    }
  } finally {
    aiModifyState.busy = false; updateAiModifyButtons();
  }
}

async function confirmAiModify() {
  const p = aiModifyState.preview;
  if (!p?.preview_id || aiModifyState.busy || !$("#ai-modify-confirm-check")?.checked) return;
  aiModifyState.busy = true; updateAiModifyButtons();
  $("#ai-modify-status").textContent = "正在更新策略…";
  try {
    const res = await api("/api/v1/ai/strategies/modify/confirm", {
      method: "POST",
      body: { preview_id: p.preview_id, revision: p.revision, confirmed: true, assumptions_confirmed: true },
    });
    const updated = res.strategy || res;
    aiModifyState.preview = null;
    aiModifyState.strategy = updated;
    $("#ai-modify-preview-box").classList.add("hidden");
    $("#ai-modify-panel").classList.add("hidden");
    activity("AI 修改策略", "ok", `${updated.name} · 新版本 rev ${updated.revision}`);
    toast(`策略已更新至 rev ${updated.revision}`);
    await loadSaved(true);
  } catch (error) {
    if (error.status === 409 && error.detail?.refreshed_preview) {
      const rp = error.detail.refreshed_preview;
      aiModifyState.strategy = { ...aiModifyState.strategy, revision: error.detail.current_revision };
      aiModifyState.preview = rp;
      renderAiModifyPreview(rp, errorText(error));
      toast("策略版本衝突，已重新產生最新預覽", "error");
    } else {
      aiModifyState.preview = null;
      $("#ai-modify-status").textContent = `套用失敗：${errorText(error)}`;
      toast(errorText(error), "error");
    }
  } finally {
    aiModifyState.busy = false; updateAiModifyButtons();
  }
}

/* ---------- V3.15 Scheduled Screener ---------- */
function renderScheduleRuns(runs) {
  const box = $("#schedule-runs");
  box.replaceChildren();
  if (!runs.length) { box.append(node("p", "empty", "尚無排程執行紀錄。")); return; }
  runs.forEach(r => {
    const row = node("article", "panel item-card");
    const newMatches = (r.new_matches || []).length ? `新符合：${r.new_matches.join("、")}` : (r.is_baseline ? "初次基準建立（不發通知）" : "無新增符合股票");
    const info = `狀態：${r.status}｜資料日：${r.data_date || "—"}｜符合：${r.matched_count ?? "—"}｜新增：${r.new_match_count ?? 0}｜${newMatches}`;
    append(row, node("b", "", fmtTime(r.started_at)), node("p", "", info));
    if (r.error) row.append(node("p", "warning", r.error));
    box.append(row);
  });
}

async function refreshScheduleRuns(strategyId) {
  try {
    const res = await api(`/api/v1/scheduled-screeners/${strategyId}/runs?limit=10`);
    renderScheduleRuns(res.items || []);
  } catch { renderScheduleRuns([]); }
}

async function openSchedulePanel(item) {
  scheduleState.strategy = item;
  $("#schedule-panel").classList.remove("hidden");
  $("#schedule-target").textContent = `排程目標策略：${item.name}（rev ${item.revision}）`;
  const existing = state.schedulesById[item.id];
  $("#schedule-mode").value = existing?.schedule_mode || "daily";
  $("#schedule-run-time").value = existing?.run_time || "17:35";
  $("#schedule-interval-minutes").value = existing?.interval_minutes || 60;
  $("#schedule-require-fresh").checked = existing ? Boolean(existing.require_fresh_day) : true;
  $("#schedule-enabled").checked = existing ? Boolean(existing.enabled) : true;
  $("#schedule-status").textContent = existing
    ? `目前狀態：${existing.enabled ? "已啟用" : "已停用"}｜上次：${existing.last_status || "尚未執行"}｜下次：${fmtTime(existing.next_run_at)}`
    : "尚未設定排程；儲存後系統會自動建立初始基準，之後僅通知新符合（NEW MATCH）股票。";
  await refreshScheduleRuns(item.id);
  $("#schedule-panel").scrollIntoView({ behavior: "smooth", block: "start" });
}

async function saveSchedule(event) {
  event.preventDefault();
  if (!scheduleState.strategy || scheduleState.busy) return;
  scheduleState.busy = true;
  try {
    const body = {
      enabled: $("#schedule-enabled").checked,
      schedule_mode: $("#schedule-mode").value,
      run_time: $("#schedule-run-time").value.trim(),
      interval_minutes: Number($("#schedule-interval-minutes").value),
      require_fresh_day: $("#schedule-require-fresh").checked,
    };
    const saved = await api(`/api/v1/scheduled-screeners/${scheduleState.strategy.id}`, { method: "PUT", body });
    $("#schedule-status").textContent = `排程已儲存：${saved.enabled ? "已啟用" : "已停用"}｜下次執行：${fmtTime(saved.next_run_at)}`;
    activity("設定策略排程", "ok", `${scheduleState.strategy.name} · ${saved.schedule_mode}`);
    toast("策略排程已儲存");
    await loadSaved(true);
  } catch (error) {
    $("#schedule-status").textContent = `儲存失敗：${errorText(error)}`;
    toast(errorText(error), "error");
  } finally { scheduleState.busy = false; }
}

async function runScheduleNow() {
  if (!scheduleState.strategy || scheduleState.busy) return;
  scheduleState.busy = true;
  $("#schedule-status").textContent = "正在執行定期選股比對…";
  try {
    const res = await api(`/api/v1/scheduled-screeners/${scheduleState.strategy.id}/run`, { method: "POST" });
    const newCount = (res.new_matches || []).length;
    if (res.error) {
      $("#schedule-status").textContent = `未建立新通知（${res.status}）：${res.error}`;
    } else if (res.is_baseline) {
      $("#schedule-status").textContent = `已建立初始基準（${res.status}）｜符合 ${res.matched_count ?? 0} 檔（初次建立不發送洗版通知）`;
    } else {
      $("#schedule-status").textContent = `執行完成（${res.status}）｜符合 ${res.matched_count ?? 0} 檔｜新符合 ${newCount} 檔${newCount ? "（已寫入通知中心）" : ""}`;
    }
    activity("立即執行排程", "ok", `${scheduleState.strategy.name}：${res.status}，新增 ${newCount}`);
    toast(res.error ? res.error : "排程執行完成", res.error ? "error" : "ok");
    await Promise.all([loadSaved(true), loadNotifications(true), refreshScheduleRuns(scheduleState.strategy.id)]);
  } catch (error) {
    $("#schedule-status").textContent = `執行失敗：${errorText(error)}`;
    toast(errorText(error), "error");
  } finally { scheduleState.busy = false; }
}

async function deleteSchedule() {
  if (!scheduleState.strategy || scheduleState.busy) return;
  if (!window.confirm(`確定刪除策略「${scheduleState.strategy.name}」的排程？策略本體與歷史通知會保留。`)) return;
  scheduleState.busy = true;
  try {
    await api(`/api/v1/scheduled-screeners/${scheduleState.strategy.id}`, { method: "DELETE" });
    $("#schedule-status").textContent = "排程已刪除（策略與歷史通知保留）。";
    activity("刪除策略排程", "ok", scheduleState.strategy.name);
    toast("排程已刪除");
    await loadSaved(true);
    renderScheduleRuns([]);
  } catch (error) { toast(errorText(error), "error"); }
  finally { scheduleState.busy = false; }
}

/* ---------- A4 Composite Chip & Fundamental Screening ---------- */
function compositeHeaders() {
  const token = compositeBearerToken.trim();
  if (!token) throw new Error("請先貼上 .env 中的 CAPITAL_MARKET_DATA_API_TOKEN（僅保留於本分頁記憶體，重整即清除）。");
  return { Authorization: `Bearer ${token}` };
}

function syncCompositeScopes() {
  const market = $("#composite-market")?.value || "TWSE";
  const scopeSelect = $("#composite-scope");
  if (!scopeSelect) return;
  scopeSelect.replaceChildren();
  const options = market === "TPEx"
    ? [["stocks", "TPEx：stocks（上櫃普通股）"], ["securities", "TPEx：securities（上櫃全有價證券）"]]
    : [["published", "TWSE：published（上市官方發布口徑）"]];
  options.forEach(([value, label]) => {
    const opt = document.createElement("option");
    opt.value = value; opt.textContent = label;
    scopeSelect.append(opt);
  });
}

function buildCompositePayload() {
  const market = $("#composite-market").value;
  const scope = $("#composite-scope").value;
  const symbols = splitValues($("#composite-symbols").value).map(s => s.toUpperCase());
  if (!symbols.length) throw new Error("請至少輸入一檔股票代號。");
  return {
    market,
    institutional_market_scope: scope,
    symbols,
    history_interval: "day",
    candle_table: "candles",
    rule: parseJSON($("#composite-rule-json").value, "複合 Rule JSON"),
  };
}

function renderCompositeResult(result) {
  const badge = $("#composite-badge");
  setBadge(badge, result.matched_count > 0 ? "matched" : result.insufficient_data_count > 0 ? "unknown" : "not-matched",
    `符合 ${result.matched_count} · 資料不足 ${result.insufficient_data_count}`);
  const summary = $("#composite-summary");
  summary.replaceChildren();
  summary.append(node("p", "", `市場：${result.market}｜三大法人市場口徑：${result.institutional_market_scope}｜共檢查 ${(result.results || []).length} 檔（缺失或未對應科目一律保留 UNKNOWN，不補 0）`));
  const container = $("#composite-items");
  container.replaceChildren();
  (result.results || []).forEach(item => {
    const card = node("article", "panel item-card");
    const statusMap = { matched: "符合", not_matched: "不符合", insufficient_data: "資料不足（UNKNOWN，不補 0）", outside_universe: "所選市場查無有效股票" };
    const tone = item.status === "matched" ? "matched" : item.status === "insufficient_data" ? "unknown" : "not-matched";
    append(card, append(node("div", "item-header"), node("h3", "", `${item.symbol}`), node("span", `status-badge ${tone}`, statusMap[item.status] || item.status)));
    const detailList = node("div", "reason-list");
    (item.details || []).forEach(d => {
      const row = node("div", `reason ${d.status || "not-matched"}`);
      append(row, node("b", "", d.reason || `${d.field} ${d.operator}`), node("small", "", `實際值：${d.actual === null || d.actual === undefined ? "UNKNOWN（無可用值）" : d.actual} · 條件值：${JSON.stringify(d.expected)}`));
      detailList.append(row);
    });
    card.append(detailList);
    const inputEntries = Object.entries(item.inputs || {});
    if (inputEntries.length) {
      const meta = node("div", "item-meta");
      inputEntries.forEach(([fieldName, info]) => {
        const src = info.source?.id || "—";
        meta.append(append(node("div"), node("small", "", `${fieldName}（${info.period || "—"} · rev ${info.revision ?? "—"}）`), node("b", "", `${info.value ?? "UNKNOWN"} ${info.unit || ""} · ${src}${info.scope ? ` · scope:${info.scope}` : ""}`)));
      });
      card.append(meta);
    }
    (item.warnings || []).forEach(w => card.append(node("p", "warning", w)));
    container.append(card);
  });
}

async function runCompositeScreen(event) {
  event.preventDefault();
  const btn = $("#composite-run-btn");
  btn.disabled = true;
  setBadge($("#composite-badge"), "working", "查詢中");
  try {
    const result = await api("/api/v1/v3/market-data/screen", {
      method: "POST",
      headers: compositeHeaders(),
      body: buildCompositePayload(),
    });
    $("#composite-raw").textContent = formatJSON(result);
    renderCompositeResult(result);
    activity("執行籌碼基本面複合選股", "ok", `${result.market}：符合 ${result.matched_count}，資料不足 ${result.insufficient_data_count}`);
    toast("複合選股完成");
  } catch (error) {
    setBadge($("#composite-badge"), "error", "錯誤");
    $("#composite-summary").textContent = errorText(error);
    $("#composite-raw").textContent = errorText(error);
    toast(errorText(error), "error");
  } finally { btn.disabled = false; }
}

async function loadCompositeFields() {
  try {
    const res = await api("/api/v1/v3/market-data/fields", { headers: compositeHeaders() });
    const target = $("#fields-list");
    target.replaceChildren();
    (res.notes || []).forEach(noteText => target.append(node("p", "warning", noteText)));
    (res.fields || []).forEach(field => {
      const card = node("article", "field-card");
      append(card, node("b", "", field.field), node("small", "", `${field.type} · ${field.operators.join("  ")}`));
      target.append(card);
    });
    $("#fields-dialog").showModal();
  } catch (error) { toast(errorText(error), "error"); }
}

async function draftCompositeRule() {
  const text = ($("#composite-nl-text")?.value || "").trim();
  if (!text) { toast("請輸入複合選股自然語言條件", "error"); return; }
  const btn = $("#composite-draft-btn");
  btn.disabled = true;
  $("#composite-draft-status").textContent = "正在產生複合規則草稿（不自動執行）…";
  try {
    const res = await api("/api/v1/v3/market-data/rule-draft", {
      method: "POST",
      headers: compositeHeaders(),
      body: { text, history_interval: "day" },
    });
    if (res.rule) {
      $("#composite-rule-json").value = formatJSON(res.rule);
      const assumText = (res.assumptions || []).map(a => `「${a.source_text}」→ ${a.interpreted_as}`).join("；");
      $("#composite-draft-status").textContent = `草稿已填入 JSON（模型：${res.model}），請核對後再手動按「執行複合選股」。${assumText ? "假設：" + assumText : ""}`;
    } else {
      $("#composite-draft-status").textContent = `無法產出規則草稿：${(res.unresolved_conditions || []).join("；")}`;
    }
  } catch (error) {
    $("#composite-draft-status").textContent = `草稿產生失敗：${errorText(error)}`;
    toast(errorText(error), "error");
  } finally { btn.disabled = false; }
}

function renderCompositeStrategies() {
  const box = $("#composite-saved-list");
  if (!box) return;
  box.replaceChildren();
  if (!state.compositeStrategies.length) { box.append(node("p", "empty", "目前沒有已儲存的複合策略。")); return; }
  state.compositeStrategies.forEach(item => {
    const card = node("article", "panel item-card");
    const heading = node("h3");
    append(heading, node("span", "type-badge composite", "複合策略"), document.createTextNode(item.name));
    const title = append(node("div"), heading, node("p", "", item.description || "沒有說明"));
    const meta = append(node("div", "item-meta"),
      append(node("div"), node("small", "", "市場／口徑"), node("b", "", `${item.configuration.market} · ${item.configuration.institutional_market_scope}`)),
      append(node("div"), node("small", "", "標的"), node("b", "", (item.configuration.symbols || []).join(", "))),
      append(node("div"), node("small", "", "更新時間"), node("b", "", fmtTime(item.updated_at))),
    );
    const actions = append(node("div", "item-actions"),
      button("執行複合策略", "primary small", "run-composite-saved", { id: item.id }),
      button("刪除", "danger-link", "delete-composite-saved", { id: item.id }),
    );
    append(card, append(node("div", "item-header"), title, node("span", "revision", `rev ${item.revision}`)), meta, actions);
    box.append(card);
  });
}

async function loadCompositeStrategies(silent = false) {
  try {
    const res = await api("/api/v1/v3/market-data/strategies?limit=50&offset=0", { headers: compositeHeaders() });
    state.compositeStrategies = res.items || [];
    renderCompositeStrategies();
  } catch (error) { if (!silent) toast(errorText(error), "error"); }
}

async function saveCompositeStrategy(event) {
  event.preventDefault();
  event.submitter.disabled = true;
  try {
    const body = {
      name: $("#composite-save-name").value.trim(),
      description: $("#composite-save-desc").value.trim(),
      configuration: buildCompositePayload(),
    };
    const saved = await api("/api/v1/v3/market-data/strategies", {
      method: "POST",
      headers: compositeHeaders(),
      body,
    });
    $("#composite-save-form").reset();
    activity("儲存複合策略", "ok", `${saved.name} · ${saved.configuration.market}`);
    toast("複合策略已儲存");
    await loadCompositeStrategies(true);
  } catch (error) { toast(errorText(error), "error"); }
  finally { event.submitter.disabled = false; }
}

async function handleCompositeSavedAction(event) {
  const trigger = event.target.closest("[data-action]");
  if (!trigger) return;
  const { action, id } = trigger.dataset;
  if (!["run-composite-saved", "delete-composite-saved"].includes(action)) return;
  const item = state.compositeStrategies.find(x => x.id === id);
  if (action === "delete-composite-saved" && !window.confirm(`確定刪除複合策略「${item?.name || id}」？`)) return;
  trigger.disabled = true;
  try {
    if (action === "run-composite-saved") {
      const result = await api(`/api/v1/v3/market-data/strategies/${id}/run`, { method: "POST", headers: compositeHeaders() });
      $("#composite-raw").textContent = formatJSON(result);
      renderCompositeResult(result);
      toast("複合策略執行完成");
    } else {
      await api(`/api/v1/v3/market-data/strategies/${id}`, { method: "DELETE", headers: compositeHeaders() });
      toast("複合策略已刪除");
      await loadCompositeStrategies(true);
    }
  } catch (error) { toast(errorText(error), "error"); }
  finally { trigger.disabled = false; }
}

function bindEvents() {
  $$('[data-view]').forEach(element => element.addEventListener("click", () => showView(element.dataset.view)));
  $("#start-validation").addEventListener("click", () => showView("rules"));
  $("#refresh-all").addEventListener("click", refreshOverview);
  $("#clear-log").addEventListener("click", () => { sessionStorage.removeItem("v3-activity"); renderActivity(); });
  $("#rule-form").addEventListener("submit", runRuleTest);
  $("#rule-preset").addEventListener("change", event => { $("#rule-json").value = formatJSON(PRESETS[event.target.value]); });
  $("#format-rule").addEventListener("click", () => { try { $("#rule-json").value = formatJSON(parseJSON($("#rule-json").value)); } catch (error) { toast(errorText(error), "error"); } });
  $("#load-rule-fields").addEventListener("click", () => loadFields(true));
  $("#alert-form").addEventListener("submit", createAlert); $("#refresh-alerts").addEventListener("click", () => loadAlerts()); $("#alerts-list").addEventListener("click", handleAlertAction);
  $("#refresh-notifications").addEventListener("click", () => loadNotifications()); $("#only-unread").addEventListener("change", () => loadNotifications()); $("#v3-notification-list").addEventListener("click", notificationAction);
  $("#create-test-notification").addEventListener("click", async () => { try { await api("/api/v1/notifications/test", { method: "POST" }); activity("建立測試通知", "ok", "通知已寫入 SQLite"); toast("測試通知已建立"); await loadNotifications(true); await dispatchDesktop(); } catch (error) { toast(errorText(error), "error"); } });
  $("#desktop-enable").addEventListener("click", async () => { if (!desktopSupported()) return; try { const permission = await Notification.requestPermission(); localStorage.setItem("capital-desktop-notifications", String(permission === "granted")); updateDesktopStatus(); await dispatchDesktop(); } catch (error) { updateDesktopStatus(errorText(error)); } });
  $("#desktop-disable").addEventListener("click", () => { try { localStorage.setItem("capital-desktop-notifications", "false"); } catch {} updateDesktopStatus(); });
  $("#mark-all-read").addEventListener("click", async () => { try { const result = await loadNotifications(true); const sequence = Math.max(0, ...(result.items || []).map(item => item.sequence)); if (!sequence) { toast("目前沒有通知"); return; } const changed = await api("/api/v1/notifications/read-all", { method: "POST", body: { through_sequence: sequence } }); activity("全部標為已讀", "ok", `更新 ${changed.updated_count} 則`); toast(`已更新 ${changed.updated_count} 則通知`); await loadNotifications(true); } catch (error) { toast(errorText(error), "error"); } });
  $("#screener-form").addEventListener("submit", runScreener); $("#universe-kind").addEventListener("change", updateUniverseForm); $("#copy-current-rule").addEventListener("click", () => { $("#screen-rule-json").value = $("#rule-json").value; toast("已套用規則測試內容"); });
  $("#saved-form").addEventListener("submit", saveScreener); $("#cancel-edit").addEventListener("click", resetSavedForm); $("#refresh-saved").addEventListener("click", () => loadSaved()); $("#saved-list").addEventListener("click", savedAction); $("#confirm-delete").addEventListener("click", deleteSaved);
  $$('[data-close-dialog]').forEach(element => element.addEventListener("click", () => element.closest("dialog").close()));

  if (standaloneMode) {
    $("#ai-alert-form")?.addEventListener("submit", previewAiAlert);
    $("#ai-alert-form")?.addEventListener("input", () => invalidateAiAlertPreview("輸入已變更，請重新解析並確認。"));
    $("#ai-alert-confirm-check")?.addEventListener("change", updateAiAlertButtons);
    $("#ai-alert-confirm-btn")?.addEventListener("click", confirmAiAlert);
    $("#ai-alert-cancel-btn")?.addEventListener("click", () => invalidateAiAlertPreview("已取消提醒預覽。"));

    $("#ai-modify-form")?.addEventListener("submit", previewAiModify);
    $("#ai-modify-instruction")?.addEventListener("input", () => invalidateAiModifyPreview("指令已變更，請重新產生修改前／後預覽。"));
    $("#ai-modify-confirm-check")?.addEventListener("change", updateAiModifyButtons);
    $("#ai-modify-confirm-btn")?.addEventListener("click", confirmAiModify);
    $("#ai-modify-cancel-btn")?.addEventListener("click", () => invalidateAiModifyPreview("已取消本次修改預覽。"));
    $("#ai-modify-close")?.addEventListener("click", () => { invalidateAiModifyPreview(); $("#ai-modify-panel").classList.add("hidden"); });

    $("#schedule-form")?.addEventListener("submit", saveSchedule);
    $("#schedule-run-btn")?.addEventListener("click", runScheduleNow);
    $("#schedule-delete-btn")?.addEventListener("click", deleteSchedule);
    $("#schedule-close")?.addEventListener("click", () => $("#schedule-panel").classList.add("hidden"));
    $("#schedule-open-notifications")?.addEventListener("click", () => showView("notifications"));

    $("#composite-token")?.addEventListener("input", event => { compositeBearerToken = event.target.value; });
    $("#composite-market")?.addEventListener("change", syncCompositeScopes);
    $("#composite-load-fields")?.addEventListener("click", loadCompositeFields);
    $("#composite-draft-btn")?.addEventListener("click", draftCompositeRule);
    $("#composite-form")?.addEventListener("submit", runCompositeScreen);
    $("#composite-save-form")?.addEventListener("submit", saveCompositeStrategy);
    $("#composite-refresh-saved")?.addEventListener("click", () => loadCompositeStrategies());
    $("#composite-saved-list")?.addEventListener("click", handleCompositeSavedAction);
  }
}

function init() {
  const initial = PRESETS.price_ma20;
  $("#rule-json").value = formatJSON(initial); $("#alert-rule-json").value = formatJSON(initial); $("#screen-rule-json").value = formatJSON(initial);
  if ($("#composite-rule-json")) {
    $("#composite-rule-json").value = formatJSON({
      logic: "AND",
      rules: [
        { field: "price", operator: ">", value: { field: "ma20" } },
        { field: "revenue_yoy_percent", operator: ">=", value: 10 },
      ],
    });
  }
  if (standaloneMode) {
    $$('[data-v1-link]').forEach(link => { link.href = new URL(link.getAttribute("href"), "http://127.0.0.1:8000"); });
    $$('.standalone-only').forEach(el => el.classList.remove("hidden"));
    syncCompositeScopes();
  }
  window.v3RefreshSaved = () => loadSaved(true);
  updateDesktopStatus();
  setInterval(() => { const active = $(".view.active")?.dataset.page; if (active === "notifications" || active === "overview") loadNotifications(true); }, 5000);
  bindEvents(); updateUniverseForm(); renderActivity(); showView(location.hash.slice(1) || "overview", false); window.addEventListener("hashchange", () => showView(location.hash.slice(1), false)); refreshOverview();
}

document.addEventListener("DOMContentLoaded", init);
