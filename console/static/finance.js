(() => {
  "use strict";
  const main = document.querySelector(".main-content:not([hidden])") || document;
  const root = main.querySelector("[data-finance-ledger]");
  if (!root || root.dataset.initialized) return;
  root.dataset.initialized = "true";
  const requestPage = window.ConsoleUI?.pageRequest ? window.ConsoleUI.pageRequest() : window.fetch.bind(window);
  const fetch = (url, options = {}) => {
    if (!url.startsWith("/finance/")) return requestPage(url, options);
    if (!options.signal) options = {...options, signal: AbortSignal.timeout(90000)};
    // 管理账套人员的写请求由路径明确定位账套，服务端另验超级管理员。
    if (url === "/finance/books" || /^\/finance\/books\/[1-9]\d*\/members$/.test(url)) return requestPage(url, options);
    if (!root.dataset.bookId) throw new Error("请选择可用账套。");
    const headers = new Headers(options.headers || {});
    headers.set("X-Finance-Book", root.dataset.bookId);
    return requestPage(url, {...options, headers});
  };
  const originalWrite = root.dataset.canManage === "true";
  const originalAdmin = root.dataset.superAdmin === "true";
  let canManage = originalWrite;
  let superAdmin = originalAdmin;
  const dirtyChecks = new Set();
  const dirtyForms = new Set();
  const isDirty = () => dirtyForms.size > 0 || [...dirtyChecks].some(check => check());
  const trackEdits = check => dirtyChecks.add(check);
  function protectDialog(dialog, busy = () => false) {
    const changed = event => {
      if (dialog.open && !event.target.disabled && event.target.matches("input, select, textarea")) dirtyForms.add(dialog);
    };
    dialog.addEventListener("input", changed);
    dialog.addEventListener("change", changed);
    const dismiss = async () => {
      if (busy() || !dialog.open) return;
      if (!dirtyForms.has(dialog) || await window.boyiAsk("尚有未保存的内容，确定放弃并关闭？")) dialog.close();
    };
    dialog.addEventListener("cancel", event => { event.preventDefault(); dismiss(); });
    dialog.addEventListener("close", () => dirtyForms.delete(dialog));
    return dismiss;
  }
  let leaving = false;
  const beforeUnload = event => {
    if (!leaving && isDirty()) { event.preventDefault(); event.returnValue = ""; }
  };
  let approvedClose;
  const guardTabClose = async event => {
    const close = event.target.closest("[data-console-tab-close]");
    if (!close || approvedClose === close || close.closest("[data-console-tab-key]")?.dataset.consoleTabKey !== main.dataset.consoleTabKey || !isDirty()) return;
    event.preventDefault(); event.stopImmediatePropagation();
    if (!await window.boyiAsk("仍有未保存的修改或文件，确定关闭这个财务页面？") || !close.isConnected) return;
    approvedClose = close;
    try { close.click(); } finally { approvedClose = null; }
  };
  const formChanged = event => {
    const form = event.target.closest(".finance-settings");
    if (form && !event.target.disabled) dirtyForms.add(form);
  };
  root.addEventListener("input", formChanged);
  const resume = () => { leaving = false; };
  window.addEventListener("pageshow", resume);
  window.addEventListener("beforeunload", beforeUnload);
  document.addEventListener("click", guardTabClose, true);
  window.ConsoleUI?.onPageCleanup?.(() => {
    window.removeEventListener("pageshow", resume);
    window.removeEventListener("beforeunload", beforeUnload);
    document.removeEventListener("click", guardTabClose, true);
  });
  async function leaveFor(url, label, beforeLeave) {
    if (isDirty() && !await window.boyiAsk(`仍有未保存的修改或未上传的文件，放弃并${label}？`)) return false;
    beforeLeave?.();
    leaving = true;
    if (url === null) history.back();
    else location.assign(url);
    return true;
  }
  function applyBook(book) {
    canManage = originalWrite && !book.archived && book.role_code !== "reader";
    superAdmin = originalAdmin && !book.archived;
    root.dataset.readOnly = String(!canManage);
    root.dataset.bookId = String(book.id);
    root.dataset.company = book.company;
    root.dataset.role = book.role_code;
    root.dataset.payrollAccess = String(superAdmin || ["admin", "accountant"].includes(book.role_code) || Boolean(book.can_payroll));
    root.querySelectorAll(".finance-settings input, .finance-settings select").forEach(input => {
      if (!superAdmin) input.disabled = true;
    });
  }
  const status = root.querySelector("[data-finance-status]");
  const $ = selector => root.querySelector(selector);
  const dismissActions = event => {
    for (const menu of root.querySelectorAll(".finance-actions[open]")) {
      if (!menu.contains(event.target) || event.target.closest("button,a")) menu.open = false;
    }
  };
  document.addEventListener("click", dismissActions);
  window.ConsoleUI?.onPageCleanup?.(() => document.removeEventListener("click", dismissActions));
  root.addEventListener("toggle", event => {
    const menu = event.target;
    if (!menu.matches(".finance-actions[open]")) return;
    const rect = menu.getBoundingClientRect();
    menu.classList.toggle("opens-up", rect.bottom + menu.lastElementChild.offsetHeight + 12 > innerHeight && rect.top > innerHeight / 2);
  }, true);
  root.addEventListener("keydown", event => {
    const menu = event.target.closest(".finance-actions[open]");
    if (menu && event.key === "Escape") { menu.open = false; menu.querySelector("summary").focus(); }
  });
  const STATUS_TEXT = {draft: "草稿", submitted: "已提交", cancelled: "已作废", deleted: "已删除"};
  const TYPE_TEXT = {manual: "记账", opening: "期初", business_doc: "业务单据", source_line: "来源流水", settlement: "核销", reversal: "冲销", closing: "结转", transfer: "期末结转", journal: "日记账", asset: "固定资产", payroll: "工资"};
  const ROOT_TEXT = {asset: "资产", liability: "负债", equity: "所有者权益", cost: "成本", profit_loss: "损益"};
  const ACCOUNT_TYPE_TEXT = {cash: "现金", bank: "银行", fund: "其他货币资金", transit: "资金在途", receivable: "应收类", payable: "应付类", suspense: "暂记", income: "收入", cost: "成本", expense: "费用", equity: "权益", other: "其他"};
  let accounts = [];
  let settings = null;

  // Amounts stay decimal strings; arithmetic uses integer ten-thousandths.
  function units(text) {
    const value = String(text ?? "").trim().replace(/,/g, "");
    const match = /^(\d+)(?:\.(\d{0,4}))?$/.exec(value);
    if (!match) return null;
    return BigInt(match[1]) * 10000n + BigInt((match[2] || "").padEnd(4, "0"));
  }
  function money(text) {
    if (text === null || text === undefined || text === "") return "";
    const negative = String(text).startsWith("-");
    let value = units(String(text).replace(/^-/, ""));
    if (value === null) return String(text);
    value = (value + 50n) / 100n;
    const whole = (value / 100n).toString().replace(/\B(?=(\d{3})+(?!\d))/g, ",");
    return `${negative ? "-" : ""}${whole}.${(value % 100n).toString().padStart(2, "0")}`;
  }
  const exactMoney = v => v == null ? "—" : /\.\d{2}\d*[1-9]0*$/.test(String(v)) ? String(v) : money(v);
  const zeroBlank = text => (units(text) === 0n ? "" : money(text));
  function cell(row, text, className) {
    const item = document.createElement("td");
    item.textContent = text ?? "";
    if (className) item.className = className;
    row.append(item);
    return item;
  }
  function empty(body, columns, text) {
    const row = document.createElement("tr");
    const item = cell(row, text, "finance-empty");
    item.colSpan = columns;
    body.replaceChildren(row);
  }
  function say(text, target = status) {
    if (target) target.textContent = text || "";
  }
  // 带“处理中”禁用与错误提示的按钮（第①期拆出凭证时误删，开单确认、往来、科目等都在用；2026-12-05 补回）。
  function button(text, handler, className = "ghost-btn", target = status) {
    const item = document.createElement("button");
    item.type = "button";
    item.className = className;
    item.textContent = text;
    item.addEventListener("click", async () => {
      item.disabled = true;
      try { await handler(); } catch (error) { say(error.message, target); } finally { item.disabled = false; }
    });
    return item;
  }
  // Local calendar date (the ledger is kept in China time, not UTC).
  const today = () => {
    const now = new Date();
    return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}-${String(now.getDate()).padStart(2, "0")}`;
  };
  const thisMonth = () => today().slice(0, 7);

  async function get(url) {
    const response = await fetch(url, {credentials: "same-origin", headers: {"X-Requested-With": "XMLHttpRequest"}});
    const payload = await response.json().catch(() => ({}));
    if (!response.ok || !payload?.ok) {
      const fallback = {401: "登录已失效，请重新登录。", 403: "没有查看权限，请联系管理员。"};
      throw new Error(payload?.message || payload?.error?.message || fallback[response.status] || "读取失败，请稍后重试。");
    }
    return payload.data;
  }
  async function send(url, body, requestId = crypto.randomUUID()) {
    const response = await fetch(url, {
      method: "POST", credentials: "same-origin",
      headers: {"Content-Type": "application/json", "X-Requested-With": "XMLHttpRequest", "X-Browser-Request-UUID": requestId},
      body: JSON.stringify({...body, request_id: requestId}),
      ...(url === "/finance/business/pull" ? {signal: AbortSignal.timeout(125000)} : {}),
    });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok || !payload.ok) throw new Error(payload.message || payload.error?.message || "操作未完成，请刷新后核对。");
    if (/^\/finance\/(vouchers|opening-balances|waybills|accounts|parties|projects|transfers|periods|assets|payroll|cash|cash-flow|allocations|settings)(\/|$)/.test(url)
        && !url.endsWith("/preview")) invalidateReports(url);
    return payload.data;
  }

  async function loadAccounts(force = false) {
    if (!accounts.length || force) accounts = await get("/finance/accounts");
    return accounts;
  }
  let parties = null;
  async function loadParties(force = false) {
    if (!parties || force) parties = await get("/finance/parties?include_inactive=1");
    return parties;
  }
  // 财务第⑥期（2026-12-11）：项目档案，凭证分录与“辅助核算”共用。
  let projects = null;
  async function loadProjects(force = false) {
    if (!projects || force) projects = await get("/finance/projects");
    return projects;
  }
  const projectLabel = item => `${item.code} ${item.name}${item.is_active ? "" : " · 已停用"}`;
  // 科目必填的辅助项：本科目或任一上级勾了就算（下级科目跟着上级走）。
  const AUX_FLAGS = [["requires_site", "网点"], ["requires_business_line", "业务线"], ["requires_project", "项目"]];
  function requiredAux(account) {
    const byCode = new Map(accounts.map(item => [item.code, item]));
    const found = new Set();
    let node = account;
    while (node) {
      AUX_FLAGS.forEach(([flag]) => { if (node[flag]) found.add(flag); });
      node = node.parent_code ? byCode.get(node.parent_code) : null;
    }
    return found;
  }
  const PARTY_TYPE_TEXT = {customer: "客户", platform: "平台", sender: "寄件人", supplier: "供应商", employee: "员工", other: "其他"};
  const partyLabel = item => `${item.name}（${PARTY_TYPE_TEXT[item.party_type] || item.party_type}）${item.is_active ? "" : " · 已停用"}`;
  const postable = () => accounts.filter(item => !item.is_group && item.is_active && !item.frozen);
  const accountLabel = item => `${item.code} ${item.name}`;

  // ---------- tabs ----------
  const loaders = {};
  const loaded = new Set();
  const tabs = [...root.querySelectorAll(".finance-tab[role=tab]")];
  function invalidateReports(url = "") {
    // 写成功后统一丢弃总账派生数据。各业务模块只维护自己的编辑状态。
    for (const name of ["vouchers", "trial", "ledger", "journal", "aux", "parties", "aging", "statements",
      "opening", "cash", "bank", "daily", "cashreports", "transfers", "periods"]) loaded.delete(name);
    if (url.startsWith("/finance/accounts")) accounts = [];
    if (url.startsWith("/finance/parties")) parties = null;
    if (url.startsWith("/finance/projects")) projects = null;
    root.financeApi.invalidateVoucherData?.(url.startsWith("/finance/accounts"));
    root.financeApi.invalidateAux?.();
  }
  function activate(tab) {
    if (tab.dataset.tab === "waybills") {
      leaveFor(`/modules/finance/orders?book_id=${root.dataset.bookId}&period=${$("[data-book-month]").value}`, "查看开单");
      return;
    }
    if (root.financeApi?.showGroup?.(tab.dataset.tab) === false) return;
    tabs.forEach(item => {
      const selected = item === tab;
      item.setAttribute("aria-selected", String(selected));
      item.tabIndex = selected ? 0 : -1;
      root.querySelector(`[data-panel="${item.dataset.tab}"]`).hidden = !selected;
    });
    say("");
    if (!loaded.has(tab.dataset.tab)) {
      loaded.add(tab.dataset.tab);
      loaders[tab.dataset.tab]?.().catch(error => { loaded.delete(tab.dataset.tab); say(error.message); });
    }
  }
  tabs.forEach(tab => {
    tab.addEventListener("click", () => activate(tab));
    tab.addEventListener("keydown", event => {
      const step = {ArrowRight: 1, ArrowLeft: -1}[event.key];
      if (!step) return;
      event.preventDefault();
      const visible = tabs.filter(item => !item.hidden).sort((a,b) => Number(a.style.order) - Number(b.style.order));
      const next = visible[(visible.indexOf(tab) + step + visible.length) % visible.length];
      next.focus();
      activate(next);
    });
  });

  // ---------- vouchers ----------
  // 凭证列表、录凭证弹窗、打印与期初余额在 finance_vouchers.js（2026-12-05 财务第①期）；这里只把共用工具交给它。
  const openVoucher = id => root.financeApi.openVoucher(id);
  root.financeApi = {main, root, request: fetch, applyBook, leaveFor, isDirty, trackEdits,
    protectDialog, markSaved: form => dirtyForms.delete(form),
    get canManage() { return canManage; }, get superAdmin() { return superAdmin; },
    $, get, send, units, money, exactMoney, cell, empty, say, button, today, thisMonth,
    loadAccounts, loadParties, accounts: () => accounts, parties: () => parties, partyLabel, accountLabel, postable,
    loadProjects, projects: () => projects, projectLabel, requiredAux, AUX_FLAGS,
    loaders, loaded, activate, invalidateReports, tabs, STATUS_TEXT, TYPE_TEXT, ROOT_TEXT};


  // ---------- Boyi waybill confirmation ----------
  const waybillMonth = $("[data-waybill-month]");
  const waybillStatus = $("[data-waybill-status]");
  const waybillRows = $("[data-waybill-rows]");
  waybillMonth.value = thisMonth();
  const WAYBILL_COLUMNS = canManage ? 11 : 9;
  const feeText = value => (String(value ?? "").trim() === "" ? "未填" : money(String(value).trim()));
  async function confirmItems(items) {
    const result = await send("/finance/waybills/confirm-batch", {items});
    const failed = result.results.filter(item => !item.ok);
    await loaders.waybills();
    say(failed.length
      ? `确认成功 ${result.succeeded} 张，失败 ${failed.length} 张：${failed.slice(0, 5).map(item => `${item.waybill_id} ${item.message}`).join("；")}`
      : `确认成功 ${result.succeeded} 张。`);
  }
  loaders.waybills = async () => {
    await loadParties();
    empty(waybillRows, WAYBILL_COLUMNS, "正在读取…");
    const params = new URLSearchParams({month: waybillMonth.value || thisMonth()});
    if (waybillStatus.value) params.set("status", waybillStatus.value);
    const data = await get(`/finance/waybills?${params}`);
    const counts = data.counts;
    $("[data-waybill-counts]").textContent = `待确认 ${counts.pending} · 待重新确认 ${counts.changed} · 待冲销 ${counts.cancelled_posted} · 已确认 ${counts.confirmed}`;
    if (!data.rows.length) { empty(waybillRows, WAYBILL_COLUMNS, "没有符合条件的博益开单。"); return; }
    waybillRows.replaceChildren(...data.rows.map(item => {
      const row = document.createElement("tr");
      row.dataset.waybillId = item.waybill_id;
      row.dataset.fingerprint = item.fingerprint;
      const actionable = ["pending", "changed", "cancelled_posted"].includes(item.status);
      if (canManage) {
        const pick = document.createElement("input");
        pick.type = "checkbox"; pick.dataset.pick = ""; pick.disabled = !actionable || item.problems.length > 0;
        pick.setAttribute("aria-label", `选择 ${item.waybill_no}`);
        cell(row, "").append(pick);
      }
      cell(row, item.open_date); cell(row, item.waybill_no); cell(row, item.sender_name || "");
      cell(row, item.payment_method || "未填");
      cell(row, feeText(item.freight_fee), "num"); cell(row, feeText(item.transfer_fee), "num"); cell(row, money(item.total), "num");
      const partyCell = cell(row, "");
      if (canManage && actionable && item.status !== "cancelled_posted") {
        const select = document.createElement("select");
        select.className = "review-input"; select.dataset.party = "";
        select.setAttribute("aria-label", `${item.waybill_no} 的往来单位`);
        select.add(new Option(item.suggested_party_name ? `按规则：${item.suggested_party_name}` : "请选择", ""));
        parties.filter(entry => entry.is_active).forEach(entry => select.add(new Option(partyLabel(entry), String(entry.id))));
        partyCell.append(select);
      } else {
        partyCell.textContent = item.posting?.party_id ? (parties.find(entry => entry.id === item.posting.party_id)?.name || "") : (item.suggested_party_name || "");
      }
      const state = cell(row, item.status_text, `finance-state finance-state--${item.status}`);
      if (item.problems.length) {
        const note = document.createElement("div");
        note.className = "finance-problem"; note.textContent = item.problems.join("；");
        state.append(note);
      }
      if (item.posting?.voucher_no) {
        const link = document.createElement("button");
        link.type = "button"; link.className = "finance-link"; link.textContent = item.posting.voucher_no;
        link.addEventListener("click", () => openVoucher(item.posting.voucher_id).catch(error => say(error.message)));
        state.append(document.createElement("br"), link);
      }
      if (canManage) {
        const actionsCell = cell(row, "");
        const itemPayload = () => {
          const chosen = row.querySelector("[data-party]")?.value;
          return {waybill_id: item.waybill_id, expected_fingerprint: item.fingerprint, ...(chosen ? {party_id: Number(chosen)} : {})};
        };
        if (actionable && !item.problems.length) {
          actionsCell.append(button(item.status === "cancelled_posted" ? "冲销" : "确认", () => confirmItems([itemPayload()]),
            item.status === "cancelled_posted" ? "ghost-btn ghost-btn--danger" : "ghost-btn", status));
        }
        if (item.source === "manual" && item.status !== "cancelled_posted" && item.status !== "reversed") {
          actionsCell.append(button("改金额", () => openAmount(item), "ghost-btn", status));
        }
      }
      return row;
    }));
  };
  $("[data-waybill-refresh]").addEventListener("click", () => loaders.waybills().catch(error => say(error.message)));
  waybillStatus.addEventListener("change", () => loaders.waybills().catch(error => say(error.message)));
  $("[data-waybill-confirm-selected]")?.addEventListener("click", async () => {
    const picked = [...waybillRows.querySelectorAll("tr[data-waybill-id]")].filter(row => row.querySelector("[data-pick]")?.checked);
    if (!picked.length) { say("请勾选要确认的运单。"); return; }
    if (picked.length > 200) { say("一次最多确认 200 张。"); return; }
    try {
      await confirmItems(picked.map(row => {
        const chosen = row.querySelector("[data-party]")?.value;
        return {waybill_id: Number(row.dataset.waybillId), expected_fingerprint: row.dataset.fingerprint, ...(chosen ? {party_id: Number(chosen)} : {})};
      }));
    } catch (error) { say(error.message); }
  });
  const amountDialog = main.querySelector("[data-amount-dialog]");
  const amountForm = amountDialog.querySelector("[data-amount-form]");
  amountDialog.querySelectorAll("[data-dialog-close]").forEach(item => item.addEventListener("click", () => amountDialog.close()));
  async function openAmount(item) {
    const response = await fetch(`/waybills/${item.waybill_id}/edit-data?source=manual`, {credentials: "same-origin", headers: {"X-Requested-With": "XMLHttpRequest"}});
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.ok) throw new Error(data.message || "运单读取失败。");
    if (!data.editable) throw new Error(data.reason || "运单不能修改。");
    amountDialog.querySelector("[data-amount-title]").textContent = `补录金额：${data.waybill_no}`;
    amountForm.freight_fee.value = data.values.field_freight_fee || "";
    amountForm.transfer_fee.value = data.values.field_transfer_fee || "";
    amountForm.payment_method.value = data.values.field_payment_method || "寄付";
    const message = amountDialog.querySelector("[data-amount-message]");
    say("", message);
    amountDialog.querySelector("[data-amount-actions]").replaceChildren(button("保存到运单", async () => {
      const fields = {...data.values, field_freight_fee: amountForm.freight_fee.value.trim(),
        field_transfer_fee: amountForm.transfer_fee.value.trim(), field_payment_method: amountForm.payment_method.value};
      const requestId = crypto.randomUUID();
      const saved = await fetch(`/waybills/${item.waybill_id}/manual-update`, {
        method: "POST", credentials: "same-origin",
        headers: {"Content-Type": "application/json", "X-Requested-With": "XMLHttpRequest", "X-Browser-Request-UUID": requestId},
        body: JSON.stringify({request_id: requestId, fingerprint: data.fingerprint, fields}),
      });
      const result = await saved.json().catch(() => ({}));
      if (!saved.ok || !result.ok) throw new Error(result.message || "运单保存失败。");
      amountDialog.close();
      await loaders.waybills();
      say(`${data.waybill_no}：${result.message || "金额已写回运单。"}请核对后确认记账。`);
    }, "primary-btn", message));
    amountDialog.showModal();
  }

  // ---------- doc posting rules (settings tab) ----------
  const RULE_KEYS = {"寄付": "prepaid", "到付": "collect", "月结": "monthly"};
  const PARTY_MODE_TEXT = {fixed: "固定往来单位", sender_customer: "按寄件人匹配月结客户", linked_platform: "按运单绑定的平台", choose: "确认时手选"};
  async function loadDocRules() {
    const body = $("[data-doc-rule-rows]");
    const rules = await get("/finance/doc-rules");
    await loadParties();
    const leafOptions = predicate => accounts.filter(item => !item.is_group && item.is_active && predicate(item));
    body.replaceChildren(...rules.map(rule => {
      const row = document.createElement("tr");
      cell(row, rule.payment_method);
      const select = (name, options, value) => {
        const field = document.createElement("select");
        field.className = "review-input"; field.name = name; field.disabled = !superAdmin;
        field.setAttribute("aria-label", `${rule.payment_method} ${name}`);
        options.forEach(([key, label]) => field.add(new Option(label, key)));
        field.value = value ?? "";
        cell(row, "").append(field);
        return field;
      };
      const receivable = select("receivable_account", leafOptions(item => item.account_type === "receivable" && item.requires_party).map(item => [item.code, accountLabel(item)]), rule.receivable_account);
      const freight = select("freight_income_account", leafOptions(item => item.account_type === "income").map(item => [item.code, accountLabel(item)]), rule.freight_income_account);
      const transfer = select("transfer_income_account", leafOptions(item => item.account_type === "income").map(item => [item.code, accountLabel(item)]), rule.transfer_income_account);
      const mode = select("party_mode", Object.entries(PARTY_MODE_TEXT), rule.party_mode);
      const fixed = select("fixed_party_id", [["", "—"], ...parties.filter(item => item.is_active).map(item => [String(item.id), partyLabel(item)])], rule.fixed_party_id ? String(rule.fixed_party_id) : "");
      const textInput = (name, value) => {
        const field = document.createElement("input");
        field.className = "review-input"; field.name = name; field.maxLength = 64; field.value = value || ""; field.disabled = !superAdmin;
        field.setAttribute("aria-label", `${rule.payment_method} ${name === "site_code" ? "网点" : "业务线"}`);
        cell(row, "").append(field);
        return field;
      };
      const siteInput = textInput("site_code", rule.site_code);
      const lineInput = textInput("business_line", rule.business_line);
      if (superAdmin) {
        cell(row, "").append(button("保存", async () => {
          await send(`/finance/doc-rules/${RULE_KEYS[rule.payment_method]}`, {
            receivable_account: receivable.value, freight_income_account: freight.value, transfer_income_account: transfer.value,
            party_mode: mode.value, fixed_party_id: mode.value === "fixed" && fixed.value ? Number(fixed.value) : null,
            site_code: siteInput.value.trim() || null, business_line: lineInput.value.trim() || null,
            expected_revision: rule.revision,
          });
          await loadDocRules();
          say(`“${rule.payment_method}”记账规则已保存。`);
        }, "ghost-btn", status));
      }
      return row;
    }));
  }

  // 同一报表连续查询时，旧响应与旧错误均不可覆盖当前结果。
  const reportRequests = new Map();
  async function readReport(body, columns, path) {
    const request = Symbol();
    reportRequests.set(body, request);
    empty(body, columns, "正在读取…");
    try {
      const result = await get(path);
      if (reportRequests.get(body) === request) return result;
    } catch (error) {
      if (reportRequests.get(body) !== request) return;
      empty(body, columns, error.message);
      throw error;
    }
  }

  // ---------- trial balance ----------
  const trialMonth = $("[data-trial-month]");
  trialMonth.value = thisMonth();
  loaders.trial = async () => {
    const body = $("[data-trial-rows]");
    const period = trialMonth.value || thisMonth();
    $("[data-trial-totals]").replaceChildren();
    $("[data-trial-balanced]").hidden = true;
    const params = new URLSearchParams({month: period});
    if ($("[data-trial-zero]").checked) params.set("include_zero", "1");
    const data = await readReport(body, 7, `/finance/reports/trial-balance?${params}`);
    if (!data) return;
    const badge = $("[data-trial-balanced]");
    badge.hidden = false;
    badge.textContent = data.balanced ? "试算平衡" : "试算不平衡";
    badge.className = `finance-badge ${data.balanced ? "finance-badge--ok" : "finance-badge--bad"}`;
    if (!data.rows.length) empty(body, 7, "本月没有发生额，也没有余额。");
    else body.replaceChildren(...data.rows.map(item => {
      const row = document.createElement("tr");
      row.className = item.is_group ? "finance-row--group" : "";
      const name = cell(row, "");
      const link = button(`${item.code} ${item.name}`, async () => {
        const y = window.scrollY;
        const back = $("[data-ledger-back]");
        back.hidden = false;
        back.onclick = () => {
          back.hidden = true;
          activate($('[data-tab="trial"]'));
          window.scrollTo(0, y);
          if (link.isConnected) link.focus({preventScroll:true});
          else $("[data-trial-refresh]").focus();
        };
        $("[data-ledger-start]").value = period + "-01";
        const end = new Date(Number(period.slice(0,4)), Number(period.slice(5)), 0).getDate();
        $("[data-ledger-end]").value = period + "-" + end;
        $("[data-ledger-start]").dispatchEvent(new Event("boyi:sync"));
        $("[data-ledger-end]").dispatchEvent(new Event("boyi:sync"));
        loaded.add("ledger");
        activate($('[data-tab="ledger"]'));
        back.focus();
        await loaders.ledger(item.code);
      }, "finance-link");
      link.title = "查看本月明细账";
      name.append(link);
      name.style.paddingInlineStart = `${12 + item.level * 16}px`;
      ["opening_debit", "opening_credit", "period_debit", "period_credit", "closing_debit", "closing_credit"]
        .forEach(key => cell(row, zeroBlank(item[key]), "num"));
      return row;
    }));
    const foot = document.createElement("tr");
    cell(foot, "合计");
    ["opening_debit", "opening_credit", "period_debit", "period_credit", "closing_debit", "closing_credit"]
      .forEach(key => cell(foot, money(data.totals[key]), "num"));
    $("[data-trial-totals]").replaceChildren(foot);
  };
  $("[data-trial-refresh]").addEventListener("click", () => loaders.trial().catch(error => say(error.message)));

  // ---------- account ledger ----------
  const ledgerAccount = $("[data-ledger-account]");
  $("[data-ledger-start]").value = `${thisMonth()}-01`;
  $("[data-ledger-end]").value = today();
  loaders.ledger = async code => {
    const body = $("[data-ledger-rows]");
    await loadAccounts();
    const selected = code || ledgerAccount.value;
    if (!ledgerAccount.options.length || code) {
      ledgerAccount.replaceChildren(...accounts.filter(item => item.is_active || item.code === selected)
        .map(item => new Option(`${"　".repeat(Math.max(0,(item.code.length - 4) / 2))}${accountLabel(item)}`, item.code)));
      if (selected || accounts.some(item => item.code === "1001" && item.is_active))
        ledgerAccount.value = selected || "1001";
    }
    if (!ledgerAccount.value) { empty(body, 9, "没有可查询的科目，请核对科目设置。"); return; }
    const params = new URLSearchParams({account: ledgerAccount.value, start: $("[data-ledger-start]").value, end: $("[data-ledger-end]").value});
    const data = await readReport(body, 9, `/finance/reports/ledger?${params}`);
    if (!data) return;
    const opening = document.createElement("tr");
    opening.className = "finance-row--group";
    cell(opening, data.start_date); cell(opening, ""); cell(opening, ""); cell(opening, "期初余额"); cell(opening, "");
    cell(opening, "", "num"); cell(opening, "", "num"); cell(opening, data.opening.direction); cell(opening, money(data.opening.balance), "num");
    const rows = data.rows.map(item => {
      const row = document.createElement("tr");
      cell(row, item.posting_date);
      const link = document.createElement("button");
      link.type = "button"; link.className = "finance-link"; link.textContent = item.voucher_no;
      link.addEventListener("click", () => openVoucher(item.voucher_id).catch(error => say(error.message)));
      cell(row, "").append(link);
      cell(row, `${item.account_code} ${item.account_name}`); cell(row, item.summary); cell(row, item.waybill_no || "");
      cell(row, zeroBlank(item.debit), "num"); cell(row, zeroBlank(item.credit), "num");
      cell(row, item.direction); cell(row, money(item.balance), "num");
      return row;
    });
    const closing = document.createElement("tr");
    closing.className = "finance-row--group";
    cell(closing, data.end_date); cell(closing, ""); cell(closing, ""); cell(closing, "本期合计 / 期末余额"); cell(closing, "");
    cell(closing, money(data.totals.debit), "num"); cell(closing, money(data.totals.credit), "num");
    cell(closing, data.closing.direction); cell(closing, money(data.closing.balance), "num");
    body.replaceChildren(opening, ...rows, closing);
  };
  $("[data-ledger-refresh]").addEventListener("click", () => loaders.ledger().catch(error => say(error.message)));

  // ---------- journal ----------
  const journalMonth = $("[data-journal-month]");
  journalMonth.value = thisMonth();
  loaders.journal = async () => {
    const body = $("[data-journal-rows]");
    const data = await readReport(body, 7, `/finance/reports/journal?month=${encodeURIComponent(journalMonth.value || thisMonth())}`);
    if (!data) return;
    if (!data.vouchers.length) { empty(body, 7, "本月没有已提交的凭证。"); return; }
    const rows = [];
    for (const voucher of data.vouchers) {
      voucher.lines.forEach((line, index) => {
        const row = document.createElement("tr");
        if (index === 0) row.className = "finance-row--first";
        if (voucher.status === "cancelled") row.classList.add("finance-row--cancelled");
        // 同一凭证的续行不重复日期、凭证号、状态，留白而不是写「—」。
        cell(row, index ? "" : voucher.posting_date, index ? "finance-cont" : "");
        const no = cell(row, "", index ? "finance-cont" : "");
        if (!index) {
          const link = document.createElement("button");
          link.type = "button"; link.className = "finance-link"; link.textContent = voucher.voucher_no;
          link.addEventListener("click", () => openVoucher(voucher.id).catch(error => say(error.message)));
          no.append(link);
        }
        cell(row, voucher.voucher_type === "opening" ? `期初 · ${line.summary}` : line.summary); cell(row, `${line.account_code} ${line.account_name || ""}`);
        cell(row, zeroBlank(line.debit), "num"); cell(row, zeroBlank(line.credit), "num");
        cell(row, index ? "" : STATUS_TEXT[voucher.status], index ? "finance-cont" : "");
        rows.push(row);
      });
    }
    body.replaceChildren(...rows);
  };
  $("[data-journal-refresh]").addEventListener("click", () => loaders.journal().catch(error => say(error.message)));


  // ---------- parties & allocation ----------
  const partySelect = $("[data-party-select]");
  const partyAccount = $("[data-party-account]");
  const partyAsOf = $("[data-party-as-of]");
  const openRows = $("[data-open-rows]");
  const allocationRows = $("[data-allocation-rows]");
  const allocationDate = $("[data-allocation-date]");
  const allocationBalance = $("[data-allocation-balance]");
  partyAsOf.value = today();
  if (allocationDate) allocationDate.value = today();
  const signedUnits = text => {
    const negative = String(text).startsWith("-");
    const value = units(String(text).replace(/^-/, "")) ?? 0n;
    return negative ? -value : value;
  };
  const unitsText = value => {
    const negative = value < 0n;
    const abs = negative ? -value : value;
    return `${negative ? "-" : ""}${abs / 10000n}.${(abs % 10000n).toString().padStart(4, "0")}`;
  };
  function fillPartySelect(select, keep) {
    const current = keep ?? select.value;
    select.replaceChildren(new Option("选择往来单位", ""), ...(parties || []).map(item => new Option(partyLabel(item), String(item.id))));
    select.value = current || "";
  }
  async function preparePartyFilters(force = false) {
    await Promise.all([loadAccounts(force), loadParties(force)]);
    fillPartySelect(partySelect);
    fillPartySelect($("[data-statement-party]"));
    if (!partyAccount.options.length || force) {
      const keep = partyAccount.value;
      partyAccount.replaceChildren(new Option("全部往来科目", ""),
        ...accounts.filter(item => item.requires_party && !item.is_group).map(item => new Option(accountLabel(item), item.code)));
      partyAccount.value = keep;
    }
  }
  function updateAllocationBalance() {
    if (!allocationBalance) return;
    let positive = 0n; let negative = 0n;
    openRows.querySelectorAll("tr[data-item-id]").forEach(row => {
      if (!row.querySelector("[data-pick]").checked) return;
      const amount = units(row.querySelector("[data-amount]").value.trim()) ?? 0n;
      if (row.dataset.sign === "+") positive += amount; else negative += amount;
    });
    allocationBalance.textContent = `已选：应收/应付 ${money(unitsText(positive))} · 收款/付款 ${money(unitsText(negative))}`;
    allocationBalance.className = `finance-badge ${positive && positive === negative ? "finance-badge--ok" : ""}`;
  }
  const partyScope = () => JSON.stringify([partySelect.value, partyAccount.value, partyAsOf.value]);
  let partyVersion = 0;
  loaders.parties = async () => {
    const version = ++partyVersion;
    delete openRows.dataset.scope;
    await preparePartyFilters();
    if (version !== partyVersion) return;
    const scope = partyScope();
    const partyId = partySelect.value;
    if (!partyId) {
      empty(openRows, canManage ? 9 : 7, "请选择往来单位。");
      allocationRows.replaceChildren();
      $("[data-open-totals]").replaceChildren();
      return;
    }
    empty(openRows, canManage ? 9 : 7, "正在读取…");
    const params = new URLSearchParams({party_id: partyId, as_of: partyAsOf.value || today()});
    if (partyAccount.value) params.set("account", partyAccount.value);
    const [data, allocations] = await Promise.all([
      get(`/finance/open-items?${params}`), get(`/finance/allocations?party_id=${encodeURIComponent(partyId)}`),
    ]);
    if (version !== partyVersion || scope !== partyScope()) return;
    openRows.dataset.scope = scope;
    if (!data.items.length) empty(openRows, canManage ? 9 : 7, "没有未清项。");
    else openRows.replaceChildren(...data.items.map(item => {
      const row = document.createElement("tr");
      row.dataset.itemId = item.item_id;
      row.dataset.available = item.outstanding.replace(/^-/, "");
      row.dataset.sign = item.outstanding.startsWith("-") ? "-" : "+";
      if (canManage) {
        const pick = document.createElement("input");
        pick.type = "checkbox"; pick.dataset.pick = "";
        pick.setAttribute("aria-label", `选择 ${item.posting_date} ${item.summary}`);
        pick.addEventListener("change", updateAllocationBalance);
        cell(row, "").append(pick);
      }
      cell(row, item.posting_date); cell(row, item.voucher_no || ""); cell(row, item.account_code);
      cell(row, item.waybill_no || ""); cell(row, item.summary);
      cell(row, money(item.amount), "num"); cell(row, money(item.outstanding), "num");
      if (canManage) {
        const amount = document.createElement("input");
        amount.className = "review-input"; amount.dataset.amount = ""; amount.inputMode = "decimal";
        amount.value = row.dataset.available;
        amount.setAttribute("aria-label", "本次核销金额");
        amount.addEventListener("input", updateAllocationBalance);
        cell(row, "", "num").append(amount);
      }
      return row;
    }));
    const foot = document.createElement("tr");
    const label = cell(foot, `未清合计：${Object.entries(data.totals).map(([code, value]) => `${code} ${money(value)}`).join("；") || "0.00"}`);
    label.colSpan = canManage ? 9 : 7;
    $("[data-open-totals]").replaceChildren(foot);
    updateAllocationBalance();
    if (!allocations.length) { empty(allocationRows, canManage ? 8 : 7, "没有核销记录。"); return; }
    allocationRows.replaceChildren(...allocations.map(item => {
      const row = document.createElement("tr");
      if (item.status === "reversed") row.className = "finance-row--cancelled";
      cell(row, item.allocation_date); cell(row, item.account_code);
      cell(row, {manual: "手工", auto_waybill: "按运单号", daily_aggregate: "按日汇总"}[item.method] || item.method);
      cell(row, money(item.total_amount), "num"); cell(row, item.remark); cell(row, item.created_by);
      cell(row, item.status === "active" ? "有效" : `已撤销：${item.reverse_reason || ""}`);
      if (canManage) {
        const actionsCell = cell(row, "");
        if (item.status === "active") actionsCell.append(button("撤销", async () => {
          const reason = await window.BoyiFeedback.prompt("撤销这笔核销？未清项会恢复。", {label: "撤销核销原因", required: true, multiline: true, ok: "撤销核销", tone: "danger"});
          if (!reason) return;
          await send(`/finance/allocations/${item.id}/reverse`, {reason});
          await loaders.parties();
          say("核销已撤销，未清项已恢复。");
        }, "ghost-btn ghost-btn--danger", status));
      }
      return row;
    }));
  };
  partyAccount.addEventListener("change", () => loaders.parties().catch(error => say(error.message)));
  $("[data-party-suggest]")?.addEventListener("click", () => {
    if (!partyAccount.value || !partySelect.value || openRows.dataset.scope !== partyScope()) {
      say("请先按往来单位和具体科目查询未清项。"); return;
    }
    const rows = [...openRows.querySelectorAll("tr[data-item-id]")];
    const sum = sign => rows.reduce((v, row) => v + (row.dataset.sign === sign ? units(row.dataset.available) : 0n), 0n);
    const limit = sum("+") < sum("-") ? sum("+") : sum("-");
    const left = {"+": limit, "-": limit};
    for (const row of rows) {
      const value = units(row.dataset.available);
      const sign = row.dataset.sign;
      const amount = value < left[sign] ? value : left[sign];
      left[sign] -= amount;
      row.querySelector("[data-pick]").checked = amount > 0n;
      row.querySelector("[data-amount]").value = unitsText(amount || value);
    }
    updateAllocationBalance();
    say(limit ? "已按最早未清项优先分配，请复核后手工提交。" : "没有可互相核销的未清项。");
  });
  $("[data-party-refresh]").addEventListener("click", () => loaders.parties().catch(error => say(error.message)));
  partySelect.addEventListener("change", () => loaders.parties().catch(error => say(error.message)));
  $("[data-allocation-submit]")?.addEventListener("click", async () => {
    if (openRows.dataset.scope !== partyScope()) { say("请重新查询未清项。"); return; }
    const picked = [...openRows.querySelectorAll("tr[data-item-id]")].filter(row => row.querySelector("[data-pick]").checked);
    const accountsPicked = new Set(picked.map(row => row.children[3].textContent));
    if (!picked.length) { say("请勾选要核销的款项。"); return; }
    if (accountsPicked.size !== 1) { say("一次核销只能选择同一科目的款项。"); return; }
    try {
      const result = await send("/finance/allocations", {
        party_id: Number(partySelect.value), account_code: [...accountsPicked][0], allocation_date: allocationDate.value,
        remark: $("[data-allocation-remark]").value.trim(),
        items: picked.map(row => ({item_id: Number(row.dataset.itemId), amount: row.querySelector("[data-amount]").value.trim()})),
      });
      await loaders.parties();
      say(`已核销 ${money(result.total_amount)}。`);
    } catch (error) { say(error.message); }
  });
  $("[data-allocation-daily]")?.addEventListener("click", async () => {
    if (!partySelect.value || !partyAccount.value) { say("请先选择往来单位和具体科目（例如寄付散客 · 112203 寄付待收）。"); return; }
    try {
      const result = await send("/finance/allocations/daily", {
        party_id: Number(partySelect.value), account_code: partyAccount.value, date: allocationDate.value,
      });
      await loaders.parties();
      say(result.allocation
        ? `${allocationDate.value} 应收 ${money(result.receivable)}，收款 ${money(result.received)}，已核销 ${money(result.allocation.total_amount)}，差额 ${money(result.difference)} 保留在未清项。`
        : `${allocationDate.value} 没有可配对的应收和收款（应收 ${money(result.receivable)}，收款 ${money(result.received)}）。`);
    } catch (error) { say(error.message); }
  });
  $("[data-allocation-auto]")?.addEventListener("click", async () => {
    if (!partySelect.value || !partyAccount.value) { say("请先选择往来单位和具体科目。"); return; }
    try {
      const result = await send("/finance/allocations/auto-waybill", {
        party_id: Number(partySelect.value), account_code: partyAccount.value, allocation_date: allocationDate.value,
      });
      await loaders.parties();
      say(result.count ? `按运单号自动核销了 ${result.count} 票。` : "没有可按运单号配对的款项。");
    } catch (error) { say(error.message); }
  });

  const partyDialog = main.querySelector("[data-party-dialog]");
  const partyForm = partyDialog.querySelector("[data-party-form]");
  partyDialog.querySelectorAll("[data-dialog-close]").forEach(item => item.addEventListener("click", () => partyDialog.close()));
  function openParty(item, preset = {}) {
    partyDialog.querySelector("[data-party-title]").textContent = item ? `编辑往来单位：${item.name}` : "新建往来单位";
    partyForm.reset();
    const source = item || preset;
    ["party_type", "name", "phone", "boyi_sender_name", "boyi_sender_phone", "remark"].forEach(key => {
      if (source[key] !== undefined && source[key] !== null) partyForm[key].value = source[key];
    });
    partyForm.is_active.checked = item ? item.is_active : true;
    partyDialog.querySelector("[data-edit-only]").hidden = !item;
    const message = partyDialog.querySelector("[data-party-message]");
    say("", message);
    const actionsBox = partyDialog.querySelector("[data-party-actions]");
    actionsBox.replaceChildren(button(item ? "保存" : "新建", async () => {
      const body = {};
      ["party_type", "name", "phone", "boyi_sender_name", "boyi_sender_phone", "remark"].forEach(key => { body[key] = partyForm[key].value.trim(); });
      try {
        const saved = item
          ? await send(`/finance/parties/${item.id}`, {...body, is_active: partyForm.is_active.checked, expected_revision: item.revision})
          : await send("/finance/parties", body);
        partyDialog.close();
        await preparePartyFilters(true);
        partySelect.value = String(saved.id);
        await loaders.parties();
        say(item ? "往来单位已保存。" : "往来单位已建档。");
      } catch (error) { say(error.message, message); }
    }, "primary-btn"));
    partyDialog.showModal();
  }
  $("[data-party-new]")?.addEventListener("click", async () => { await loadParties(); openParty(null); });
  $("[data-party-edit]")?.addEventListener("click", async () => {
    await loadParties();
    const item = parties.find(entry => String(entry.id) === partySelect.value);
    if (!item) { say("请先选择往来单位。"); return; }
    openParty(item);
  });
  const sendersDialog = main.querySelector("[data-senders-dialog]");
  sendersDialog.querySelectorAll("[data-dialog-close]").forEach(item => item.addEventListener("click", () => sendersDialog.close()));
  $("[data-party-senders]")?.addEventListener("click", async () => {
    const body = sendersDialog.querySelector("[data-sender-rows]");
    empty(body, 5, "正在读取…");
    sendersDialog.showModal();
    try {
      const rows = await get("/finance/parties/sender-candidates");
      if (!rows.length) { empty(body, 5, "没有尚未建档的月结寄件人。"); return; }
      body.replaceChildren(...rows.map(item => {
        const row = document.createElement("tr");
        cell(row, item.sender_name); cell(row, item.sender_phone); cell(row, String(item.waybills), "num"); cell(row, item.last_open_date);
        const create = document.createElement("button");
        create.type = "button"; create.className = "ghost-btn"; create.textContent = "建档";
        create.addEventListener("click", () => {
          sendersDialog.close();
          openParty(null, {party_type: "customer", name: item.sender_name, phone: item.sender_phone,
            boyi_sender_name: item.sender_name, boyi_sender_phone: item.sender_phone});
        });
        cell(row, "").append(create);
        return row;
      }));
    } catch (error) { say(error.message, sendersDialog.querySelector("[data-senders-message]")); }
  });

  // ---------- aging & statement ----------
  $("[data-aging-as-of]").value = today();
  $("[data-statement-start]").value = `${thisMonth()}-01`;
  $("[data-statement-end]").value = today();
  const AGING_KEYS = ["0_30", "31_60", "61_90", "over_90", "unapplied", "total"];
  loaders.aging = async () => {
    await preparePartyFilters();
    const body = $("[data-aging-rows]");
    empty(body, 7, "正在读取…");
    const params = new URLSearchParams({as_of: $("[data-aging-as-of]").value || today(), kind: $("[data-aging-kind]").value});
    const data = await get(`/finance/reports/aging?${params}`);
    if (!data.rows.length) empty(body, 7, "没有未清款项。");
    else body.replaceChildren(...data.rows.map(item => {
      const row = document.createElement("tr");
      cell(row, `${item.party_name}（${PARTY_TYPE_TEXT[item.party_type] || item.party_type}）`);
      AGING_KEYS.forEach(key => cell(row, zeroBlank(item[key]), "num"));
      return row;
    }));
    const foot = document.createElement("tr");
    cell(foot, "合计");
    AGING_KEYS.forEach(key => cell(foot, money(data.totals[key]), "num"));
    $("[data-aging-totals]").replaceChildren(foot);
  };
  $("[data-aging-refresh]").addEventListener("click", () => loaders.aging().catch(error => say(error.message)));
  let statement = null;
  $("[data-statement-refresh]").addEventListener("click", async () => {
    const partyId = $("[data-statement-party]").value;
    if (!partyId) { say("请选择往来单位。"); return; }
    const body = $("[data-statement-rows]");
    const matches = $("[data-statement-matches]");
    matches.hidden = true;
    $("[data-statement-summary]").textContent = "";
    empty(body, 8, "正在读取…");
    try {
      const params = new URLSearchParams({party_id: partyId, start: $("[data-statement-start]").value, end: $("[data-statement-end]").value});
      statement = await get(`/finance/reports/statement?${params}`);
      matches.hidden = !statement.allocations?.length;
      matches.querySelector("ul").replaceChildren(...(statement.allocations || []).map(item => {
        const li = document.createElement("li");
        li.textContent = `#${item.id} · ${item.allocation_date} · ${item.account_code} · ${money(item.total_amount)} ${item.remark || ""}`;
        return li;
      }));
      const describe = balances => Object.entries(balances).map(([code, value]) => `${code} ${money(value)}`).join("；") || "0.00";
      $("[data-statement-summary]").textContent = `${statement.party.name}：期初 ${describe(statement.opening)}，期末 ${describe(statement.closing)}`;
      if (!statement.rows.length) empty(body, 8, "期间内没有往来。");
      else body.replaceChildren(...statement.rows.map(item => {
        const row = document.createElement("tr");
        cell(row, item.posting_date); cell(row, item.voucher_no || ""); cell(row, `${item.account_code} ${item.account_name}`);
        cell(row, item.waybill_no || ""); cell(row, item.summary);
        cell(row, zeroBlank(item.increase), "num"); cell(row, zeroBlank(item.decrease), "num"); cell(row, money(item.balance), "num");
        return row;
      }));
      $("[data-statement-export]").disabled = false;
    } catch (error) { say(error.message); }
  });
  $("[data-statement-export]").addEventListener("click", () => {
    if (!statement) return;
    const quote = value => `"${String(value ?? "").replace(/"/g, '""')}"`;
    const lines = [["日期", "凭证号", "科目", "运单号", "摘要", "增加", "减少", "余额"].map(quote).join(",")];
    statement.rows.forEach(item => lines.push([item.posting_date, item.voucher_no, `${item.account_code} ${item.account_name}`,
      item.waybill_no, item.summary, money(item.increase), money(item.decrease), money(item.balance)].map(quote).join(",")));
    const blob = new Blob(["﻿" + lines.join("\r\n")], {type: "text/csv;charset=utf-8"});
    const link = document.createElement("a");
    link.href = URL.createObjectURL(blob);
    link.download = root.dataset.company+"-"+`对账单-${statement.party.name}-${statement.start_date}-${statement.end_date}.csv`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  });


  // ---------- sources, files, batches ----------
  const KIND_TEXT = {online: "在线抓取", file: "文件导入"};
  const BATCH_STATUS = {accepted: "已接受", rejected: "已拒绝", superseded: "已被重提替换"};
  const POSTING_TEXT = {posted: "已入账（第③期前）", suspense: "暂记（第③期前）", no_account: "未配置资金科目", closed_period: "封账期未改账", unposted: "待银行对账"};
  const CHECK_TEXT = {schema: "结构", source_key_unique: "唯一键", balance_chain: "余额链", opening_closing: "期初期末", summary: "汇总", complete_period: "整月完整"};
  let sources = [];
  let currentSource = null;
  let currentBatch = null;
  let linePage = 1;
  const sourceRows = $("[data-source-rows]");
  loaders.sources = async () => {
    await loadAccounts();
    empty(sourceRows, 9, "正在读取…");
    sources = await get("/finance/sources");
    if (!sources.length) { empty(sourceRows, 9, "还没有财务来源。"); return; }
    sourceRows.replaceChildren(...sources.map(item => {
      const row = document.createElement("tr");
      cell(row, `${item.display_name}（${item.source_key}）`); cell(row, KIND_TEXT[item.kind]); cell(row, item.provider);
      cell(row, item.producer_instance_id || "未指定");
      const fund = accounts.find(entry => entry.code === item.fund_account);
      cell(row, fund ? accountLabel(fund) : "未配置（不入账）"); cell(row, item.covered_until || "—");
      cell(row, item.kind === "file" ? String(item.pending_files) : "—", "num"); cell(row, item.is_enabled ? "启用" : "停用");
      const actionsCell = cell(row, "");
      actionsCell.append(button("查看", () => openSource(item), "ghost-btn", status));
      if (superAdmin) actionsCell.append(button("编辑", async () => openSourceDialog(item), "ghost-btn", status));
      return row;
    }));
  };
  async function openSource(item) {
    currentSource = item;
    const detail = $("[data-source-detail]");
    detail.hidden = false;
    $("[data-source-detail-title]").textContent = `${item.display_name}（${KIND_TEXT[item.kind]}）`;
    $("[data-file-toolbar]").hidden = item.kind !== "file";
    $("[data-file-table]").hidden = item.kind !== "file";
    $("[data-line-panel]").hidden = true;
    const [batches, files] = await Promise.all([
      get(`/finance/sources/${item.id}/batches`), item.kind === "file" ? get(`/finance/sources/${item.id}/files`) : Promise.resolve([]),
    ]);
    const fileRows = $("[data-file-rows]");
    if (item.kind === "file") {
      if (!files.length) empty(fileRows, canManage ? 6 : 5, "还没有上传账单。");
      else fileRows.replaceChildren(...files.map(file => {
        const row = document.createElement("tr");
        cell(row, file.file_name); cell(row, `${(file.size_bytes / 1024).toFixed(1)} KB`, "num");
        cell(row, {pending: "待解析", consumed: `已解析（批次 ${file.batch_id}）`, discarded: "已作废"}[file.status]);
        cell(row, file.uploaded_by); cell(row, file.uploaded_at || "");
        if (canManage) {
          const actionsCell = cell(row, "");
          if (file.status === "pending") actionsCell.append(button("作废", async () => {
            if (!await boyiAsk(`作废文件 ${file.file_name}？`)) return;
            await send(`/finance/source-files/${file.id}/discard`, {});
            await openSource(item);
          }, "ghost-btn ghost-btn--danger", status));
        }
        return row;
      }));
    }
    const batchRows = $("[data-batch-rows]");
    if (!batches.length) { empty(batchRows, 9, "还没有提交过批次。"); return; }
    batchRows.replaceChildren(...batches.map(batch => {
      const row = document.createElement("tr");
      const link = document.createElement("button");
      link.type = "button"; link.className = "finance-link"; link.textContent = `#${batch.id}`;
      link.addEventListener("click", () => { linePage = 1; openBatch(batch).catch(error => say(error.message)); });
      cell(row, "").append(link);
      cell(row, `${batch.period_start} ~ ${batch.period_end}`);
      const state = cell(row, BATCH_STATUS[batch.status], `finance-state finance-state--${batch.status}`);
      if (batch.error_code) {
        const note = document.createElement("div");
        note.className = "finance-problem"; note.textContent = `${batch.error_code}：${batch.error_message || ""}`;
        state.append(note);
      }
      cell(row, String(batch.row_count), "num"); cell(row, money(batch.inflow), "num"); cell(row, money(batch.outflow), "num");
      cell(row, (batch.checks || []).map(check => `${CHECK_TEXT[check.check] || check.check}${check.ran ? (check.declared_only ? "（声明）" : "✓") : "（未校验）"}`).join(" "));
      cell(row, batch.evidence_kind === "file" ? `文件 #${batch.file_id}` : "宿主观测的在线请求");
      cell(row, batch.created_at);
      return row;
    }));
  }
  async function openBatch(batch) {
    currentBatch = batch;
    const data = await get(`/finance/source-batches/${batch.id}/lines?page=${linePage}`);
    $("[data-line-panel]").hidden = false;
    $("[data-line-title]").textContent = `批次 #${batch.id} 流水（共 ${data.total} 笔）`;
    const body = $("[data-batch-line-rows]");
    if (!data.rows.length) empty(body, 9, "没有流水。");
    else body.replaceChildren(...data.rows.map(line => {
      const row = document.createElement("tr");
      if (!line.is_active) row.className = "finance-row--cancelled";
      cell(row, line.source_key); cell(row, line.business_date); cell(row, money(line.amount), "num");
      cell(row, line.item_l1); cell(row, line.item_l2); cell(row, line.counterparty); cell(row, line.waybill_no || "");
      cell(row, POSTING_TEXT[line.posting_status] || line.posting_status, `finance-state finance-state--${line.posting_status}`);
      const voucherCell = cell(row, "");
      if (line.voucher_id) {
        const link = document.createElement("button");
        link.type = "button"; link.className = "finance-link"; link.textContent = line.voucher_no || `#${line.voucher_id}`;
        link.addEventListener("click", () => openVoucher(line.voucher_id).catch(error => say(error.message)));
        voucherCell.append(link);
      }
      return row;
    }));
    const pages = Math.max(1, Math.ceil(data.total / data.page_size));
    $("[data-line-page]").textContent = `第 ${data.page} / ${pages} 页`;
    $("[data-line-prev]").disabled = data.page <= 1;
    $("[data-line-next]").disabled = data.page >= pages;
  }
  $("[data-line-prev]").addEventListener("click", () => { linePage -= 1; openBatch(currentBatch).catch(error => say(error.message)); });
  $("[data-line-next]").addEventListener("click", () => { linePage += 1; openBatch(currentBatch).catch(error => say(error.message)); });
  $("[data-file-upload]")?.addEventListener("click", async () => {
    const input = $("[data-file-input]");
    const file = input.files?.[0];
    if (!currentSource || !file) { say("请先选择账单文件。"); return; }
    if (file.size > 20 * 1024 * 1024) { say("文件不能超过 20MB。"); return; }
    const requestId = crypto.randomUUID();
    try {
      const response = await fetch(`/finance/sources/${currentSource.id}/files`, {
        method: "POST", credentials: "same-origin", body: file,
        headers: {"Content-Type": file.type || "application/octet-stream", "X-Requested-With": "XMLHttpRequest",
          "X-Browser-Request-UUID": requestId, "X-File-Name": encodeURIComponent(file.name)},
      });
      const payload = await response.json().catch(() => ({}));
      if (!response.ok || !payload.ok) throw new Error(payload.message || "上传失败。");
      input.value = "";
      await openSource(currentSource);
      say(`已上传 ${file.name}，请到“自动化”页运行该来源的连接器解析。`);
    } catch (error) { say(error.message); }
  });
  const sourceDialog = main.querySelector("[data-source-dialog]");
  const sourceForm = sourceDialog.querySelector("[data-source-form]");
  sourceDialog.querySelectorAll("[data-dialog-close]").forEach(item => item.addEventListener("click", () => sourceDialog.close()));
  function openSourceDialog(item) {
    sourceDialog.querySelector("[data-source-title]").textContent = item ? `编辑来源：${item.display_name}` : "新建来源";
    sourceForm.reset();
    sourceDialog.querySelectorAll("[data-create-only]").forEach(node => { node.hidden = Boolean(item); });
    sourceDialog.querySelector("[data-edit-only]").hidden = !item;
    sourceForm.fund_account.replaceChildren(new Option("不配置（只接收流水，不入账）", ""),
      ...accounts.filter(entry => !entry.is_group && entry.is_active && ["cash", "bank", "fund"].includes(entry.account_type))
        .map(entry => new Option(accountLabel(entry), entry.code)));
    if (item) {
      sourceForm.display_name.value = item.display_name; sourceForm.producer_instance_id.value = item.producer_instance_id || "";
      sourceForm.fund_account.value = item.fund_account || ""; sourceForm.remark.value = item.remark || "";
      sourceForm.site_code.value = item.site_code || ""; sourceForm.business_line.value = item.business_line || "";
      sourceForm.is_enabled.checked = item.is_enabled;
    }
    const message = sourceDialog.querySelector("[data-source-message]");
    say("", message);
    sourceDialog.querySelector("[data-source-actions]").replaceChildren(button(item ? "保存" : "新建", async () => {
      const common = {display_name: sourceForm.display_name.value.trim(), producer_instance_id: sourceForm.producer_instance_id.value.trim(),
        fund_account: sourceForm.fund_account.value || null, remark: sourceForm.remark.value.trim(),
        site_code: sourceForm.site_code.value.trim() || null, business_line: sourceForm.business_line.value.trim() || null};
      if (item) await send(`/finance/sources/${item.id}`, {...common, is_enabled: sourceForm.is_enabled.checked, expected_revision: item.revision});
      else await send("/finance/sources", {...common, source_key: sourceForm.source_key.value.trim(), kind: sourceForm.kind.value,
        provider: sourceForm.provider.value.trim()});
      sourceDialog.close();
      await loaders.sources();
      say(item ? "来源已保存。" : "来源已建立。");
    }, "primary-btn", message));
    sourceDialog.showModal();
  }
  $("[data-source-new]")?.addEventListener("click", async () => { await loadAccounts(); openSourceDialog(null); });

  // ---------- CSV export of any rendered table (代账导出) ----------
  root.querySelectorAll("[data-export-target]").forEach(control => control.addEventListener("click", () => {
    const table = root.querySelector(control.dataset.exportTarget);
    if (!table || !table.querySelector("tbody tr")) { say("请先查询出数据再导出。"); return; }
    const quote = value => `"${String(value ?? "").replace(/\s+/g, " ").trim().replace(/"/g, '""')}"`;
    const lines = [...table.querySelectorAll("tr")].map(row => [...row.children].map(item => {
      const span = Number(item.colSpan || 1);
      return [quote(item.textContent), ...Array(Math.max(0, span - 1)).fill('""')].join(",");
    }).join(","));
    const tab = root.querySelector("[role=tab][aria-selected=true]")?.textContent.trim() || "财务";
    const blob = new Blob(["﻿" + lines.join("\r\n")], {type: "text/csv;charset=utf-8"});
    const link = document.createElement("a");
    link.href = URL.createObjectURL(blob);
    link.download = root.dataset.company+"-"+`${tab}-${today()}.csv`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  }));

  // ---------- statements ----------
  const statementKind = $("[data-statement-kind]");
  $("[data-report-month]").value = thisMonth();
  $("[data-report-start]").value = `${thisMonth()}-01`;
  $("[data-report-end]").value = today();
  $("[data-report-split]").addEventListener("change", () => loaders.statements().catch(error => say(error.message)));
  $("[data-report-scope]").addEventListener("change", () => loaders.statements().catch(error => say(error.message)));
  statementKind.addEventListener("change", () => {
    root.querySelectorAll("[data-statement-pl]").forEach(node => { node.hidden = statementKind.value !== "profit-loss"; });
    const range = statementKind.value === "waybill-margin";
    root.querySelectorAll("[data-statement-range]").forEach(node => { node.hidden = !range; });
    $("[data-statement-month-field]").hidden = range;
    loaders.statements().catch(error => say(error.message));
  });
  function head(...labels) {
    const row = document.createElement("tr");
    labels.forEach(([label, className]) => {
      const item = document.createElement("th");
      item.scope = "col"; item.textContent = label;
      if (className) item.className = className;
      row.append(item);
    });
    $("[data-report-head]").replaceChildren(row);
  }
  function badge(ok, good, bad) {
    const element = $("[data-report-badge]");
    element.hidden = false;
    element.textContent = ok ? good : bad;
    element.className = `finance-badge ${ok ? "finance-badge--ok" : "finance-badge--bad"}`;
  }
  function showFlow(data) {
    const section = $("[data-flow-section]");
    section.hidden = false;
    const view = $("[data-flow-view]");
    const note = $("[data-flow-note]");
    note.textContent = data.complete ? "已核对全部资金分录" :
      `预览 · 待确认 ${data.pending_count} 笔，共 ${money(data.pending_amount)} 元。确认后才可正式导出和结账。`;
    const categories = {operating: "经营活动", investing: "投资活动", financing: "筹资活动", transfer: "内部划转"};
    const states = {submitted: "待管理员确认", pending: "待分配", returned: "已退回", revoked: "已撤销", approved: "已确认", auto: "自动归集"};
    function display() {
      const host = $("[data-flow-rows]");
      host.replaceChildren();
      const summary = view.value === "summary";
      $("[data-report-table]").parentElement.hidden = !summary;
      for (const target of ["[data-excel='statements']", "[data-export-target='[data-report-table]']"]) {
        $(target).disabled = !data.complete || !summary;
      }
      if (summary) return;
      const groups = new Map();
      for (const entry of data.entries) {
        if (view.value === "pending" && ["auto", "approved"].includes(entry.status)) continue;
        if (!groups.has(entry.voucher_id)) groups.set(entry.voucher_id, []);
        groups.get(entry.voucher_id).push(entry);
      }
      if (!groups.size) host.textContent = "没有符合条件的现金流分录。";
      for (const [id, rows] of groups) {
        const group = document.createElement("section");
        const ref = rows.find(item => item.status !== "auto");
        const editable = ref && ["pending", "returned", "revoked"].includes(ref.status) && (canManage || superAdmin);
        const title = document.createElement("p");
        title.append(button(rows[0].voucher_no, () => openVoucher(id), "finance-link"), "　", rows[0].date);
        group.append(title);
        const editors = [];
        for (const entry of rows) {
          const line = document.createElement("p");
          line.textContent = [entry.account, entry.direction === "inflow" ? "流入" : "流出", entry.amount,
            entry.summary, states[entry.status], entry.basis.join("、")].filter(Boolean).join("　");
          group.append(line);
          if (editable && entry.status !== "auto") {
            const fields = document.createElement("div");
            const add = part => {
              const wrap = document.createElement("div");
              wrap.className = "finance-toolbar";
              const select = document.createElement("select");
              select.className = "review-input";
              select.setAttribute("aria-label", "现金流分类");
              select.add(new Option("选择分类", ""));
              for (const [value, label] of Object.entries(categories)) select.add(new Option(label, value));
              select.value = part?.category || "";
              const input = document.createElement("input");
              input.className = "review-input";
              input.inputMode = "decimal";
              input.setAttribute("aria-label", "分配金额");
              input.value = part?.amount || "";
              wrap.append(select, input, button("移除", () => wrap.remove()));
              fields.append(wrap);
              editors.push({wrap, select, input, entry});
            };
            if (entry.parts.length) entry.parts.forEach(add);
            else add({amount: entry.amount});
            group.append(fields, button("拆分金额", () => add(null)));
          } else {
            const detail = document.createElement("p");
            detail.className = "section-note";
            detail.textContent = entry.parts.map(part => [categories[part.category], part.amount, part.basis].join(" · ")).join("　");
            group.append(detail);
          }
        }
        if (ref?.reason) {
          const stamp = document.createElement("p");
          stamp.textContent = ref.reason;
          group.append(stamp);
        }
        if (editable || (superAdmin && ref)) {
          const actions = document.createElement("div");
          actions.className = "finance-toolbar";
          const reason = document.createElement("input");
          reason.className = "review-input";
          reason.placeholder = "分配或复核依据";
          reason.setAttribute("aria-label", reason.placeholder);
          reason.maxLength = 255;
          actions.append(reason);
          function action(label, key) {
            actions.append(button(label, async () => {
              if (!reason.value.trim()) throw new Error("请先填写分配或复核依据。");
              const body = {action: key, month: data.month, voucher_id: id, version: ref.version, fingerprint: ref.fingerprint, reason: reason.value.trim()};
              if (editable) body.parts = editors.filter(item => item.wrap.isConnected).map(item => ({
                entry_id: item.entry.entry_id, category: item.select.value, amount: item.input.value.trim()
              }));
              await send("/finance/cash-flow/allocations" + (editable ? "" : `/${ref.version}/review`), body);
              await loaders.statements();
            }));
          }
          if (editable) { action("提交分配", "submit"); if (superAdmin) action("直接确认", "confirm"); }
          else if (ref.status === "submitted") { action("确认分配", "approve"); action("退回", "return"); }
          else if (ref.status === "approved") action("撤销确认", "revoke");
          group.append(actions);
        }
        host.append(group);
      }
    }
    view.onchange = display;
    display();
  }
  let reportVersion = 0;
  let marginPage = 1;
  function marginParams() {
    const params = new URLSearchParams({start: $("[data-report-start]").value, end: $("[data-report-end]").value});
    root.querySelectorAll("[data-margin]").forEach(node => { if (node.value.trim()) params.set(node.dataset.margin, node.value.trim()); });
    return params;
  }
  loaders.statements = async (page = 1, ticket = null) => {
    $("[data-margin-pages]").replaceChildren();
    $("[data-margin-pages]").hidden = statementKind.value !== "waybill-margin";
    const version = ++reportVersion;
    $("[data-flow-section]").hidden = true;
    $("[data-flow-rows]").replaceChildren();
    $("[data-flow-view]").onchange = null;
    $("[data-report-table]").parentElement.hidden = false;
    $("[data-excel='statements']").disabled = statementKind.value === "cash-flow";
    $("[data-export-target='[data-report-table]']").disabled = statementKind.value === "cash-flow";
    const kind = statementKind.value;
    const body = $("[data-report-rows]");
    const foot = $("[data-report-foot]");
    foot.replaceChildren();
    $("[data-report-badge]").hidden = true;
    $("[data-report-note]").textContent = "";
    empty(body, 4, "正在读取…");
    const month = $("[data-report-month]").value || thisMonth();
    const split = $("[data-report-split]").value;
    $("[data-statement-scope]").hidden = !(kind === "profit-loss" && split);
    try {
    if (kind === "profit-loss" && split) {
      const scope = $("[data-report-scope]").value;
      const data = await get(`/finance/reports/profit-loss?month=${month}&split=${split}&scope=${scope}`);
      if (version !== reportVersion) return;
      head(["项目"], ...data.columns.map(column => [column.label, "num"]), ["合计", "num"]);
      body.replaceChildren(...data.rows.map(item => {
        const row = document.createElement("tr");
        if (item.subtotal) row.className = "finance-row--group";
        cell(row, item.label);
        data.columns.forEach(column => cell(row, money(item.values[column.key]), "num"));
        cell(row, money(item.total), "num");
        return row;
      }));
      $("[data-report-note]").textContent = `${data.start_date} 至 ${data.end_date}，按${split === "site_code" ? "网点" : "业务线"}拆分；“未指定”是分录上没有填写该维度的金额。网点和业务线来自来源设置、开单记账规则或手工凭证。`;
    } else if (kind === "profit-loss") {
      const data = await get(`/finance/reports/profit-loss?month=${month}`);
      if (version !== reportVersion) return;
      head(["项目"], ["本月金额", "num"], ["本年累计", "num"]);
      body.replaceChildren(...data.rows.map(item => {
        const row = document.createElement("tr");
        if (item.subtotal) row.className = "finance-row--group";
        cell(row, item.label); cell(row, money(item.month), "num"); cell(row, money(item.year_to_date), "num");
        return row;
      }));
      $("[data-report-note]").textContent = "小企业会计准则格式；不含期末结转凭证。所得税由代账公司计提，本表为 0。";
    } else if (kind === "balance-sheet") {
      const data = await get(`/finance/reports/balance-sheet?month=${month}`);
      if (version !== reportVersion) return;
      head(["项目"], ["期末余额", "num"]);
      const rows = [];
      const section = (title, items, total, totalLabel) => {
        const titleRow = document.createElement("tr");
        titleRow.className = "finance-row--group"; cell(titleRow, title); cell(titleRow, "");
        rows.push(titleRow);
        items.forEach(item => { const row = document.createElement("tr"); cell(row, `　${item.label}`); cell(row, money(item.amount), "num"); rows.push(row); });
        const totalRow = document.createElement("tr");
        totalRow.className = "finance-row--group"; cell(totalRow, totalLabel); cell(totalRow, money(total), "num");
        rows.push(totalRow);
      };
      section("资产", data.assets, data.total_assets, "资产合计");
      section("负债", data.liabilities, data.total_liabilities, "负债合计");
      section("所有者权益", data.equity, data.total_equity, "所有者权益合计");
      const sum = document.createElement("tr");
      sum.className = "finance-row--group"; cell(sum, "负债和所有者权益总计"); cell(sum, money(data.total_liabilities_and_equity), "num");
      rows.push(sum);
      body.replaceChildren(...rows);
      badge(data.balanced, "资产 = 负债 + 所有者权益", "资产负债表不平衡");
      $("[data-report-note]").textContent = `截至 ${data.as_of}。未结转的本年损益 ${money(data.unclosed_profit)} 已计入未分配利润。`;
    } else if (kind === "cash-flow") {
      const data = await get(`/finance/reports/cash-flow?month=${month}`);
      if (version !== reportVersion) return;
      showFlow(data);
      head(["项目"], ["流入", "num"], ["流出", "num"], ["净额", "num"]);
      const rows = [];
      data.rows.forEach(item => {
        const row = document.createElement("tr");
        row.className = "finance-row--group";
        cell(row, `${item.label}现金流量`); cell(row, money(item.inflow), "num"); cell(row, money(item.outflow), "num"); cell(row, money(item.net), "num");
        rows.push(row);
        item.details.forEach(detail => {
          const sub = document.createElement("tr");
          cell(sub, `　${detail.account}`); cell(sub, "", "num"); cell(sub, "", "num"); cell(sub, money(detail.amount), "num");
          rows.push(sub);
        });
      });
      body.replaceChildren(...rows);
      const total = document.createElement("tr");
      cell(total, "现金净增加额"); cell(total, ""); cell(total, ""); cell(total, money(data.net_change), "num");
      foot.replaceChildren(total);
      badge(data.balanced, "与资金科目变动一致", "与资金科目变动不一致");
      $("[data-report-note]").textContent = "按资金科目对方科目的现金流分类归集；资金科目之间的划转（含资金在途）不计入。";
    } else {
      const [people, projectsList] = await Promise.all([loadParties(), loadProjects()]);
      if (version !== reportVersion) return;
      for (const [field, label, options, describe] of [["party_id", "全部单位", people, partyLabel], ["project_id", "全部项目", projectsList, projectLabel]]) {
        const select = $(`[data-margin="${field}"]`);
        const value = select.value;
        select.replaceChildren(new Option(label, ""), ...options.map(item => new Option(describe(item), item.id)));
        if (value && !options.some(item => String(item.id) === value)) throw new Error("当前筛选对象已不可用，请重新选择。");
        select.value = value;
      }
      const params = marginParams();
      params.set("page", page);
      if (ticket !== null) { params.set("detail", "1"); params.set("waybill", ticket); }
      const data = await get(`/finance/reports/waybill-margin?${params}`);
      if (version !== reportVersion) return;
      const nav = $("[data-margin-pages]");
      const go = (n, no) => loaders.statements(n, no);
      if (ticket !== null) {
        head(["日期"], ["凭证号"], ["科目"], ["摘要"], ["借方", "num"], ["贷方", "num"]);
        body.replaceChildren(...data.entries.map(item => {
          const row = document.createElement("tr");
          cell(row, item.posting_date);
          cell(row, "").append(button(item.voucher_no, () => openVoucher(item.voucher_id), "finance-link"));
          cell(row, item.account_code); cell(row, item.summary);
          cell(row, money(item.debit), "num"); cell(row, money(item.credit), "num");
          return row;
        }));
        if (!data.entries.length) empty(body, 6, "该范围没有对应的分录。");
        nav.append(button("返回毛利表", () => go(marginPage, null)));
        $("[data-report-note]").textContent = `${ticket || "未归集"} · 总账分录。Excel 导出整个筛选范围的毛利表。`;
      } else {
        marginPage = page;
        head(["运单号"], ["收入", "num"], ["运单级成本", "num"], ["毛利", "num"], ["毛利率", "num"]);
        const line = (label, item, no = null) => {
          const row = document.createElement("tr");
          if (no === null) cell(row, label);
          else cell(row, "").append(button(label, () => go(1, no), "finance-link"));
          for (const field of ["revenue", "cost", "margin"]) cell(row, money(item[field]), "num");
          const rate = no ? data.rates[no] : null;
          cell(row, rate == null ? "—" : money(rate) + "%", "num");
          return row;
        };
        body.replaceChildren(...data.rows.map(item => line(item.waybill_no, item, item.waybill_no)));
        if (!data.rows.length) empty(body, 5, "期间内没有带运单号的收入或成本。");
        foot.replaceChildren(line("已归集", data.totals), line("未归集", data.unassigned, data.unassigned_count ? "" : null), line("全部合计", data.coverage));
        $("[data-report-note]").textContent = `共 ${data.total_count} 票，另有 ${data.unassigned_count} 条分录未归集。毛利仅扣除成本类科目。CSV 为当前页，Excel 为全部筛选结果。`;
      }
      if (page > 1) nav.append(button("上一页", () => go(page - 1, ticket)));
      nav.append(`第 ${page} 页`);
      if (ticket !== null ? data.more : page * data.page_size < data.total_count) nav.append(button("下一页", () => go(page + 1, ticket)));
    }
    } catch (error) {
      if (version !== reportVersion) return;
      empty(body, 4, "读取失败，请重新查询。");
      $("[data-excel='statements']").disabled = true;
      $("[data-export-target='[data-report-table]']").disabled = true;
      throw error;
    }
  };
  $("[data-report-month]").addEventListener("change", () => loaders.statements().catch(error => say(error.message)));
  $("[data-report-refresh]").addEventListener("click", () => loaders.statements().catch(error => say(error.message)));

  // ---------- period close ----------
  // 期末结转与结账（财务第②期，2026-12-05）在 finance_close.js。

  // ---------- Excel export (server-side xlsx) ----------
  function excelUrl(kind) {
    const value = selector => root.querySelector(selector)?.value || "";
    if (kind === "statements") {
      const report = statementKind.value;
      if (report === "waybill-margin") return `/finance/exports/waybill-margin.xlsx?${marginParams()}`;
      const params = new URLSearchParams({month: value("[data-report-month]") || thisMonth()});
      if (report === "profit-loss" && value("[data-report-split]")) { params.set("split", value("[data-report-split]")); params.set("scope", value("[data-report-scope]")); }
      return `/finance/exports/${report}.xlsx?${params}`;
    }
    const builders = {
      "trial-balance": () => ({month: value("[data-trial-month]") || thisMonth(), include_zero: root.querySelector("[data-trial-zero]")?.checked ? "1" : ""}),
      journal: () => ({month: value("[data-journal-month]") || thisMonth()}),
      ledger: () => ({account: value("[data-ledger-account]"), start: value("[data-ledger-start]"), end: value("[data-ledger-end]")}),
      aging: () => ({as_of: value("[data-aging-as-of]") || today(), kind: value("[data-aging-kind]")}),
      statement: () => ({party_id: value("[data-statement-party]"), start: value("[data-statement-start]"), end: value("[data-statement-end]")}),
    };
    return `/finance/exports/${kind}.xlsx?${new URLSearchParams(builders[kind]())}`;
  }
  async function downloadExcel(url) {
    const response = await fetch(url, {credentials: "same-origin", headers: {"X-Requested-With": "XMLHttpRequest"}});
    if (!response.ok) {
      const payload = await response.json().catch(() => ({}));
      throw new Error(payload.message || "导出失败。");
    }
    const disposition = response.headers.get("Content-Disposition") || "";
    const match = /filename\*=UTF-8''([^;]+)/.exec(disposition);
    const link = document.createElement("a");
    link.href = URL.createObjectURL(await response.blob());
    link.download = (root.dataset.company ? root.dataset.company+"-" : "") + (match ? decodeURIComponent(match[1]) : "财务导出.xlsx");
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  }
  root.financeApi.downloadExcel = downloadExcel;
  root.querySelectorAll("[data-excel]").forEach(control => control.addEventListener("click", async () => {
    const kind = control.dataset.excel;
    if (kind === "ledger" && !root.querySelector("[data-ledger-account]")?.value) { say("请先选择科目并查询。"); return; }
    if (kind === "statement" && !root.querySelector("[data-statement-party]")?.value) { say("请先选择往来单位。"); return; }
    control.disabled = true;
    try { await downloadExcel(excelUrl(kind)); } catch (error) { say(error.message); } finally { control.disabled = false; }
  }));

  // ---------- accounts ----------
  const accountDialog = main.querySelector("[data-account-dialog]");
  const accountForm = accountDialog.querySelector("[data-account-form]");
  const accountMessage = accountDialog.querySelector("[data-account-message]");
  accountDialog.querySelectorAll("[data-dialog-close]").forEach(item => item.addEventListener("click", () => accountDialog.close()));
  loaders.accounts = async () => {
    const body = $("[data-account-rows]");
    const columns = superAdmin ? 7 : 6;
    empty(body, columns, "正在读取…");
    await loadAccounts(true);
    body.replaceChildren(...accounts.map(item => {
      const row = document.createElement("tr");
      if (item.is_group) row.className = "finance-row--group";
      cell(row, item.code);
      const name = cell(row, item.name);
      name.style.paddingInlineStart = `${12 + (item.code.length - 4) * 8}px`;
      cell(row, ROOT_TEXT[item.root_type]); cell(row, ACCOUNT_TYPE_TEXT[item.account_type]);
      cell(row, item.normal_balance === "debit" ? "借" : "贷");
      cell(row, [!item.is_active && "已停用", item.frozen && "已冻结", item.is_group && "有下级", item.requires_waybill && "需运单号", item.requires_party && "需往来单位",
        ...AUX_FLAGS.filter(([flag]) => item[flag]).map(([, label]) => `需${label}`)].filter(Boolean).join(" · ") || "可记账");
      if (superAdmin) {
        const edit = document.createElement("button");
        edit.type = "button"; edit.className = "ghost-btn"; edit.textContent = "编辑";
        edit.addEventListener("click", () => openAccount(item));
        cell(row, "").append(edit);
      }
      return row;
    }));
  };
  function openAccount(item) {
    const editing = Boolean(item);
    accountDialog.querySelector("[data-account-title]").textContent = editing ? `编辑科目 ${item.code}` : "新增科目";
    accountForm.reset();
    accountForm.code.value = item?.code || "";
    accountForm.code.disabled = editing;
    accountForm.name.value = item?.name || "";
    accountForm.account_type.value = item?.account_type || "";
    accountForm.requires_waybill.checked = Boolean(item?.requires_waybill);
    accountForm.requires_party.checked = Boolean(item?.requires_party);
    AUX_FLAGS.forEach(([flag]) => { accountForm[flag].checked = Boolean(item?.[flag]); });
    const syncInherited = () => {
      const code = editing ? item.code : accountForm.code.value.trim();
      const parent = code.length > 4 ? accounts.find(entry => entry.code === code.slice(0, -2)) : null;
      const inherited = parent ? requiredAux(parent) : new Set();
      const note = accountDialog.querySelector("[data-account-inherited]");
      note.hidden = !inherited.size;
      note.textContent = inherited.size
        ? `上级科目已要求必填${AUX_FLAGS.filter(([flag]) => inherited.has(flag)).map(([, label]) => label).join("、")}，本科目跟着上级。` : "";
    };
    syncInherited();
    accountForm.is_active.checked = item ? item.is_active : true;
    accountForm.frozen.checked = Boolean(item?.frozen);
    accountDialog.querySelectorAll("[data-edit-only]").forEach(node => { node.hidden = !editing; });
    const syncTopOnly = () => accountDialog.querySelectorAll("[data-top-only]").forEach(node => {
      node.hidden = editing || accountForm.code.value.trim().length > 4;
    });
    accountForm.code.oninput = () => { syncTopOnly(); syncInherited(); };
    syncTopOnly();
    say("", accountMessage);
    const actionsBox = accountDialog.querySelector("[data-account-actions]");
    actionsBox.replaceChildren();
    const run = async (work, message) => {
      try { await work(); accountDialog.close(); accounts = []; await loaders.accounts(); say(message); }
      catch (error) { say(error.message, accountMessage); }
    };
    if (editing) {
      if (!item.has_entries && !item.is_group) {
        actionsBox.append(button("删除", () => run(async () => {
          if (!await boyiAsk(`确定删除科目 ${item.code}？`)) throw new Error("已取消。");
          await send(`/finance/accounts/${item.code}/delete`, {expected_revision: item.revision});
        }, "科目已删除。"), "ghost-btn ghost-btn--danger"));
      }
      actionsBox.append(button("保存", () => run(() => {
        const body = {expected_revision: item.revision, name: accountForm.name.value.trim(), is_active: accountForm.is_active.checked,
          frozen: accountForm.frozen.checked, requires_waybill: accountForm.requires_waybill.checked};
        if (accountForm.requires_party.checked !== item.requires_party) body.requires_party = accountForm.requires_party.checked;
        AUX_FLAGS.forEach(([flag]) => { if (accountForm[flag].checked !== Boolean(item[flag])) body[flag] = accountForm[flag].checked; });
        if (accountForm.account_type.value && accountForm.account_type.value !== item.account_type) body.account_type = accountForm.account_type.value;
        return send(`/finance/accounts/${item.code}`, body);
      }, "科目已保存。"), "primary-btn"));
    } else {
      actionsBox.append(button("新增", () => run(() => {
        const code = accountForm.code.value.trim();
        const body = {code, name: accountForm.name.value.trim(), requires_waybill: accountForm.requires_waybill.checked};
        AUX_FLAGS.forEach(([flag]) => { if (accountForm[flag].checked) body[flag] = true; });
        if (accountForm.account_type.value) body.account_type = accountForm.account_type.value;
        if (code.length === 4) Object.assign(body, {root_type: accountForm.root_type.value, normal_balance: accountForm.normal_balance.value,
          requires_party: accountForm.requires_party.checked});
        return send("/finance/accounts", body);
      }, "科目已新增。"), "primary-btn"));
    }
    accountDialog.showModal();
  }
  $("[data-account-new]")?.addEventListener("click", () => openAccount(null));

  // ---------- settings ----------
  const settingsForm = $("[data-settings-form]");
  loaders.settings = async () => {
    await loadAccounts(true);
    settings = await get("/finance/settings");
    settingsForm.start_month.value = settings.start_month || "";
    settingsForm.start_month.disabled = !superAdmin || settings.start_month_locked;
    settingsForm.querySelector("[data-settings-lock]").textContent = settings.start_month_locked
      ? "总账已有分录，启用月已锁定。" : "启用月之前的日期不能记账；期初凭证只能记在启用月。一旦有分录即锁定。";
    settingsForm.querySelectorAll("select[data-account-type]").forEach(select => {
      select.replaceChildren(...postable().filter(item => item.account_type === select.dataset.accountType)
        .map(item => new Option(accountLabel(item), item.code)));
      select.value = settings[select.name];
      select.disabled = !superAdmin;
    });
    await loadDocRules();
    await loaders.sources();
  };
  settingsForm.addEventListener("submit", async event => {
    event.preventDefault();
    if (!superAdmin || !settings) return;
    const body = {expected_revision: settings.revision};
    if (!settings.start_month_locked && settingsForm.start_month.value) body.start_month = settingsForm.start_month.value;
    settingsForm.querySelectorAll("select[data-account-type]").forEach(select => {
      if (select.value && select.value !== settings[select.name]) body[select.name] = select.value;
    });
    if (Object.keys(body).length === 1 || (body.start_month === settings.start_month && Object.keys(body).length === 2)) { say("没有修改。"); return; }
    try { await send("/finance/settings", body); dirtyForms.delete(settingsForm); await loaders.settings(); say("财务设置已保存。"); }
    catch (error) { say(error.message); }
  });


})();
