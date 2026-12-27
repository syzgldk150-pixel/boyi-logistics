// 财务 · 派件账单（邵阳大祥S站，2026-11-24）。“查询”经 Console → Agent：到货日期或融辉结算日选规则，实时读融辉结算明细。
// The Agent composes every amount (融辉结算金额、派送费、增值费、应付) and keeps the bill as a 30-minute snapshot;
// this page only shows it, lets people pick rows to confirm and manage the 派送费 rule. Since 2026-11-26 增值费
// and 其他收入 come from the 融辉 结算明细 (nothing entered by hand); 自提 rows carry no 派送费.
// Since 2026-12-01 rows can be given to a 司机 and each 司机 gets a 结算单 of their confirmed rows (amounts recorded
// at confirmation, read from the database only); a 司机 may have their own 派送费 rule, otherwise the default applies.
// Amounts are exact decimal strings, never floats.
(() => {
  "use strict";
  const main = document.querySelector(".main-content:not([hidden])") || document;
  const root = main.querySelector("[data-delivery-bills]");
  if (!root || root.dataset.initialized) return;
  root.dataset.initialized = "true";
  const more = root.querySelector(".db-optional");
  more.addEventListener("click", event => { if (event.target.closest("a")) more.open=false; });
  more.addEventListener("keydown", event=>{
    if(event.key==="Escape"){more.open=false;more.querySelector("summary").focus();}
  });
  root.querySelector("[data-db-open-claims]")?.addEventListener("click", () => window.openDriverClaims());
  const fetch = window.ConsoleUI?.pageRequest ? window.ConsoleUI.pageRequest() : window.fetch.bind(window);
  const canManage = root.dataset.canManage === "true";
  const superAdmin = root.dataset.superAdmin === "true";
  const maxSpan = Number(root.dataset.maxSpan || 31);
  const $ = (selector, scope = root) => scope.querySelector(selector);
  const $$ = (selector, scope = root) => [...scope.querySelectorAll(selector)];
  const els = {
    form: $("[data-db-filters]"), start: $("[data-db-start]"), end: $("[data-db-end]"), query: $("[data-db-query]"),
    dateError: $("[data-db-date-error]"), context: $("[data-db-context]"), strip: $("[data-db-strip]"),
    notices: $("[data-db-notices]"), bulk: $("[data-db-bulk]"), picked: $("[data-db-picked]"),
    confirmPicked: $("[data-db-confirm-picked]"), body: $("[data-db-body]"), status: $("[data-db-status]"),
    search: $("[data-db-search]"), exportBtn: $("[data-db-export]"),
    detail: $("[data-db-detail]"), rules: $("[data-db-rules]"), settings: $("[data-db-settings]"),
    list: $("[data-db-list]"), codes: $("[data-db-codes]"), codesChip: $("[data-db-codes-chip]"),
    assignPicked: $("[data-db-assign-picked]"), driverFilter: $("[data-db-driver-filter]"),
    assign: $("[data-db-assign]"), drivers: $("[data-db-drivers]"),
  };
  const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (char) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[char]));
  const dateSource = window.BoyiDeliverySettlementPdf.dateSource;
  const dateNote = (row) => row.date_source === "settlement" ? "按融辉结算日计费" : dateSource(row);
  const pad = (value) => String(value).padStart(2, "0");
  const ymd = (date) => `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
  const say = (message) => { els.status.textContent = message || ""; };
  // 2026-12-02 交互：写操作的结果除了读屏，也在右上角弹提示（之前只有读屏能听到，页面上看不到）。
  const tell = (message, tone = "success") => { say(message); if (message) window.BoyiFeedback?.toast(message, { tone }); };
  // 融辉结算金额列可隐藏（只遮表格里的逐单数值），选择记在本浏览器。
  const HIDE_KEY = "boyi.deliveryBills.hideRonghui";
  let hideRonghui = false;
  try { hideRonghui = localStorage.getItem(HIDE_KEY) === "1"; } catch (_) { /* storage blocked */ }
  const EYE_ON = '<svg viewBox="0 0 24 24" width="14" height="14" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/></svg>';
  const EYE_OFF = '<svg viewBox="0 0 24 24" width="14" height="14" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M10.6 5.1A10.8 10.8 0 0 1 12 5c6.5 0 10 7 10 7a17 17 0 0 1-2.2 3.1M6.6 6.6C3.7 8.4 2 12 2 12s3.5 7 10 7a10 10 0 0 0 5.4-1.6"/><path d="M9.9 9.9a3 3 0 0 0 4.2 4.2"/><path d="M3 3l18 18"/></svg>';

  // -- amounts: server strings (up to 4 decimals) shown with thousands and 2 decimals, half-up ------------
  const NUMERIC = /^-?\d{1,15}(\.\d{1,8})?$/;
  function money(value) {
    const raw = String(value ?? "").trim();
    if (!NUMERIC.test(raw)) return "—";
    const negative = raw.startsWith("-");
    const [whole, frac = ""] = raw.replace("-", "").split(".");
    let units = BigInt(whole || "0") * 100n + BigInt((frac + "00").slice(0, 2));
    if (Number((frac + "000").charAt(2)) >= 5) units += 1n;
    const digits = units.toString().padStart(3, "0");
    const body = `${digits.slice(0, -2).replace(/\B(?=(\d{3})+(?!\d))/g, ",")}.${digits.slice(-2)}`;
    return negative && units > 0n ? `-${body}` : body;
  }
  const amountCell = (value, tone = "") => `<td class="num"${tone ? ` data-tone="${tone}"` : ""}>${value == null ? '<span class="pb-null">—</span>' : esc(money(value))}</td>`;
  const weight = (value) => {
    if (value == null || value === "") return "—";
    const raw = String(value);
    return raw.includes(".") ? raw.replace(/0+$/, "").replace(/\.$/, "") : raw;
  };

  async function request(url, { method = "GET", body = null, write = false } = {}) {
    const headers = { "X-Requested-With": "XMLHttpRequest" };
    let payload = body;
    if (method === "POST") {
      headers["Content-Type"] = "application/json";
      const requestId = crypto.randomUUID();
      headers["X-Browser-Request-UUID"] = requestId;
      payload = JSON.stringify({ ...(body || {}), request_id: requestId });
    }
    const response = await fetch(url, { method, credentials: "same-origin", headers, body: payload }).catch(() => {
      throw new Error(write
        ? "网络中断，提交结果未知，请先在司机结算中核对。"
        : "网络中断，未取得查询结果，请恢复连接后重试。");
    });
    const data = await response.json().catch(() => ({}));
    if (response.status === 403) throw new Error(data.message || "当前账号没有权限进行这个操作。");
    if (!response.ok || !data.ok) throw new Error(data.message || data.error?.message || (write ? "操作未完成，请重新查询核对结果。" : "读取失败，请稍后重试。"));
    return data.data;
  }

  // 金额按万分之一的整数相加，不用浮点。
  function units(value) {
    const raw = String(value ?? "0").trim();
    const negative = raw.startsWith("-");
    const [whole, frac = ""] = raw.replace("-", "").split(".");
    const result = BigInt(whole || "0") * 10000n + BigInt((frac + "0000").slice(0, 4));
    return negative ? -result : result;
  }
  function fromUnits(value) {
    const negative = value < 0n; const abs = negative ? -value : value;
    return `${negative ? "-" : ""}${abs / 10000n}.${String(abs % 10000n).padStart(4, "0")}`;
  }
  function payableSum(rows) {
    if (rows.some(row=> !NUMERIC.test(String(row?.payable_total??"")))) return null;
    return money(fromUnits(rows.reduce((sum,row)=>sum+units(row.payable_total),0n)));
  }

  // -- state ---------------------------------------------------------------------------------------------
  let bill = null;
  let filter = "all";
  let busy = false;
  let savingRows = false;
  let codes = null; // 批量上传的单号（2026-11-29）：有就只查这些单
  const picked = new Set();
  const expand = $("[data-db-expand]");
  expand.onclick=()=>{
    const open=root.classList.toggle("db-expanded");
    expand.setAttribute("aria-expanded",String(open));
    expand.textContent=open ? "收起费用" : "费用构成";
  };
  let drivers = []; // 司机（2026-12-01）：{id, name, status, ...}
  const today = new Date();
  els.start.value = ymd(new Date(today.getFullYear(), today.getMonth(), 1));
  els.end.value = ymd(today);

  function dateProblem() {
    const start = els.start.value; const end = els.end.value;
    if (!start || !end) return "请选择到货表日期范围。";
    const days = Math.round((new Date(`${end}T00:00:00`) - new Date(`${start}T00:00:00`)) / 86400000) + 1;
    if (days < 1) return "结束日期不能早于开始日期。";
    if (days > maxSpan) return `一次最多查询 ${maxSpan} 天到货表，当前选了 ${days} 天，请缩短区间。`;
    return "";
  }
  function syncDates() {
    // 按单号查询时不看日期：日期框和快捷区间变灰，也不校验。
    [els.start, els.end].forEach((item) => { item.disabled = Boolean(codes) || busy; });
    $$("[data-db-open-codes],[data-db-codes-clear]").forEach(item=>{item.disabled=busy;});
    const problem = codes ? "" : dateProblem();
    els.dateError.hidden = !problem;
    els.dateError.textContent = problem;
    window.BoyiFeedback?.buttonBusy(els.query, busy && !savingRows);  // 查询中：按钮转圈并显示“查询中…”
    els.query.disabled = Boolean(problem) || busy;
  }
  function changeDates() {
    syncDates();
    if (!bill || codes || busy) return;
    bill=null;
    picked.clear();
    els.exportBtn.disabled=true;
    els.context.hidden=els.strip.hidden=els.notices.hidden=true;
    updatePicked();
    stateBlock("empty","日期已变化，请重新查询。");
  }
  els.start.addEventListener("change", changeDates);
  els.end.addEventListener("change", changeDates);
  syncDates();

  function stateBlock(kind, title, detail = "", action = "") {
    els.body.innerHTML = `<div class="pb-empty" data-kind="${kind}"><b>${esc(title)}</b>${detail ? `<span>${esc(detail)}</span>` : ""}${action}</div>`;
  }

  function setSavingRows(saving) {
    busy = savingRows = saving;
    els.body.inert = saving;
    syncDates();
    updatePicked();
  }

  function matchesScope(data) {
    if (!data?.snapshot_id || !data.summary || !Array.isArray(data.rows) ||
        !Array.isArray(data.unsettled) || !Array.isArray(data.missing_in_arrival)) return false;
    if (!codes) return data.by_codes === false && data.start === els.start.value && data.end === els.end.value;
    if (data.by_codes !== true || data.codes?.count !== codes.length || !Array.isArray(data.codes.absent)) return false;
    const returned = new Set([...data.rows, ...data.unsettled, ...data.missing_in_arrival, ...data.codes.absent]
      .map(row => row?.tracking_number));
    return returned.size === codes.length && codes.every(code => returned.has(code));
  }

  function acceptUpdatedBill(data) {
    if (bill && data?.snapshot_id === bill.snapshot_id && matchesScope(data)) {
      bill = data;
      return;
    }
    bill = null;
    picked.clear();
    els.exportBtn.disabled = true;
    els.context.hidden = els.strip.hidden = els.notices.hidden = true;
    els.detail?.close();
    els.assign?.close();
    const reason = "返回的账单与提交时不一致，请重新查询并核对已处理的运单。";
    stateBlock("error", "需核对处理结果", reason, '<button type="button" class="ghost-btn" data-db-retry>重新查询</button>');
    throw new Error(reason);
  }

  async function load() {
    if (busy) return;
    const problem = codes ? "" : dateProblem();
    if (problem) { syncDates(); return; }
    busy = true; syncDates(); picked.clear();
    if(els.bulk) els.bulk.hidden=true;
    els.body.inert=true;
    els.exportBtn.disabled = true;
    // 2026-12-02 交互：已有账单时保留旧表变浅、顶部进度条，读完再换；第一次读显示占位行和已等秒数。
    const feedback = window.BoyiFeedback;
    const keep = Boolean(feedback && bill && els.body.querySelector("table"));
    if (keep) {
      [els.body, els.strip, els.notices].forEach((node) => feedback.busy(node, true));
    } else {
      els.context.hidden = true; els.strip.hidden = true; els.notices.hidden = true; if (els.bulk) els.bulk.hidden = true;
      if (feedback) feedback.loading(els.body, { title: "正在读取每日到货表和融辉结算明细…", detail: "融辉结算明细要实时读全，通常需要十几秒。" });
      else stateBlock("loading", "正在读取每日到货表和融辉结算明细…", "融辉结算明细要实时读全，通常需要十几秒。");
    }
    say("正在读取派件账单");
    try {
      if (codes) {
        bill = await request("/finance/delivery-bills/query", { method: "POST", body: { codes } });
      } else {
        const query = new URLSearchParams({ start: els.start.value, end: els.end.value });
        bill = await request(`/finance/delivery-bills?${query}`);
      }
      if (!matchesScope(bill)) throw new Error("返回的账单与查询范围不一致，请重新查询。");
      render();
      say(`已读取：融辉已结算 ${bill.summary.settled_count} 单`);
    } catch (error) {
      bill = null;
      els.context.hidden = true; els.strip.hidden = true; els.notices.hidden = true; if (els.bulk) els.bulk.hidden = true;
      stateBlock("error", "派件账单读取失败", error.message, '<button type="button" class="ghost-btn" data-db-retry>重试</button>');
      say(error.message);
    } finally {
      busy = false; syncDates(); els.body.inert=false; updatePicked();
      [els.body, els.strip, els.notices].forEach((node) => window.BoyiFeedback?.busy(node, false));
    }
  }
  els.form.addEventListener("submit", (event) => { event.preventDefault(); load(); });

  // -- render ------------------------------------------------------------------------------------------
  const STATUS = { pending: "待确认", confirmed: "已确认" };
  function rowProblem(row) { return row.problems.length > 0 || (row.status === "pending" && !row.can_confirm); }
  function visibleRows() {
    if (!bill) return [];
    const term = els.search.value.trim().toUpperCase();
    const driver = els.driverFilter.value;
    return bill.rows.filter((row) => {
      if (term && !row.tracking_number.includes(term)) return false;
      if (driver === "none" && row.driver_id != null) return false;
      if (driver && driver !== "none" && String(row.driver_id) !== driver) return false;
      if (filter === "pending") return row.status === "pending";
      if (filter === "confirmed") return row.status === "confirmed";
      if (filter === "problem") return rowProblem(row);
      return true;
    });
  }

  function render() {
    const summary = bill.summary;
    els.context.hidden = false;
    const arrivalLabel = bill.by_codes ? "计费日期（按单号）" : "到货表日期";
    els.context.innerHTML = `<span><em>网点</em>${esc(bill.station)}</span><span><em>${arrivalLabel}</em>${!bill.start || !bill.end ? "—" : `${esc(bill.start)} 至 ${esc(bill.end)}`}</span>
      <span><em>融辉结算</em>${bill.settlement_read ? "按运单号查询，不限结算日期" : "无到货运单，未查询"}</span>
      <span><em>融辉读取时间</em>${esc(bill.fetched_at || "—")}</span>
      ${bill.codes ? `<span><em>单号</em>只看上传的 ${bill.codes.count} 个</span>` : ""}`;
    els.context.append(expand);
    renderStrip();
    const notices = [];
    const historical = bill.rows.filter((row) => row.date_source === "settlement").length;
    if (historical) notices.push(`<p>${historical} 单按融辉结算日计费，日期取“付派送费”的结算时间。</p>`);
    if (bill.codes?.absent.length) notices.push(`<p data-tone="warn">上传的单号里有 ${bill.codes.absent.length} 个不在这次账单里。<button type="button" class="pb-link" data-db-show="absent">查看</button></p>`);
    if (!bill.by_codes && bill.missing_dates.length) notices.push(`<p data-tone="warn">每日到货表缺这些日期的统计：${esc(bill.missing_dates.join("、"))}，这几天的单不会出现在账单里。</p>`);
    if (summary.unsettled_count) notices.push(`<p>到货表里还有 ${summary.unsettled_count} 单融辉未结算派送费，不进账单。<button type="button" class="pb-link" data-db-show="unsettled">查看</button></p>`);
    if (bill.missing_in_arrival.length) notices.push(`<p data-tone="warn">融辉已结算 ${bill.missing_in_arrival.length} 单派送费，其中以下运单缺少到货记录，计费依据待核对。<button type="button" class="pb-link" data-db-show="missing">查看</button></p>`);
    if (summary.blocked_count) notices.push(`<p data-tone="warn">${summary.blocked_count} 单现在不能确认（看“需处理”）。</p>`);
    els.notices.hidden = !notices.length;
    const flags = [
      historical && `结算日计费 ${historical} 单`,
      bill.codes?.absent.length && `未查到 ${bill.codes.absent.length} 单`,
      !bill.by_codes && bill.missing_dates.length && `缺到货统计 ${bill.missing_dates.length} 天`,
      summary.unsettled_count && `未结算 ${summary.unsettled_count} 单`,
      bill.missing_in_arrival.length && `待核对 ${bill.missing_in_arrival.length} 单`,
      summary.blocked_count && `需处理 ${summary.blocked_count} 单`,
    ].filter(Boolean);
    els.notices.innerHTML = notices.length
      ? `<button type="button" class="db-notice-summary" aria-expanded="false">${esc(flags.join(" · "))} ▾</button>` + notices.join("")
      : "";
    els.notices.classList.remove("is-open");
    renderTable();
  }

  // 汇总条：融辉结算金额、差额（由融辉金额推出）跟表格列共用一个隐藏开关。
  function renderStrip() {
    const summary = bill.summary;
    const masked = (value) => (hideRonghui ? "****" : money(value));
    els.strip.hidden = false;
    els.strip.innerHTML = [
      ["进账单（融辉已结算）", `${summary.settled_count} 单`, `到货表 ${summary.arrival_count} 单`],
      ["融辉结算金额", masked(summary.ronghui_total), "融辉付给网点", true],
      ["派送费", money(summary.delivery_total), "按公斤段：起步价＋超出部分"],
      ["增值费", money(summary.value_added_total), "派送费规则勾选的、算给司机的融辉结算金额"],
      ["其他增值费", money(summary.extra_fee_total ?? 0), "人工录入，算进应付"],
      ["其他收入", money(summary.other_income_total), "代收/到付手续费等，不给司机"],
      ["到付", money(summary.to_pay_total), `${summary.to_pay_count || 0} 单到付 · 融辉“派到付款”`],
      ["应付合计", money(summary.payable_total), `已确认 ${summary.confirmed_count} · 待确认 ${summary.pending_count}`],
      ["差额", masked(summary.difference_total), "融辉 − 应付", true],
    ].map(([label, value, note, toggle]) => `<div class="pb-strip__cell"><span${toggle ? ' class="db-th-toggle"' : ""}>${esc(label)}${toggle ? eyeButton() : ""}</span><b${toggle && hideRonghui ? ' class="db-masked"' : ""}>${esc(value)}</b><small>${esc(note)}</small></div>`).join("");
  }

  function eyeButton() {
    const label = hideRonghui ? "显示融辉结算金额" : "隐藏融辉结算金额";
    return `<button type="button" class="db-eye" data-db-hide-ronghui aria-pressed="${hideRonghui}" title="${label}" aria-label="${label}">${hideRonghui ? EYE_OFF : EYE_ON}</button>`;
  }

  function toggleRonghui(fromStrip) {
    hideRonghui = !hideRonghui;
    try { localStorage.setItem(HIDE_KEY, hideRonghui ? "1" : "0"); } catch (_) { /* storage blocked */ }
    const scroll = els.body.querySelector(".db-table-wrap")?.scrollTop || 0;
    renderStrip();
    renderTable();
    const wrap = els.body.querySelector(".db-table-wrap");
    if (wrap) wrap.scrollTop = scroll;
    (fromStrip ? els.strip : els.body).querySelector("[data-db-hide-ronghui]")?.focus();
  }

  function renderTable() {
    const rows = visibleRows();
    els.exportBtn.disabled = !rows.length;
    const allowed = new Set(rows.filter(canPick).map(row => row.tracking_number));
    for (const code of [...picked]) if (!allowed.has(code)) picked.delete(code);
    if (!bill.rows.length) {
      stateBlock("empty", bill.codes ? "上传的单号里没有融辉已结算的派件单" : "这段日期没有融辉已结算的派件单",
        "融辉结算后可重新查询，结算日期不限。");
      updatePicked();
      return;
    }
    if (!rows.length) { stateBlock("empty", "没有符合条件的单"); updatePicked(); return; }
    const pickable = rows.filter(canPick);
    const allPicked = pickable.length > 0 && pickable.every((row) => picked.has(row.tracking_number));
    const head = `<tr>${canManage ? `<th scope="col" class="db-pick"><input type="checkbox" aria-label="全选（不含已结算的单）" data-db-pick-all ${allPicked ? "checked" : ""} ${pickable.length ? "" : "disabled"}></th>` : ""}
      <th scope="col">单号 / 计费日期</th><th scope="col">货物 / 配送方式</th><th scope="col">件数 / 结算重量</th>
      <th scope="col"><span class="db-th-toggle">融辉结算金额${eyeButton()}</span></th><th scope="col">派送费</th><th scope="col">增值费</th><th scope="col">其他增值费</th><th scope="col">其他收入</th><th scope="col">到付</th><th scope="col">应付合计</th><th scope="col">司机</th><th scope="col">状态</th></tr>`;
    const body = rows.map((row) => {
      const tip = row.ronghui_types.map((item) => `${item.type} ${money(item.amount)}${item.counted ? "" : "（不计入）"}`).join("\n");
      const status = row.status === "confirmed" ? '<span class="db-badge" data-tone="ok">已确认</span>'
        : row.can_confirm ? '<span class="db-badge">待确认</span>' : '<span class="db-badge" data-tone="warn">需处理</span>';
      const partNames = (part) => row.ronghui_types.filter((item) => item.part === part && Number(item.amount) !== 0).map((item) => item.type);
      const valueNames = partNames("value_added");
      const otherNames = partNames("other");
      const otherTip = row.ronghui_types.filter((item) => item.part === "other").map((item) => `${item.type} ${money(item.amount)}`).join("\n");
      const fees = row.entry_source === "manual" ? '<small>人工填费</small>' : valueNames.length ? `<small>${esc(valueNames.join("、"))}</small>` : "";
      const deliveryCell = row.no_delivery_fee && row.delivery_fee == null
        ? `<td class="pb-cell--pair num db-c-deliv" data-label="派送费"><span class="pb-null">—</span><small>${esc(row.delivery_method)}不算</small></td>`
        : row.delivery_fee == null ? `<td class="pb-cell--pair num db-c-deliv" data-label="派送费"><span>${row.entry_source === "manual" ? "待填" : "待计算"}</span>${!hideRonghui && row.ronghui_delivery_fee != null ? `<small>网点派费 ${esc(money(row.ronghui_delivery_fee))}</small>` : ""}</td>`
        : amountCell(row.delivery_fee).replace("<td ", '<td data-label="派送费" ').replace('class="num"', 'class="num db-c-deliv"');
      return `<tr class="pb-row--link" data-db-row="${esc(row.tracking_number)}">
        ${canManage ? `<td class="db-pick db-c-pick"><input type="checkbox" aria-label="选择 ${esc(row.tracking_number)}" data-db-pick="${esc(row.tracking_number)}" ${picked.has(row.tracking_number) ? "checked" : ""} ${canPick(row) ? "" : "disabled"}></td>` : ""}
        <td class="pb-cell--pair db-c-code"><button type="button" class="pb-link db-code">${esc(row.tracking_number)}</button><small>${esc(row.arrival_date)}</small>${row.date_source !== "arrival" ? `<small>${esc(dateNote(row))}</small>` : ""}</td>
        <td class="pb-cell--pair db-c-goods"><span>${esc(row.goods_name || "—")}</span><small>${esc(row.delivery_method || "—")}</small></td>
        <td class="pb-cell--pair num db-c-weight"><span>${esc(row.pieces ?? "—")} 件</span><small>${esc(weight(row.settlement_weight))} kg</small></td>
        ${hideRonghui ? '<td class="num db-masked db-c-ronghui" data-label="融辉结算">****</td>' : `<td class="num db-c-ronghui" data-label="融辉结算" title="${esc(tip)}">${esc(money(row.ronghui_amount))}</td>`}
        ${deliveryCell}
        <td class="pb-cell--pair num db-c-va" data-label="增值费"><span>${row.entry_source === "manual" && row.value_added_total == null ? "待填" : esc(money(row.value_added_total))}</span>${fees}</td>
        <td class="pb-cell--pair num db-c-extra" data-label="其他增值费"><span>${esc(money(row.extra_fee ?? 0))}</span>${row.extra_fee_reason ? `<small>${esc(row.extra_fee_reason)}</small>` : ""}</td>
        <td class="pb-cell--pair num db-c-other" data-label="其他收入" title="${esc(otherTip)}"><span>${esc(money(row.other_income))}</span>${otherNames.length ? `<small>${esc(otherNames.join("、"))}</small>` : ""}</td>
        ${row.to_pay_amount == null ? '<td class="num db-c-topay db-c-topay--none"><span class="pb-null">—</span></td>'
          : `<td class="num db-c-topay" data-label="到付" title="融辉结算明细“派到付款”">${esc(money(row.to_pay_amount))}</td>`}
        ${amountCell(row.payable_total).replace("<td ", '<td data-label="应付合计" ').replace('class="num"', 'class="num db-c-pay"')}
        <td class="pb-cell--pair db-c-driver" data-label="司机">${row.driver_name ? `<span>${esc(row.driver_name)}</span>` : row.suggested_driver ? `<span class="pb-null">未分配</span><small>派送记录 · ${esc(row.suggested_driver.name)}</small>` : '<span class="pb-null">未分配</span>'}${row.settlement_id != null ? `<small>结算单 #${esc(row.settlement_id)}</small>` : ""}</td>
        <td class="db-c-status">${status}${row.problems.length ? `<small class="db-problem">${esc(row.problems[0])}</small>` : ""}</td></tr>`;
    }).join("");
    els.body.innerHTML = `<div class="pb-table-wrap db-table-wrap"><table class="pb-table db-table"><thead>${head}</thead><tbody>${body}</tbody></table></div>`;
    updatePicked();
  }

  // 能勾选：没进司机结算单的单（分给司机用）；“确认所选”只确认其中能确认的。
  function canPick(row) { return row.settlement_id == null; }
  function pickedConfirmable() { return [...picked].filter((code) => findRow(code)?.can_confirm); }
  function updatePicked() {
    if (!els.bulk) return;
    els.bulk.hidden = !bill || !picked.size;
    const summary=$("[data-db-picked-total]");
    const total=bill && picked.size ? payableSum([...picked].map(findRow)) : null;
    summary.textContent=total==null ? "应付待核对" : `应付 ${total} 元`;
    const pickAll=$("[data-db-pick-all]");
    if(pickAll) {
      const available=visibleRows().filter(canPick).length;
      pickAll.indeterminate=picked.size>0 && picked.size<available;
      pickAll.checked=available>0 && picked.size===available;
    }
    const confirmable = pickedConfirmable().length;
    els.picked.textContent = `已选 ${picked.size} 单${picked.size && confirmable !== picked.size ? `（其中 ${confirmable} 单可确认）` : ""}`;
    els.confirmPicked.disabled = !confirmable || busy;
    els.assignPicked.disabled = !picked.size || busy;
  }

  $("[data-db-unpick]")?.addEventListener("click",()=>{picked.clear();if(bill)renderTable();});
  const statusTabs=$$("[data-db-filter]");
  statusTabs.forEach((tab,index)=>tab.addEventListener("keydown",event=>{
    const step={ArrowLeft:-1,ArrowRight:1}[event.key];
    if(!step)return;
    event.preventDefault();
    const next=statusTabs[(index+statusTabs.length+step)%statusTabs.length];
    next.focus();next.click();
  }));
  $$("[data-db-filter]").forEach((tab) => tab.addEventListener("click", () => {
    filter = tab.dataset.dbFilter;
    $$("[data-db-filter]").forEach((item) => { const on = item === tab; item.setAttribute("aria-selected", String(on)); item.tabIndex = on ? 0 : -1; });
    if (bill) renderTable();
  }));
  els.search.addEventListener("input", () => { if (bill) renderTable(); });
  els.driverFilter.addEventListener("change", () => { if (bill) renderTable(); });

  els.body.addEventListener("change", (event) => {
    const box = event.target.closest("[data-db-pick], [data-db-pick-all]");
    if (!box) return;
    if (box.dataset.dbPickAll !== undefined) {
      visibleRows().filter(canPick).forEach((row) => (box.checked ? picked.add(row.tracking_number) : picked.delete(row.tracking_number)));
      renderTable();
    } else {
      box.checked ? picked.add(box.dataset.dbPick) : picked.delete(box.dataset.dbPick);
      updatePicked();
    }
  });
  els.body.addEventListener("click", (event) => {
    if (event.target.closest("[data-db-retry]")) { load(); return; }
    if (event.target.closest("[data-db-hide-ronghui]")) { toggleRonghui(false); return; }
    if (event.target.closest("input, button, a") && !event.target.closest(".db-code")) return;
    const row = event.target.closest("[data-db-row]");
    if (row) openDetail(row.dataset.dbRow);
  });
  els.strip.addEventListener("click", (event) => {
    if (event.target.closest("[data-db-hide-ronghui]")) toggleRonghui(true);
  });
  els.notices.addEventListener("click", (event) => {
    const summary=event.target.closest(".db-notice-summary");
    if (summary) {
      const expanded=els.notices.classList.toggle("is-open");
      summary.setAttribute("aria-expanded", String(expanded));
      return;
    }
    const button = event.target.closest("[data-db-show]");
    if (button) showList(button.dataset.dbShow);
  });

  // -- confirm -----------------------------------------------------------------------------------------
  async function confirmRows(codes) {
    const items = codes.map((code) => bill.rows.find((row) => row.tracking_number === code)).filter(Boolean)
      .map((row) => ({ tracking_number: row.tracking_number, fingerprint: row.fingerprint }));
    if (!items.length) return;
    for (let index = 0; index < items.length; index += 200) {
      const result = await request("/finance/delivery-bills/confirm", { method: "POST", write: true,
        body: { snapshot_id: bill.snapshot_id, items: items.slice(index, index + 200) } });
      acceptUpdatedBill(result.bill);
      const failed = result.results.filter((item) => !item.ok);
      tell(`已确认 ${result.succeeded} 单${failed.length ? `，${failed.length} 单未确认` : ""}`);
      if (failed.length) boyiNotify(`${failed.length} 单未确认：\n${failed.slice(0, 10).map((item) => `${item.tracking_number}：${item.message}`).join("\n")}`);
    }
    for (const code of codes) picked.delete(code);
    render();
  }
  els.confirmPicked?.addEventListener("click", async () => {
    const codes = pickedConfirmable();
    if (!codes.length || !bill) return;
    const total=payableSum(codes.map(findRow));
    if(total==null){boyiNotify("选中单据的应付金额不完整，请先核对。");return;}
    const excluded=picked.size-codes.length;
    if (!await boyiAsk(`确认 ${codes.length} 单，应付合计 ${total} 元？${excluded ? "另有 "+excluded+" 单无法确认，已排除。" : ""}确认后应付金额固定，要改需先撤销确认。`)) return;
    setSavingRows(true);
    try { await confirmRows(codes); } catch (error) { boyiNotify(error.message); } finally { setSavingRows(false); }
  });

  // -- detail ------------------------------------------------------------------------------------------
  const findRow = (code) => bill?.rows.find((row) => row.tracking_number === code);
  function closeOn(dialog) { $$("[data-db-close]", dialog).forEach((button) => button.addEventListener("click", () => dialog.close())); }
  [els.detail, els.rules, els.settings, els.list, els.codes, els.assign, els.drivers].filter(Boolean).forEach(closeOn);
  const PART = { delivery: "派送费（融辉）", value_added: "增值费（给司机）", other: "其他收入" };

  // 其他增值费（2026-12-03 用户定）：人工录入金额与原因，默认 0，算进应付；只能在确认前改。
  function extraFeeBlock(row) {
    const reason = row.extra_fee_reason ? `<p class="db-hint">原因：${esc(row.extra_fee_reason)}</p>` : "";
    if (!canManage) return reason;
    if (row.settlement_id != null) return `${reason}<p class="db-hint">已进司机结算单，不能改。</p>`;
    if (row.entry_source === "manual") return `${reason}<p class="db-hint">手工单请在司机结算中核对和修改费用。</p>`;
    if (row.status === "confirmed") return `${reason}<p class="db-hint">已确认，要改请先撤销确认。</p>`;
    return `<form class="db-extra-form" data-db-extra-form novalidate>
      <label class="pb-field">金额（元） <input name="amount" inputmode="decimal" autocomplete="off" value="${esc(Number(row.extra_fee || 0) ? money(row.extra_fee).replace(/,/g, "") : "0")}"></label>
      <label class="pb-field db-extra-reason">原因 <input name="reason" maxlength="200" autocomplete="off" value="${esc(row.extra_fee_reason || "")}" placeholder="金额大于 0 时必填"></label>
      <button type="submit" class="ghost-btn">保存其他增值费</button></form>`;
  }

  async function saveExtraFee(row, amount, reason) {
    const text = String(amount ?? "").trim() || "0";
    if (!/^\d{1,7}(\.\d{1,4})?$/.test(text)) throw new Error("其他增值费请填 0 或正数，最多 4 位小数。");
    if (Number(text) > 0 && !String(reason || "").trim()) throw new Error("填了其他增值费，请写明原因。");
    const result = await request("/finance/delivery-bills/extra-fee", { method: "POST", write: true,
      body: { snapshot_id: bill.snapshot_id, tracking_number: row.tracking_number, fingerprint: row.fingerprint,
        amount: text, reason: String(reason || "").trim() } });
    acceptUpdatedBill(result.bill);
    render();
    BoyiFeedback.toast(`${row.tracking_number} 其他增值费已保存`, { tone: "success" });
  }

  function openDetail(code) {
    const row = findRow(code);
    if (!row) return;
    $("[data-db-detail-title]", els.detail).textContent = `${row.tracking_number} · ${STATUS[row.status]}`;
    // 2026-12-06：结算类型下面写融辉备注（如“付其他费用”里的“拆托费”），看得出这笔钱是什么。
    const remarks = row.ronghui_remarks || {};
    const types = row.ronghui_types.map((item) => `<tr><td>${esc(item.type)}${(remarks[item.type] || []).length
      ? `<small class="db-sub">融辉备注：${esc(remarks[item.type].join("；"))}</small>` : ""}</td><td class="num">${hideRonghui ? "****" : esc(money(item.amount))}</td><td>${item.count}</td><td>${esc(item.date || "—")}</td><td>${item.counted ? esc(PART[item.part] || "计入") : "不计入"}</td></tr>`).join("");
    $("[data-db-detail-body]", els.detail).innerHTML = `
      ${row.problems.map((item) => `<p class="db-alert">${esc(item)}</p>`).join("")}
      <dl class="db-facts"><div><dt>计费日期</dt><dd>${esc(row.arrival_date)} · ${esc(dateNote(row))}</dd></div><div><dt>货物</dt><dd>${esc(row.goods_name || "—")}</dd></div>
        <div><dt>配送方式</dt><dd>${esc(row.delivery_method || "—")}</dd></div><div><dt>件数 / 结算重量</dt><dd>${esc(row.pieces ?? "—")} 件 / ${esc(weight(row.settlement_weight))} kg</dd></div>
        <div><dt>司机</dt><dd>${esc(row.driver_name || "未分配")}${row.settlement_id != null ? ` · 已在结算单 #${esc(row.settlement_id)}` : ""}</dd></div>
        ${row.confirmed_by ? `<div><dt>确认</dt><dd>${esc(row.confirmed_by)} · ${esc(row.confirmed_at || "")}</dd></div>` : ""}</dl>
      <h3>融辉结算（合计 ${hideRonghui ? "****" : esc(money(row.ronghui_amount))}）</h3>
      <table class="pb-table db-mini"><thead><tr><th>结算类型</th><th>金额</th><th>笔数</th><th>结算日期</th><th>口径</th></tr></thead><tbody>${types}</tbody></table>
      <h3>派送费 ${row.delivery_fee == null ? (row.no_delivery_fee ? "自提不算" : "待计算") : esc(money(row.delivery_fee))}</h3>
      ${row.delivery_steps.length ? `<ol class="db-steps">${row.delivery_steps.map((step) => `<li>${esc(step)}</li>`).join("")}</ol>` : '<p class="db-hint">没有算出派送费。</p>'}
      <h3>增值费 ${esc(money(row.value_added_total))}<small class="db-sub">${row.status === "confirmed" ? "确认时记下的融辉结算金额" : "融辉结算明细里增值费结算类型的合计"}</small></h3>
      ${row.status !== "confirmed" && row.value_added_basis ? `<p class="db-hint">${esc(row.value_added_basis)}</p>` : ""}
      <h3>其他增值费 ${esc(money(row.extra_fee ?? 0))}<small class="db-sub">人工录入，算进应付</small></h3>
      ${extraFeeBlock(row)}
      <h3>其他收入 ${esc(money(row.other_income))}<small class="db-sub">不给司机</small></h3>
      <h3>应付合计 ${row.payable_total == null ? "—" : esc(money(row.payable_total))}</h3>`;
    const extraForm = $("[data-db-extra-form]", els.detail);
    if (extraForm) extraForm.onsubmit = async (event) => {
      event.preventDefault();
      if (busy) return;
      const button = extraForm.querySelector("button[type=submit]");
      button.disabled = true;
      setSavingRows(true);
      try {
        await saveExtraFee(row, extraForm.elements.amount.value, extraForm.elements.reason.value);
        if (els.detail.open) openDetail(row.tracking_number);
      } catch (error) { boyiNotify(error.message); button.disabled = false; }
      finally { setSavingRows(false); }
    };
    const foot = $("[data-db-detail-foot]", els.detail);
    foot.innerHTML = !canManage ? "" : row.status === "confirmed"
      ? (row.settlement_id != null ? '<span class="db-hint">已进司机结算单，要撤销确认请先作废那张结算单。</span>'
        : '<button type="button" class="ghost-btn" data-db-revoke>撤销确认</button>')
      : `<button type="button" class="primary-btn" data-db-confirm-one ${row.can_confirm ? "" : "disabled"}>确认这单</button>`;
    foot.onclick = async (event) => {
      const button = event.target.closest("button");
      if (!button || busy) return;
      button.disabled = true;
      setSavingRows(true);
      try {
        if (button.matches("[data-db-confirm-one]")) {
          await confirmRows([row.tracking_number]);
          if (els.detail.open) openDetail(row.tracking_number);
        } else if (button.matches("[data-db-revoke]")) {
          if (!await boyiAsk("撤销确认后这单按融辉最新结算重新计算，需要再次确认。继续？")) { button.disabled = false; return; }
          const result = await request("/finance/delivery-bills/revoke", { method: "POST", write: true,
            body: { snapshot_id: bill.snapshot_id, tracking_number: row.tracking_number, expected_revision: row.item_revision } });
          acceptUpdatedBill(result.bill); render(); if (els.detail.open) openDetail(row.tracking_number);
        }
      } catch (error) { boyiNotify(error.message); button.disabled = false; }
      finally { setSavingRows(false); }
    };
    if (!els.detail.open) els.detail.showModal();
  }

  // -- lists: 未结算 / 到货表缺单 ------------------------------------------------------------------------
  function showList(kind) {
    const title = $("[data-db-list-title]", els.list);
    const body = $("[data-db-list-body]", els.list);
    if (kind === "absent") {
      title.textContent = `上传了但不在账单里的单号（${bill.codes.absent.length} 个）`;
      body.innerHTML = `<p class="db-hint">按单号查询优先按首次到货日计费，无到货记录时按融辉“付派送费”的结算日计费。融辉明细不限结算日期。</p>
        <table class="pb-table db-mini"><thead><tr><th>单号</th><th>原因</th></tr></thead><tbody>
        ${bill.codes.absent.map((row) => `<tr><td>${esc(row.tracking_number)}</td><td>${esc(row.reason)}</td></tr>`).join("")}</tbody></table>`;
    } else if (kind === "unsettled") {
      title.textContent = `融辉未结算派送费（${bill.unsettled.length} 单，不进账单）`;
      body.innerHTML = `<table class="pb-table db-mini"><thead><tr><th>单号</th><th>到货表日期</th><th>货物</th><th>配送方式</th><th>融辉已有的结算</th></tr></thead><tbody>
        ${bill.unsettled.map((row) => `<tr><td>${esc(row.tracking_number)}</td><td>${esc(row.arrival_date)}</td><td>${esc(row.goods_name || "—")}</td><td>${esc(row.delivery_method || "—")}</td>
          <td>${row.types.length ? row.types.map((item) => `${esc(item.type)} ${esc(money(item.amount))}`).join("；") : "—"}</td></tr>`).join("")}</tbody></table>`;
    } else {
      title.textContent = `融辉已结算但每日到货表没有（${bill.missing_in_arrival.length} 单）`;
      body.innerHTML = `<p class="db-hint">以下运单缺少到货记录，暂时无法按融辉结算日计费。请核对原因后重试。</p>
        <table class="pb-table db-mini"><thead><tr><th>单号</th><th>派送费结算日期</th><th>融辉结算金额</th><th>原因</th></tr></thead><tbody>
        ${bill.missing_in_arrival.map((row) => `<tr><td>${esc(row.tracking_number)}</td><td>${esc(row.settled_on || "待核对")}</td><td class="num">${hideRonghui ? "****" : esc(money(row.ronghui_amount))}</td><td>${esc(row.reason || "缺少到货记录")}</td></tr>`).join("")}</tbody></table>`;
    }
    els.list.showModal();
  }

  // -- 派送费规则 ----------------------------------------------------------------------------------------
  // 2026-11-26：每段只填“到多少公斤”，起点自动接上一段（第 1 段从 0 起，最后一段“以上”），不会漏重量或重叠。
  // 每段“算出来”的钱由 Agent 用同一计费引擎算（rules/trial 不带重量），页面不算钱。
  const ruleForm = $("[data-db-rule-form]");
  const segmentBody = $("[data-db-segments]");
  const segCheck = $("[data-db-seg-check]");
  const kg = (value) => `${weight(value)} kg`;
  const startText = (value) => (value ? weight(value) : "?");
  let roundingLabels = {};
  try { roundingLabels = JSON.parse(els.rules.dataset.roundings || "{}"); } catch (_error) { roundingLabels = {}; }
  let rulesLoaded = [];
  let editorTouched = false;
  let exampleSeq = 0;
  let exampleTimer = 0;
  let fillEditor = () => {};  // set below when the edit form exists

  function todayText() { return ymd(new Date()); }
  // 现在执行的一版：执行日期不晚于今天的最新在用版本（列表已按执行日期倒序）。
  function currentRule(rules) {
    const active = rules.filter((rule) => rule.status === "active");
    return active.find((rule) => rule.effective_from <= todayText()) || active[active.length - 1] || null;
  }
  function exampleText(points) {
    if (!Array.isArray(points) || !points.length) return "—";
    if (points.length === 1) return `${kg(points[0].weight)} ${money(points[0].amount)} 元起`;
    return points.map((point) => `${kg(point.weight)} ${money(point.amount)}`).join(" → ");
  }
  function rangeText(segments, index) {
    const low = weight(segments[index].from);
    return index + 1 < segments.length ? `${low}–${weight(segments[index + 1].from)} kg` : `${low} kg 以上`;
  }
  function ruleTable(rule) {
    const segments = rule.segments || [];
    const examples = rule.examples || [];
    return `<table class="pb-table db-mini db-rule-table"><thead><tr><th>重量范围</th><th>起步价</th><th>起步价含</th><th>超出单价</th><th>算出来</th></tr></thead><tbody>
      ${segments.map((segment, index) => `<tr><td>${esc(rangeText(segments, index))}</td><td class="num">${esc(money(segment.first_price))} 元</td>
        <td class="num">${esc(kg(segment.first_weight))}</td><td class="num">${esc(weight(segment.extra_price))} 元/kg</td>
        <td class="db-seg-example">${esc(exampleText(examples[index]))}</td></tr>`).join("")}</tbody></table>`;
  }
  function ruleCard(rule, current) {
    const future = rule.status === "active" && rule.effective_from > todayText();
    const badge = rule.status !== "active" ? '<span class="db-badge">已作废</span>'
      : rule === current ? '<span class="db-badge" data-tone="ok">现在用的</span>'
        : future ? '<span class="db-badge" data-tone="warn">还没到执行日期</span>' : '<span class="db-badge">较早的一版</span>';
    const rounding = roundingLabels[rule.rounding] || "";
    const retire = superAdmin && rule.status === "active" && !rule.confirmed_count
      ? `<button type="button" class="pb-link" data-db-retire="${rule.id}" data-revision="${rule.revision}">作废</button>` : "";
    return `<article class="db-rule-card" data-db-rule-card>
      <header><b>${esc(rule.effective_from)} 起执行</b>${badge}${superAdmin && rule.status === "active"
        ? `<button type="button" class="pb-link" data-db-date-open>修改执行日期</button>` : ""}${retire}</header>
      ${superAdmin && rule.status === "active" ? `<div class="db-date-edit" data-db-date-edit hidden>
        <label class="pb-field">新执行日期<input type="date" value="${esc(rule.effective_from)}" required></label>
        <button type="button" class="primary-btn" data-db-date-save="${rule.id}" data-revision="${rule.revision}">查看影响并保存</button>
        <button type="button" class="ghost-btn" data-db-date-cancel>取消</button>
        <span class="db-error" role="alert" hidden></span></div>` : ""}
      ${ruleTable(rule)}
      <p class="db-va-summary">${vaSummary(rule)}${superAdmin && rule.status === "active"
        ? ` <button type="button" class="pb-link" data-db-va-open="${rule.id}">修改</button>` : ""}</p>
      ${superAdmin && rule.status === "active" ? `<div class="db-va-edit" data-db-va-edit="${rule.id}" hidden>
        <div data-db-va-box></div>
        <p class="db-hint">改了只影响还没确认的单；已确认的单金额照旧，要按新的算请在“司机结算”里刷新金额。</p>
        <div class="db-va-actions"><button type="button" class="primary-btn" data-db-va-save="${rule.id}" data-revision="${rule.revision}">保存增值费</button>
          <button type="button" class="ghost-btn" data-db-va-cancel>取消</button></div></div>` : ""}
      <p class="db-sub">超出部分的零头：${esc(rounding)} · 已确认 ${esc(rule.confirmed_count)} 单 · ${esc(rule.created_by)} ${esc(rule.created_at || "")}${rule.note ? ` · ${esc(rule.note)}` : ""}</p>
    </article>`;
  }
  // 适用范围（2026-12-01）：空＝默认规则；司机编号＝这位司机单独的规则（没设就用默认）。
  const ruleScope = $("[data-db-rule-scope]");
  const ruleScopeHint = $("[data-db-rule-scope-hint]");
  let allRules = [];
  const scopeRules = (scope) => allRules.filter((rule) => String(rule.driver_id ?? "") === scope);

  // 算给司机的增值费（2026-12-04 用户定）：每版规则从业务手册“计算规则”勾选费用，每项对应一个融辉结算类型，
  // 金额仍取融辉结算明细；对应类型按名字自动对上（类型名里含费用名），可以改。规则为 null 时沿用设置。
  let vaInfo = { fees: [], types: [], settingsTypes: [], error: "" };
  function matchType(name) {
    const hits = vaInfo.types.filter((type) => name && type.includes(name));
    return hits.sort((a, b) => a.length - b.length)[0] || "";
  }
  function vaChosen(rule) {
    // 规则没勾过（沿用设置）时，按设置里的类型预先勾上对得上的费用。
    if (Array.isArray(rule?.value_added)) return rule.value_added;
    return vaInfo.fees.map((fee) => ({ ...fee, ronghui_type: matchType(fee.fee_name) }))
      .filter((fee) => fee.ronghui_type && vaInfo.settingsTypes.includes(fee.ronghui_type));
  }
  function vaSummary(rule) {
    if (!Array.isArray(rule.value_added)) {
      const types = vaInfo.settingsTypes;
      return `算给司机的增值费：沿用设置里的增值费结算类型（${types.length ? types.map(esc).join("、") : "没有"}）`;
    }
    if (!rule.value_added.length) return "算给司机的增值费：不算";
    // 对同一个结算类型的几项费用合在一起写，钱只算一次（2026-12-06）。
    const groups = new Map();
    rule.value_added.forEach((item) => groups.set(item.ronghui_type, [...(groups.get(item.ronghui_type) || []), item.fee_name]));
    return `算给司机的增值费：${[...groups].map(([type, names]) => `${names.map(esc).join("/")}（${esc(type)}）`).join("、")}`;
  }
  function drawVa(box, chosen, prefix) {
    const picked = new Map((chosen || []).map((item) => [item.fee_kind, item]));
    const fees = [...vaInfo.fees];
    (chosen || []).forEach((item) => { if (!fees.some((fee) => fee.fee_kind === item.fee_kind)) fees.push(item); });
    if (!fees.length) {
      box.innerHTML = `<p class="db-hint">${esc(vaInfo.error || "业务手册“计算规则”里还没有已生效的费用，先到业务手册里建好再来勾选。")}</p>`;
      return;
    }
    box.innerHTML = `<p class="db-hint">勾上的费用算给司机，金额取融辉结算明细里对应类型的金额；没勾的算“其他收入”。对应的融辉结算类型已按名字自动填上，不对可以改；几项费用可以对同一个类型，钱只算一次。</p>
      ${vaInfo.error ? `<p class="db-hint" data-tone="warn">${esc(vaInfo.error)}</p>` : ""}
      <ul class="db-va-list">${fees.map((fee, index) => {
        const item = picked.get(fee.fee_kind);
        const id = `${prefix}-${index}`;
        return `<li class="db-va-row" data-va-row data-fee-kind="${esc(fee.fee_kind)}" data-fee-name="${esc(fee.fee_name)}">
          <label><input type="checkbox" id="${id}" data-va-check${item ? " checked" : ""}>${esc(fee.fee_name)}</label>
          <input data-va-type list="db-va-types" maxlength="60" value="${esc(item ? item.ronghui_type : matchType(fee.fee_name))}"
            placeholder="对应的融辉结算类型" aria-label="${esc(fee.fee_name)}对应的融辉结算类型"${item ? "" : " disabled"}></li>`;
      }).join("")}</ul>`;
  }
  function readVa(box) {
    return [...box.querySelectorAll("[data-va-row]")].filter((row) => row.querySelector("[data-va-check]").checked).map((row) => ({
      fee_kind: row.dataset.feeKind, fee_name: row.dataset.feeName,
      ronghui_type: row.querySelector("[data-va-type]").value.trim(),
    }));
  }
  function vaCheckMissing(list) {
    const missing = list.find((item) => !item.ronghui_type);
    return missing ? `“${missing.fee_name}”还没填对应的融辉结算类型。` : "";
  }
  els.rules.addEventListener("change", (event) => {
    const check = event.target.closest("[data-va-check]");
    if (!check) return;
    const input = check.closest("[data-va-row]").querySelector("[data-va-type]");
    input.disabled = !check.checked;
    if (check.checked && !input.value.trim()) input.focus();
  });
  function fillScopes(list) {
    const keep = ruleScope.value;
    ruleScope.innerHTML = '<option value="">默认规则（所有司机）</option>' + list
      .filter((driver) => driver.status === "active" || String(driver.id) === keep)
      .map((driver) => `<option value="${driver.id}">司机：${esc(driver.name)}</option>`).join("");
    ruleScope.value = [...ruleScope.options].some((option) => option.value === keep) ? keep : "";
  }
  async function loadRules() {
    const box = $("[data-db-rules-list]");
    box.innerHTML = '<p class="db-hint">正在读取…</p>';
    try {
      const data = await request("/finance/delivery-bills/rules");
      allRules = data.rules || [];
      vaInfo = { fees: data.handbook_fees || [], types: data.ronghui_types || [],
        settingsTypes: data.settings_value_added_types || [], error: data.handbook_fees_error || "" };
      // 原站的完整列表另外读（loadTypeOptions）；还没读到时先放规则和设置里已经用到的类型。
      if (!liveTypes) els.rules.querySelector("[data-db-va-types]").innerHTML = vaInfo.types.map((type) => `<option value="${esc(type)}"></option>`).join("");
      fillScopes(data.drivers || []);
      drawRules();
    } catch (error) {
      box.innerHTML = `<p class="db-alert">${esc(error.message)}</p>`;
    }
  }
  function drawRules() {
    const box = $("[data-db-rules-list]");
    const scope = ruleScope.value;
    rulesLoaded = scopeRules(scope);
    const current = currentRule(rulesLoaded);
    const active = rulesLoaded.filter((rule) => rule.status === "active");
    const retired = rulesLoaded.filter((rule) => rule.status !== "active");
    const driverName = scope ? ruleScope.selectedOptions[0]?.textContent.replace(/^司机：/, "") : "";
    ruleScopeHint.hidden = !scope;
    ruleScopeHint.textContent = scope ? `分给“${driverName}”的单，计费日期在这里某一版执行日期及以后的按这里算；早于第一版或这里没有在用的版本，就用默认规则。` : "";
    box.innerHTML = (superAdmin ? `<div class="db-grid-tools"><button type="button" class="ghost-btn" data-db-reprice>${scope ? "重算这位司机的派费" : "重算所有司机派费"}</button>
      <span class="db-hint">按已保存规则先看差额，确认后更新。手填派费始终保留。</span></div>` : "") + (active.length ? active.map((rule) => ruleCard(rule, current)).join("")
      : scope ? `<p class="db-hint">“${esc(driverName)}”还没有单独的规则，用的是默认规则。要单独设，在下面按默认规则改好后保存。</p>`
        : '<p class="db-alert">还没有在用的派送费规则，账单里的派送费算不出来，也不能确认。</p>')
      + (retired.length ? `<details class="db-rule-retired"><summary>已作废的版本（${retired.length}）</summary>${retired.map((rule) => ruleCard(rule, current)).join("")}</details>` : "")
      + (active.length > 1 ? '<p class="db-hint">每单按计费日期，用执行日期不晚于那天的最新一版；已有确认单用过的版本不能作废，改价请新增一版。</p>' : "");
    if (!editorTouched) fillEditor(current || currentRule(scopeRules("")));
  }
  ruleScope.addEventListener("change", () => { editorTouched = false; ruleError(""); drawRules(); });

  function ruleError(message) {
    const node = $("[data-db-rule-error]");
    if (!node) { if (message) say(message); return; }
    node.hidden = !message; node.textContent = message || "";
  }
  // 2026-12-06：增值费对应的融辉结算类型从原站读完整列表（与结算明细同名），近三个月结过钱的排前面、标出合计，
  // 没结过钱的标“近三个月没有结算记录”（如“付木架服务费”，拆托实际登记在“付其他费用”）。读不到写明原因，照样可以手动输入。
  let liveTypes = false;
  let typesSeq = 0;
  async function loadTypeOptions() {
    const seq = ++typesSeq;
    const status = els.rules.querySelector("[data-db-va-types-status]");
    const list = els.rules.querySelector("[data-db-va-types]");
    liveTypes = false;
    status.hidden = false;
    delete status.dataset.tone;
    status.textContent = "正在从融辉读取结算类型…";
    try {
      const data = await request("/finance/delivery-bills/ronghui-types");
      if (seq !== typesSeq) return;
      const options = data.options || [];
      liveTypes = true;
      list.innerHTML = options.map((option) => `<option value="${esc(option.type)}" label="${option.recent_amount == null
        ? "近三个月没有结算记录" : `近三个月合计 ${esc(money(option.recent_amount))} 元`}"></option>`).join("");
      const used = options.filter((option) => option.recent_amount != null).length;
      status.textContent = `结算类型下拉是融辉原站的列表（${options.length} 个），近三个月结过钱的 ${used} 个排在前面；选“近三个月没有结算记录”的类型，可能一分钱都对不上。`;
    } catch (error) {
      if (seq !== typesSeq) return;
      status.dataset.tone = "warn";
      status.textContent = `${error.message.replace(/[。.]$/, "")}。可以直接输入类型名，要和融辉结算明细里的一字不差。`;
    }
  }
  // 预览跨草稿、未付款单；只向后台提交范围与本次预览摘要。
  let reloadDriverPanel = async () => {};
  async function previewReprice(driverId) {
    if (!superAdmin || $("[data-db-reprice-dialog]")) return;
    const dialog = document.createElement("dialog");
    dialog.className = "db-dialog db-dialog--wide";
    dialog.dataset.dbRepriceDialog = "";
    dialog.setAttribute("aria-label", "重算派费");
    dialog.innerHTML = `<header class="db-dialog__head"><h2>重算派费</h2>
      <button type="button" class="ghost-btn" data-db-close>关闭</button></header>
      <div class="db-dialog__body" aria-live="polite"><p>正在逐单核对派费…</p></div>
      <footer class="db-dialog__foot"></footer>`;
    const path = "/finance/delivery-bills/rules/reprice";
    const body = { driver_id: driverId };
    const area = $(".db-dialog__body", dialog);
    const foot = $("footer", dialog);
    const close = $("[data-db-close]", dialog);
    let saving = false;
    close.onclick = () => dialog.close();
    dialog.addEventListener("cancel", (event) => { if (saving) event.preventDefault(); });
    dialog.addEventListener("close", () => dialog.remove(), { once: true });
    root.append(dialog);
    dialog.showModal();
    function fail(error) {
      area.innerHTML = `<p class="db-error" role="alert">${esc(error.message)}</p>`;
      foot.innerHTML = '<button class="ghost-btn" type="button">重新预览</button>';
      $("button", foot).onclick = read;
    }
    async function read() {
      foot.replaceChildren();
      area.textContent = "正在逐单核对派费…";
      try {
        const p = await request(path + "/preview", { method: "POST", body });
        if (!dialog.open) return;
        if (!p?.preview_hash || p.driver_id !== driverId || !Array.isArray(p.changes) ||
            !Array.isArray(p.excluded) || !Array.isArray(p.settlements) || p.updated !== p.changes.length ||
            p.updated + p.unchanged + p.excluded.length !== p.total ||
            ![p.before, p.after, p.delta, p.fee_before, p.fee_after].every(v => NUMERIC.test(v))) {
          throw new Error("预览数据不完整，请重新核对。");
        }
        const exact = value => /\.\d{2}\d*[1-9]0*$/.test(String(value)) ? weight(value) : money(value);
        const who = driverId == null ? "全部司机（含未分配）" : `司机“${p.driver_name}”`;
        const diff = `${Number(p.delta) > 0 ? "+" : ""}${exact(p.delta)}`;
        area.innerHTML = `<h3>${esc(who)} · 已确认 ${p.total} 单</h3>
          <p class="db-hint">按每单计费日期、结算重量和已保存的规则计算。包含全部草稿、未分组和未付款结算单，不受列表勾选或日期筛选限制。增值费和到付不变。</p>
          <p>更新 ${p.updated} 单，原样保留 ${p.unchanged} 单，跳过 ${p.excluded.length} 单。</p>
          <dl class="db-facts"><div><dt>可调整范围派送费</dt><dd>${exact(p.fee_before)} → ${exact(p.fee_after)} 元</dd></div>
          <div><dt>应付合计（差额 ${diff} 元）</dt><dd><b>${exact(p.before)} → ${exact(p.after)} 元</b></dd></div></dl>
          ${p.settlements.length ? '<h3>同步更新未付款结算单</h3>' + p.settlements.map(s =>
            `<div>#${esc(s.id)}　应付 ${exact(s.before)} → ${exact(s.after)} 元</div>`).join("") : ""}
          ${p.changes.length ? `<div class="pb-table-wrap db-table-wrap db-table-wrap--short" tabindex="0" aria-label="派送费调整明细">
          <table class="pb-table db-mini"><thead><tr><th>运单号</th><th>司机 / 分组</th><th>计费日期</th><th>适用规则</th><th>原派费</th><th>新派费</th></tr></thead>
          <tbody>${p.changes.map(c => `<tr><td>${esc(c.tracking_number)}</td><td>${esc(c.driver_name)} · ${esc(c.group)}</td>
          <td>${esc(c.arrival_date)}<small class="db-sub">${esc(dateSource(c))}</small></td><td>${esc(c.rule)}</td><td data-label="原派费">${exact(c.before)}</td><td data-label="新派费">${exact(c.after)}</td></tr>`).join("")}</tbody></table></div>`
            : '<p class="db-hint">没有需要更新的派费。</p>'}
          ${p.excluded.length ? `<details class="db-pending"><summary>跳过的 ${p.excluded.length} 单及原因</summary>
            ${p.excluded.map(c => `<p>${esc(c.tracking_number)} · ${esc(c.reason)}</p>`).join("")}</details>` : ""}
          <p class="db-hint">手填派费、手工补录、已付款和已入账的单据始终保留。关闭预览不会改动金额。</p>`;
        if (!p.updated) return;
        foot.innerHTML = '<button type="button" class="primary-btn" data-db-reprice-apply>确认重算派费</button>';
        const apply = $("button", foot);
        apply.onclick = async () => {
          if (saving) return;
          saving = true;
          close.disabled = apply.disabled = true;
          try {
            if (!await boyiAsk(`${who}将更新 ${p.updated} 单，应付 ${exact(p.before)} → ${exact(p.after)} 元（差额 ${diff} 元）。\n同步更新 ${p.settlements.length} 张未付款结算单。已核对新规则和逐单明细，确认重算？`, { ok: "确认重算", tone: "danger" }) || !dialog.open) return;
            const done = await request(path, { method: "POST", write: true, body: { ...body, confirmed: true, preview_hash: p.preview_hash } });
            if (done?.preview_hash !== p.preview_hash || done.updated !== p.updated) throw new Error("未收到完整结果，请重新预览核对。");
            dialog.close();
            tell(`已重算 ${done.updated} 单，应付差额 ${diff} 元。`);
            if (els.rules.open) loadRules();
            if (els.drivers?.open) reloadDriverPanel();
            if (bill) load();
          } catch (error) { if (dialog.open) fail(error); }
          finally { saving = false; close.disabled = apply.disabled = false; }
        };
      } catch (error) { if (dialog.open) fail(error); }
    }
    await read();
  }
  function openRules(scope = "") {
    ruleError("");
    ruleScope.value = scope;
    if (ruleScope.value !== scope) ruleScope.insertAdjacentHTML("beforeend", `<option value="${esc(scope)}">司机</option>`);
    ruleScope.value = scope;
    editorTouched = false;
    if (!els.rules.open) els.rules.showModal();
    loadRules();
    loadTypeOptions();
  }
  $("[data-db-open-rules]").addEventListener("click", () => openRules(""));
  $("[data-db-rules-list]").addEventListener("click", async (event) => {
    if (superAdmin && event.target.closest("[data-db-reprice]")) {
      await previewReprice(ruleScope.value ? Number(ruleScope.value) : null);
      return;
    }
    const card = event.target.closest("[data-db-rule-card]");
    const editor = card?.querySelector("[data-db-date-edit]");
    if (editor && event.target.closest("[data-db-date-open], [data-db-date-cancel]")) {
      const opener = $("[data-db-date-open]", card);
      editor.hidden = !editor.hidden;
      opener.hidden = !editor.hidden;
      $(".db-error", editor).hidden = true;
      if (editor.hidden) opener.focus();
      else $("button:not([hidden]), input:not([hidden])", editor)?.focus();
      return;
    }
    const dateSave = event.target.closest("[data-db-date-save]");
    if (dateSave && !dateSave.disabled) {
      const input = $("input[type=date]", editor);
      const error = $(".db-error", editor);
      const path = `/finance/delivery-bills/rules/${dateSave.dataset.dbDateSave}/effective-date`;
      const body = { effective_from: input.value, expected_revision: Number(dateSave.dataset.revision) };
      error.hidden = true;
      editor.inert = true;
      dateSave.disabled = true;
      try {
        const impact = await request(path + "/preview", { method: "POST", body });
        if (!els.rules.open || !editor.isConnected || editor.hidden) return;
        if (!impact?.preview_hash || impact.effective_from !== body.effective_from) throw new Error("影响范围读取失败，请重试。");
        const ok = await boyiAsk(`执行日期从 ${impact.previous} 调整为 ${impact.effective_from}？\n已保存运单中，${impact.affected} 单适用的规则会变化，其中 ${impact.confirmed} 单已确认。已确认的金额保持不变，未确认的单下次查询按新日期计算。`, { ok: "确认修改" });
        if (!ok || !els.rules.open || !editor.isConnected || editor.hidden) return;
        await request(path, { method: "POST", write: true, body: { ...body, preview_hash: impact.preview_hash } });
        if (editor.isConnected && els.rules.open) await loadRules();
        tell("执行日期已修改。要更新已确认金额，请点重算派费。");
        if (els.rules.open) $("[data-db-reprice]", els.rules)?.focus();
      } catch (failure) { error.textContent = failure.message; error.hidden = false; }
      finally { editor.inert = false; dateSave.disabled = false; }
      return;
    }
    const open = event.target.closest("[data-db-va-open]");
    const list = $("[data-db-rules-list]");
    if (open) {
      const edit = list.querySelector(`[data-db-va-edit="${open.dataset.dbVaOpen}"]`);
      const rule = allRules.find((item) => String(item.id) === open.dataset.dbVaOpen);
      drawVa(edit.querySelector("[data-db-va-box]"), vaChosen(rule), `db-va-${rule.id}`);
      edit.hidden = false;
      open.hidden = true;
      edit.querySelector("[data-va-check]")?.focus();
      return;
    }
    if (event.target.closest("[data-db-va-cancel]")) {
      const edit = event.target.closest("[data-db-va-edit]");
      edit.hidden = true;
      const opener = list.querySelector(`[data-db-va-open="${edit.dataset.dbVaEdit}"]`);
      if (opener) { opener.hidden = false; opener.focus(); }
      return;
    }
    const save = event.target.closest("[data-db-va-save]");
    if (save) {
      const chosen = readVa(save.closest("[data-db-va-edit]"));
      const missing = vaCheckMissing(chosen);
      if (missing) { ruleError(missing); return; }
      ruleError("");
      save.disabled = true;
      try {
        await request(`/finance/delivery-bills/rules/${save.dataset.dbVaSave}/value-added`, { method: "POST", write: true,
          body: { expected_revision: Number(save.dataset.revision), value_added: chosen } });
        await loadRules();
        tell("算给司机的增值费已保存，请重新查询账单。");
      } catch (error) { ruleError(error.message); save.disabled = false; }
      return;
    }
    const button = event.target.closest("[data-db-retire]");
    if (!button || !await boyiAsk("作废这一版派送费规则？")) return;
    try {
      await request(`/finance/delivery-bills/rules/${button.dataset.dbRetire}/retire`, { method: "POST", write: true, body: { expected_revision: Number(button.dataset.revision) } });
      await loadRules();
    } catch (error) { ruleError(error.message); }
  });

  // 编辑表（只有能操作财务的人有）：每行 {to, first_price, first_weight, extra_price}；最后一行没有“到”。
  if (ruleForm) {
  function segmentRow(row, index, count, start) {
    const last = index + 1 === count;
    const range = last ? `<span class="db-seg-range">${esc(startText(start))} kg 以上</span>`
      : `<span class="db-seg-range">${esc(startText(start))} 到 <input data-field="to" inputmode="decimal" value="${esc(row.to ?? "")}" aria-label="第 ${index + 1} 段到多少公斤"> kg</span>`;
    const cell = (field, label, placeholder = "") => `<td><input data-field="${field}" inputmode="decimal" value="${esc(row[field] ?? "")}"${placeholder ? ` placeholder="${esc(placeholder)}"` : ""} aria-label="第 ${index + 1} 段${label}"></td>`;
    return `<tr data-db-segment>
      <td>${range}</td>${cell("first_price", "起步价（元）")}${cell("first_weight", "起步价含（公斤）", start ? weight(start) : "")}${cell("extra_price", "超出单价（元/公斤）")}
      <td class="db-seg-example" data-db-seg-example>—</td>
      <td>${count > 1 ? '<button type="button" class="pb-link" data-db-segment-remove>删除</button>' : ""}</td></tr>`;
  }
  function readRows() {
    return $$("[data-db-segment]", segmentBody).map((row) => Object.fromEntries(
      $$("input[data-field]", row).map((input) => [input.dataset.field, input.value.trim()])));
  }
  function startsOf(rows) { return rows.map((_row, index) => (index === 0 ? "0" : rows[index - 1].to || "")); }
  function drawRows(rows) {
    const list = rows.length ? rows : [{}];
    const starts = startsOf(list);
    segmentBody.innerHTML = list.map((row, index) => segmentRow(row, index, list.length, starts[index])).join("");
    scheduleExamples();
  }
  // 表单 → 接口的公斤段：起点＝上一段的“到”；“起步价含”空着＝这一段起点。
  function readSegments() {
    const rows = readRows();
    const starts = startsOf(rows);
    return rows.map((row, index) => ({
      from: starts[index], first_weight: row.first_weight || starts[index],
      first_price: row.first_price || "", extra_price: row.extra_price || "",
    }));
  }
  fillEditor = (rule) => {
    const segments = rule?.segments || [];
    drawRows(segments.map((segment, index) => ({
      to: segments[index + 1]?.from ?? "", first_price: segment.first_price,
      first_weight: segment.first_weight, extra_price: segment.extra_price,
    })));
    if (rule?.rounding) ruleForm.querySelector("[name=rounding]").value = rule.rounding;
    drawVa(ruleForm.querySelector("[data-db-va-editor]"), vaChosen(rule), "db-va-new");
  };
  // 改“到”时只更新后面各行显示的起点，不重画（保留光标）。
  function refreshStarts() {
    const rows = readRows();
    const starts = startsOf(rows);
    $$("[data-db-segment]", segmentBody).forEach((row, index) => {
      const range = row.querySelector(".db-seg-range");
      const input = range.querySelector("input");
      range.firstChild.textContent = input ? `${startText(starts[index])} 到 ` : `${startText(starts[index])} kg 以上`;
      row.querySelector('[data-field="first_weight"]').placeholder = starts[index] ? weight(starts[index]) : "";
    });
  }
  function scheduleExamples() {
    window.clearTimeout(exampleTimer);
    exampleTimer = window.setTimeout(drawExamples, 350);
  }
  async function drawExamples() {
    const cells = $$("[data-db-seg-example]", segmentBody);
    const segments = readSegments();
    const blank = segments.some((segment) => Object.values(segment).some((value) => !value));
    const seq = ++exampleSeq;
    if (blank) {
      cells.forEach((cell) => { cell.textContent = "—"; });
      segCheck.textContent = "";
      return;
    }
    try {
      const result = await request("/finance/delivery-bills/rules/trial", { method: "POST",
        body: { rule: { segments, rounding: ruleForm.querySelector("[name=rounding]").value } } });
      if (seq !== exampleSeq) return;
      cells.forEach((cell, index) => { cell.textContent = exampleText(result.examples?.[index]); });
      segCheck.textContent = "";
    } catch (error) {
      if (seq !== exampleSeq) return;
      cells.forEach((cell) => { cell.textContent = "—"; });
      segCheck.textContent = error.message;
    }
  }
  segmentBody.addEventListener("input", (event) => {
    editorTouched = true;
    if (event.target.dataset.field === "to") refreshStarts();
    scheduleExamples();
  });
  segmentBody.addEventListener("click", (event) => {
    const button = event.target.closest("[data-db-segment-remove]");
    if (!button) return;
    editorTouched = true;
    const rows = readRows();
    rows.splice($$("[data-db-segment]", segmentBody).indexOf(button.closest("[data-db-segment]")), 1);
    drawRows(rows);
  });
  $("[data-db-segment-add]").addEventListener("click", () => {
    editorTouched = true;
    drawRows([...readRows(), {}]);
    $$('[data-db-segment] [data-field="to"]', segmentBody).at(-1)?.focus();
  });
  ruleForm.querySelector("[name=rounding]").addEventListener("change", () => { editorTouched = true; scheduleExamples(); });
  ruleForm.querySelector("[data-db-va-editor]").addEventListener("input", () => { editorTouched = true; });
  ruleForm.querySelector("[data-db-va-editor]").addEventListener("change", () => { editorTouched = true; });
  drawRows([]);

  $("[data-db-rule-trial]").addEventListener("click", async () => {
    const data = Object.fromEntries(new FormData(ruleForm).entries());
    const out = $("[data-db-rule-trial-result]");
    ruleError("");
    if (!data.trial_weight?.trim()) { out.textContent = "请先填结算重量。"; return; }
    out.textContent = "计算中…";
    try {
      const result = await request("/finance/delivery-bills/rules/trial", { method: "POST",
        body: { rule: { segments: readSegments(), rounding: data.rounding }, settlement_weight: data.trial_weight.trim() } });
      out.innerHTML = `<b>派送费 ${esc(money(result.amount))} 元</b><details class="db-steps-box"><summary>怎么算的</summary>
        <ol class="db-steps">${result.steps.map((step) => `<li>${esc(step)}</li>`).join("")}</ol></details>`;
    } catch (error) { out.textContent = ""; ruleError(error.message); }
  });
  ruleForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!superAdmin) return;
    const data = Object.fromEntries(new FormData(ruleForm).entries());
    ruleError("");
    if (!data.effective_from) { ruleError("请先填执行日期。"); return; }
    const valueAdded = readVa(ruleForm.querySelector("[data-db-va-editor]"));
    const vaMissing = vaCheckMissing(valueAdded);
    if (vaMissing) { ruleError(vaMissing); return; }
    const scope = ruleScope.value;
    const whom = scope ? `司机“${ruleScope.selectedOptions[0]?.textContent.replace(/^司机：/, "")}”单独的` : "默认";
    const old = scopeRules(scope).find(r => r.status === "active" && r.effective_from === data.effective_from);
    const prompt = old ? `替换 ${data.effective_from} 起执行的${whom}派送费规则？旧版留档，原来确认的 ${old.confirmed_count} 单金额暂时不变。`
      : `保存 ${data.effective_from} 起执行的${whom}派送费规则？`;
    const body = { segments: readSegments(), rounding: data.rounding, effective_from: data.effective_from,
      note: data.note?.trim() || null, driver_id: scope ? Number(scope) : null, value_added: valueAdded,
      ...(old ? { replace_id: old.id, expected_revision: old.revision } : {}) };
    if (!await boyiAsk(prompt + "\n保存后可预览并确认重算未付款派费。", { ok: old ? "确认替换" : "确认保存" })) return;
    try {
      await request("/finance/delivery-bills/rules", { method: "POST", write: true, body });
      ruleForm.reset();
      editorTouched = false;
      $("[data-db-rule-trial-result]").textContent = "";
      await loadRules();
      tell("派送费规则已保存。要更新已确认金额，请点重算派费。");
      if (els.rules.open) $("[data-db-reprice]", els.rules)?.focus();
    } catch (error) { ruleError(error.message); }
  });
  }

  // -- 司机（2026-12-01）：分给司机、司机结算 ---------------------------------------------------------------
  const deliveryDriver = (driver) => driver.status === "active" && driver.service_role !== "pickup";
  const driverLabel = (driver) => driver.name + (driver.driver_type === "temporary" ? "（临时）" : "");
  let openManualDriver;
  async function loadDrivers() {
    try {
      const result = await request("/finance/delivery-bills/drivers");
      if (!Array.isArray(result?.drivers)) throw new Error("司机名单读取不完整，请重试。");
      drivers = result.drivers;
    } catch (error) {
      tell(error.message, "error");
      return null;
    }
    fillDriverFilter();
    return drivers;
  }
  function fillDriverFilter() {
    const keep = els.driverFilter.value;
    els.driverFilter.innerHTML = '<option value="">全部司机</option><option value="none">未分配</option>'
      + drivers.map((driver) => `<option value="${driver.id}">${esc(driver.name)}${driver.status === "active" ? "" : "（已停用）"}</option>`).join("");
    els.driverFilter.value = [...els.driverFilter.options].some((option) => option.value === keep) ? keep : "";
  }
  loadDrivers();

  // 分给司机：选已有司机、写新名字（新建）或取消分配；按 200 单一批提交，每单各自给结果。
  if (els.assign) {
    const form = $("[data-db-assign-form]", els.assign);
    const select = $("[data-db-assign-driver]", els.assign);
    const newBox = $("[data-db-assign-new]", els.assign);
    const error = $("[data-db-assign-error]", els.assign);
    const submit = $("[data-db-assign-submit]", els.assign);
    const showError = (message) => { error.hidden = !message; error.textContent = message || ""; };
    function syncAssign() {
      newBox.hidden = select.value !== "new";
      submit.disabled = !select.value || busy;
      submit.textContent = select.value === "none" ? "取消这些单的分配" : "分给这位司机";
    }
    select.addEventListener("change", () => { syncAssign(); if (select.value === "new") form.name.focus(); });
    els.assignPicked.addEventListener("click", async () => {
      if (!picked.size || !bill || busy) return;
      const source = bill;
      showError("");
      els.assignPicked.disabled = true;
      const latest = await loadDrivers();
      updatePicked();
      if (!latest || source !== bill || busy || !picked.size || els.assign.open) return;
      const active = latest.filter(deliveryDriver);
      select.innerHTML = active.map((driver) => `<option value="${driver.id}">${esc(driverLabel(driver))}</option>`).join("")
        + '<option value="new">＋ 新司机…</option><option value="none">不分给任何司机（取消分配）</option>';
      if (active.length > 1) select.prepend(new Option("请选择司机", ""));
      select.value = active.length > 1 ? "" : active.length ? String(active[0].id) : "new";
      form.name.value = "";
      $("[data-db-assign-title]", els.assign).textContent = `把已选的 ${picked.size} 单分给司机`;
      syncAssign();
      els.assign.showModal();
    });
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      showError("");
      let driverId = select.value === "none" ? null : Number(select.value);
      if (busy || !select.value || !picked.size || !bill) return;
      submit.disabled = true;
      setSavingRows(true);
      try {
        if (select.value === "new") {
          const name = form.name.value.trim();
          if (!name) { showError("请填写新司机的名字。"); return; }
          const created = await request("/finance/delivery-bills/drivers", { method: "POST", write: true, body: { name, driver_type: form.elements.driver_type.value, service_role: "delivery" } });
          drivers = created.drivers || drivers; fillDriverFilter();
          driverId = created.id;
        }
        const items = [...picked].map(findRow).filter(Boolean)
          .map((row) => ({ tracking_number: row.tracking_number, fingerprint: row.fingerprint }));
        const failed = []; let done = 0;
        for (let index = 0; index < items.length; index += 200) {
          const result = await request("/finance/delivery-bills/assign", { method: "POST", write: true,
            body: { snapshot_id: bill.snapshot_id, items: items.slice(index, index + 200), driver_id: driverId } });
          acceptUpdatedBill(result.bill);
          done += result.succeeded;
          failed.push(...result.results.filter((item) => !item.ok));
        }
        picked.clear();
        for (const item of failed) picked.add(item.tracking_number); // 没分成的留着勾选，方便处理
        render();
        els.assign.close();
        tell(`${driverId == null ? "已取消分配" : "已分给司机"} ${done} 单${failed.length ? `，${failed.length} 单没分成` : ""}`);
        if (failed.length) boyiNotify(`${failed.length} 单没分成（仍勾选着）：\n${failed.slice(0, 10).map((item) => `${item.tracking_number}：${item.message}`).join("\n")}`);
        loadDrivers();
      } catch (failure) { showError(failure.message); } finally { setSavingRows(false); syncAssign(); }
    });
  }

  // 司机结算：左边司机列表，右边选中司机的可结算单（已确认、没结算）、没确认的单、历史结算单。
  if (els.drivers) {
    const list = $("[data-db-driver-list]", els.drivers);
    const mainBox = $("[data-db-driver-main]", els.drivers);
    const showDisabled = $("[data-db-show-disabled]", els.drivers);
    const SETTLEMENT = { settled: ["已结算", "warn"], paid: ["已付款", "ok"], void: ["已作废", ""] };
    let current = null; // 选中的司机编号
    let candidates = null;
    let activeDraft = null;
    let driverRead = 0;
    let draftBusy = false;
    let lastRefresh = null; // 上一次“刷新金额”的结果（只显示在当前司机下）
    const chosen = new Set();
    const range = { start: "", end: "" };

    function drawList() {
      const shown = drivers.filter((driver) => showDisabled.checked || driver.status === "active" || driver.id === current);
      list.innerHTML = shown.length ? `<ul class="db-driver-items">${shown.map((driver) => `<li><button type="button" data-db-driver="${driver.id}" aria-pressed="${driver.id === current}">
        <b>${esc(driverLabel(driver))}${driver.status === "active" ? "" : ' <span class="db-badge">已停用</span>'}</b>
        <small>可结算 ${driver.unsettled_confirmed} 单 · ${esc(money(driver.unsettled_payable))} 元${driver.unconfirmed ? ` · 没确认 ${driver.unconfirmed} 单` : ""}</small>
        <small>${driver.service_role === "pickup" ? "仅接货" : (driver.service_role === "delivery" ? "仅派件" : "派件和接货") + (driver.own_rule_count ? " · 单独派送费规则" : " · 默认派送费规则")}</small></button></li>`).join("")}</ul>`
        : '<p class="db-hint">还没有司机。在账单里勾选单后点“分给司机”，或在下面新增。</p>';
    }
    function candidateQuery(id, draftId) {
      const query = new URLSearchParams({ driver_id: String(id) });
      if (draftId) query.set("draft_id", String(draftId));
      if (range.start) query.set("start", range.start);
      if (range.end) query.set("end", range.end);
      return query;
    }
    async function openDriver(id, draftId = id === current ? activeDraft?.id : null) {
      const readId = ++driverRead;
      if (id !== current || (draftId || null) !== (activeDraft?.id || null)) {
        range.start = ""; range.end = ""; lastRefresh = null;
      }
      activeDraft = null;
      if (lastRefresh && lastRefresh.driver !== id) lastRefresh = null;
      current = id; chosen.clear(); candidates = null;
      drawList();
      const driver = drivers.find((item) => item.id === id);
      mainBox.innerHTML = '<div class="pb-empty" data-kind="loading"><b>正在读取…</b></div>';
      try {
        const query = candidateQuery(id, draftId);
        const [data, history] = await Promise.all([
          request(`/finance/delivery-bills/driver-settlements/candidates?${query}`),
          request(`/finance/delivery-bills/driver-settlements?driver_id=${id}`)]);
        if (current !== id || readId !== driverRead || !els.drivers.open) return;
        activeDraft = (data.drafts || []).find((d) => d.id === draftId) || null;
        if (draftId && (!activeDraft || activeDraft.item_count !== gridRows(data).length)) {
          throw new Error("这份草稿的单数已变化，请重新打开后核对。");
        }
        candidates = data;
        data.confirmed.forEach((row) => chosen.add(row.tracking_number));
        drawDriver(driver || data.driver, history.settlements || []);
      } catch (error) {
        if (readId !== driverRead || !els.drivers.open) return;
        mainBox.innerHTML = `<div class="pb-empty" data-kind="error"><b>读取失败</b><span>${esc(error.message)}</span></div>`;
      }
    }
    openManualDriver = async (driverId, draftId) => {
      await loadDrivers();
      if (!els.drivers.open) els.drivers.showModal();
      range.start = ""; range.end = ""; lastRefresh = null;
      await openDriver(driverId, draftId);
    };
    function gridRows(data = candidates) { return data.ordered || [...(data.manual_pending || []), ...data.confirmed]; }
    function chosenTotals() {
      const rows = candidates.confirmed.filter((row) => chosen.has(row.tracking_number));
      return { count: rows.length, payable: rows.reduce((sum, row) => sum + units(row.payable_total), 0n),
        toPay: rows.reduce((sum, row) => sum + units(row.to_pay_amount ?? 0), 0n) };
    }
    // 到付是司机代收的到付款，只列出、不进应付（与结算单一致）。
    function settleBarText(totals) {
      const pending = chosen.size - totals.count;
      const selection = pending ? `已选 <b>${chosen.size}</b> 单（待填 ${pending} 单，可结算 ${totals.count} 单）` : `已选 <b>${totals.count}</b> 单`;
      return `${selection}，应付 <b>${esc(money(fromUnits(totals.payable)))}</b> 元，到付 <b>${esc(money(fromUnits(totals.toPay)))}</b> 元（只列出，不进应付）`;
    }
    function draftOptions() {
      return (candidates.drafts || []).map((draft) => `<option value="${draft.id}" ${draft.id === activeDraft?.id ? "selected" : ""}>${esc(draft.name)} · ${draft.item_count} 单</option>`).join("");
    }
    const editLabels = { arrival_date: "计费日期", settlement_weight: "结算重量", delivery_fee: "派送费",
      value_added_total: "增值费", extra_fee: "其他增值费", to_pay_amount: "到付" };
    function gridCell(row, key) {
      const value = row[key] ?? (key === "extra_fee" ? "0" : null);
      const text = value == null ? (row.manual_pending && ["arrival_date", "delivery_fee", "value_added_total"].includes(key) ? "待填" : "—") : key === "arrival_date" ? value : key === "settlement_weight" ? `${weight(value)} kg` : money(value);
      const edit = canManage ? `data-db-cell="${key}" tabindex="0" aria-label="${esc(row.tracking_number)} ${editLabels[key]} ${esc(text)}"` : "";
      const extra = activeDraft && !row.manual_pending && canManage && key === "extra_fee"
        ? ` <button class="pb-link" type="button" data-db-draft-action="extra" data-code="${esc(row.tracking_number)}" aria-label="修改 ${esc(row.tracking_number)} 其他增值费">修改</button>` : "";
      const source = key === "arrival_date" && value ? `<small class="db-sub">${esc(dateSource(row))}</small>` : "";
      return `<td class="num" ${edit}><span>${esc(text)}</span>${source}${extra}</td>`;
    }
    function drawDriver(driver, history) {
      const totals = chosenTotals();
      const lines = gridRows();
      const all = lines.length > 0 && lines.every((row) => chosen.has(row.tracking_number));
      const rows = lines.map((row, index) => `<tr data-db-line="${index}">
        ${canManage ? `<td class="db-pick"><label><input type="checkbox" data-db-choose="${esc(row.tracking_number)}" aria-label="结算 ${esc(row.tracking_number)}" ${chosen.has(row.tracking_number) ? "checked" : ""}></label></td>` : ""}
        <td>${esc(row.tracking_number)}${row.manual_pending ? ' <span class="db-badge" data-tone="warn">待填</span>' : row.entry_source === "manual" ? ' <span class="db-badge">手工单</span>' : row.driver_edited ? ' <span class="db-badge">已手改</span>' : ""}</td>
        ${["arrival_date", "settlement_weight", "delivery_fee", "value_added_total", "extra_fee"].map((key) => gridCell(row, key)).join("")}
        <td class="num" data-db-line-total>${row.manual_pending ? "待填" : esc(money(row.payable_total))}</td>${gridCell(row, "to_pay_amount")}
        <td class="num">${hideRonghui ? "****" : row.ronghui_amount == null ? "无数据" : esc(money(row.ronghui_amount))}</td></tr>`).join("");
      const pending = candidates.pending.length ? `<details class="db-pending" data-scroll-region data-scroll-label="待确认运单"><summary data-tone="warn">还有 ${candidates.pending.length} 单分给了这位司机但没确认，不会结算</summary>
        <p class="db-hint">在账单里按司机筛选这位司机，确认后再来结算。</p>
        <table class="pb-table db-mini"><thead><tr><th>单号</th><th>计费日期</th><th>分配</th></tr></thead><tbody>
        ${candidates.pending.map((row) => `<tr><td>${esc(row.tracking_number)}</td><td>${esc(row.arrival_date)} · ${esc(dateSource(row))}</td><td>${esc(row.assigned_by || "")} ${esc(row.assigned_at || "")}</td></tr>`).join("")}</tbody></table></details>` : "";
      const historyRows = history.map((item) => {
        const [label, tone] = SETTLEMENT[item.status] || [item.status, ""];
        const actions = [`<button type="button" class="pb-link" data-db-settlement-view="${item.id}">明细</button>`];
        if (superAdmin && item.status === "settled") actions.push(`<button type="button" class="pb-link" data-db-settlement-edit="${item.id}" data-revision="${item.revision}">修改</button>`);
        if (item.status === "settled" && /^0(?:\.0+)?$/.test(String(item.payable_total))) actions.push('<span class="db-hint">零元无需付款</span>');
        else if (canManage && item.status === "settled") actions.push(`<button type="button" class="pb-link" data-db-settlement-paid="${item.id}" data-revision="${item.revision}">登记付款</button>`);
        if (superAdmin && item.status === "settled") actions.push(`<button type="button" class="pb-link" data-db-settlement-void="${item.id}" data-revision="${item.revision}">作废</button>`);
        return `<tr><td>#${item.id}${item.note ? `<br><small class="db-draft-note">${esc(item.note)}</small>` : ""}</td><td><span class="db-date">${esc(item.arrival_from)}</span> 至 <span class="db-date">${esc(item.arrival_to)}</span></td><td class="num">${item.item_count}</td>
          ${amountCell(item.payable_total)}<td><span class="db-badge"${tone ? ` data-tone="${tone}"` : ""}>${label}</span></td>
          <td><small>${esc(item.created_by)} ${esc(item.created_at || "")}${item.paid_at ? `<br>付款 ${esc(item.paid_by || "")} ${esc(item.payment_date || "日期待核")}` : ""}${item.voided_at ? `<br>作废 ${esc(item.voided_by || "")} ${esc(item.voided_at)}` : ""}</small></td>
          <td class="db-link-row">${actions.join("")}</td></tr>`;
      }).join("");
      mainBox.innerHTML = `
        <header class="db-driver-head"><h3>${esc(driver.name)}${driver.status === "active" ? "" : ' <span class="db-badge">已停用</span>'}</h3>
          <span class="db-link-row">
            <button type="button" class="pb-link" data-db-driver-rules>派送费规则</button>
            ${canManage ? `<button type="button" class="pb-link" data-db-driver-profile>司机档案</button>
              <button type="button" class="pb-link" data-db-driver-rename>改名</button>
              <button type="button" class="pb-link" data-db-driver-status>${driver.status === "active" ? "停用" : "启用"}</button>` : ""}
          </span></header>
        <div class="db-draft-tools">
          <label class="pb-field">结算草稿<select data-db-draft aria-label="结算草稿"><option value="">未分组运单</option>${draftOptions()}</select></label>
          ${canManage ? `<button type="button" class="ghost-btn" data-db-draft-action="create">新建草稿</button>
            ${activeDraft ? '<button type="button" class="pb-link" data-db-draft-action="rename">重命名</button><button type="button" class="pb-link" data-db-draft-action="delete">删除草稿</button>' : ""}` : ""}
        </div>
        ${activeDraft ? '<p class="db-hint">可继续扫码，移出的单保留在未分组中。导出整份草稿，包含待填单。Excel 含融辉明细，发给司机请用 PDF。</p>' : `
        <div class="db-cand-filter">
          <label class="pb-field">计费日期 <input type="date" data-db-cand-start data-date-range-end="[data-db-cand-end]" value="${esc(range.start)}"><input type="date" data-db-cand-end value="${esc(range.end)}"></label>
          <button type="button" class="ghost-btn" data-db-cand-apply>筛选</button>
          <span class="db-hint">按计费日期筛选未分组运单。导出当前列表，包含待填单。Excel 含融辉明细，发给司机请用 PDF。</span>
        </div>`}
        ${canManage && !activeDraft && lines.length ? `<div class="db-draft-tools">
          <button type="button" class="ghost-btn" data-db-draft-action="save">将所选存为新草稿</button>
          ${candidates.drafts?.length ? `<label class="pb-field">追加到<select data-db-add-to aria-label="追加到草稿"><option value="">选择已有草稿</option>${draftOptions()}</select></label>
            <button type="button" class="ghost-btn" data-db-draft-action="add">加入所选单</button>` : ""}
        </div>` : ""}
        ${canManage || lines.length ? `<div class="db-grid-tools db-driver-actions">
          ${canManage && activeDraft && lines.length ? '<button type="button" class="ghost-btn" data-db-draft-action="remove">移出所选</button>' : ""}
          ${canManage && deliveryDriver(driver) ? '<button type="button" class="ghost-btn" data-db-manual-batch>批量人工填费</button><button type="button" class="ghost-btn" data-db-manual>新增结算行</button>' : ""}
          ${superAdmin ? '<button type="button" class="ghost-btn" data-db-reprice>重算这位司机的派费</button>' : ""}
          ${lines.length ? `<div class="db-draft-downloads" role="group" aria-label="导出全部 ${lines.length} 单，含待填单">
            <button type="button" class="ghost-btn" data-db-draft-export="xlsx">导出 Excel</button>
            <button type="button" class="ghost-btn" data-db-draft-export="pdf">导出 PDF</button>
          </div>` : ""}
        </div>` : ""}
        <div class="db-cand-head"><h4>可结算：已确认、还没结算（${candidates.confirmed.length} 单，合计 ${esc(money(candidates.totals.payable))} 元${candidates.totals.to_pay != null ? `，到付 ${esc(money(candidates.totals.to_pay))} 元` : ""}）</h4>
          ${activeDraft && lines.length ? '<div data-draft-search></div>' : ""}
          ${canManage && candidates.confirmed.length ? `<button type="button" class="ghost-btn" data-db-refresh-amounts title="按融辉最新结算明细和当前派送费规则重算所选单，其他增值费照旧">刷新金额</button>` : ""}</div>
        <div class="db-grid-slot">
        ${rows && canManage ? `<span class="db-hint">${lines.length - totals.count ? "待填 " + (lines.length - totals.count) + " 单，补齐日期、派送费和增值费后可结算。" : ""}双击或按回车修改，Tab 切换，改完统一保存。</span>` : ""}
        <div class="db-grid-tools" data-db-grid-tools hidden>
          <button type="button" class="primary-btn" data-db-grid-save>保存修改</button>
          <button type="button" class="ghost-btn" data-db-grid-cancel>取消修改</button>
          <span class="db-hint" data-db-grid-count aria-live="polite"></span>
          <span class="db-error" data-db-grid-error role="alert" hidden></span></div></div>
        ${lastRefresh && lastRefresh.driver === current ? window.DeliveryRefresh.html(lastRefresh.result) : ""}
        ${lines.length ? `<div class="pb-table-wrap db-table-wrap db-table-wrap--short"><table class="pb-table db-mini"><thead><tr>
          ${canManage ? `<th class="db-pick"><label><input type="checkbox" data-db-choose-all aria-label="${activeDraft ? "全选整份草稿" : "全选可结算的单"}" ${all ? "checked" : ""}></label></th>` : ""}
          <th>单号</th><th>计费日期</th><th>结算重量</th><th>派送费</th><th>增值费</th><th>其他增值费</th><th>应付合计</th><th title="融辉“派到付款”，只列出、不进应付">到付</th><th>融辉实结</th></tr></thead><tbody>${rows}</tbody></table></div>`
          : '<p class="db-hint">没有可结算的单。</p>'}
        ${canManage && lines.length ? `<div class="db-settle-bar"><span>${settleBarText(totals)}</span>
          <input class="db-search" data-db-settle-note maxlength="200" placeholder="备注（选填）" aria-label="结算单备注">
          <button type="button" class="primary-btn" data-db-settle ${totals.count && (!activeDraft || totals.count === activeDraft.item_count) ? "" : "disabled"}>生成结算单</button></div>` : ""}
        ${pending}
        <h4>结算单</h4>
        ${history.length ? `<div class="db-history-wrap" data-scroll-region data-scroll-label="结算单"><table class="pb-table db-mini"><thead><tr><th>编号</th><th>计费日期</th><th>单数</th><th>应付合计</th><th>状态</th><th>经办</th><th><span class="sr-only">操作</span></th></tr></thead><tbody>${historyRows}</tbody></table></div>`
          : '<p class="db-hint">还没有结算单。</p>'}
        <p class="db-error" data-db-driver-error role="alert" hidden></p>`;
      const search = $("[data-draft-search]", mainBox);
      if (search) {
        const body = $("[data-db-line]", mainBox).parentElement;
        window.DeliveryDraftSearch(search, body, (row) => lines[Number(row.dataset.dbLine)].tracking_number);
      }
    }

    function driverError(message) {
      const node = $("[data-db-driver-error]", mainBox);
      if (node) { node.hidden = !message; node.textContent = message || ""; } else if (message) boyiNotify(message);
    }
    async function refresh(id = current) {
      await loadDrivers();
      drawList();
      if (id != null) await openDriver(id);
    }

    reloadDriverPanel = async () => {
      lastRefresh = null;
      await refresh();
    };
    $("[data-db-open-drivers]").addEventListener("click", async () => {
      els.drivers.showModal();
      list.innerHTML = '<p class="db-hint">正在读取…</p>';
      await loadDrivers();
      drawList();
      if (current != null) openDriver(current);
    });
    showDisabled.addEventListener("change", drawList);
    list.addEventListener("click", (event) => {
      const button = event.target.closest("[data-db-driver]");
      if (button) openDriver(Number(button.dataset.dbDriver));
    });
    $("[data-db-driver-add]", els.drivers)?.addEventListener("submit", async (event) => {
      event.preventDefault();
      const input = event.target.name;
      const name = input.value.trim();
      if (!name) { input.focus(); return; }
      try {
        const created = await request("/finance/delivery-bills/drivers", { method: "POST", write: true, body: { name, driver_type: event.target.elements.driver_type.value, service_role: event.target.elements.service_role.value } });
        input.value = "";
        drivers = created.drivers || drivers; fillDriverFilter();
        await openDriver(created.id);
      } catch (error) { boyiNotify(error.message); }
    });
    mainBox.addEventListener("change", (event) => {
      if (event.target.matches("[data-db-draft]")) {
        openDriver(current, Number(event.target.value) || null);
        return;
      }
      const box = event.target.closest("[data-db-choose], [data-db-choose-all]");
      if (!box || !candidates) return;
      if (box.dataset.dbChooseAll !== undefined) gridRows().forEach((row) => (box.checked ? chosen.add(row.tracking_number) : chosen.delete(row.tracking_number)));
      else if (box.checked) chosen.add(box.dataset.dbChoose); else chosen.delete(box.dataset.dbChoose);
      const totals = chosenTotals();
      const bar = $(".db-settle-bar span", mainBox);
      if (bar) bar.innerHTML = settleBarText(totals);
      const settle = $("[data-db-settle]", mainBox);
      if (settle) settle.disabled = !totals.count || totals.count !== chosen.size || Boolean(activeDraft && totals.count !== activeDraft.item_count);
      const all = $("[data-db-choose-all]", mainBox);
      if (all) all.checked = gridRows().every((row) => chosen.has(row.tracking_number));
      if (box.dataset.dbChooseAll !== undefined) $$("[data-db-choose]", mainBox).forEach((item) => { item.checked = box.checked; });
    });
    // 编辑过程中保留原始行和版本，保存前不提交，不允许切换司机或直接生成结算单。
    const opened = new Map();
    let gridBusy = false;
    const controls = () => $$("[data-db-grid-tools] button", mainBox);
    function lockGrid(locked) {
      for (const control of $$("button, select, input", els.drivers)) {
        if (control.closest("[data-db-grid-tools], [data-db-cell] input, .bdp")) continue;
        if (locked && !control.disabled) { control.disabled = true; control.dataset.gridLock = ""; }
        else if (!locked && control.hasAttribute("data-grid-lock")) {
          control.disabled = false;
          delete control.dataset.gridLock;
        }
      }
      $("[data-db-grid-tools]", mainBox).hidden = !locked;
    }
    function gridError(message) {
      const node = $("[data-db-grid-error]", mainBox);
      node.textContent = message;
      node.hidden = !message;
    }
    function gridPreview() {
      const edits = new Map();
      let problem = "";
      for (const [cell, original] of opened) {
        const { row, input, reason } = original;
        const field = cell.dataset.dbCell;
        const raw = input.value.trim();
        const date = field === "arrival_date";
        const amount = date ? null : window.DeliveryManual.amount(raw);
        if (row[field] == null && !raw && field !== "extra_fee") continue;
        const invalid = date ? !raw : amount === null;
        const changed = date ? raw !== row[field] : (row[field] == null && field !== "extra_fee") || amount !== units(row[field]);
        if (reason) reason.hidden = amount == null || amount === 0n;
        if (invalid || (reason && !reason.hidden && !reason.value.trim())) {
          problem ||= `${row.tracking_number} ${invalid ? `请检查${editLabels[field]}` : "请填写其他增值费原因"}。`;
          continue;
        }
        if (!changed && !(reason && !reason.hidden && reason.value.trim() !== (row.extra_fee_reason || ""))) continue;
        if (!edits.has(row)) edits.set(row, {});
        edits.get(row)[field] = raw;
        if (reason) edits.get(row).extra_fee_reason = reason.hidden ? "" : reason.value.trim();
      }
      let payable = 0n, toPay = 0n, selected = 0n, selectedToPay = 0n, count = 0, selectedCount = 0;
      const incomplete = (row) => row.manual_pending && (!row.arrival_date || row.delivery_fee == null || row.value_added_total == null);
      const items = [];
      for (const row of gridRows()) {
        const patch = edits.get(row);
        const merged = { ...row, ...patch };
        const sum = units(merged.delivery_fee) + units(merged.value_added_total) + units(merged.extra_fee);
        if (patch) items.push({ tracking_number: row.tracking_number, revision: row.revision, changes: patch });
        if (incomplete(merged)) continue;
        count += 1;
        payable += sum; toPay += units(merged.to_pay_amount);
        if (chosen.has(row.tracking_number)) { selectedCount += 1; selected += sum; selectedToPay += units(merged.to_pay_amount); }
      }
      for (const [cell, { row }] of opened) {
        const merged = { ...row, ...edits.get(row) };
        $("[data-db-line-total]", cell.parentElement).textContent = problem ? "待计算" : incomplete(merged) ? "待填"
          : money(fromUnits(units(merged.delivery_fee) + units(merged.value_added_total) + units(merged.extra_fee)));
      }
      $(".db-cand-head h4", mainBox).textContent = problem ? "可结算金额待计算" :
        `可结算（${count} 单，合计 ${money(fromUnits(payable))} 元，到付 ${money(fromUnits(toPay))} 元）`;
      $(".db-settle-bar span", mainBox).innerHTML = problem ? "待计算" :
        settleBarText({ count: selectedCount, payable: selected, toPay: selectedToPay });
      $("[data-db-grid-count]", mainBox).textContent = `已修改 ${items.length} 单，尚未保存`;
      $("[data-db-grid-save]", mainBox).disabled = gridBusy || !items.length || Boolean(problem);
      gridError(problem);
      return { items, problem, payable, toPay, count };
    }
    function editCell(cell) {
      if (!canManage || draftBusy || gridBusy || !cell || !candidates) return;
      if (opened.has(cell)) { ($(".bdp-trigger", cell) || opened.get(cell).input).focus({ preventScroll: true }); return; }
      const field = cell.dataset.dbCell;
      const row = gridRows()[Number(cell.parentElement.dataset.dbLine)];
      const date = field === "arrival_date";
      const value = row[field] ?? (field === "extra_fee" ? "0" : "");
      if (!opened.size) lockGrid(true);
      cell.insertAdjacentHTML("beforeend", `<input class="db-search" ${date ? 'type="date"' : 'inputmode="decimal"'} aria-label="${esc(row.tracking_number)} ${editLabels[field]}" value="${esc(date || value === "" ? value : weight(value))}">`
        + (field === "extra_fee" ? `<input class="db-search" data-db-reason maxlength="200" placeholder="其他增值费原因" aria-label="其他增值费原因" value="${esc(row.extra_fee_reason || "")}">` : ""));
      const input = $("input", cell);
      opened.set(cell, { row, input, reason: $("[data-db-reason]", cell) });
      cell.addEventListener("input", gridPreview);
      cell.addEventListener("change", gridPreview);
      gridPreview();
      if (date) window.BoyiDatePicker?.enhance(input);
      ($(".bdp-trigger", cell) || input).focus({ preventScroll: true });
      if (!date) input.select();
    }
    mainBox.addEventListener("dblclick", (event) => {
      if (!event.target.closest("button, input")) editCell(event.target.closest("[data-db-cell]"));
    });
    mainBox.addEventListener("click", (event) => {
      if (window.matchMedia("(pointer: coarse)").matches && !event.target.closest("button, input")) editCell(event.target.closest("[data-db-cell]"));
    });
    mainBox.addEventListener("keydown", (event) => {
      const cell = event.target.closest("[data-db-cell]");
      if (!cell || event.isComposing || event.repeat || (event.target.closest("button") &&
        !(event.target.matches(".bdp-trigger") && ["Tab", "Escape"].includes(event.key)))) return;
      if (event.key === "Enter" && event.target === cell) { event.preventDefault(); editCell(cell); return; }
      if (event.key === "Escape" && opened.has(cell) && !gridBusy) {
        event.preventDefault();
        const { row } = opened.get(cell);
        closeEditor(cell, row);
        opened.delete(cell);
        if (opened.size) gridPreview(); else cancelGrid();
        cell.focus({ preventScroll: true });
        return;
      }
      if (!opened.has(cell) || !["Enter", "Tab"].includes(event.key) || gridBusy) return;
      const reason = opened.get(cell).reason;
      if (reason && !reason.hidden && event.target !== reason && !event.shiftKey) {
        event.preventDefault(); reason.focus(); return;
      }
      const target = event.key === "Enter" ? `[data-db-cell="${cell.dataset.dbCell}"]` : "[data-db-cell]";
      const cells = $$(`[data-db-line]:not([hidden]) ${target}`, mainBox);
      const next = cells[cells.indexOf(cell) + (event.shiftKey ? -1 : 1)];
      if (next || event.key === "Enter") {
        event.preventDefault();
        if (next) { next.scrollIntoView({ block: "nearest", inline: "nearest" }); editCell(next); } else $("[data-db-grid-save]", mainBox).focus();
      }
    });
    function closeEditor(cell, row) {
      $$(".bdp, input", cell).forEach((input) => input.remove());
      cell.removeEventListener("input", gridPreview);
      cell.removeEventListener("change", gridPreview);
      $("[data-db-line-total]", cell.parentElement).textContent = row.manual_pending ? "待填" : money(row.payable_total);
    }
    function cancelGrid() {
      for (const [cell, { row }] of opened) closeEditor(cell, row);
      opened.clear();
      lockGrid(false);
      $(".db-cand-head h4", mainBox).textContent = `可结算（${candidates.confirmed.length} 单，合计 ${money(candidates.totals.payable)} 元，到付 ${money(candidates.totals.to_pay)} 元）`;
      $(".db-settle-bar span", mainBox).innerHTML = settleBarText(chosenTotals());
    }
    els.drivers.addEventListener("cancel", (event) => {
      if (opened.size) { event.preventDefault(); if (!gridBusy) cancelGrid(); }
    });
    async function saveGrid() {
      if (gridBusy || !opened.size) return;
      const { items, problem, payable, toPay, count } = gridPreview();
      if (problem || !items.length) return;
      const id = current;
      const scope = activeDraft ? { draft_id: activeDraft.id, draft_revision: activeDraft.revision } : {};
      gridBusy = true;
      controls().forEach((button) => { button.disabled = true; });
      const table = $("[data-db-line]", mainBox).closest("table");
      table.inert = true;
      try {
        if (!await boyiAsk(`保存 ${items.length} 单修改？其中资料齐全的手工单将确认。当前可结算 ${count} 单，应付共 ${money(fromUnits(payable))} 元，到付共 ${money(fromUnits(toPay))} 元。只修改司机结算记录，不回写融辉。`, { ok: "保存修改" })) return;
        const result = await request("/finance/delivery-bills/driver-edits", { method: "POST", write: true, body: { driver_id: id, ...scope, items } });
        if (result.updated !== items.length) throw new Error("保存单数不符，请重新打开草稿核对。");
        // 保存后保留原有行、顺序、选择与滚动位置，用服务端复算的应付回填。
        const updated = new Map(result.changes?.map((line) => [line.tracking_number, line]));
        const lines = gridRows();
        const indexes = new Map(lines.map((row, index) => [row.tracking_number, index]));
        if (updated.size !== items.length || items.some(({ tracking_number }) => !updated.has(tracking_number)))
          throw new Error("保存结果明细不完整，请重新打开草稿核对。");
        cancelGrid();
        for (const { tracking_number, changes } of items) {
          const index = indexes.get(tracking_number);
          const row = lines[index];
          const confirmed = updated.get(tracking_number);
          Object.assign(row, changes);
          row.revision++;
          if (changes.arrival_date) row.date_source = "manual";
          row.payable_total = confirmed.payable_total;
          row.manual_pending = row.payable_total == null;
          const line = $(`[data-db-line="${index}"]`, mainBox);
          for (const cell of $$("[data-db-cell]", line)) {
            if (cell.dataset.dbCell in changes) cell.outerHTML = gridCell(row, cell.dataset.dbCell);
          }
          $("[data-db-line-total]", line).textContent = row.manual_pending ? "待填" : money(row.payable_total);
          if (row.entry_source === "manual" && !row.manual_pending) {
            const badge = $(".db-badge", line);
            if (badge) { badge.textContent = "手工单"; badge.removeAttribute("data-tone"); }
            chosen.add(tracking_number);
            $("[data-db-choose]", line).checked = true;
          }
        }
        if (activeDraft) activeDraft.revision++;
        candidates.ordered = lines;
        candidates.confirmed = lines.filter((row) => !row.manual_pending);
        candidates.manual_pending = lines.filter((row) => row.manual_pending);
        candidates.totals = { count: candidates.confirmed.length,
          payable: fromUnits(candidates.confirmed.reduce((sum, row) => sum + units(row.payable_total), 0n)),
          to_pay: fromUnits(candidates.confirmed.reduce((sum, row) => sum + units(row.to_pay_amount), 0n)) };
        cancelGrid();
        const pending = candidates.manual_pending.length;
        $(".db-grid-slot > .db-hint", mainBox).textContent = (pending ? `待填 ${pending} 单。` : "") + "双击或按回车修改，Tab 切换，改完统一保存。";
        const totals = chosenTotals();
        $("[data-db-settle]", mainBox).disabled = !totals.count || totals.count !== chosen.size || Boolean(activeDraft && totals.count !== activeDraft.item_count);
        $("[data-db-choose-all]", mainBox).checked = lines.every((row) => chosen.has(row.tracking_number));
        lastRefresh = null;
        tell(`已保存 ${items.length} 单修改。`);
        await loadDrivers();
        drawList();
      } catch (error) { gridError(error.message); }
      finally { gridBusy = false; table.inert = false; controls().forEach((button) => { button.disabled = false; }); }
    }
    // 导出重新读取已保存的结算行。搜索和勾选不改变导出范围，也不触发确认或结算。
    async function exportDraft(button, driver) {
      const readId = driverRead;
      const draft = activeDraft;
      const count = gridRows().length;
      const query = candidateQuery(current, draft?.id);
      const url = "/finance/delivery-bills/driver-settlements/candidates?";
      const name = `司机结算草稿_${driver.name}_${draft?.name || "未分组运单"}`.replace(/[\\/:*?"<>|]/g, "_");
      const stillOpen = () => readId === driverRead && els.drivers.open && !opened.size;
      driverError("");
      window.BoyiFeedback.buttonBusy(button, true, "导出中…");
      try {
        if (button.dataset.dbDraftExport === "xlsx") {
          query.set("export", "xlsx");
          query.set("item_count", String(count));
          if (draft) query.set("draft_revision", String(draft.revision));
          const response = await fetch(url + query, { credentials: "same-origin", headers: { "X-Requested-With": "XMLHttpRequest" } });
          if (!response.ok || !response.headers.get("Content-Type")?.includes("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")) {
            const error = await response.json().catch(() => ({}));
            throw new Error(error.message || "未取得 Excel 文件，请重新打开草稿后重试。");
          }
          const blob = await response.blob();
          if (!stillOpen()) return;
          if (!blob.size) throw new Error("Excel 文件为空，请重试。");
          const link = document.createElement("a");
          link.href = URL.createObjectURL(blob);
          link.download = name + "_含融辉明细.xlsx";
          link.click();
          setTimeout(() => URL.revokeObjectURL(link.href), 10000);
        } else {
          const data = await request(url + query);
          if (!stillOpen()) return;
          const latest = data.drafts?.find((item) => item.id === draft?.id);
          if (data.driver?.id !== driver.id || gridRows(data).length !== count ||
              (draft && (latest?.revision !== draft.revision || latest.item_count !== count))) {
            throw new Error("结算列表已变化，请重新打开核对后导出。");
          }
          await window.BoyiTablePdf.download(window.BoyiDeliverySettlementPdf.draftSpec(data, latest), name + ".pdf");
        }
        if (stillOpen()) tell(`已导出 ${count} 单，未生成正式结算单。`);
      } catch (error) {
        if (!stillOpen()) return;
        const message = error instanceof TypeError ? "导出失败，请检查网络并重新打开草稿。" : error.message;
        driverError(message);
        tell(message, "error");
      } finally {
        window.BoyiFeedback.buttonBusy(button, false);
        if (opened.size && button.isConnected) { button.disabled = true; button.dataset.gridLock = ""; }
      }
    }
    async function changeDraft(action, button) {
      if (draftBusy || !canManage || !candidates) return;
      const id = current;
      const target = action === "add"
        ? candidates.drafts.find((d) => d.id === Number($("[data-db-add-to]", mainBox).value))
        : activeDraft;
      const body = { driver_id: id, action: action === "save" ? "create" : action };
      if (body.action !== "create") {
        if (!target) { driverError("请选择要追加的草稿。"); return; }
        Object.assign(body, { draft_id: target.id, expected_revision: target.revision });
      }
      if (["save", "add", "remove"].includes(action)) {
        body.items = gridRows().filter((r) => chosen.has(r.tracking_number))
          .map(({ tracking_number, revision }) => ({ tracking_number, revision }));
        if (!body.items.length) { driverError("请先勾选运单。"); return; }
      }
      draftBusy = true;
      try {
        if (action === "extra") {
          const row = candidates.confirmed.find((r) => r.tracking_number === button.dataset.code);
          const amount = await window.BoyiFeedback.prompt(`修改 ${row.tracking_number} 的其他增值费，填 0 可清除。`,
            { label: "其他增值费（元）", value: row.extra_fee, required: true, ok: "下一步" });
          if (amount === null) return;
          if (!/^\d+(\.\d{1,4})?$/.test(amount)) { driverError("请填非负金额，最多四位小数。"); return; }
          const reason = /^0+(\.0+)?$/.test(amount) ? "" : await window.BoyiFeedback.prompt("填写其他增值费原因",
            { label: "原因", value: row.extra_fee_reason || "", required: true, maxLength: 200, ok: "下一步" });
          if (reason === null || !await boyiAsk(`将 ${row.tracking_number} 的其他增值费从 ${row.extra_fee} 元改为 ${amount} 元？应付合计会同步更新。`)) return;
          Object.assign(body, { amount, reason, items: [{ tracking_number: row.tracking_number, revision: row.revision }] });
        } else if (["create", "rename"].includes(body.action)) {
          const rename = action === "rename";
          const name = await window.BoyiFeedback.prompt(rename ? "重命名结算草稿" : body.items
            ? `将所选 ${body.items.length} 单保存为新草稿` : "新建空白结算草稿",
          { label: "草稿名称", value: rename ? target.name : "", required: true, maxLength: 60, ok: "保存" });
          if (!name?.trim()) return;
          body.name = name.trim();
        } else {
          const question = action === "delete" ? `删除草稿「${target.name}」？${target.item_count} 单将回到未分组，保留司机和确认金额。`
            : action === "remove" ? `将所选 ${body.items.length} 单移出「${target.name}」？运单和确认金额都会保留。`
            : `将所选 ${body.items.length} 单加入「${target.name}」？`;
          if (!await boyiAsk(question)) return;
        }
        window.BoyiFeedback.buttonBusy(button, true);
        const result = await request("/finance/delivery-bills/driver-drafts", { method: "POST", write: true, body });
        if (action === "extra") await loadDrivers();
        if (id !== current || !els.drivers.open) return;
        tell(action === "delete" ? "草稿已删除，原单已回到未分组。" : `草稿「${result.name}」已保存，共 ${result.item_count} 单。`);
        lastRefresh = null;
        await openDriver(id, action === "delete" ? null : result.id);
      } finally {
        draftBusy = false;
        window.BoyiFeedback.buttonBusy(button, false);
      }
    }
    mainBox.addEventListener("click", async (event) => {
      const button = event.target.closest("button");
      if (!button || current == null) return;
      const driver = drivers.find((item) => item.id === current);
      try {
        if (draftBusy) return;
        if (button.matches("[data-db-grid-save]")) { await saveGrid(); return; }
        if (button.matches("[data-db-grid-cancel]")) { if (!gridBusy) cancelGrid(); return; }
        if (opened.size) return;
        if (button.dataset.dbDraftExport) { await exportDraft(button, driver || candidates.driver); return; }
        if (button.matches("[data-db-reprice]")) {
          await previewReprice(current);
        } else if (button.matches("[data-db-driver-profile]")) {
          const result = await window.DeliveryManual.createDriver({ driver, request });
          if (result) await refresh(driver.id);
        } else if (button.matches("[data-db-manual-batch]")) {
          openCodes(driver, activeDraft);
        } else if (button.matches("[data-db-manual]")) {
          draftBusy = true;
          try {
            const saved = await window.DeliveryManual.add({ driver, draft: activeDraft, request });
            if (saved && current === driver.id && els.drivers.open) {
              tell(`${saved.tracking_number} 已存入，手工单应付 ${money(saved.payable_total)} 元。`);
              range.start = ""; range.end = ""; lastRefresh = null;
              await refresh();
            }
          } finally { draftBusy = false; }
        } else if (button.dataset.dbDraftAction) {
          await changeDraft(button.dataset.dbDraftAction, button);
        } else if (button.matches("[data-db-cand-apply]")) {
          range.start = $("[data-db-cand-start]", mainBox).value; range.end = $("[data-db-cand-end]", mainBox).value;
          await openDriver(current);
        } else if (button.matches("[data-db-driver-rules]")) {
          openRules(String(current));
        } else if (button.matches("[data-db-driver-rename]")) {
          const name = await window.BoyiFeedback.prompt(`给司机“${driver?.name || ""}”改名`, { label: "司机的新名字", value: driver?.name || "", required: true, maxLength: 40, ok: "改名" });
          if (!name || name === driver?.name) return;
          await request(`/finance/delivery-bills/drivers/${current}`, { method: "POST", write: true, body: { name: name.trim(), expected_revision: driver.revision } });
          await refresh();
        } else if (button.matches("[data-db-driver-status]")) {
          const disable = driver.status === "active";
          if (disable && !await boyiAsk(`停用司机“${driver.name}”？停用后不能再分新单，已分的单和结算单不受影响。`)) return;
          await request(`/finance/delivery-bills/drivers/${current}`, { method: "POST", write: true, body: { status: disable ? "disabled" : "active", expected_revision: driver.revision } });
          await refresh();
        } else if (button.matches("[data-db-refresh-amounts]")) {
          // 刷新金额（2026-12-03）：先保存后补申请的增值费等，按融辉最新数据重算所选单（已进结算单的不动）。
          const codes = candidates.confirmed.filter((row) => chosen.has(row.tracking_number)).map((row) => row.tracking_number);
          if (!codes.length) { driverError("先勾选要刷新的单。"); return; }
          window.BoyiFeedback?.buttonBusy(button, true);
          try {
            const result = await window.DeliveryRefresh.run(codes, (url, body) => request(url, { method: "POST", write: true, body }));
            lastRefresh = { driver: current, result };
            tell(window.DeliveryRefresh.summary(result), result.failed ? "info" : "success");
            await refresh();
          } finally { window.BoyiFeedback?.buttonBusy(button, false); }
        } else if (button.matches("[data-db-settle]")) {
          const rows = candidates.confirmed.filter((row) => chosen.has(row.tracking_number));
          const totals = chosenTotals();
          if (activeDraft && rows.length !== activeDraft.item_count) { driverError("请勾选整份草稿，或先移出暂不结算的运单。"); return; }
          const scope = activeDraft ? { draft_id: activeDraft.id, draft_revision: activeDraft.revision } : {};
          if (!rows.length || !await boyiAsk(`给“${driver.name}”${activeDraft ? `的草稿「${activeDraft.name}」` : ""}生成结算单：${totals.count} 单，应付 ${money(fromUnits(totals.payable))} 元？\n生成后运单锁定。未付款、未入账时，超级管理员可退回草稿修改。`)) return;
          button.disabled = true;
          const note = $("[data-db-settle-note]", mainBox).value.trim();
          const result = await request("/finance/delivery-bills/driver-settlements", { method: "POST", write: true,
            body: { driver_id: driver.id, ...scope, items: rows.map((row) => ({ tracking_number: row.tracking_number, revision: row.revision })), note: note || null } });
          if (driver.id !== current) return;
          activeDraft = null; lastRefresh = null;
          tell(`已生成结算单 #${result.id}：${result.item_count} 单，应付 ${money(result.payable_total)} 元`);
          await refresh();
          showSettlement(result.id);
        } else if (button.matches("[data-db-settlement-view]")) {
          await showSettlement(Number(button.dataset.dbSettlementView));
        } else if (button.matches("[data-db-settlement-edit]")) {
          const id = button.dataset.dbSettlementEdit;
          if (!await boyiAsk(`将未付款结算单 #${id} 退回草稿？原单作废并保留明细，所有运单和确认金额都转入同一司机的草稿。修改后重新生成，会使用新编号。`, { ok: "退回草稿", tone: "danger" })) return;
          button.disabled = true;
          const result = await request(`/finance/delivery-bills/driver-settlements/${id}/edit`, {
            method: "POST", write: true, body: { expected_revision: Number(button.dataset.revision) } });
          tell(`已将 #${id} 的 ${result.released} 单退回草稿，核对后请重新生成结算单。`);
          await loadDrivers();
          if (current === driver.id && els.drivers.open) await openDriver(driver.id, result.draft_id);
        } else if (button.matches("[data-db-settlement-paid]")) {
          location.assign("/modules/finance?driver_payment=delivery&source_id=" + button.dataset.dbSettlementPaid + "#imports");
        } else if (button.matches("[data-db-settlement-void]")) {
          if (!await boyiAsk(`作废结算单 #${button.dataset.dbSettlementVoid}？作废后里面的单回到“可结算”，可以撤销确认或改分配；结算单记录保留。`)) return;
          await request(`/finance/delivery-bills/driver-settlements/${button.dataset.dbSettlementVoid}/void`, { method: "POST", write: true, body: { expected_revision: Number(button.dataset.revision) } });
          await refresh();
        }
      } catch (error) { driverError(error.message); button.disabled = false; }
    });

    // 一张结算单的明细（结算当时的快照），可导出 CSV 与 PDF（派件运费结算单，2026-12-03）。
    // 到付是司机代收的到付款，只列出、不进应付，是否抵扣由人工决定；迁移 099 之前生成的结算单没有记录到付。
    const toPayText = (value) => (value == null ? "未记录" : money(value));
    async function showSettlement(id) {
      const data = await request(`/finance/delivery-bills/driver-settlements/${id}`);
      const [label] = SETTLEMENT[data.status] || [data.status];
      $("[data-db-list-title]", els.list).textContent = `结算单 #${data.id} · ${data.driver_name} · ${label}`;
      $("[data-db-list-body]", els.list).innerHTML = `
        <dl class="db-facts"><div><dt>计费日期</dt><dd><span class="db-date">${esc(data.arrival_from)}</span> 至 <span class="db-date">${esc(data.arrival_to)}</span></dd></div>
          <div><dt>单数</dt><dd>${data.item_count}</dd></div>
          <div><dt>派送费 / 增值费 / 其他增值费</dt><dd>${esc(money(data.delivery_total))} / ${esc(money(data.value_added_total))} / ${esc(money(data.extra_fee_total ?? 0))}</dd></div>
          <div><dt>应付合计</dt><dd><b>${esc(money(data.payable_total))}</b></dd></div>
          <div><dt>到付（只列出，不进应付）</dt><dd>${esc(toPayText(data.to_pay_total))}</dd></div>
          <div><dt>生成</dt><dd>${esc(data.created_by)} ${esc(data.created_at || "")}</dd></div>
          ${data.note ? `<div><dt>备注</dt><dd>${esc(data.note)}</dd></div>` : ""}</dl>
        <p class="db-settlement-exports"><button type="button" class="ghost-btn" data-db-settlement-pdf>导出 PDF 结算单</button>
          <button type="button" class="ghost-btn" data-db-settlement-export>导出 CSV</button></p>
        <table class="pb-table db-mini"><thead><tr><th>单号</th><th>计费日期</th><th>件数</th><th>结算重量</th><th>派送费</th><th>增值费</th><th>其他增值费</th><th>应付合计</th><th>到付</th></tr></thead><tbody>
        ${data.lines.map((line) => `<tr><td>${esc(line.tracking_number)}</td><td>${esc(line.arrival_date)}<small class="db-sub">${esc(dateSource(line))}</small></td><td class="num">${esc(line.pieces ?? "—")}</td>
          <td class="num">${esc(weight(line.settlement_weight))} kg</td>${amountCell(line.delivery_fee)}${amountCell(line.value_added_total)}<td class="num">${esc(money(line.extra_fee ?? 0))}${line.extra_fee_reason ? `<small class="db-sub">${esc(line.extra_fee_reason)}</small>` : ""}</td>${amountCell(line.payable_total)}<td class="num">${esc(toPayText(line.to_pay_amount))}</td></tr>`).join("")}</tbody></table>`;
      $("[data-db-settlement-export]", els.list).onclick = () => downloadCsv(
        `司机结算单_${data.id}_${data.driver_name}.csv`,
        ["单号", "计费日期", "日期来源", "件数", "结算重量", "派送费", "增值费", "其他增值费", "其他增值费原因", "应付合计", "到付", "确认人"],
        [...data.lines.map((line) => [line.tracking_number, line.arrival_date, dateSource(line), line.pieces ?? "", weight(line.settlement_weight),
          line.delivery_fee == null ? "" : money(line.delivery_fee), money(line.value_added_total), money(line.extra_fee ?? 0),
          line.extra_fee_reason || "", money(line.payable_total), toPayText(line.to_pay_amount), line.confirmed_by || ""]),
        ["合计", "", "", "", "", money(data.delivery_total), money(data.value_added_total), money(data.extra_fee_total ?? 0), "",
          money(data.payable_total), toPayText(data.to_pay_total), ""]]);
      $("[data-db-settlement-pdf]", els.list).onclick = async (event) => {
        const button = event.currentTarget;
        window.BoyiFeedback?.buttonBusy(button, true);
        try {
          await window.BoyiDeliverySettlementPdf.download(data);
          window.BoyiFeedback?.toast?.("PDF 已生成", { tone: "success" });
        } catch (error) {
          boyiNotify(`PDF 没能生成：${error?.message || error}`);
        } finally {
          window.BoyiFeedback?.buttonBusy(button, false);
        }
      };
      if (!els.list.open) els.list.showModal();
    }
  }

  // -- 设置（超级管理员） ---------------------------------------------------------------------------------
  if (els.settings) {
    const form = $("[data-db-settings-form]", els.settings);
    const error = $("[data-db-settings-error]", els.settings);
    let revision = null;
    $("[data-db-open-settings]").addEventListener("click", async () => {
      error.hidden = true;
      els.settings.showModal();
      try {
        const data = await request("/finance/delivery-bills/settings");
        revision = data.revision;
        form.include_types.value = data.include_types.join("\n");
        form.exclude_types.value = data.exclude_types.join("\n");
        form.value_added_types.value = data.value_added_types.join("\n");
        form.no_fee_methods.value = data.no_fee_methods.join("\n");
      } catch (failure) { error.hidden = false; error.textContent = failure.message; }
    });
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const lines = (value) => value.split("\n").map((item) => item.trim()).filter(Boolean);
      try {
        await request("/finance/delivery-bills/settings", { method: "POST", write: true, body: {
          include_types: lines(form.include_types.value),
          exclude_types: lines(form.exclude_types.value), value_added_types: lines(form.value_added_types.value),
          no_fee_methods: lines(form.no_fee_methods.value), expected_revision: revision } });
        els.settings.close();
        tell("设置已保存，请重新查询账单。");
      } catch (failure) { error.hidden = false; error.textContent = failure.message; }
    });
  }


  // -- 批量单号（2026-11-29）-------------------------------------------------------------------------------
  // 粘贴或上传 Excel/CSV/TXT；文件内容先放进文本框让人看得到再查询。单号只认字母、数字、连字符，至少 4 位且含数字。
  const MAX_CODES = 5000;
  const codesInput = $("[data-db-codes-input]");
  const codesCount = $("[data-db-codes-count]");
  const codesError = $("[data-db-codes-error]");
  const codesApply = $("[data-db-codes-apply]");
  function parseCodes(text) {
    const found = []; const seen = new Set(); let ignored = 0;
    for (const raw of String(text || "").split(/[\s,，;；、|]+/)) {
      const token = raw.replace(/^['"‘’“”]+|['"‘’“”]+$/g, "").trim().toUpperCase();
      if (!token) continue;
      if (!/^[A-Z0-9][A-Z0-9-]{3,63}$/.test(token) || !/\d/.test(token)) { ignored += 1; continue; }
      if (!seen.has(token)) { seen.add(token); found.push(token); }
    }
    return { found, ignored };
  }
  const pricing = $("[data-db-pricing]");
  const manualDriver = $("[data-db-manual-driver]");
  let manualDraft = null;
  function syncPricing() {
    if (!pricing) return;
    const manual = pricing.value === "manual";
    $("[data-db-manual-target]").hidden = !manual;
    const hint = $("[data-db-manual-hint]");
    hint.hidden = !manual;
    hint.textContent = (manualDraft ? `将加入草稿「${manualDraft.name}」。` : "") + "只查融辉实结，存入后在司机结算表里双击填写派送费和增值费。";
    codesApply.textContent = manual ? "查询并核对单号" : "按这些单号查询";
  }
  function openCodes(driver = null, draft = null) {
    manualDraft = draft;
    if (pricing) {
      pricing.value = driver ? "manual" : "auto";
      pricing.disabled = Boolean(driver);
      manualDriver.replaceChildren(new Option("请选择司机", ""),
        ...drivers.filter(deliveryDriver).map((d) => new Option(driverLabel(d), String(d.id))),
        new Option("＋ 新司机…", "new"));
      manualDriver.value = String(driver?.id || "");
      manualDriver.disabled = Boolean(driver);
      syncPricing();
    }
    codesInput.value = driver ? "" : codes ? codes.join("\n") : codesInput.value;
    codesError.hidden = true;
    syncCodes();
    els.codes.showModal();
    codesInput.focus();
  }
  pricing?.addEventListener("change", syncPricing);
  manualDriver?.addEventListener("change", async () => {
    if (manualDriver.value !== "new") return;
    manualDriver.value = "";
    const result = await window.DeliveryManual.createDriver({ request, role: "delivery" });
    if (!result) return;
    drivers = result.drivers;
    fillDriverFilter();
    const driver = drivers.find((d) => d.id === result.id && deliveryDriver(d));
    if (driver) manualDriver.add(new Option(driverLabel(driver), String(driver.id), true, true));
  });
  async function storeCodes(found) {
    const driver = drivers.find((d) => String(d.id) === manualDriver.value && deliveryDriver(d));
    if (!driver) { codesError.hidden = false; codesError.textContent = "请选择可派件的司机。"; return; }
    const draft = manualDraft;
    els.codes.inert = true;
    const stopCancel = (event) => event.preventDefault();
    els.codes.addEventListener("cancel", stopCancel);
    try {
      const data = await window.DeliveryManual.query(request, found, driver.id);
      const duplicates = data.manual_rows.filter((r) => r.item_revision != null);
      if (duplicates.length) throw new Error(`${duplicates.length} 单已有记录（${duplicates.slice(0, 6).map((r) => r.tracking_number).join("、")}），请移除后重试，未存入任何运单。`);
      const missing = data.manual_rows.filter((row) => row.ronghui_amount == null).length;
      const missingDate = data.manual_rows.filter((row) => !row.arrival_date).length;
      if (!await boyiAsk(`为${driver.name}存入 ${found.length} 单${draft ? "到草稿「" + draft.name + "」" : "到未分组运单"}？其中 ${missing} 单无派送结算，${missingDate} 单待填日期。\n派费和增值费均待填，核对并保存后才计入结算。`, { ok: "存入待填单" })) return;
      await window.DeliveryManual.store(request, driver, draft, data, found.map((tracking_number) => ({ tracking_number, changes: {} })));
      els.codes.close();
      codesInput.value = "";
      await openManualDriver(driver.id, draft?.id || null);
      tell(`已存入 ${found.length} 单，请双击填写派送费和增值费。`);
    } catch (error) { codesError.hidden = false; codesError.textContent = error.message; }
    finally { els.codes.removeEventListener("cancel", stopCancel); els.codes.inert = false; }
  }
  function syncCodes() {
    const { found, ignored } = parseCodes(codesInput.value);
    const over = found.length > MAX_CODES;
    codesCount.textContent = found.length
      ? `识别到 ${found.length} 个单号（已去重）${ignored ? `，忽略 ${ignored} 个不像单号的内容（如表头）` : ""}。`
      : (ignored ? `没有识别到单号，忽略了 ${ignored} 个不像单号的内容。` : "还没有单号。");
    codesError.hidden = !over;
    codesError.textContent = over ? `一次最多 ${MAX_CODES} 个单号，请分批查询。` : "";
    codesApply.disabled = !found.length || over;
    return found;
  }
  function showCodesChip() {
    els.codesChip.hidden = !codes;
    $("[data-db-codes-text]").innerHTML = codes ? `按上传的 <b>${codes.length}</b> 个单号查询，不受上方日期限制` : "";
    syncDates();
    $$("[data-db-open-codes]").forEach((button) => button.classList.toggle("is-active", Boolean(codes)));
  }
  // 表格（CSV/Excel）取哪一列：前 5 行里有含“单号”的表头就取那一列（表头以下），否则取第一列。
  function pickColumn(rows) {
    for (let index = 0; index < Math.min(rows.length, 5); index += 1) {
      const column = rows[index].findIndex((cell) => /单号/.test(String(cell || "")));
      if (column >= 0) return rows.slice(index + 1).map((row) => row[column]);
    }
    return rows.map((row) => row[0]);
  }
  function decodeText(buffer) {
    try { return new TextDecoder("utf-8", { fatal: true }).decode(buffer).replace(/^﻿/, ""); }
    catch (_) { return new TextDecoder("gbk").decode(buffer); } // Excel 另存的 CSV 常是 GBK
  }
  function csvRows(text) {
    return text.split(/\r?\n/).map((line) => line.split(/[,\t]/).map((cell) => cell.trim().replace(/^="?|^"|"$/g, "")));
  }
  // 最小的 .xlsx 读取：zip 目录 → 第一个工作表 + 共享字符串（浏览器自带 DecompressionStream 解压）。
  async function xlsxRows(buffer) {
    const bytes = new Uint8Array(buffer); const view = new DataView(buffer);
    let end = -1;
    for (let i = bytes.length - 22; i >= Math.max(0, bytes.length - 65557); i -= 1) if (view.getUint32(i, true) === 0x06054b50) { end = i; break; }
    if (end < 0) throw new Error("文件不是有效的 Excel（.xlsx）文件。旧版 .xls 请另存为 .xlsx 或 CSV。");
    const entries = new Map();
    let pos = view.getUint32(end + 16, true);
    for (let n = view.getUint16(end + 10, true); n > 0 && view.getUint32(pos, true) === 0x02014b50; n -= 1) {
      const nameLength = view.getUint16(pos + 28, true);
      entries.set(new TextDecoder().decode(bytes.subarray(pos + 46, pos + 46 + nameLength)),
        { method: view.getUint16(pos + 10, true), size: view.getUint32(pos + 20, true), offset: view.getUint32(pos + 42, true) });
      pos += 46 + nameLength + view.getUint16(pos + 30, true) + view.getUint16(pos + 32, true);
    }
    async function xml(name) {
      const entry = entries.get(name);
      if (!entry) return null;
      const start = entry.offset + 30 + view.getUint16(entry.offset + 26, true) + view.getUint16(entry.offset + 28, true);
      const data = bytes.subarray(start, start + entry.size);
      let text;
      if (entry.method === 0) text = new TextDecoder().decode(data);
      else if (entry.method === 8 && typeof DecompressionStream !== "undefined") {
        text = await new Response(new Blob([data]).stream().pipeThrough(new DecompressionStream("deflate-raw"))).text();
      } else throw new Error("这个浏览器读不了这个 Excel 文件，请把单号那一列复制后粘贴进来。");
      return new DOMParser().parseFromString(text, "application/xml");
    }
    const tags = (doc, name) => (doc ? [...doc.getElementsByTagNameNS("*", name)] : []);
    let sheet = "xl/worksheets/sheet1.xml";
    const firstSheet = tags(await xml("xl/workbook.xml"), "sheet")[0];
    const relId = firstSheet && [...firstSheet.attributes].find((attr) => attr.localName === "id")?.value;
    const rel = relId && tags(await xml("xl/_rels/workbook.xml.rels"), "Relationship").find((item) => item.getAttribute("Id") === relId);
    if (rel) { const target = rel.getAttribute("Target") || ""; sheet = target.startsWith("/") ? target.slice(1) : `xl/${target}`; }
    const shared = tags(await xml("xl/sharedStrings.xml"), "si").map((si) => tags(si, "t").map((t) => t.textContent).join(""));
    const doc = await xml(sheet);
    if (!doc) throw new Error("Excel 文件里没有找到工作表。");
    const rows = [];
    for (const cell of tags(doc, "c")) {
      const ref = /^([A-Z]+)(\d+)$/.exec(cell.getAttribute("r") || "");
      const value = tags(cell, "v")[0]?.textContent ?? "";
      const type = cell.getAttribute("t");
      let text = type === "s" ? shared[Number(value)] ?? "" : type === "inlineStr" ? tags(cell, "t").map((t) => t.textContent).join("") : value;
      if (!type && /^\d+(\.\d+)?E\+\d+$/i.test(text) && Number(text) < Number.MAX_SAFE_INTEGER) text = Number(text).toFixed(0);
      const rowIndex = ref ? Number(ref[2]) - 1 : rows.length;
      const column = ref ? [...ref[1]].reduce((sum, char) => sum * 26 + char.charCodeAt(0) - 64, 0) - 1 : 0;
      (rows[rowIndex] ||= [])[column] = text;
    }
    return rows.filter(Boolean);
  }
  async function readCodesFile(file) {
    if (file.size > 10 * 1024 * 1024) throw new Error("文件太大（超过 10MB），请只保留单号那一列。");
    const buffer = await file.arrayBuffer();
    const name = file.name.toLowerCase();
    if (name.endsWith(".xlsx")) return pickColumn(await xlsxRows(buffer));
    if (name.endsWith(".xls")) throw new Error("旧版 .xls 读不了，请另存为 .xlsx 或 CSV，或直接复制粘贴单号。");
    const text = decodeText(buffer);
    return name.endsWith(".csv") ? pickColumn(csvRows(text)) : [text];
  }
  if (els.codes) {
    $$("[data-db-open-codes]").forEach((button) => button.addEventListener("click", () => openCodes()));
    codesInput.addEventListener("input", syncCodes);
    $("[data-db-codes-file]").addEventListener("change", async (event) => {
      const file = event.target.files?.[0];
      if (!file) return;
      try {
        const values = await readCodesFile(file);
        codesInput.value = values.filter((value) => value != null && String(value).trim()).join("\n");
        syncCodes();
        say(`已读取文件 ${file.name}`);
      } catch (error) {
        codesError.hidden = false;
        codesError.textContent = error.message || "文件读取失败。";
      } finally { event.target.value = ""; }
    });
    $("[data-db-codes-empty]").addEventListener("click", () => { codesInput.value = ""; syncCodes(); codesInput.focus(); });
    codesApply.addEventListener("click", () => {
      const found = syncCodes();
      if (!found.length || found.length > MAX_CODES) return;
      if (pricing?.value === "manual") { storeCodes(found); return; }
      codes = found;
      els.codes.close();
      showCodesChip();
      load();
    });
    $("[data-db-codes-clear]").addEventListener("click", () => {
      codes = null;
      codesInput.value = "";
      showCodesChip();
      if (bill) load(); else say("已清除上传的单号");
    });
  }

  // -- export ----------------------------------------------------------------------------------------------
  els.exportBtn.addEventListener("click", () => {
    const rows = visibleRows();
    const header = ["单号", "计费日期", "日期来源", "货物", "配送方式", "件数", "结算重量", "融辉结算金额", "派送费", "增值费", "其他增值费", "其他增值费原因", "其他收入", "到付", "应付合计", "差额", "司机", "状态", "确认人"];
    const cells = rows.map((row) => [row.tracking_number, row.arrival_date, dateSource(row), row.goods_name, row.delivery_method, row.pieces ?? "",
      weight(row.settlement_weight), money(row.ronghui_amount), row.delivery_fee == null ? "" : money(row.delivery_fee),
      money(row.value_added_total), money(row.extra_fee ?? 0), row.extra_fee_reason || "", money(row.other_income), row.to_pay_amount == null ? "" : money(row.to_pay_amount), row.payable_total == null ? "" : money(row.payable_total),
      row.difference == null ? "" : money(row.difference), row.driver_name || "", STATUS[row.status], row.confirmed_by || ""]);
    downloadCsv(`派件账单_${bill.start}_${bill.end}${bill.codes ? "_上传单号" : ""}.csv`, header, cells);
  });
  function downloadCsv(name, header, cells) {
    const csv = [header, ...cells].map((line) => line.map((value) => `"${String(value ?? "").replace(/"/g, '""')}"`).join(",")).join("\r\n");
    const link = document.createElement("a");
    link.href = URL.createObjectURL(new Blob(["﻿" + csv], { type: "text/csv;charset=utf-8" }));
    link.download = name;
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  }
})();
