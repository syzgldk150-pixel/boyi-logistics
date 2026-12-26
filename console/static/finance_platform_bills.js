// 融辉/韵达对账单 (frontend-spec ㉓a/㉓b/㉓c, rules 16). “查询”经 Console → Agent 直连平台，不存库。
// The page reshapes what the platform returned for checking: columns whose value is the same on every row
// move to the account bar, 一级/二级 columns share one two-line cell, amounts are right-aligned with one
// formatter, a single record is shown as KPIs + a field grid, and totals come from the platform footer or are
// summed from the rows shown (never from guesses). Values themselves are never changed.
(() => {
  "use strict";
  const main = document.querySelector(".main-content:not([hidden])") || document;
  const root = main.querySelector("[data-platform-bills]");
  if (!root || root.dataset.initialized) return;
  root.dataset.initialized = "true";
  const fetch = window.ConsoleUI?.pageRequest ? window.ConsoleUI.pageRequest() : window.fetch.bind(window);
  const platform = root.dataset.platform;
  const NAME = platform === "ronghui" ? "融辉" : "韵达";
  const maxSpan = Number(root.dataset.maxSpan || 31);
  const filterKeys = new Set(JSON.parse(root.dataset.filterKeys || "[]"));
  const $ = (selector) => root.querySelector(selector);
  const $$ = (selector) => [...root.querySelectorAll(selector)];
  const els = {
    form: $("[data-bill-filters]"), account: $("[data-bill-account]"), start: $("[data-bill-start]"), end: $("[data-bill-end]"),
    dateType: $("[data-bill-date-type]"), query: $("[data-bill-query]"), dateError: $("[data-bill-date-error]"),
    exportBtn: $("[data-bill-export]"), trail: $("[data-bill-trail]"), context: $("[data-bill-context]"), strip: $("[data-bill-strip]"),
    body: $("[data-bill-body]"), pager: $("[data-bill-pager]"), pageSize: $("[data-bill-page-size]"), total: $("[data-bill-total]"),
    pages: $("[data-bill-pages]"), status: $("[data-bill-status]"),
  };
  const VIEW_TITLES = platform === "ronghui"
    ? { summary: "统计查询", summary_detail: "明细数据", detail: "明细查询", balance: "预付款余额" }
    : { summary: "交易汇总", daily: "交易汇总·按天", detail: "交易明细", branches: "分部预付款" };
  const YUNDA_TABS = { ac_trade_sum_query: "summary", ac_trade_sum_day: "daily", ac_trade_detail_es: "detail" };
  const DATED = platform === "ronghui" ? new Set(["summary", "summary_detail", "detail"]) : new Set(["summary", "daily", "detail"]);
  const PAGED = platform === "ronghui" ? new Set(["summary_detail", "detail"]) : new Set(["summary", "daily", "detail", "branches"]);
  // 分部余额本身不按日期查，但点账号下钻要用这里的日期，所以照常显示。
  const SHOW_DATES = platform === "ronghui" ? DATED : new Set([...DATED, "branches"]);

  const escapeHtml = (value) => String(value ?? "").replace(/[&<>"']/g, (char) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[char]));
  const text = (value) => (value === null || value === undefined ? "" : typeof value === "object" ? JSON.stringify(value) : String(value));
  const pad = (value) => String(value).padStart(2, "0");
  const ymd = (date) => `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;

  // -- amounts: exact decimal strings, one formatter (thousands + at least two decimals) --------------
  const NUMERIC = /^-?\d{1,15}(\.\d{1,8})?$/;
  const isNumber = (value) => NUMERIC.test(text(value).trim());
  function scaleOf(values) { return values.reduce((max, value) => Math.max(max, (text(value).split(".")[1] || "").length), 2); }
  function toUnits(value, scale) {
    const raw = text(value).trim();
    const negative = raw.startsWith("-");
    const [whole, frac = ""] = raw.replace("-", "").split(".");
    const units = BigInt(whole || "0") * 10n ** BigInt(scale) + BigInt((frac + "0".repeat(scale)).slice(0, scale) || "0");
    return negative ? -units : units;
  }
  function fromUnits(units, scale) {
    const negative = units < 0n;
    const digits = (negative ? -units : units).toString().padStart(scale + 1, "0");
    return `${negative ? "-" : ""}${digits.slice(0, -scale)}.${digits.slice(-scale)}`;
  }
  function sum(values) {
    if (!values.every(isNumber)) throw new Error("结算金额缺失或格式异常，无法计算合计。");
    const scale = scaleOf(values);
    return fromUnits(values.reduce((total, value) => total + toUnits(value, scale), 0n), scale);
  }
  function money(value, { sign = false } = {}) {
    const raw = text(value).trim();
    if (!isNumber(raw)) return raw;
    const negative = raw.startsWith("-");
    const [whole, frac = ""] = raw.replace("-", "").split(".");
    const grouped = whole.replace(/^0+(?=\d)/, "").replace(/\B(?=(\d{3})+(?!\d))/g, ",");
    const body = `${grouped}.${frac.padEnd(2, "0")}`;
    if (negative && /[1-9]/.test(raw)) return `-${body}`;
    return sign && /[1-9]/.test(raw) ? `+${body}` : body;
  }
  const negative = (value) => text(value).trim().startsWith("-") && /[1-9]/.test(text(value));

  // -- state ---------------------------------------------------------------------------------------
  const now = new Date();
  els.start.value = ymd(new Date(now.getFullYear(), now.getMonth(), 1));
  els.end.value = ymd(now);
  els.end.max = ymd(now);
  let current = null; // {action, params, page, label}
  let trail = [];
  let result = null;
  let busy = false;
  let seq = 0; // 每次查询的序号：被新查询或切换条件取代的旧响应直接丢弃
  let lastColumns = [];
  let exportRows = null; // {header: [...], rows: [[...]]}

  const account = () => els.account.value;
  const activeView = () => $("[data-bill-view][aria-selected=true]").dataset.billView;
  function say(message) { els.status.textContent = message || ""; }

  function selectView(action) {
    const button = $(`[data-bill-view="${action}"]`);
    if (!button) return;
    $$("[data-bill-view]").forEach((item) => {
      const on = item === button;
      item.setAttribute("aria-selected", String(on));
      item.tabIndex = on ? 0 : -1;
    });
  }

  // -- dates: the platform limit is enforced in the control, not after the query (rules 16) ----------
  function dateProblem() {
    const start = els.start.value; const end = els.end.value;
    if (!start || !end) return "请选择开始和结束日期。";
    const days = Math.round((new Date(`${end}T00:00:00`) - new Date(`${start}T00:00:00`)) / 86400000) + 1;
    if (days < 1) return "结束日期不能早于开始日期。";
    if (days > maxSpan) return `平台一次最多查询 ${maxSpan} 天，当前选了 ${days} 天，请缩短区间。`;
    return "";
  }
  function syncDates() {
    const show = SHOW_DATES.has(current?.action || activeView());
    $$("[data-bill-dates]").forEach((item) => { item.hidden = !show; });
    const problem = show ? dateProblem() : "";
    els.dateError.hidden = !problem;
    els.dateError.textContent = problem;
    window.BoyiFeedback?.buttonBusy(els.query, busy);  // 查询中：按钮转圈并显示“查询中…”
    els.query.disabled = Boolean(problem) || busy;
    if (els.start.value) {
      const limit = new Date(`${els.start.value}T00:00:00`);
      limit.setDate(limit.getDate() + maxSpan - 1);
      els.end.max = ymd(limit < now ? limit : now);
    }
  }
  function checkedDates() {
    const problem = dateProblem();
    if (problem) throw new Error(problem);
    return { start: els.start.value, end: els.end.value };
  }

  // -- loading / empty / failure states (spec 50, rules 16) ------------------------------------------
  function hideExtras() {
    $("[data-bill-save]").hidden = true;
    els.context.hidden = true; els.strip.hidden = true; els.pager.hidden = true; els.exportBtn.disabled = true; exportRows = null;
  }
  function skeleton() {
    hideExtras();
    const count = Math.max(lastColumns.length, 6);
    const head = lastColumns.length ? lastColumns.map((title) => `<th scope="col">${escapeHtml(title)}</th>`).join("") : Array.from({ length: count }, () => '<th scope="col"><span class="pb-skel pb-skel--head"></span></th>').join("");
    const row = `<tr>${Array.from({ length: count }, () => '<td><span class="pb-skel"></span></td>').join("")}</tr>`;
    els.body.innerHTML = `<div class="pb-table-wrap"><table class="pb-table" aria-busy="true"><thead><tr>${head}</tr></thead><tbody>${row.repeat(6)}</tbody></table></div>
      <p class="pb-state">正在从${NAME}读取最新数据…</p>`;
  }
  function stateBlock(kind, title, detail = "", action = "") {
    hideExtras();
    els.body.innerHTML = `<div class="pb-empty" data-kind="${kind}"><b>${escapeHtml(title)}</b>${detail ? `<span>${detail}</span>` : ""}${action}</div>`;
  }

  // -- query -----------------------------------------------------------------------------------------
  // append=true 是滚动到底的续接：保留已加载的行，只在表底显示「正在加载下一批…」，不整页 loading（rules 7.7）。
  async function run(state, { append = false } = {}) {
    if (busy && append) return;
    const mine = ++seq;
    busy = true;
    const previous = append ? result : null;
    current = state;
    if (append) {
      setLoadingMore(true);
    } else {
      renderTrail();
      syncDates();
      say(`正在从${NAME}读取最新数据`);
      skeleton();
    }
    const query = new URLSearchParams();
    for (const [key, value] of Object.entries(state.params)) {
      if (key === "filters") query.set("filters", JSON.stringify(value));
      else if (value !== undefined && value !== "") query.set(key, String(value));
    }
    if (PAGED.has(state.action)) query.set("page", String(state.page || 1));
    try {
      const response = await fetch(`/finance/platform-bills/${platform}?${query}`, { credentials: "same-origin", headers: { "X-Requested-With": "XMLHttpRequest" } });
      const payload = await response.json().catch(() => ({}));
      if (mine !== seq) return;
      if (response.status === 403) {
        if (append) setLoadingMore(false);
        stateBlock("denied", "没有查看对账单的权限", "需要身份“后台页面”中的“财务”为可见；请联系超级管理员。");
        return;
      }
      if (!response.ok || !payload.ok) throw new Error(payload.message || "读取失败，请稍后重试。");
      result = payload.data;
      if (previous) result = { ...result, rows: [...(previous.rows || []), ...(result.rows || [])] };
      const scroller = append ? els.body.querySelector(".pb-table-wrap") : null;
      const keep = scroller ? scroller.scrollTop : 0;
      render();
      if (scroller) {
        const next = els.body.querySelector(".pb-table-wrap");
        if (next) next.scrollTop = keep;
      }
      say(append ? `已加载 ${(result.rows || []).length} 条` : `已读取${VIEW_TITLES[state.action] || ""}`);
    } catch (error) {
      if (mine !== seq) return;
      if (append) {
        // 续接失败不丢已加载的行：恢复上一批结果，在页脚写明原因，可再次滚动重试。
        current = { ...state, page: Math.max(1, (state.page || 2) - 1) };
        result = previous;
        setLoadingMore(false, error.message || "读取失败");
        say(error.message || "读取失败");
        return;
      }
      result = null;
      stateBlock("error", `没有读到${NAME}的数据`, escapeHtml(error.message || "读取失败，请稍后重试。"), '<button type="button" class="ghost-btn" data-bill-retry>重试</button>');
      say(error.message || "读取失败");
    } finally {
      if (mine === seq) {
        busy = false;
        syncDates();
      }
    }
  }

  function baseParams(action, extra = {}) {
    const params = { account_id: account(), action, ...extra };
    if (DATED.has(action)) {
      Object.assign(params, checkedDates());
      if (platform === "ronghui") params.date_type = els.dateType.value;
    }
    if (PAGED.has(action)) params.page_size = els.pageSize.value;
    return params;
  }

  function freshQuery(action) {
    trail = [];
    try {
      const filters = platform === "yunda" && action !== "branches" ? {} : undefined;
      run({ action, page: 1, label: VIEW_TITLES[action], params: baseParams(action, filters ? { filters } : {}) });
    } catch (error) {
      syncDates();
      say(error.message);
    }
  }

  // -- shared pieces -----------------------------------------------------------------------------------
  function renderContext(items) {
    const list = items.filter(([, value]) => text(value).trim());
    els.context.hidden = !list.length;
    els.context.innerHTML = list.map(([label, value]) => `<span><em>${escapeHtml(label)}</em>${escapeHtml(value)}</span>`).join("");
  }

  function renderStrip(cells) {
    els.strip.hidden = !cells.length;
    els.strip.innerHTML = cells.map(({ label, value, tone = "", note = "" }) => `<div class="pb-strip__cell"><span>${escapeHtml(label)}</span>
      <b data-tone="${tone}">${escapeHtml(value)}</b>${note ? `<small>${escapeHtml(note)}</small>` : ""}</div>`).join("");
  }

  // 页脚（rules 7.7）：左「已加载 N / 共 M 条」，右滚动提示；一次取完的表只写「共 N 条」+「已全部显示」。
  function renderFooter(loaded, total) {
    els.pager.hidden = false;
    const more = loaded < total;
    els.total.textContent = more ? `已加载 ${loaded.toLocaleString("zh-CN")} / 共 ${total.toLocaleString("zh-CN")} 条` : `共 ${total.toLocaleString("zh-CN")} 条`;
    els.pages.textContent = more ? "向下滚动加载更多 · 滚动到底自动续接" : "已全部显示";
  }
  function setLoadingMore(on, problem = "") {
    const body = els.body.querySelector(".pb-table tbody");
    els.body.querySelector("[data-bill-more]")?.remove();
    if (on && body) {
      const cols = body.rows[0]?.cells.length || 1;
      body.insertAdjacentHTML("beforeend", `<tr data-bill-more class="pb-more"><td colspan="${cols}"><span class="pb-skel"></span><span>正在加载下一批…</span></td></tr>`);
    }
    if (problem) els.pages.textContent = `下一批读取失败：${problem}（再次滚动到底重试）`;
  }
  function watchScroll(loaded, total) {
    const wrap = els.body.querySelector(".pb-table-wrap");
    if (!wrap || loaded >= total) return;
    wrap.classList.add("pb-table-wrap--scroll");
    const nearBottom = () => wrap.scrollTop + wrap.clientHeight >= wrap.scrollHeight - 48;
    wrap.onscroll = () => {
      if (busy || !nearBottom()) return;
      run({ ...current, page: Number(result.page || 1) + 1 }, { append: true });
    };
  }

  function sourceContext() {
    const where = platform === "ronghui" ? ["网点", `${result.site_name || ""}${result.site_code ? `（${result.site_code}）` : ""}`] : ["账号", result.user_id || ""];
    return [where, ["查询时间", result.fetched_at || ""]];
  }

  // -- generic platform table (detail, drill-downs, Yunda views) --------------------------------------
  // Codes and account numbers are digits but not money: no thousands separators, no ".00",
  // kept as the platform wrote them and aligned like text (2026-11-19: 开户户名编码/账户 were shown as amounts).
  const IDENTIFIER_TITLE = /编码|编号|代码|账户|账号|卡号|单号|电话|手机|ID$|id$/;
  function columnKinds(columns, rows) {
    return columns.map((column) => {
      const values = rows.map((row) => text(row[column.field]).trim()).filter(Boolean);
      const numeric = values.length > 0 && values.every(isNumber) && !IDENTIFIER_TITLE.test(column.title || "");
      const dated = values.length > 0 && values.every((value) => /^\d{4}-\d{2}-\d{2}/.test(value));
      const constant = rows.length > 1 && !numeric && !column.drill && values.length === rows.length && new Set(values).size === 1;
      return { ...column, numeric, dated, constant };
    });
  }

  function pairColumns(kinds) {
    const used = new Set();
    const out = [];
    kinds.forEach((column, index) => {
      if (used.has(index) || column.constant) return;
      if (column.title.includes("一级") && !column.numeric) {
        const partner = kinds.findIndex((other, otherIndex) => otherIndex !== index && !other.constant && other.title === column.title.replace("一级", "二级"));
        if (partner >= 0) {
          used.add(partner);
          out.push({ pair: true, title: column.title.replace("一级", "").replace(/^\/|\/$/g, "") || "项目", first: column, second: kinds[partner] });
          return;
        }
      }
      out.push(column);
    });
    return out;
  }

  function toneFor(column, value) {
    const title = column.title;
    if (/收入/.test(title)) return "income";
    if (/支出/.test(title)) return "expense";
    if (/期初|前余额/.test(title)) return "muted";
    return negative(value) ? "expense" : "";
  }

  function cellHtml(column, row) {
    if (column.pair) {
      const first = text(row[column.first.field]).trim();
      const second = text(row[column.second.field]).trim();
      return `<td class="pb-cell--pair"><span>${escapeHtml(first || "—")}</span>${second ? `<small>${escapeHtml(second)}</small>` : ""}</td>`;
    }
    const value = text(row[column.field]).trim();
    if (!value) return `<td class="${column.numeric ? "num" : ""}"><span class="pb-null">—</span></td>`;
    if (column.drill) return `<td><button type="button" class="pb-link" data-bill-drill="${escapeHtml(column.field)}">${escapeHtml(value)} ›</button></td>`;
    if (column.numeric) return `<td class="num" data-tone="${toneFor(column, value)}">${escapeHtml(money(value))}</td>`;
    return `<td class="${column.dated ? "pb-cell--time" : ""}">${escapeHtml(value)}</td>`;
  }

  function renderGeneric() {
    const columns = result.columns || [];
    const rows = result.rows || [];
    const kinds = columnKinds(columns, rows);
    const constants = kinds.filter((column) => column.constant);
    const shown = pairColumns(kinds);
    lastColumns = shown.map((column) => column.title);
    renderContext([...sourceContext(), ...constants.map((column) => [column.title, text(rows[0][column.field])])]);
    renderFooterStrip(columns);
    if (!rows.length) {
      els.body.innerHTML = `<div class="pb-empty"><b>该区间没有记录</b><span>${DATED.has(current.action) ? `可以放宽日期区间（最多 ${maxSpan} 天）后再查。` : "平台没有返回数据。"}</span></div>`;
    } else {
      const drills = kinds.filter((column) => column.drill);
      const head = shown.map((column) => `<th scope="col" class="${column.numeric ? "num" : ""}">${escapeHtml(column.title)}</th>`).join("");
      const body = rows.map((row, index) => {
        const single = drills.length === 1 && text(row[drills[0].field]).trim();
        return `<tr data-row="${index}" ${single ? 'class="pb-row--link"' : ""}>${shown.map((column) => cellHtml(column, row)).join("")}</tr>`;
      }).join("");
      els.body.innerHTML = `<div class="pb-table-wrap"><table class="pb-table"><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table></div>`;
      els.body.querySelector("tbody").onclick = (event) => {
        const tr = event.target.closest("tr[data-row]");
        if (!tr) return;
        const row = rows[Number(tr.dataset.row)];
        const button = event.target.closest("[data-bill-drill]");
        const column = button ? drills.find((item) => item.field === button.dataset.billDrill) : drills.length === 1 && tr.classList.contains("pb-row--link") ? drills[0] : null;
        if (!column) return;
        if (platform === "yunda") yundaDrill(row, column.drill, text(row[column.field]));
      };
    }
    const total = Math.max(Number(result.total || 0), rows.length);
    renderFooter(rows.length, total);
    if (PAGED.has(current.action)) watchScroll(rows.length, total);
    exportRows = { header: columns.map((column) => column.title), rows: rows.map((row) => columns.map((column) => text(row[column.field]))) };
    els.exportBtn.disabled = !rows.length;
  }

  function renderFooterStrip(columns) {
    const footer = result.footer;
    const cells = [];
    if (Array.isArray(footer) && footer.length) {
      for (let i = 0; i + 1 < footer.length; i += 2) {
        const label = text(footer[i]).replace(/[：:]\s*$/, "");
        const value = text(footer[i + 1]);
        const tone = /收入/.test(label) ? "income" : /支出/.test(label) ? "expense" : negative(value) ? "expense" : "";
        cells.push({ label, value: isNumber(value) && !IDENTIFIER_TITLE.test(label) ? money(value) : value, tone, note: /收支差/.test(label) ? "收支差 = 收入 − 支出" : "" });
      }
    } else if (footer && typeof footer === "object" && Object.keys(footer).length) {
      const titles = Object.fromEntries(columns.map((column) => [column.field, column.title]));
      Object.entries(footer).forEach(([key, value]) => cells.push({ label: `${titles[key] || key}合计`, value: isNumber(value) ? money(value) : text(value), tone: negative(value) ? "expense" : "" }));
    }
    if (cells.length) cells.push({ label: current.action === "detail" ? "明细条数" : "条数", value: `${Number(result.total || 0).toLocaleString("zh-CN")} 条` });
    if (cells.length && platform === "yunda" && current.action !== "detail") {
      cells[cells.length - 1].note = "汇总与明细的统计口径以平台为准，合计可能不同";
    }
    renderStrip(cells);
  }

  // -- 融辉 统计查询: one row per 结算类型 with 笔数 / 合计 / 占比 / 最近结算日 (spec ㉓a) ------------------
  function ronghuiGroups(amountField) {
    const counts = new Map();
    for (const group of result.groups || []) {
      const key = JSON.stringify([group.center_code, group.site_code, group.balance_type]);
      counts.set(key, counts.has(key) ? null : group);
    }
    const byType = new Map();
    result.rows.forEach((row) => {
      const type = typeof row?.BALANCE_TYPE === "string" ? row.BALANCE_TYPE.trim() : "";
      if (!type) throw new Error("结算类型缺失，无法汇总金额。");
      const key = JSON.stringify([text(row.CENTER_NAME_CODE), text(row.SITE_NAME_CODE), type]);
      const item = byType.get(type) || { type, amounts: [], groups: [], targets: [] };
      item.amounts.push(text(row[amountField]).trim());
      if (!item.targets.some((target) => target.key === key)) {
        item.targets.push({ key, center_code: text(row.CENTER_NAME_CODE), site_code: text(row.SITE_NAME_CODE), balance_type: type });
        if (counts.get(key)) item.groups.push(counts.get(key));
      }
      byType.set(type, item);
    });
    return [...byType.values()].map((item) => {
      const dates = item.groups.map((group) => group.latest_date).filter(Boolean);
      const known = item.groups.length === item.targets.length;
      const counted = known && item.groups.every((group) => Number.isSafeInteger(group.count) && group.count >= 0);
      return {
        type: item.type, amount: sum(item.amounts), targets: item.targets,
        count: counted ? item.groups.reduce((total, group) => total + group.count, 0) : null,
        latest: known && dates.length === item.groups.length ? dates.sort().at(-1) : null,
        latestNote: known ? item.groups.map((group) => group.latest_note).find(Boolean) || "" : "网点明细缺失或重复，无法核对。",
      };
    });
  }

  function renderRonghuiSummary() {
    if (!Array.isArray(result.rows) || result.rows.length !== result.total) {
      throw new Error("结算记录与平台返回的总条数不一致，无法汇总。");
    }
    if (!result.rows.length) {
      stateBlock("empty", "该区间没有结算记录", `可以放宽日期区间（最多 ${maxSpan} 天）或换一个日期口径后再查。`);
      renderContext(sourceContext());
      return;
    }
    const columns = result.columns || [];
    const amounts = columns.filter((column) => /金额/.test(column.title));
    const amount = columns.find((column) => column.field === "BALANCE_CUR_MONEY") ||
      (amounts.length === 1 ? amounts[0] : null);
    if (!amount?.field) throw new Error("无法确定结算金额列，请核对平台表头。");
    const groups = ronghuiGroups(amount.field);
    const net = sum(groups.map((group) => group.amount));
    const income = sum(groups.filter((group) => !negative(group.amount)).map((group) => group.amount));
    const deduction = sum(groups.filter((group) => negative(group.amount)).map((group) => group.amount));
    const scale = scaleOf(groups.map((group) => group.amount));
    const absTotal = groups.reduce((total, group) => total + (toUnits(group.amount, scale) < 0n ? -toUnits(group.amount, scale) : toUnits(group.amount, scale)), 0n);
    const counts = groups.every((group) => group.count !== null) ? groups.reduce((total, group) => total + group.count, 0) : null;
    const constants = columnKinds(result.columns || [], result.rows || []).filter((column) => column.constant && !["BALANCE_TYPE"].includes(column.field));
    // Column titles come from the platform page; 笔数 and 最近结算日期 are the drill-down's total and its 结算日期.
    const titleOf = (pattern, fallback) => (result.columns || []).find((column) => pattern.test(column.title))?.title || fallback;
    const typeTitle = titleOf(/结算类型/, "结算类型");
    const amountTitle = amount.title || "结算金额";
    renderContext([...sourceContext(), ...constants.map((column) => [column.title, text(result.rows[0][column.field])])]);
    renderStrip([
      { label: "结算净额", value: money(net), tone: negative(net) ? "expense" : "" },
      { label: "收入类", value: money(income, { sign: true }), tone: "income" },
      { label: "扣减类", value: money(deduction), tone: "expense" },
      { label: "结算笔数", value: counts === null ? "—" : `${counts.toLocaleString("zh-CN")} 笔` },
    ]);
    lastColumns = [typeTitle, "笔数", amountTitle, "占比", "最近结算日期", "明细"];
    // 结算类型只有几行，一屏放得下：不分页，页脚写「共 N 条 · X 个结算类型 / 已全部显示」（㉓a）。
    const visible = groups.map((group) => {
      if (!absTotal) return { ...group, share: null, shareText: "" };
      const units = toUnits(group.amount, scale);
      // 按金额的最小单位直接四舍五入到千分位，避免先截断、再用浮点数舍入一次。
      const absolute = units < 0n ? -units : units;
      const share = Number((absolute * 1000n + absTotal / 2n) / absTotal) / 10;
      return { ...group, share, shareText: `${share.toFixed(1)}%` };
    });
    els.body.innerHTML = `<div class="pb-table-wrap"><table class="pb-table pb-table--summary">
      <colgroup><col style="width:19.96%"><col style="width:9.60%"><col style="width:17.14%"><col style="width:23.73%"><col style="width:15.25%"><col style="width:14.32%"></colgroup>
      <thead><tr><th scope="col">${escapeHtml(typeTitle)}</th><th scope="col" class="num">笔数</th><th scope="col" class="num">${escapeHtml(amountTitle)}</th><th scope="col">占比</th><th scope="col">最近结算日期</th><th scope="col" class="num">明细</th></tr></thead>
      <tbody>${visible.map((group, index) => {
        const { share, shareText } = group;
        return `<tr class="pb-row--link" data-group="${index}">
          <td>${escapeHtml(group.type)}</td><td class="num">${group.count === null ? '<span class="pb-null" title="网点明细缺失、重复或笔数无效">—</span>' : group.count.toLocaleString("zh-CN")}</td>
          <td class="num" data-tone="${negative(group.amount) ? "expense" : ""}">${escapeHtml(money(group.amount))}</td>
          <td>${share === null ? '<span class="pb-null" title="结算金额均为零">—</span>' :
            `<span class="pb-share"><span class="pb-share__track"><span style="width:${share}%"></span></span><small>${shareText}</small></span>`}</td>
          <td class="pb-cell--time">${group.latest ? escapeHtml(group.latest) : `<span class="pb-null" title="${escapeHtml(group.latestNote)}">—</span>`}</td>
          <td class="num"><button type="button" class="pb-link" ${group.targets.length > 1 ? 'aria-expanded="false"' : ""}>${group.targets.length > 1 ? "选择网点" : "查看明细 ›"}</button></td></tr>`;
      }).join("")}</tbody>
      <tfoot><tr><th scope="row">合计</th><td class="num">${counts === null ? "—" : counts.toLocaleString("zh-CN")}</td>
        <td class="num" data-tone="${negative(net) ? "expense" : ""}">${escapeHtml(money(net))}</td><td>${absTotal ? "100.0%" : "—"}</td><td><span class="pb-null">—</span></td><td></td></tr></tfoot>
      </table></div>`;
    els.body.querySelector("tbody").onclick = (event) => {
      const tr = event.target.closest("tr[data-group]");
      if (!tr) return;
      const group = groups[Number(tr.dataset.group)];
      if (group.targets.length === 1) return ronghuiDrill(group, group.targets[0]);
      const trigger = tr.querySelector("button");
      if (trigger.getAttribute("aria-expanded") === "true") {
        tr.nextElementSibling.remove();
        trigger.setAttribute("aria-expanded", "false");
        return;
      }
      // 同一费用类型可能包含不同中心和网点。保留合计，让用户指定要查的明细。
      const choice = document.createElement("tr");
      const cell = choice.insertCell();
      cell.colSpan = tr.cells.length;
      const options = document.createElement("div");
      options.className = "pb-summary-targets";
      options.setAttribute("role", "group");
      options.setAttribute("aria-label", `${group.type} · 选择明细网点`);
      for (const target of group.targets) {
        const pick = document.createElement("button");
        pick.type = "button";
        pick.className = "ghost-btn";
        pick.textContent = `中心 ${target.center_code || "缺失"} · 网点 ${target.site_code || "缺失"}`;
        pick.disabled = !target.center_code || !target.site_code;
        pick.onclick = () => ronghuiDrill(group, target);
        options.append(pick);
      }
      options.onkeydown = (key) => {
        if (key.key !== "Escape" || key.isComposing || key.defaultPrevented) return;
        key.preventDefault();
        choice.remove();
        trigger.setAttribute("aria-expanded", "false");
        trigger.focus();
      };
      cell.append(options);
      tr.after(choice);
      trigger.setAttribute("aria-expanded", "true");
      options.querySelector("button:enabled")?.focus();
    };
    renderFooter(0, 0);
    els.total.textContent = `${counts === null ? "" : `共 ${counts.toLocaleString("zh-CN")} 条 · `}${groups.length} 个结算类型`;
    exportRows = { header: [typeTitle, "笔数", amountTitle, "占比", "最近结算日期"],
      rows: visible.map((group) => [group.type, group.count ?? "", group.amount, group.shareText, group.latest || ""]) };
    els.exportBtn.disabled = false;
  }

  // -- 1 record → KPIs + field grid (spec ㉓b) ----------------------------------------------------------
  const KPIS = [
    { match: /目前结算余额|当前结算余额/, label: "当前结算余额" },
    { match: /真实结算余额/, label: "真实结算余额" },
    { match: /警戒结算金额/, label: "警戒结算金额", tone: "warn" },
    { match: /保证金|押金/, label: "保证金 / 押金" },
  ];
  function renderBalance() {
    const columns = result.columns || [];
    const rows = result.rows || [];
    renderContext(sourceContext());
    lastColumns = [];
    if (!rows.length) {
      stateBlock("empty", `${NAME}平台未返回预付款账户`, '这个网点可能没有开通预付款，或账号没有该菜单权限；可到 <a href="/automation-accounts">业务账号</a> 检查登录与授权。');
      renderContext(sourceContext());
      return;
    }
    if (rows.length > 1) { renderGeneric(); return; }
    const row = rows[0];
    const kpis = KPIS.map((kpi) => ({ ...kpi, column: columns.find((column) => kpi.match.test(column.title)) })).filter((kpi) => kpi.column);
    els.body.innerHTML = `${kpis.length ? `<div class="pb-kpis">${kpis.map((kpi) => {
      const value = text(row[kpi.column.field]);
      return `<div class="pb-kpi" data-tone="${kpi.tone || ""}"><span>${escapeHtml(kpi.column.title)}</span><b>${escapeHtml(isNumber(value) && !IDENTIFIER_TITLE.test(kpi.column.title || "") ? money(value) : value || "—")}</b>${kpi.note ? `<small>${escapeHtml(kpi.note)}</small>` : ""}</div>`;
    }).join("")}</div>` : ""}
      <dl class="pb-fields">${columns.map((column) => {
        const value = text(row[column.field]).trim();
        const amount = isNumber(value) && !IDENTIFIER_TITLE.test(column.title || "");
        return `<div><dt>${escapeHtml(column.title)}</dt><dd class="${amount ? "num" : ""}">${value ? escapeHtml(amount ? money(value) : value) : '<span class="pb-null">—</span>'}</dd></div>`;
      }).join("")}</dl>`;
    els.pager.hidden = true;
    exportRows = { header: columns.map((column) => column.title), rows: [columns.map((column) => text(row[column.field]))] };
    els.exportBtn.disabled = false;
  }

  const persist=$("[data-bill-save]");
  persist.addEventListener("click",async()=>{
    if(!result?.rows?.length || !current || current.action!=="detail") return;
    const snapshot=result, accountId=current.params.account_id, rows=result.rows, columns=result.columns;
    const dialog=document.createElement("dialog");
    dialog.className="finance-dialog";
    dialog.setAttribute("aria-label","保存实际扣款明细");
    const body=document.createElement("div"); body.className="finance-dialog-body";
    const title=document.createElement("h2");title.textContent="保存已加载的 "+rows.length+" 条明细";
    const tip=document.createElement("p");tip.className="section-note";tip.textContent="核对平台账号和字段后保存。扣款为负数，退款为正数。不会自动生成凭证。";
    const status=document.createElement("p");status.setAttribute("role","status");
    const close=document.createElement("button");close.type="button";close.className="ghost-btn";close.textContent="关闭";close.onclick=()=>dialog.close();
    const save=document.createElement("button");save.type="button";save.className="primary-btn";save.textContent="确认保存";save.disabled=true;
    body.append(title,tip);
    const pick=(name)=>{
      const label=document.createElement("label");label.className="finance-field";label.textContent=name;
      const select=document.createElement("select");select.className="review-input";
      label.append(select);body.append(label);return select;
    };
    const book=pick("归集操作账套");
    const fields={};
    for(const [key,labels] of Object.entries({waybill:["运单号","运单编号","运单号码"],line_key:["流水号","流水编号","明细ID","交易流水号"],
      label:["费用项目","结算类型","费用名称","二级费用"],business_date:["业务日期","结算时间","发生时间","交易时间"],amount:["发生金额","实际金额","金额","发生额"]})) {
      const select=pick(labels[0]);select.add(new Option("请选择",""));
      const matches=columns.filter(col=>labels.includes(col.title));
      for(const col of columns)select.add(new Option(col.title,col.field));
      if(matches.length===1) select.value=matches[0].field;
      fields[key]=select;
    }
    const actions=document.createElement("footer");actions.className="finance-dialog-actions";actions.append(close,save);body.append(status,actions);
    dialog.append(body);root.append(dialog);dialog.onclose=()=>{dialog.remove();persist.focus();};dialog.showModal();
    try {
      const response=await fetch("/finance/books"), payload=await response.json();
      if(!payload.ok)throw new Error(payload.message || "无法读取账套。");
      for(const b of payload.data)if(!b.archived&&(b.role_code==="admin"||b.can_assign))book.add(new Option(b.name,b.id));
      if(!book.value)throw new Error("没有业务来源分配权限。");
      if(rows.length>500)throw new Error("一次最多保存 500 条，请缩小查询范围。");
      save.disabled=false;
    }catch(error){status.textContent=error.message;}
    save.onclick=async()=>{
      save.disabled=true;
      try {
        if(result!==snapshot || accountId!==account())throw new Error("查询已变更，请重新选择。");
        const lines=rows.map(raw=>{
          const item={provider:platform,account:accountId,raw};
          for(const [key,select] of Object.entries(fields)){
            if(!select.value || raw[select.value]==null)throw new Error("请核对每项字段。");
            item[key]=String(raw[select.value]).trim();
          }
          item.business_date=item.business_date.slice(0,10);
          return item;
        });
        const uuid=crypto.randomUUID();
        const response=await fetch("/finance/business/charges",{method:"POST",headers:{"X-Finance-Book":book.value,"Content-Type":"application/json","X-Browser-Request-UUID":uuid},
          body:JSON.stringify({request_id:uuid,rows:lines})});
        const payload=await response.json();
        if(!payload.ok)throw new Error(payload.message || "保存未完成。");
        status.textContent="已处理 "+payload.data.rows.length+" 条，重复 "+payload.data.duplicates+" 条。请到开单确认核对。";
      }catch(error){status.textContent=error.message;save.disabled=false;}
    };
  });

  function render() {
    persist.hidden=current.action!=="detail"||!result?.rows?.length;
    hideExtras();
    if (platform === "ronghui" && current.action === "summary") renderRonghuiSummary();
    else if (platform === "ronghui" && current.action === "balance") renderBalance();
    else renderGeneric();
  }

  // -- drill-downs ------------------------------------------------------------------------------------
  function renderTrail() {
    els.trail.replaceChildren();
    els.trail.hidden = !trail.length;
    if (!trail.length) return;
    const back = document.createElement("button");
    back.type = "button";
    back.className = "pb-link";
    back.textContent = "‹ 返回上一级";
    back.addEventListener("click", () => {
      const previous = trail.pop();
      if (previous.params.start) { els.start.value = previous.params.start; els.end.value = previous.params.end; }
      selectView(previous.action);
      run(previous);
    });
    const path = document.createElement("span");
    path.textContent = [...trail, current].map((item) => item.label).join(" › ");
    els.trail.append(back, path);
  }

  function ronghuiDrill(group, target) {
    const scope = group.targets.length > 1 ? ` · 中心 ${target.center_code} · 网点 ${target.site_code}` : "";
    const state = { action: "summary_detail", page: 1, label: `${VIEW_TITLES.summary_detail}：${group.type}${scope}`,
      params: { ...current.params, action: "summary_detail", page_size: els.pageSize.value,
        center_code: target.center_code, site_code: target.site_code, balance_type: target.balance_type } };
    trail.push(current);
    run(state);
  }

  // 平台规则：跳转参数名取列的 skipData，值优先取所点行，其次沿用当前查询条件。
  function yundaDrill(row, drill, value) {
    const action = YUNDA_TABS[drill.tab];
    if (!action) { say(`平台跳转到未核实的页面（${drill.tab}），已停止。`); return; }
    const fromBranches = current.action === "branches";
    const filters = { ...(current.params.filters || {}) };
    let { start, end } = current.params;
    if (fromBranches) {
      try { ({ start, end } = checkedDates()); } catch (error) { say(error.message); return; }
      filters.workType = "branch";
    }
    for (const key of drill.keys) {
      if (key === "initSearch") continue;
      const has = Object.prototype.hasOwnProperty.call(row, key) && row[key] !== null && row[key] !== "";
      if (key === "start_time" || key === "end_time") {
        if (has && !fromBranches && /^\d{4}-\d{2}-\d{2}$/.test(text(row[key]))) {
          if (key === "start_time") start = text(row[key]); else end = text(row[key]);
        }
        continue;
      }
      if (!has) continue;
      if (!filterKeys.has(key)) { stateBlock("error", "这一项暂时不能下钻", `平台下钻参数“${escapeHtml(key)}”尚未核实，请联系维护。`); return; }
      filters[key] = text(row[key]);
    }
    const name = text(row.branch_name || row.parent_project_name || row.trade_date || value);
    const state = { action, page: 1, label: `${VIEW_TITLES[action]}：${name}`,
      params: { account_id: account(), action, start, end, page_size: els.pageSize.value, filters } };
    trail.push(current);
    selectView(action);
    run(state);
  }

  // -- events -----------------------------------------------------------------------------------------
  function resetView(message) {
    seq += 1; busy = false;
    trail = []; current = null; result = null; renderTrail(); hideExtras(); syncDates();
    els.body.innerHTML = `<div class="pb-empty"><b>${escapeHtml(message)}</b><span>每次查询都直接读取平台最新数据，不显示旧数据。</span></div>`;
  }

  $$("[data-bill-view]").forEach((button) => button.addEventListener("click", () => {
    if (busy) return;
    selectView(button.dataset.billView);
    lastColumns = [];
    resetView("选择条件后点“查询”");
    if (!dateProblem() || !SHOW_DATES.has(button.dataset.billView)) freshQuery(button.dataset.billView);
  }));
  els.account.addEventListener("change", () => { resetView("选择条件后点“查询”"); if (!dateProblem()) freshQuery(activeView()); });
  [els.start, els.end].forEach((input) => input.addEventListener("change", syncDates));
  els.dateType?.addEventListener("change", syncDates);
  // 已下钻时“查询”按新日期重查当前这一级，保留下钻条件；否则从当前页签重新开始。
  els.form.addEventListener("submit", (event) => {
    event.preventDefault();
    if (busy) return;
    if (!current || !trail.length) { freshQuery(activeView()); return; }
    try {
      const params = { ...current.params, page_size: els.pageSize.value };
      if (DATED.has(current.action)) {
        Object.assign(params, checkedDates());
        if (platform === "ronghui") params.date_type = els.dateType.value;
      }
      run({ ...current, page: 1, params });
    } catch (error) {
      say(error.message);
    }
  });
  root.addEventListener("click", (event) => {
    if (event.target.closest("[data-bill-retry]") && current) run(current);
  });
  els.exportBtn.addEventListener("click", () => {
    if (!exportRows || !current) return;
    const quote = (value) => `"${text(value).replace(/"/g, '""')}"`;
    const lines = [exportRows.header.map(quote).join(","), ...exportRows.rows.map((row) => row.map(quote).join(","))];
    const blob = new Blob(["﻿" + lines.join("\r\n")], { type: "text/csv;charset=utf-8" });
    const link = document.createElement("a");
    link.href = URL.createObjectURL(blob);
    link.download = `${NAME}${current.label.replace(/[\\/:*?"<>|]/g, "_")}-${(result?.fetched_at || "").replace(/[: ]/g, "")}.csv`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  });

  syncDates();
  freshQuery(activeView());
})();
