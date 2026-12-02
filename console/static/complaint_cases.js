// 投诉/仲裁（用户 2026-12-02）：问题件处理下的子模块。融辉被投诉、投诉方登记、申诉与韵达仲裁的完整列表，
// 每次查询实时读原平台（Agent 用消息中心同一读取和条目），处理按钮就是消息中心卡片里的同一组原页动作
// （OriginalPageActions：投诉 ComplaintForm、仲裁 ArbitrationForm），提交仍走 /customer-service/process。
// 消息中心的“投诉·仲裁”就是这里“最近 3 天、未完结”的部分。动态内容只用 textContent 写入。
(() => {
  "use strict";
  const main = document.querySelector(".main-content:not([hidden])") || document;
  const root = main.querySelector("[data-complaint-cases]");
  if (!root || root.dataset.initialized) return;
  root.dataset.initialized = "true";
  const fetch = window.ConsoleUI?.pageRequest ? window.ConsoleUI.pageRequest() : window.fetch.bind(window);
  const maxSpan = Number(root.dataset.maxSpan || 31);
  const $ = (selector) => root.querySelector(selector);
  const els = {
    form: $("[data-cc-filters]"), keyword: $("[data-cc-keyword]"), category: $("[data-cc-category]"),
    status: $("[data-cc-status]"), start: $("[data-cc-start]"), end: $("[data-cc-end]"), quick: $("[data-cc-quick]"),
    query: $("[data-cc-query]"), dateError: $("[data-cc-date-error]"), statusText: $("[data-cc-status-text]"),
    total: $("[data-cc-total]"), failures: $("[data-cc-failures]"), body: $("[data-cc-body]"), create: $("[data-cc-create]"),
  };
  const CREATE_LABELS = { "融辉投诉方登记": "新增投诉", "融辉申诉登记": "新增申诉" };
  let request = 0;
  let rows = [];
  const done = new Map();  // item key -> 本页刚处理的结果

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = String(text);
    return node;
  }
  const iso = (day) => `${day.getFullYear()}-${String(day.getMonth() + 1).padStart(2, "0")}-${String(day.getDate()).padStart(2, "0")}`;

  function setRange(kind) {
    const range = window.BoyiDateRange?.quickRange(kind);
    if (!range) return;
    els.start.value = iso(range[0]);
    els.end.value = iso(range[1]);
  }
  (window.BoyiDateRange?.PRESETS || []).forEach(([kind, label]) => {
    const button = el("button", "ghost-btn", label);
    button.type = "button";
    button.addEventListener("click", () => { setRange(kind); load(); });
    els.quick.append(button);
  });
  setRange("last7");

  function dateProblem() {
    if (!els.start.value || !els.end.value) return "请选择开始和结束日期。";
    const span = (new Date(els.end.value) - new Date(els.start.value)) / 86400000 + 1;
    if (span < 1) return "结束日期不能早于开始日期。";
    if (span > maxSpan) return `原平台一次最多查询 ${maxSpan} 天，请缩小日期范围。`;
    return "";
  }

  const itemKey = (item) => `${item.category_id}|${item.id}`;

  function renderCreate(actions) {
    els.create.replaceChildren();
    (actions || []).forEach((action) => {
      (action.specs || []).forEach((spec) => {
        const button = el("button", "ghost-btn", CREATE_LABELS[action.label] || spec.label || action.label);
        button.type = "button";
        button.addEventListener("click", () => {
          window.OriginalPageActions.open(spec, { platform: action.platform, account_id: action.account_id, item: action.item },
            () => load());
        });
        els.create.append(button);
      });
    });
    els.create.hidden = !els.create.childElementCount;
  }

  function statusCell(item) {
    const cell = el("td");
    const badge = el("span", "cc-badge", done.get(itemKey(item)) || item.status_label || "—");
    if (done.has(itemKey(item))) badge.dataset.tone = "done";
    else if (["danger", "success"].includes(item.status_tone)) badge.dataset.tone = item.status_tone;
    cell.append(badge);
    if (item.large_amount === true) cell.append(el("span", "cc-badge cc-badge--amount", "罚款金额>5000"));
    return cell;
  }

  function toggle(row, item, trigger) {
    const next = row.nextElementSibling;
    if (next?.classList.contains("cc-detail")) {
      next.remove();
      trigger.setAttribute("aria-expanded", "false");
      return;
    }
    const detail = el("tr", "cc-detail");
    const cell = el("td");
    cell.colSpan = 8;
    cell.append(el("p", "cc-detail__content", item.content || "原系统正文为空"));
    const bar = el("div", "cc-detail__actions");
    const count = window.OriginalPageActions.renderButtons(bar, item.actions, {
      hideBlocked: true,
      onDone: (result) => {
        done.set(itemKey(item), `已${result?.label || "处理"}`);
        const badge = row.querySelector(".cc-badge");
        if (badge) { badge.textContent = done.get(itemKey(item)); badge.dataset.tone = "done"; }
      },
    });
    cell.append(count ? bar : el("p", "cc-detail__hint", "当前状态在原平台没有可做的操作。"));
    detail.append(cell);
    row.after(detail);
    trigger.setAttribute("aria-expanded", "true");
  }

  function render() {
    els.total.textContent = String(rows.length);
    if (!rows.length) {
      els.body.replaceChildren();
      const tr = el("tr");
      const td = el("td", "cc-empty", "没有符合条件的投诉或仲裁");
      td.colSpan = 8;
      tr.append(td);
      els.body.append(tr);
      return;
    }
    els.body.replaceChildren(...rows.map((item) => {
      const tr = el("tr");
      const platform = el("td");
      platform.append(el("span", `cc-platform cc-platform--${item.system}`, item.system === "yunda" ? "韵达" : "融辉"),
        document.createTextNode(` ${item.category_label || ""}`));
      const content = el("td");
      content.append(el("span", "cc-content", (item.content || "").split("\n")[0]));
      const action = el("td");
      const open = el("button", "ghost-btn cc-open", "处理");
      open.type = "button";
      open.setAttribute("aria-expanded", "false");
      open.addEventListener("click", () => toggle(tr, item, open));
      action.append(open);
      tr.append(platform, el("td", "cc-strong", item.waybill_no || "—"), el("td", "", item.title || "—"), statusCell(item),
        content, el("td", "", item.occurred_at || "—"), el("td", "cc-muted", item.source_label || ""), action);
      return tr;
    }));
  }

  async function load() {
    const problem = dateProblem();
    els.dateError.hidden = !problem;
    els.dateError.textContent = problem;
    if (problem) return;
    const mine = ++request;
    els.query.disabled = true;
    window.BoyiFeedback?.buttonBusy(els.query, true);
    els.statusText.textContent = "正在查询原平台…";
    els.failures.hidden = true;
    // 2026-12-02 交互：已有结果时旧表变浅＋顶部进度条，读完再换；没有结果时显示占位行和已等秒数。
    const wrap = root.querySelector(".cc-table-wrap");
    if (rows.length) window.BoyiFeedback?.busy(wrap, true);
    else if (window.BoyiFeedback) {
      const tr = el("tr");
      const td = el("td");
      td.colSpan = 8;
      tr.append(td);
      els.body.replaceChildren(tr);
      window.BoyiFeedback.loading(td, { title: "正在查询原平台…", detail: "融辉四个账号与韵达仲裁实时读取，通常几秒到十几秒。", rows: 3 });
    }
    const params = new URLSearchParams({ date_from: els.start.value, date_to: els.end.value, status: els.status.value,
      categories: els.category.value, keyword: els.keyword.value.trim() });
    try {
      const response = await fetch(`/customer-service/complaints/cases?${params}`, { headers: { Accept: "application/json" } });
      const data = await response.json().catch(() => ({}));
      if (mine !== request) return;
      if (!response.ok || data.ok === false) throw new Error(data.message || `查询失败（${response.status}）`);
      rows = Array.isArray(data.items) ? data.items : [];
      done.clear();
      render();
      renderCreate(data.create_actions);
      const failures = Array.isArray(data.failures) ? data.failures : [];
      els.failures.replaceChildren(...failures.map((text) => el("li", "", text)));
      els.failures.hidden = !failures.length;
      els.statusText.textContent = failures.length
        ? `部分来源没有读到（见下方），以下 ${rows.length} 条不完整 · ${data.updated_at || ""}`
        : `已从原平台读取 · ${data.updated_at || ""}`;
    } catch (error) {
      if (mine !== request) return;
      rows = [];
      els.total.textContent = "—";
      els.body.replaceChildren();
      const tr = el("tr");
      const td = el("td", "cc-empty cc-empty--error", `${error.message || "查询失败"}。没有显示旧数据，请稍后重试。`);
      td.colSpan = 8;
      tr.append(td);
      els.body.append(tr);
      els.statusText.textContent = "查询失败";
    } finally {
      if (mine === request) {
        window.BoyiFeedback?.buttonBusy(els.query, false);
        els.query.disabled = false;
        window.BoyiFeedback?.busy(root.querySelector(".cc-table-wrap"), false);
      }
    }
  }

  els.form.addEventListener("submit", (event) => { event.preventDefault(); load(); });
  load();
})();
