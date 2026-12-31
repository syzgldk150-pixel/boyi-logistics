// 三平台预付款账单 (frontend-spec ㉓a/㉓b/㉓c, rules 16). “查询”经 Console → Agent 直连平台，不存库。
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
  const NAME = { ronghui: "融辉", yunda: "韵达", best: "百世" }[platform];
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
  const VIEW_TITLES = platform !== "yunda"
    ? { summary: "统计查询", summary_detail: "明细数据", detail: "明细查询", balance: "预付款余额" }
    : { summary: "交易汇总", daily: "交易汇总·按天", detail: "交易明细", branches: "分部预付款" };
  const YUNDA_TABS = { ac_trade_sum_query: "summary", ac_trade_sum_day: "daily", ac_trade_detail_es: "detail" };
  const DATED = platform === "ronghui" ? new Set(["summary", "summary_detail", "detail"]) : new Set(["summary", "daily", "detail"]);
  const PAGED = platform !== "yunda" ? new Set(["summary_detail", "detail"]) : new Set(["summary", "daily", "detail", "branches"]);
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
  // 从新湘补查时沿用原单的账套与日期。实际扣款日可另选，返回地址只指向本地账簿。
  const params = new URLSearchParams(location.search);
  const sourceBook = params.get("book_id"), statement = params.get("xinxiang_id");
  const fromXinxiang = platform === "yunda" && [sourceBook, statement].every(id => /^[1-9]\d*$/.test(id || "")) &&
    ["start", "end"].every(key => /^\d{4}-\d{2}-\d{2}$/.test(params.get(key) || ""));
  const activeView = () => $("[data-bill-view][aria-selected=true]").dataset.billView;
  function say(message) { els.status.textContent = message || ""; }

  function selectView(action) {
    const button = $(`[data-bill-view="${action}"]`);
    if (!button) return;
    if (platform === "yunda") {
      const statement = action === "statement";
      els.form.hidden = els.body.hidden = els.exportBtn.hidden = $("[data-bill-note]").hidden = statement;
      $("[data-yd-filters]").hidden = $("[data-yd-panel]").hidden = !statement;
      root.dispatchEvent(new CustomEvent("boyi:branch-view", {detail: statement}));
    }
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
    persist.disabled = true;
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
      const response = await fetch(`/finance/platform-bills/${platform}?${query}`, { credentials: "same-origin", signal: AbortSignal.timeout(95000), headers: { "X-Requested-With": "XMLHttpRequest" } });
      const payload = await response.json().catch(() => ({}));
      if (mine !== seq) return;
      if (response.status === 403) {
        if (append) setLoadingMore(false);
        stateBlock("denied", "没有查看对账单的权限", "需要身份“后台页面”中的“财务”为可见；请联系超级管理员。");
        return;
      }
      if (!response.ok || !payload.ok) throw new Error(payload.message || "读取失败，请稍后重试。");
      const data = payload.data;
      if (platform !== data?.platform || data.action !== state.action || data.account_id !== state.params.account_id
          || (PAGED.has(state.action) && data.page !== (state.page || 1)) || !Array.isArray(data.columns)
          || !Array.isArray(data.rows) || !Number.isSafeInteger(data.total) || data.total < 0)
        throw new Error("平台账单格式或查询范围异常，请重试。");
      if (data.rows.length > data.total || (data.total > 0 && !data.rows.length))
        throw new Error("账单记录与平台返回的总条数不一致，请重新查询。");
      if (previous && (data.total !== previous.total || !data.rows.length
          || data.rows.length + previous.rows.length > data.total
          || JSON.stringify(data.columns) !== JSON.stringify(previous.columns)))
        throw new Error("平台记录或字段已变化，请重新查询。");
      result = data;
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
        persist.disabled = false;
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
    if (platform === "best") {
      const centers = (result.centers || []).map(c => [c.center, c.count ? c.count + " 条" : "无数据"]);
      return [["账号", els.account.selectedOptions[0].textContent], ["查询时间", result.fetched_at], ...centers];
    }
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
        if (platform === "yunda") yundaDrill(row, column.drill, text(row[column.field]), button || tr.querySelector("[data-bill-drill]"));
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
    if (platform === "best" && current.action === "summary" && result.rows.length) {
      for (const [field, label] of [["income", "收入"], ["expend", "支出"], ["net", "收支差"]]) {
        cells.push({label, value: money(sum(result.rows.map(row => row[field])))});
      }
      cells.push({label: "明细笔数", value: String(result.transaction_count)});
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
      if (group.targets.length === 1) return ronghuiDrill(group, group.targets[0], tr.querySelector("button"));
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
        pick.onclick = () => ronghuiDrill(group, target, trigger);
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

  // 仅归集当前可见查询已加载的逐笔明细。字段和目标账套完全确定后再预览。
  const persist = $("[data-bill-save]");
  const mappings = {
    waybill: ["运单号", "运单编号", "运单号码"], line_key: ["流水号", "流水编号", "明细ID", "交易流水号"],
    label: ["费用项目", "结算类型", "费用名称", "二级费用"], business_date: ["业务日期", "结算时间", "发生时间", "交易时间"],
    amount: ["发生金额", "实际金额", "金额", "发生额"],
  };
  // The Yunda trade detail can have two unsigned columns instead of a signed net.
  const splitAmount = "__yunda_income_minus_expense__";
  function yundaAmounts(columns) {
    if (platform !== "yunda" || columns.some(col => col.field === splitAmount)) return null;
    const pair = ["金额/收入", "金额/支出"].map(title => columns.filter(col => col.title === title));
    if (pair.some(matches => matches.length !== 1)) return null;
    const keys = pair.map(([col]) => col.field);
    return keys[0] && keys[1] && keys[0] !== keys[1] ? keys : null;
  }
  function yundaNet(row, keys, index) {
    const values = keys.map(key => row[key]);
    const populated = values.filter(v => v != null && String(v).trim() !== "");
    if (!populated.length || populated.some(v => !["number", "string"].includes(typeof v) ||
        !/^\d{1,15}(?:\.\d{1,4})?$/.test(String(v).trim()))) {
      throw new Error(`第 ${index + 1} 条收入或支出缺失、带负号或金额无效，请核对韵达明细。`);
    }
    const scale = scaleOf(populated);
    const [income, expense] = values.map(v => v == null || String(v).trim() === "" ? null : toUnits(v, scale));
    if (income && expense) throw new Error(`第 ${index + 1} 条同时有收入和支出，请先核对资金方向。`);
    return fromUnits(expense ? -expense : income ?? expense, scale);
  }
  function mappedLines(rows, accountId, fields, pair) {
    const selected = Object.values(fields).flatMap(field => pair && field.value === splitAmount ? pair : [field.value]);
    if (selected.includes("")) throw new Error("请逐项选择对应的平台字段。");
    if (new Set(selected).size !== selected.length) throw new Error("同一列不能对应多项字段。");
    const keys = new Set();
    return rows.map((raw, index) => {
      const item = {provider: platform, account: accountId, raw};
      for (const [key, select] of Object.entries(fields)) {
        if (key === "amount" && pair && select.value === splitAmount) {
          item.amount = yundaNet(raw, pair, index);
          continue;
        }
        const value = raw[select.value];
        if (!["number", "string"].includes(typeof value) || !String(value).trim())
          throw new Error(`第 ${index + 1} 条缺少${mappings[key][0]}，请核对来源列。`);
        item[key] = String(value).trim();
      }
      item.business_date = item.business_date.slice(0, 10);
      if (!/^\d{4}-\d{2}-\d{2}$/.test(item.business_date) || !/^-?\d{1,15}(?:\.\d{1,4})?$/.test(item.amount))
        throw new Error(`第 ${index + 1} 条日期或金额无效，请核对字段和原始数据。`);
      if (keys.has(item.line_key)) throw new Error(`第 ${index + 1} 条流水号重复，请核对查询范围和流水号列。`);
      keys.add(item.line_key);
      return item;
    });
  }
  persist.addEventListener("click", async () => {
    if (busy || !result?.rows?.length || current?.action !== "detail" || root.dataset.canManage !== "true") return;
    const snapshot = result, {rows, columns, total} = result, {account_id: accountId, start, end} = current.params;
    const label = els.account.selectedOptions[0].text;
    const dialog = document.createElement("dialog");
    dialog.className = "finance-dialog pb-collect";
    dialog.setAttribute("aria-label", "归集结算明细");
    dialog.innerHTML = `<div class="finance-dialog-body">
      <h2>归集${NAME}明细</h2>
      <p>${escapeHtml(label)} · ${escapeHtml(start)} 至 ${escapeHtml(end)}<br>
      已加载 ${rows.length} / ${total} 条${rows.length < total ? "，只保存已加载的部分" : ""}。扣款为负，退款为正，不自动生成凭证。</p>
      <div class="pb-fields-map"></div>
      <p role="status">正在读取可归集的账套…</p>
      <footer class="finance-dialog-actions"><button type="button" class="ghost-btn">关闭</button>
      <button type="button" class="primary-btn" data-bill-commit disabled>确认归集</button></footer>
      </div>`;
    const status = dialog.querySelector("[role=status]"), grid = dialog.querySelector(".pb-fields-map");
    const save = dialog.querySelector("[data-bill-commit]"), close = dialog.querySelector(".ghost-btn");
    const pick = (key, name) => {
      const field = document.createElement("label");
      field.className = "finance-field";
      field.textContent = name;
      const select = document.createElement("select");
      select.className = "review-input"; select.dataset.billMap = key;
      select.add(new Option(`请选择${name}`, ""));
      field.append(select); grid.append(field); return select;
    };
    const book = pick("book", "归集账套"), fields = {};
    const pair = yundaAmounts(columns);
    for (const [key, labels] of Object.entries(mappings)) {
      const select = pick(key, labels[0]);
      const matches = columns.filter(col => labels.includes(col.title));
      const split = key === "amount" && pair;
      if (split) select.add(new Option("收入 − 支出", splitAmount));
      for (const col of columns) {
        if (split && pair.includes(col.field)) continue;
        const duplicate = columns.some(other => other !== col && other.title === col.title);
        select.add(new Option(duplicate ? `${col.title}（${col.field}）` : col.title, col.field));
      }
      if (split && !matches.length) select.value = splitAmount;
      if (!split && matches.length === 1) select.value = matches[0].field;
      fields[key] = select;
    }
    let pending = false, ready = false, finished = false, uuid;
    const review = () => {
      if (!ready || pending || finished) return;
      save.disabled = true;
      try {
        if (result !== snapshot || busy || accountId !== account() || start !== els.start.value || end !== els.end.value)
          throw new Error("查询已变更，请关闭后重新查询。");
        if (!book.value) throw new Error("请先选择归集账套。");
        if (fromXinxiang && (book.value !== sourceBook || accountId !== params.get("account_id")))
          throw new Error("请使用原新湘结账单的账套和韵达业务账号。");
        const lines = mappedLines(rows, accountId, fields, pair);
        const amount = money(sum(lines.map(item => item.amount)));
        status.textContent = `将归集到「${book.selectedOptions[0].text}」 · ${lines.length} 条，所选流水净额 ${amount} 元。已有相同流水会跳过。`;
        save.disabled = false;
        return lines;
      } catch (error) { status.textContent = error.message; }
    };
    grid.onchange = () => { uuid = null; review(); };
    close.onclick = () => dialog.close();
    dialog.oncancel = event => { if (pending) event.preventDefault(); };
    dialog.onclose = () => { dialog.remove(); persist.focus(); };
    root.append(dialog); dialog.showModal();
    try {
      if (rows.length > 500) throw new Error("一次最多归集 500 条，请缩小查询范围。");
      const response = await fetch("/finance/books", {cache: "no-store", signal: AbortSignal.timeout(20000)});
      const payload = await response.json();
      if (!response.ok || !payload.ok || !Array.isArray(payload.data)) throw new Error(payload.message || "无法读取账套。");
      const available = payload.data.filter(b => !b.archived && (b.role_code === "admin" || (b.role_code === "accountant" && b.can_assign)));
      if (!available.length) throw new Error("没有可归集的账套，请联系管理员开通业务来源分配权限。");
      for (const b of available) book.add(new Option(b.name, b.id));
      if (fromXinxiang) {
        if (!available.some(b => String(b.id) === sourceBook)) throw new Error("没有原新湘结账单所属账套的归集权限。");
        book.value = sourceBook;
      } else if (available.length === 1) book.value = String(available[0].id);
      ready = true;
      review();
    } catch (error) { status.textContent = error.message; }
    save.onclick = async () => {
      const lines = review();
      if (!lines) return;
      const target = book.value;
      pending = save.disabled = close.disabled = grid.inert = true;
      status.textContent = "正在归集，请勿重复提交…";
      try {
        uuid ||= crypto.randomUUID();
        const response = await fetch("/finance/business/charges", {method:"POST", signal: AbortSignal.timeout(90000),
          headers: {"X-Finance-Book":target, "Content-Type":"application/json", "X-Browser-Request-UUID":uuid},
          body:JSON.stringify({request_id:uuid, rows:lines})});
        const payload = await response.json();
        if (!response.ok || !payload.ok) throw new Error(payload.message || "归集未完成，请核对后重试。");
        const data = payload.data;
        if (!Array.isArray(data?.rows) || data.rows.length !== lines.length || !Number.isInteger(data.duplicates)
            || data.duplicates < 0 || data.duplicates > lines.length)
          throw new Error("归集结果条数异常，请先到开单确认核对。");
        finished = true;
        status.textContent = `「${book.selectedOptions[0].text}」已处理 ${data.rows.length} 条，重复 ${data.duplicates} 条。`;
        const link = document.createElement("a");
        link.className = "primary-btn"; link.textContent = "到开单确认核对";
        link.href = "/modules/finance/orders?book_id=" + encodeURIComponent(target);
        if (fromXinxiang) {
          link.textContent = "返回新湘结账单";
          link.href = "/modules/finance?" + new URLSearchParams({book_id:target, xinxiang_id:statement,
            period:params.get("end").slice(0, 7)}) + "#imports";
        }
        save.replaceWith(link); link.focus();
      } catch (error) {
        status.textContent = error.name === "TimeoutError" ? "归集响应超时，请核对开单记录，重试将沿用本次请求编号。" : error.message;
        save.disabled = grid.inert = false;
      } finally { pending = close.disabled = false; }
    };
  });

  function render() {
    hideExtras();
    persist.hidden = platform === "best" || root.dataset.canManage !== "true" || current.action !== "detail" || !result?.rows?.length;
    if (platform === "ronghui" && current.action === "summary") renderRonghuiSummary();
    else if (platform === "ronghui" && current.action === "balance") renderBalance();
    else renderGeneric();
  }

  // -- drill-downs ------------------------------------------------------------------------------------
  function remember(button) {
    const scroller = els.body.querySelector(".pb-table-wrap");
    const triggers = [...els.body.querySelectorAll("[data-bill-drill], tr[data-group] button")];
    trail.push({...current, position: {index: triggers.indexOf(button), top: scroller?.scrollTop,
      left: scroller?.scrollLeft, y: window.scrollY, page: main.scrollTop}});
  }
  function renderTrail() {
    els.trail.replaceChildren();
    els.trail.hidden = !trail.length;
    if (!trail.length) return;
    const back = document.createElement("button");
    back.type = "button";
    back.className = "pb-link";
    back.textContent = "‹ 返回上一级";
    back.addEventListener("click", async () => {
      const previous = trail.pop();
      if (previous.params.start) { els.start.value = previous.params.start; els.end.value = previous.params.end; }
      if (els.dateType && previous.params.date_type) els.dateType.value = previous.params.date_type;
      selectView(previous.action);
      const {position, ...parent} = previous;
      // 平台列表按页续接。返回时重新查询原页面，防止把某一页单独标成完整结果。
      const pageCount = parent.page || 1;
      parent.page = 1;
      await run(parent);
      if (!position || current !== parent || !result) return;
      let expected = parent;
      while (current === expected && result && current.page < pageCount && result.rows.length < result.total) {
        expected = {...current, page: current.page + 1};
        await run(expected, {append:true});
      }
      if (current !== expected || !result) return;
      const scroller = els.body.querySelector(".pb-table-wrap");
      if (scroller) { scroller.scrollTop = position.top; scroller.scrollLeft = position.left; }
      const button = els.body.querySelectorAll("[data-bill-drill], tr[data-group] button")[position.index];
      (button || els.query).focus({preventScroll:true});
      main.scrollTop = position.page;
      window.scrollTo({top:position.y, behavior:"instant"});
    });
    const path = document.createElement("span");
    path.textContent = [...trail, current].map((item) => item.label).join(" › ");
    els.trail.append(back, path);
  }

  function ronghuiDrill(group, target, button) {
    const scope = group.targets.length > 1 ? ` · 中心 ${target.center_code} · 网点 ${target.site_code}` : "";
    const state = { action: "summary_detail", page: 1, label: `${VIEW_TITLES.summary_detail}：${group.type}${scope}`,
      params: { ...current.params, action: "summary_detail", page_size: els.pageSize.value,
        center_code: target.center_code, site_code: target.site_code, balance_type: target.balance_type } };
    remember(button);
    run(state);
  }

  // 平台规则：跳转参数名取列的 skipData，值优先取所点行，其次沿用当前查询条件。
  function yundaDrill(row, drill, value, button) {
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
    remember(button);
    if (start && end) { els.start.value = start; els.end.value = end; }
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
    if (button.dataset.billView === "statement") return;
    if (!dateProblem() || !SHOW_DATES.has(button.dataset.billView)) freshQuery(button.dataset.billView);
  }));
  els.account.addEventListener("change", () => { resetView("选择条件后点“查询”"); if (!dateProblem()) freshQuery(activeView()); });
  function criteriaChanged() {
    syncDates();
    if (!current || !DATED.has(current.action)) return;
    if (current.params.start === els.start.value && current.params.end === els.end.value
        && (!els.dateType || current.params.date_type === els.dateType.value)) return;
    seq += 1; busy = false; result = null; syncDates();
    stateBlock("empty", "查询条件已变更", "请点查询重新读取平台数据。");
  }
  [els.start, els.end, els.dateType].filter(Boolean).forEach(input => {
    input.addEventListener("change", criteriaChanged);
    input.addEventListener("input", criteriaChanged);
  });
  const related = $(".pb-related");
  related.onkeydown = event => {
    if (event.key === "Escape") { related.open = false; related.querySelector("summary").focus(); }
  };
  const tabs = $$("[data-bill-view]");
  tabs.forEach((tab, i) => tab.addEventListener("keydown", event => {
    if (busy) return;
    const move = {Home:0, End:tabs.length-1, ArrowRight:(i+1)%tabs.length, ArrowLeft:(i+tabs.length-1)%tabs.length};
    if (!Object.hasOwn(move, event.key)) return;
    event.preventDefault();
    const next = tabs[move[event.key]];
    next.focus(); next.click();
  }));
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

  if (fromXinxiang) {
    selectView("detail");
    els.start.value = params.get("start");
    els.end.value = params.get("end");
    els.start.dispatchEvent(new Event("boyi:sync"));
    els.account.value = params.get("account_id");
    if (!account()) {
      syncDates();
      stateBlock("error", "原结账单的韵达业务账号不可用", "请核对账号与查询权限。");
      return;
    }
  }
  syncDates();
  freshQuery(activeView());
})();
