// 财务第③期出纳（2026-12-05 用户定）：日记账（出纳登记后由会计复核入账）、银行对账（导入银行 Excel / 读取融辉明细、核对、
// 人勾选生成日记账、余额调节表）、资金报表（现金银行统计、流水查询、资金分析），以及“设置”里的资金账户、收支类型、核对设置。
// 规则、金额、核对与报表全部在服务端（shared/finance/cash），页面只显示；金额只按字符串和整数（万分之一）处理。
(() => {
  "use strict";
  const main = document.querySelector(".main-content:not([hidden])") || document;
  const root = main.querySelector("[data-finance-ledger]");
  const api = root?.financeApi;
  if (!api || root.dataset.cashInitialized) return;
  root.dataset.cashInitialized = "true";
  const {get, send, money, units, cell, empty, say, button, today, loaders, loaded, $, request,
    loadAccounts, loadParties, accounts, parties, partyLabel, accountLabel, postable} = api;
  const status = root.querySelector("[data-finance-status]");
  const notify = text => (window.boyiNotify ? window.boyiNotify(text) : say(text));
  const toast = text => (window.BoyiFeedback?.toast ? window.BoyiFeedback.toast(text) : say(text));
  const ask = text => (window.boyiAsk ? window.boyiAsk(text) : Promise.resolve(false));
  const el = (tag, className = "", text = "") => {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text) node.textContent = text;
    return node;
  };
  // "120.5000" → "120.5"（编辑框里显示原值，不按两位小数四舍五入）。
  const plain = text => (String(text).includes(".") ? String(text).replace(/0+$/, "").replace(/\.$/, "") : String(text));
  const dash = text => (text === null || text === undefined || text === "" ? "—" : text);
  const monthStart = () => `${today().slice(0, 8)}01`;
  const openVoucher = id => root.financeApi.openVoucher(id);
  const voucherLink = (id, label) => {
    const link = el("button", "finance-link", label || `#${id}`);
    link.type = "button";
    link.addEventListener("click", () => openVoucher(id).catch(error => say(error.message)));
    return link;
  };
  const query = params => new URLSearchParams(Object.entries(params).filter(([, value]) => value !== "" && value !== null && value !== undefined)).toString();
  function closers(dialog, protect = false) {
    const close = protect ? api.protectDialog(dialog, () => dialog.inert) : () => dialog.close();
    dialog.querySelectorAll("[data-dialog-close]").forEach(item => item.addEventListener("click", close));
  }
  function segment(buttons, value) {
    buttons.forEach(item => item.setAttribute("aria-pressed", String(Object.values(item.dataset)[0] === value)));
  }

  // ---------- shared data ----------
  let funds = null; // {accounts, can_add_bank, platform_accounts}
  let categories = null;
  async function loadFunds(force = false) {
    if (!funds || force) funds = await get("/finance/cash/fund-accounts");
    return funds;
  }
  async function loadCategories(force = false) {
    if (!categories || force) categories = await get("/finance/cash/categories");
    return categories;
  }
  const enabledFunds = () => (funds?.accounts || []).filter(item => item.is_enabled);
  const fundLabel = item => `${item.display_name}（${item.account_code}）`;
  function fillFundSelect(select, {keep = true, exclude = null, blank = null} = {}) {
    const previous = keep ? select.value : "";
    const options = enabledFunds().filter(item => item.account_code !== exclude).map(item => new Option(fundLabel(item), item.account_code));
    select.replaceChildren(...(blank ? [new Option(blank, "")] : []), ...options);
    if (previous && [...select.options].some(option => option.value === previous)) select.value = previous;
  }
  const categoryById = id => (categories || []).find(item => item.id === Number(id));
  function fillCategorySelect(select, direction, selected) {
    const items = (categories || []).filter(item => item.direction === direction && (item.is_active || item.id === Number(selected)));
    select.replaceChildren(new Option("请选择", ""), ...items.map(item => new Option(item.name, String(item.id))));
    select.value = selected ? String(selected) : "";
  }
  function fillPartySelect(select, selected) {
    select.replaceChildren(new Option("请选择", ""), ...(parties() || []).filter(item => item.is_active || item.id === Number(selected))
      .map(item => new Option(partyLabel(item), String(item.id))));
    select.value = selected ? String(selected) : "";
  }
  const invalidate = () => { ["cash", "bank", "cashreports"].forEach(tab => loaded.delete(tab)); };

  // ---------- 日记账 ----------
  const cashAccount = $("[data-cash-account]");
  const cashStart = $("[data-cash-start]");
  const cashEnd = $("[data-cash-end]");
  const cashQuery = $("[data-cash-query]");
  const cashRows = $("[data-cash-rows]");
  const cashTotals = $("[data-cash-totals]");
  const cashColumns = () => api.canManage ? 11 : 10;
  cashStart.value = monthStart();
  cashEnd.value = today();
  function totals(target, items) {
    target.replaceChildren(...items.map(([label, value]) => {
      const box = el("div");
      box.append(el("dt", "", label), el("dd", "", money(value)));
      return box;
    }));
  }
  api.selectCashSource = async voucher => {
    await loadFunds(true);
    const line = voucher.lines.find(item => enabledFunds().some(fund => fund.account_code === item.account_code));
    if (!line) throw new Error("这张凭证没有可查询的启用资金账户。");
    fillFundSelect(cashAccount);
    cashAccount.value = line.account_code;
    cashStart.value = cashEnd.value = voucher.posting_date;
    cashQuery.value = "";
  };
  let cashSequence = 0;
  loaders.cash = async () => {
    const sequence = ++cashSequence;
    const register = $("[data-book-register]");
    register.replaceChildren();
    await Promise.all([loadFunds(), loadCategories()]);
    if (sequence !== cashSequence) return;
    fillFundSelect(cashAccount);
    if (!cashAccount.value) { cashTotals.replaceChildren(); empty(cashRows, cashColumns(), "还没有启用的资金账户，请超级管理员在“设置 → 资金账户”里添加。"); return; }
    cashTotals.replaceChildren();
    empty(cashRows, cashColumns(), "正在读取…");
    const data = await get(`/finance/cash/journal?${query({account: cashAccount.value, start: cashStart.value, end: cashEnd.value, q: cashQuery.value.trim()})}`);
    if (sequence !== cashSequence) return;
    register.dataset.closing=String(data.closing_balance);
    try { await api.showCash?.(); }
    catch (error) { if (sequence === cashSequence) register.textContent = "登记读取失败 · " + error.message; }
    if (sequence !== cashSequence) return;
    totals(cashTotals, [["期初余额", data.opening_balance], ["本期收入", data.income], ["本期支出", data.expense], ["期末余额", data.closing_balance]]);
    if (!data.rows.length) { empty(cashRows, cashColumns(), "这段日期没有收支。"); return; }
    cashRows.replaceChildren(...data.rows.map(item => {
      const row = document.createElement("tr");
      row.dataset.cashVoucher = item.voucher_id;
      cell(row, item.posting_date);
      cell(row, "").append(voucherLink(item.voucher_id, item.voucher_no));
      cell(row, item.summary); cell(row, dash(item.category_name));
      cell(row, dash(item.counterparty_name || item.party_name));
      cell(row, item.counter_account ? `${item.counter_account.code} ${item.counter_account.name}` : "多个科目");
      cell(row, item.income ? money(item.income) : "", "num"); cell(row, item.expense ? money(item.expense) : "", "num");
      cell(row, money(item.balance), "num");
      cell(row, [item.source === "journal" ? "日记账" : "凭证录入", item.reviewed ? "已审核" : "未审核", item.reconciled ? "已核对" : ""].filter(Boolean).join(" · "));
      if (api.canManage) {
        const actions = cell(row, "");
        if (item.editable) {
          actions.append(button("修改", () => openEntry(item.voucher_id), "ghost-btn", status));
          actions.append(button("删除", async () => {
            if (!await ask(`删除这笔日记账（${item.voucher_no}）？对应的凭证一起删除。`)) return;
            await send(`/finance/cash/journal/${item.voucher_id}/delete`, {expected_revision: item.revision});
            invalidate(); await loaders.cash(); toast("已删除。");
          }, "ghost-btn ghost-btn--danger", status));
        }
      }
      return row;
    }));
    if (data.truncated) say("这段日期笔数太多，只显示了前面一部分，请缩短日期范围。");
  };
  $("[data-cash-refresh]").addEventListener("click", () => loaders.cash().catch(error => say(error.message)));
  const refreshCash = () => loaders.cash().catch(error => say(error.message));
  for (const item of [cashAccount, cashStart, cashEnd]) item.addEventListener("change", refreshCash);
  cashQuery.onkeydown = event => { if (event.key === "Enter" && !event.isComposing) { event.preventDefault(); refreshCash(); } };

  const entryDialog = main.querySelector("[data-cash-entry-dialog]");
  const entryForm = entryDialog.querySelector("[data-cash-entry-form]");
  const entryMessage = entryDialog.querySelector("[data-cash-entry-message]");
  const directionButtons = [...entryDialog.querySelectorAll("[data-cash-direction]")];
  let entryDirection = "in";
  closers(entryDialog, true);
  entryForm.onsubmit = event => event.preventDefault();
  function syncEntry() {
    segment(directionButtons, entryDirection);
    const category = categoryById(entryForm.category_id.value);
    entryDialog.querySelector("[data-cash-transfer]").hidden = !category?.is_transfer;
    entryDialog.querySelector("[data-transfer-label]").textContent = entryDirection === "in" ? "转出账户" : "转入账户";
    for (const key of ["counterparty_name", "waybill_no"]) {
      const field = entryForm.elements[key];
      field.closest("label").hidden = Boolean(category?.is_transfer && !field.dataset.existingTransfer);
    }
    entryDialog.querySelectorAll("[data-cod-field]").forEach(field => { field.hidden = category?.counter_account !== "224101"; });
    entryDialog.querySelector("[data-cash-party]").hidden = !category?.requires_party;
    fillFundSelect(entryForm.transfer_account, {exclude: entryForm.account_code.value, blank: "请选择"});
  }
  directionButtons.forEach(item => item.addEventListener("click", () => {
    if (entryDirection === item.dataset.cashDirection) return;
    entryDirection = item.dataset.cashDirection;
    entryForm.category_id.dispatchEvent(new Event("input", {bubbles:true}));
    fillCategorySelect(entryForm.category_id, entryDirection, null);
    syncEntry();
  }));
  entryForm.category_id.addEventListener("change", syncEntry);
  entryForm.account_code.addEventListener("change", syncEntry);
  api.editRegistration = row => openEntry(null,row);
  async function openEntry(voucherId = null, registration = null) {
    await Promise.all([loadFunds(), loadCategories(), loadParties()]);
    const current = voucherId ? await get(`/finance/cash/journal/${voucherId}`) : registration;
    entryForm.reset();
    say("", entryMessage);
    entryDialog.querySelector("[data-cash-entry-title]").textContent = registration ? (registration.returned ? "修正退回登记" : "修改登记") : current ? `修改日记账 ${current.voucher_no}` : "记一笔";
    entryDialog.querySelector("[data-entry-receipt]").hidden = !!voucherId;
    entryDialog.querySelector("[data-entry-previous]").hidden = !registration?.attachment;
    if (registration?.returned) say("退回原因 · " + registration.returned, entryMessage);
    fillFundSelect(entryForm.account_code, {keep: false});
    entryForm.account_code.value = current?.account_code || cashAccount.value || entryForm.account_code.value;
    entryDirection = current?.direction || "in";
    fillCategorySelect(entryForm.category_id, entryDirection, current?.category_id);
    fillPartySelect(entryForm.party_id, current?.party_id);
    entryForm.posting_date.value = current?.posting_date || api.periodDate();
    entryForm.amount.value = current ? plain(current.amount) : "";
    entryForm.summary.value = current?.summary || "";
    for (const key of ["waybill_no", "cod_channel", "trade_ref"]) entryForm.elements[key].value = current?.[key] || "";
    entryForm.counterparty_name.value = current?.counterparty_name || "";
    // 历史转账可能带有可选运单号或户名，修改摘要时不得将它们清空。
    for (const key of ["counterparty_name", "waybill_no"])
      entryForm.elements[key].dataset.existingTransfer = current?.transfer_account && current[key] ? "1" : "";
    syncEntry();
    if (current?.transfer_account) entryForm.transfer_account.value = current.transfer_account;
    entryDialog.querySelector("[data-cash-entry-actions]").replaceChildren(button(current ? "保存修改" : "保存", async () => {
      const amount = units(entryForm.amount.value);
      if (amount === null || amount <= 0n) throw new Error("金额请填正数，最多 4 位小数。");
      if (!entryForm.posting_date.value || !entryForm.summary.value.trim()) throw new Error("请填写登记日期和摘要。");
      const category = categoryById(entryForm.category_id.value);
      if (!category) throw new Error("请选择收支类型。");
      const body = {account_code: entryForm.account_code.value, posting_date: entryForm.posting_date.value, direction: entryDirection,
        amount: entryForm.amount.value.trim().replace(/,/g, ""), category_id: category.id, summary: entryForm.summary.value.trim(),
        counterparty_name: entryForm.counterparty_name.closest("label").hidden ? "" : entryForm.counterparty_name.value.trim()};
      if (category.is_transfer) {
        if (!entryForm.transfer_account.value || entryForm.transfer_account.value === body.account_code) throw new Error("请选择另一个资金账户。");
        body.transfer_account = entryForm.transfer_account.value;
      }
      if (category.requires_party && entryForm.party_id.value) body.party_id = Number(entryForm.party_id.value);
      if (!entryForm.waybill_no.closest("label").hidden && entryForm.waybill_no.value.trim()) body.waybill_no = entryForm.waybill_no.value.trim();
      if (category.counter_account === "224101") {
        body.cod_channel = entryForm.cod_channel.value;
        body.trade_ref = entryForm.trade_ref.value.trim();
      }
      entryDialog.inert = true;
      try {
        if (voucherId) await send(`/finance/cash/journal/${voucherId}`, {...body, expected_revision: current.revision});
        else {
          const file = entryForm.elements.receipt.files[0];
          let attachment = registration?.attachment || null;
          if (file) {
            if (!["image/jpeg","image/png"].includes(file.type) || file.size > 290 * 1024)
              throw new Error("请选择 290 KB 以内的 JPG 或 PNG。");
            attachment = await new Promise((resolve,reject) => {
              const reader = new FileReader();
              reader.onload = () => resolve(reader.result);
              reader.onerror = () => reject(new Error("无法读取凭据。"));
              reader.readAsDataURL(file);
            });
          }
          await send("/finance/cash-registrations", {entry:body, attachment, ...(registration ? {id:registration.id,revision:registration.revision} : {})});
        }
        entryDialog.close();
      } finally { entryDialog.inert = false; }
      invalidate();
      if (!root.querySelector("[data-panel=cash]").hidden) await loaders.cash();
      toast(voucherId ? "日记账已修改。" : "已登记，等待会计复核。");
    }, "primary-btn", entryMessage));
    entryDialog.showModal();
  }
  $("[data-cash-new]")?.addEventListener("click", () => openEntry().catch(error => say(error.message)));

  // ---------- 银行对账 ----------
  const bankAccount = $("[data-bank-account]");
  const bankStart = $("[data-bank-start]");
  const bankEnd = $("[data-bank-end]");
  const bankAsOf = $("[data-bank-as-of]");
  const viewButtons = [...root.querySelectorAll("[data-bank-view]")];
  const openOnly = $("[data-bank-open-only]");
  bankStart.value = monthStart();
  bankEnd.value = today();
  bankAsOf.value = today();
  let bankView = "match", bankSequence = 0, reconciling = false;
  let reconcile = null, reviewEntries = [];
  const picked = {lines: new Set(), entries: new Set(), statements: new Set()};
  const currentFund = () => enabledFunds().find(item => item.account_code === bankAccount.value) || null;
  function checkbox(set, id, onChange) {
    const box = document.createElement("input");
    box.type = "checkbox";
    box.checked = set.has(id);
    box.setAttribute("aria-label", "选择这一行");
    box.addEventListener("change", () => { if (box.checked) set.add(id); else set.delete(id); onChange(); });
    return box;
  }
  function selectedTotal(items) {
    let total = 0n;
    for (const item of items) {
      const value = String(item.amount ?? "");
      const amount = units(value.replace(/^-/,""));
      if (amount === null) return null;
      total += value.startsWith("-") ? -amount : amount;
    }
    return total;
  }
  function selectedMoney(value) {
    if (value === null) return "待核对";
    const whole = value < 0n ? -value : value;
    const parts = String(whole % 10000n).padStart(4, "0");
    return (value < 0n ? "-" : "") + (whole / 10000n) + "." + (parts.endsWith("00") ? parts.slice(0,2) : parts);
  }
  function syncMatchButtons() {
    if (!api.canManage) return;
    const selection = $("[data-bank-selection]");
    selection.hidden = !reconcile || (!picked.lines.size && !picked.entries.size);
    $("[data-bank-auto]").disabled = !reconcile || reconciling;
    if (selection.hidden) return;
    const lines = reconcile.statements.filter(item => picked.lines.has(item.id));
    const entries = reviewEntries.filter(item => picked.entries.has(item.id));
    const open = [...lines, ...entries].every(item => !item.reconciled);
    const left = selectedTotal(lines), right = selectedTotal(entries);
    const valid = left !== null && right !== null && picked.lines.size === lines.length && picked.entries.size === entries.length;
    const match = valid && left !== 0n && left === right;
    $("[data-bank-selected]").textContent = `对账单 ${lines.length} 笔 ${selectedMoney(left)} · 日记账 ${entries.length} 笔 ${selectedMoney(right)} · 差额 ${selectedMoney(valid ? left - right : null)}`
      + (valid && left === 0n && right === 0n ? "（合计为零，不能核对）" : "");
    $("[data-bank-manual]").disabled = reconciling || !match || !open;
    $("[data-bank-cancel]").disabled = reconciling || open;
    $("[data-bank-generate]").disabled = reconciling || !open || !valid || !lines.length || !!entries.length;
  }
  function stateText(item) { return item.reconciled ? "已核对" : "未核对"; }
  function renderMatch() {
    const onlyOpen = openOnly.checked;
    const conflictOnly = $("[data-bank-conflicts]").checked;
    const statements = reconcile.statements.filter(item => (!onlyOpen || !item.reconciled) && (!conflictOnly || item.conflict));
    const candidates = new Map(statements.flatMap(item => (item.conflict?.candidates || []).map(c => [c.id, c])));
    const entries = conflictOnly ? [...candidates.values()] : reconcile.entries.filter(item => !onlyOpen || !item.reconciled);
    reviewEntries = entries;
    const visibleStatements = new Set(statements.map(item => item.id)), visibleEntries = new Set(entries.map(item => item.id));
    for (const id of picked.lines) if (!visibleStatements.has(id)) picked.lines.delete(id);
    for (const id of picked.entries) if (!visibleEntries.has(id)) picked.entries.delete(id);
    const statementBody = $("[data-bank-statement-rows]");
    const entryBody = $("[data-bank-entry-rows]");
    const columns = api.canManage ? 7 : 6;
    if (!statements.length) empty(statementBody, columns, conflictOnly ? "没有匹配冲突。" : onlyOpen ? "没有未核对的对账单。" : "这段日期没有对账单，先到“对账单”里导入。");
    else statementBody.replaceChildren(...statements.map(item => {
      const row = document.createElement("tr");
      if (item.reconciled) row.className = "finance-row--matched";
      if (api.canManage) cell(row, "").append(checkbox(picked.lines, item.id, syncMatchButtons));
      cell(row, item.business_date); cell(row, dash(item.summary)); cell(row, dash(item.counterparty));
      cell(row, item.income ? money(item.income) : "", "num"); cell(row, item.expense ? money(item.expense) : "", "num");
      const state = cell(row, stateText(item));
      if (item.conflict) {
        state.textContent = item.conflict.reason;
        for (const c of item.conflict.candidates) {
          state.append(el("div", "section-note", [c.posting_date, c.voucher_no, c.counterparty_name, c.summary, money(c.amount)].filter(Boolean).join(" · ")));
        }
      }
      return row;
    }));
    if (!entries.length) empty(entryBody, columns, conflictOnly ? "没有待选择的候选分录。" : onlyOpen ? "没有未核对的日记账。" : "这段日期没有日记账。");
    else entryBody.replaceChildren(...entries.map(item => {
      const row = document.createElement("tr");
      if (item.reconciled) row.className = "finance-row--matched";
      if (api.canManage) cell(row, "").append(checkbox(picked.entries, item.id, syncMatchButtons));
      cell(row, item.posting_date); cell(row, "").append(voucherLink(item.voucher_id, item.voucher_no));
      cell(row, item.summary);
      cell(row, item.income ? money(item.income) : "", "num"); cell(row, item.expense ? money(item.expense) : "", "num");
      cell(row, stateText(item));
      return row;
    }));
    $("[data-bank-counts]").textContent = `未核对：对账单 ${reconcile.counts.statements_open} 笔，日记账 ${reconcile.counts.entries_open} 笔`;
    const rule = reconcile.settings;
    $("[data-bank-rule]").textContent = `自动核对：金额和方向相同、日期相差不超过 ${rule.date_window_days} 天${rule.require_counterparty ? "、对方户名相同" : ""}的一对一。手工核对可以多对多，两边合计要相等。未核对的对账单可勾选后“生成日记账”。`;
    syncMatchButtons();
  }
  async function loadMatch() {
    const sequence = ++bankSequence;
    reconcile = null; picked.lines.clear(); picked.entries.clear();
    $("[data-bank-counts]").textContent = "";
    syncMatchButtons();
    empty($("[data-bank-statement-rows]"), api.canManage ? 7 : 6, "正在读取…");
    empty($("[data-bank-entry-rows]"), api.canManage ? 7 : 6, "正在读取…");
    const scope = {account: bankAccount.value, start: bankStart.value, end: bankEnd.value};
    let data;
    try {
      data = await get(`/finance/cash/reconcile?${query(scope)}`);
      if (data.account_code !== scope.account || data.date_from !== scope.start || data.date_to !== scope.end ||
          !Array.isArray(data.entries) || !Array.isArray(data.statements) || !data.counts || !data.settings)
        throw new Error("账户、期间或对账记录不一致，请重新查询。");
    } catch (error) {
      if (sequence !== bankSequence || bankView !== "match") return;
      for (const side of ["statement","entry"]) empty($(`[data-bank-${side}-rows]`), api.canManage ? 7 : 6, error.message);
      return;
    }
    if (sequence !== bankSequence || bankView !== "match") return;
    reconcile = data;
    renderMatch();
  }
  async function loadStatementLines() {
    const sequence = ++bankSequence;
    picked.statements.clear();
    $("[data-bank-opening]").textContent = "";
    if ($("[data-bank-delete]")) $("[data-bank-delete]").hidden = true;
    const body = $("[data-bank-line-rows]");
    const columns = api.canManage ? 10 : 9;
    const fund = currentFund();
    const platform = $("[data-bank-platform]");
    if (platform) platform.hidden = fund?.kind !== "platform";
    empty(body, columns, "正在读取…");
    const data = await get(`/finance/cash/statements?${query({account: bankAccount.value, start: bankStart.value, end: bankEnd.value, status: "all"})}`);
    if (sequence !== bankSequence || bankView !== "statements") return;
    $("[data-bank-opening]").textContent = data.statement_opening_date
      ? `对账单期初：${data.statement_opening_date} 余额 ${money(data.statement_opening_balance)}`
      : "还没填对账单期初（超级管理员在“设置 → 资金账户”里填），余额调节表会用最近一行的余额。";
    const deleteButton = $("[data-bank-delete]");
    const sync = () => { if (deleteButton) {
      deleteButton.hidden = deleteButton.disabled = !picked.statements.size;
      deleteButton.textContent = `删除所选 ${picked.statements.size} 行`;
    } };
    if (!data.rows.length) { empty(body, columns, "这段日期没有对账单。"); sync(); return; }
    body.replaceChildren(...data.rows.map(item => {
      const row = document.createElement("tr");
      if (item.reconciled) row.className = "finance-row--matched";
      if (api.canManage) {
        const box = cell(row, "");
        if (item.origin === "import" && !item.reconciled) box.append(checkbox(picked.statements, item.id, sync));
      }
      cell(row, item.business_date); cell(row, dash(item.summary)); cell(row, dash(item.counterparty)); cell(row, dash(item.reference));
      cell(row, item.income ? money(item.income) : "", "num"); cell(row, item.expense ? money(item.expense) : "", "num");
      cell(row, item.balance_after ? money(item.balance_after) : "", "num");
      cell(row, item.origin === "import" ? "导入" : `连接器：${item.source_name}`); cell(row, stateText(item));
      return row;
    }));
    sync();
  }
  function balanceSide(title, start, startValue, plus, minus, endLabel, endValue) {
    const box = el("section", "finance-balance-side");
    box.append(el("h2", "", title));
    const line = (label, value, className = "") => {
      const item = el("div", `finance-balance-line ${className}`.trim());
      item.append(el("span", "", label), el("strong", "", value === null ? "无法计算" : money(value)));
      return item;
    };
    const list = rows => {
      if (!rows.length) return null;
      const items = el("ul", "finance-balance-items");
      rows.slice(0, 20).forEach(row => items.append(el("li", "", `${row.posting_date || row.business_date} ${row.summary || ""} ${money(row.income || row.expense || row.amount)}`)));
      if (rows.length > 20) items.append(el("li", "", `另有 ${rows.length - 20} 笔`));
      return items;
    };
    box.append(line(start, startValue));
    [plus, minus].forEach(([label, part, sign]) => {
      box.append(line(`${sign} ${label}`, part.total));
      const items = list(part.rows);
      if (items) box.append(items);
    });
    box.append(line(endLabel, endValue, "finance-balance-line--total"));
    return box;
  }
  async function loadBalance() {
    const sequence = ++bankSequence;
    $("[data-bank-balance-badge]").hidden = true;
    $("[data-bank-balance-note]").textContent = "";
    const target = $("[data-bank-balance]");
    target.replaceChildren(el("p", "section-note", "正在计算…"));
    const data = await get(`/finance/cash/balance-table?${query({account: bankAccount.value, as_of: bankAsOf.value})}`);
    if (sequence !== bankSequence || bankView !== "balance") return;
    const badge = $("[data-bank-balance-badge]");
    badge.hidden = false;
    badge.textContent = data.balanced ? "已平衡" : (data.difference === null ? "缺对账单余额" : `相差 ${money(data.difference)}`);
    badge.className = `finance-badge ${data.balanced ? "finance-badge--ok" : "finance-badge--bad"}`;
    $("[data-bank-balance-note]").textContent = {
      opening: `银行余额 = 对账单期初（${data.statement_opening_date}）加上之后导入的对账单。`,
      last_balance: "没填对账单期初，银行余额取截至这天最后一行对账单上的余额。",
      unknown: "没填对账单期初、对账单上也没有余额，算不出银行余额；请超级管理员在“设置 → 资金账户”里填对账单期初。",
    }[data.bank_basis] || "";
    target.replaceChildren(
      balanceSide("银行对账单", "对账单余额", data.bank_balance, ["企业已收、银行未收", data.book_in_bank_not, "加"],
        ["企业已付、银行未付", data.book_out_bank_not, "减"], "调节后余额", data.adjusted_bank),
      balanceSide("企业账", "日记账余额", data.book_balance, ["银行已收、企业未收", data.bank_in_book_not, "加"],
        ["银行已付、企业未付", data.bank_out_book_not, "减"], "调节后余额", data.adjusted_book),
    );
  }
  const ANOMALY_TEXT = {CLOSED_PERIOD_DRIFT: "已结账月份的对账单有变化"};
  async function loadAnomalies() {
    const body = $("[data-anomaly-rows]");
    const anomalies = await get("/finance/anomalies");
    if (!anomalies.length) { empty(body, api.canManage ? 5 : 4, "没有未处理的异常。"); return; }
    body.replaceChildren(...anomalies.map(item => {
      const row = document.createElement("tr");
      cell(row, item.created_at); cell(row, ANOMALY_TEXT[item.kind] || item.kind); cell(row, item.period_month || "");
      cell(row, item.detail?.message ? `${item.detail.day || ""} ${item.detail.message}` : JSON.stringify(item.detail));
      if (api.canManage) cell(row, "").append(button("确认知悉", async () => {
        const reason = await window.BoyiFeedback.prompt("确认知悉这条异常？", {label: "确认原因", required: true, multiline: true, ok: "确认知悉"});
        if (!reason) return;
        await send(`/finance/anomalies/${item.id}/acknowledge`, {reason});
        await loadAnomalies();
      }, "ghost-btn", status));
      return row;
    }));
  }
  async function loadBankView() {
    ++bankSequence;
    if (!bankAccount.value && bankView !== "cod") return;
    if (bankView === "cod") {
      const body = $("[data-cod-rows]");
      empty(body, 9, "正在读取…");
      const end = bankEnd.value || today();
      const data = await get("/finance/cash/cod?as_of=" + encodeURIComponent(end));
      if (bankView !== "cod" || end !== (bankEnd.value || today())) return;
      body.replaceChildren(...data.rows.map(item => {
        const row = el("tr");
        for (const v of [item.waybill_no, item.party, ...[item.expected,item.received,item.paid,item.due].map(money),
          item.channels.map(c => c === "platform" ? "平台" : "线下").join("、"), item.status]) cell(row, dash(v));
        cell(row, "").append(...item.voucher_ids.map(id => voucherLink(id, "#" + id)));
        return row;
      }));
      if (!data.rows.length) empty(body, 9, "暂无代收货款。");
    } else if (bankView === "match") await loadMatch();
    else if (bankView === "statements") await loadStatementLines();
    else await loadBalance();
  }
  loaders.bank = async () => {
    await Promise.all([loadFunds(), loadCategories()]);
    fillFundSelect(bankAccount);
    root.querySelectorAll("[data-bank-section]").forEach(section => { section.hidden = section.dataset.bankSection !== bankView; });
    if (!bankAccount.value) {
      empty($("[data-bank-statement-rows]"), api.canManage ? 7 : 6, "还没有启用的资金账户，请超级管理员在“设置 → 资金账户”里添加。");
      empty($("[data-bank-entry-rows]"), api.canManage ? 7 : 6, "—");
    } else await loadBankView();
    await loadAnomalies();
  };
  const reloadBank = () => loadBankView().catch(error => say(error.message));
  viewButtons.forEach(item => item.addEventListener("click", () => {
    bankView = item.dataset.bankView;
    segment(viewButtons, bankView);
    root.querySelectorAll("[data-bank-section]").forEach(section => { section.hidden = section.dataset.bankSection !== bankView; });
    reloadBank();
  }));
  $("[data-bank-refresh]").addEventListener("click", reloadBank);
  for (const input of [bankAccount, bankStart, bankEnd]) input.addEventListener("change", reloadBank);
  bankAsOf.addEventListener("change", () => { if (bankView === "balance") reloadBank(); });
  $("[data-bank-conflicts]").addEventListener("change", () => { if (reconcile) renderMatch(); });
  openOnly.addEventListener("change", () => { if (reconcile) renderMatch(); });
  const accountPath = action => `/finance/cash/accounts/${bankAccount.value}/${action}`;
  const afterMatch = async message => { invalidate(); loaded.add("bank"); await loadBankView(); toast(message); };
  async function reconcileSelected(auto) {
    if (reconciling || !reconcile) return;
    const snapshot = reconcile, account = bankAccount.value;
    const fields = {line_ids:[...picked.lines],entry_ids:[...picked.entries]};
    const range = {date_from:bankStart.value,date_to:bankEnd.value};
    const title = currentFund()?.display_name || account;
    const prompt = auto ? `自动核对「${title}」${range.date_from} 至 ${range.date_to} 的未核对记录？只处理一对一匹配。`
      : `核对「${title}」的所选流水？\n${$("[data-bank-selected]").textContent}`;
    if (!await ask(prompt) || reconcile !== snapshot || account !== bankAccount.value) return;
    reconciling = true; syncMatchButtons();
    try {
      const result = await send(accountPath(auto ? "reconcile/auto" : "reconcile/manual"), auto ? range : fields);
      await afterMatch(auto ? `自动核对了 ${result.matched} 对，还有 ${result.statements_left} 笔对账单未核对。` : "已核对。");
    } catch (error) { notify(error.message); } finally { reconciling = false; syncMatchButtons(); }
  }
  $("[data-bank-auto]")?.addEventListener("click", () => reconcileSelected(true));
  $("[data-bank-manual]")?.addEventListener("click", () => reconcileSelected(false));
  $("[data-bank-cancel]")?.addEventListener("click", async () => {
    const lines = reconcile.statements.filter(item => picked.lines.has(item.id) && item.reconciled).map(item => item.id);
    const entries = reconcile.entries.filter(item => picked.entries.has(item.id) && item.reconciled).map(item => item.id);
    if (!await ask(`取消所选的核对（对账单 ${lines.length} 笔、日记账 ${entries.length} 笔，同一组核对一起取消）？`)) return;
    try {
      const result = await send(accountPath("reconcile/cancel"), {line_ids: lines, entry_ids: entries});
      await afterMatch(`已取消 ${result.cancelled} 组核对。`);
    } catch (error) { notify(error.message); }
  });
  $("[data-bank-delete]")?.addEventListener("click", async () => {
    if (!await ask(`删除所选的 ${picked.statements.size} 行对账单？只删导入的、未核对的行。`)) return;
    try {
      const result = await send(accountPath("statements/delete"), {line_ids: [...picked.statements]});
      invalidate(); loaded.add("bank"); await loadStatementLines(); toast(`已删除 ${result.deleted} 行。`);
    } catch (error) { notify(error.message); }
  });

  // 对账单 → 日记账
  const generateDialog = main.querySelector("[data-generate-dialog]");
  const generateMessage = generateDialog.querySelector("[data-generate-message]");
  closers(generateDialog);
  $("[data-bank-generate]")?.addEventListener("click", async () => {
    const selected = reconcile;
    await loadParties();
    if (!selected || selected !== reconcile || bankView !== "match") return;
    const lines = reconcile.statements.filter(item => picked.lines.has(item.id) && !item.reconciled);
    if (lines.length > 200) { notify("一次最多 200 行。"); return; }
    say("", generateMessage);
    const editors = lines.map(line => {
      const direction = units(line.income || "0") ? "in" : "out";
      const row = document.createElement("tr");
      cell(row, line.business_date);
      cell(row, [line.summary, line.counterparty].filter(Boolean).join(" · ") || "—");
      cell(row, `${direction === "in" ? "收" : "支"} ${money(line.income || line.expense)}`, "num");
      const category = document.createElement("select");
      category.className = "review-input";
      category.setAttribute("aria-label", "收支类型");
      fillCategorySelect(category, direction, line.suggested_category_id);
      cell(row, "").append(category);
      const extraCell = cell(row, "");
      const waybill = el("input", "review-input");
      waybill.placeholder = "运单号";
      const ref = el("input", "review-input");
      ref.placeholder = "原始收付编号";
      const channel = el("select", "review-input");
      channel.setAttribute("aria-label", "收返渠道");
      channel.append(new Option("选择渠道", ""), new Option("平台", "platform"), new Option("线下", "offline"));
      const transfer = document.createElement("select");
      transfer.className = "review-input";
      transfer.setAttribute("aria-label", "另一个资金账户");
      fillFundSelect(transfer, {exclude: bankAccount.value, blank: "请选择", keep: false});
      const party = document.createElement("select");
      party.className = "review-input";
      party.setAttribute("aria-label", "往来单位");
      fillPartySelect(party, null);
      const sync = () => {
        const chosen = categoryById(category.value);
        extraCell.replaceChildren(...(chosen?.is_transfer ? [transfer] : chosen?.requires_party ? [party] : []), waybill);
        if (chosen?.counter_account === "224101") extraCell.append(channel, ref);
      };
      category.addEventListener("change", sync);
      sync();
      return {row, read: () => {
        const chosen = categoryById(category.value);
        if (!chosen) throw new Error(`${line.business_date} ${line.summary || ""}：请选择收支类型。`);
        const item = {line_id: line.id, category_id: chosen.id};
        if (waybill.value.trim()) item.waybill_no = waybill.value.trim();
        if (chosen.counter_account === "224101") { item.trade_ref = ref.value.trim(); item.cod_channel = channel.value; }
        if (chosen.is_transfer) item.transfer_account = transfer.value;
        if (chosen.requires_party && party.value) item.party_id = Number(party.value);
        return item;
      }};
    });
    generateDialog.querySelector("[data-generate-rows]").replaceChildren(...editors.map(item => item.row));
    generateDialog.querySelector("[data-generate-actions]").replaceChildren(button(`生成 ${lines.length} 笔日记账`, async () => {
      const items = editors.map(item => item.read());
      const result = await send(accountPath("statements/generate"), {items});
      generateDialog.close();
      await afterMatch(`已生成 ${result.created.length} 笔待复核流水。`);
    }, "primary-btn", generateMessage));
    generateDialog.showModal();
  });

  // 导入对账单（银行 Excel / CSV，或融辉预付款明细）
  const importDialog = main.querySelector("[data-import-dialog]");
  const importForm = importDialog.querySelector("[data-import-form]");
  const importMessage = importDialog.querySelector("[data-import-message]");
  const mappingBox = importDialog.querySelector("[data-import-mapping]");
  closers(importDialog, true);
  let importState = null;
  let previewVersion = 0;
  const previewBox = importDialog.querySelector("[data-import-preview]");
  const importActions = importDialog.querySelector("[data-import-actions]");
  function resetPreview(changedMapping) {
    ++previewVersion;
    previewBox.hidden = true; importActions.replaceChildren();
    mappingBox.hidden = !changedMapping;
    if (importState) importState.preview = null;
  }
  for (const event of ["change","input"]) importForm.addEventListener(event, e => {
    const mapped = mappingBox.contains(e.target);
    resetPreview(mapped);
    say(mapped ? "对应列已变更，请重新识别后再导入。" : "请读取当前选择并核对明细。", importMessage);
  });
  importForm.onsubmit = event => event.preventDefault();
  importDialog.addEventListener("close", () => { ++previewVersion; importState = null; });
  function mappingFromForm() {
    const mapping = {header_row: Number(mappingBox.querySelector("[name=header_row]").value || 0)};
    mappingBox.querySelectorAll("select[data-field]").forEach(select => { if (select.value !== "") mapping[select.dataset.field] = Number(select.value); });
    return mapping;
  }
  function renderPreview(preview) {
    importState.preview = preview;
    const header = preview.mapping?.header_row ? preview.rows[preview.mapping.header_row - 1] || [] : [];
    const width = Math.max(0, ...preview.rows.map(row => row.length));
    const columnLabel = index => `第 ${index + 1} 列${header[index] ? `：${header[index]}` : ""}`;
    const headerField = el("label", "finance-field", "表头在第几行（0 表示没有表头）");
    const headerInput = document.createElement("input");
    headerInput.className = "review-input"; headerInput.type = "number"; headerInput.min = "0"; headerInput.max = "50"; headerInput.name = "header_row";
    headerInput.value = String(preview.mapping?.header_row ?? 1);
    headerField.append(headerInput);
    const fields = Object.entries(preview.fields).map(([field, label]) => {
      const wrap = el("label", "finance-field", label);
      const select = document.createElement("select");
      select.className = "review-input"; select.dataset.field = field;
      select.append(new Option("不用", ""), ...Array.from({length: width}, (_, index) => new Option(columnLabel(index), String(index))));
      select.value = preview.mapping && preview.mapping[field] !== undefined ? String(preview.mapping[field]) : "";
      wrap.append(select);
      return wrap;
    });
    const refresh = button("按这个对应重新识别", () => readPreview(mappingFromForm()), "ghost-btn", importMessage);
    mappingBox.replaceChildren(headerField, ...fields, refresh);
    mappingBox.hidden = false;
    const sample = importDialog.querySelector("[data-import-sample]");
    const lines = preview.sample?.lines || [];
    importDialog.querySelector("[data-import-preview]").hidden = false;
    if (!lines.length) empty(sample, 7, preview.mapping ? "按当前对应没有识别出数据行。" : "没认出表头，请手动选择每一项对应的列。");
    else sample.replaceChildren(...lines.map(line => {
      const row = document.createElement("tr");
      cell(row, String(line.row)); cell(row, line.business_date); cell(row, dash(line.summary)); cell(row, dash(line.counterparty));
      cell(row, dash(line.reference)); cell(row, money(line.amount), "num"); cell(row, line.balance_after === null ? "" : money(line.balance_after), "num");
      return row;
    }));
    const errors = preview.sample?.errors || [];
    say(errors.length ? `有 ${errors.length} 行识别不了（导入会被拒绝）：${errors.slice(0, 3).join("；")}`
      : `共识别 ${preview.sample?.line_count ?? lines.length} 行${preview.mapping_saved ? "（用的是上次记住的对应）" : ""}。`, importMessage);
    importState.mapping = mappingFromForm();
    const commit = button("导入", importNow, "primary-btn", importMessage);
    commit.disabled = !!errors.length || !lines.length || !preview.mapping;
    importActions.replaceChildren(commit);
  }
  async function rawPost(url, file, mapping) {
    const requestId = crypto.randomUUID();
    const headers = {"Content-Type": "application/octet-stream", "X-Requested-With": "XMLHttpRequest", "X-Browser-Request-UUID": requestId,
      "X-File-Name": encodeURIComponent(file.name)};
    if (mapping) headers["X-Import-Mapping"] = encodeURIComponent(JSON.stringify(mapping));
    const response = await request(url, {method: "POST", credentials: "same-origin", body: file, headers});
    const payload = await response.json().catch(() => ({}));
    if (!response.ok || !payload.ok) throw new Error(payload.message || "对账单读取失败。");
    return payload.data;
  }
  async function readPreview(mapping = null) {
    resetPreview(!!mapping);
    const stamp = previewVersion, state = importState;
    say("正在读取…", importMessage);
    const valid = () => stamp === previewVersion && state === importState && importDialog.open && state.account === bankAccount.value;
    try {
      let data;
      if (state.mode === "file") {
        const file = importForm.file.files?.[0];
        if (!file) throw new Error("请先选择对账单文件。");
        if (file.size > 20 * 1024 * 1024) throw new Error("文件不能超过 20MB。");
        state.file = file;
        data = await rawPost(accountPath("statements/file/preview"), file, mapping);
      } else {
        state.start = importForm.platform_start.value;
        state.end = importForm.platform_end.value;
        if (!state.start || !state.end) throw new Error("请选择结算日期。");
        const body = {start:state.start, end:state.end};
        if (mapping) body.mapping = mapping;
        data = await send(accountPath("statements/platform/preview"), body);
      }
      if (!valid()) return;
      if (data?.account_code !== state.account || !Array.isArray(data.rows)) throw new Error("对账单账户或格式不符，请重新读取。");
      renderPreview(data);
    } catch (error) { if (valid()) say(error.message, importMessage); }
  }
  async function importNow() {
    const state = importState;
    const valid = () => state === importState && state?.preview && state.account === bankAccount.value &&
      JSON.stringify(state.mapping) === JSON.stringify(mappingFromForm()) && (state.mode === "file"
        ? state.file === importForm.file.files[0] : state.start === importForm.platform_start.value && state.end === importForm.platform_end.value);
    if (!valid()) throw new Error("账户、文件、日期或对应列已变化，请重新识别。");
    const sample = state.preview.sample;
    const source = state.mode === "file" ? state.file.name : `${state.start} 至 ${state.end}`;
    if (!await ask(`将「${source}」中识别的 ${sample.line_count ?? sample.lines.length} 行导入「${currentFund().display_name}」？已有流水将跳过。`)) return;
    if (!valid()) throw new Error("预览已变更，请重新识别。");
    importDialog.inert = true;
    try {
      const result = state.mode === "file"
        ? await rawPost(accountPath("statements/file/import"), state.file, state.mapping)
        : await send(accountPath("statements/platform/import"), {start:state.start, end:state.end, mapping:state.mapping});
      importDialog.close();
      invalidate(); loaded.add("bank");
      toast(`导入 ${result.imported} 行，跳过已导入的 ${result.skipped} 行。`);
      await loadBankView();
    } finally { importDialog.inert = false; }
  }
  function openImport(mode) {
    const fund = currentFund();
    if (!fund) { notify("请先选择资金账户。"); return; }
    importForm.reset();
    importState = {mode, account:bankAccount.value};
    importDialog.querySelector("[data-import-title]").textContent = `${mode === "file" ? "导入对账单" : "读取融辉明细"}：${fund.display_name}`;
    importDialog.querySelector("[data-import-file-step]").hidden = mode !== "file";
    importDialog.querySelector("[data-import-platform-step]").hidden = mode === "file";
    importDialog.querySelector("[data-import-note]").textContent = mode === "file"
      ? "先读取文件，核对每一项对应哪一列（导入后记住，下次同一账户直接用），看下面的识别结果没问题再导入。已导入过的行自动跳过。"
      : "按结算日期从融辉原页实时读取预付款明细（最长 31 天），核对列对应后导入；已导入过的行自动跳过。";
    if (mode === "platform") { importForm.platform_start.value = bankStart.value; importForm.platform_end.value = bankEnd.value; }
    mappingBox.hidden = true;
    importDialog.querySelector("[data-import-preview]").hidden = true;
    importDialog.querySelector("[data-import-actions]").replaceChildren();
    say("", importMessage);
    importDialog.showModal();
  }
  importDialog.querySelector("[data-import-read]").addEventListener("click", () => readPreview().catch(error => say(error.message, importMessage)));
  importDialog.querySelector("[data-import-platform-read]").addEventListener("click", () => readPreview().catch(error => say(error.message, importMessage)));
  $("[data-bank-import]")?.addEventListener("click", () => openImport("file"));
  $("[data-bank-platform]")?.addEventListener("click", () => openImport("platform"));

  // ---------- 资金报表 ----------
  const reportButtons = [...root.querySelectorAll("[data-cashreport-view]")];
  const reportStart = $("[data-cashreport-start]");
  const reportEnd = $("[data-cashreport-end]");
  const reportHead = $("[data-cashreport-head]");
  const reportRows = $("[data-cashreport-rows]");
  const reportFoot = $("[data-cashreport-foot]");
  const reportNote = $("[data-cashreport-note]");
  const analysisBox = $("[data-cashreport-analysis]");
  const tableWrap = $("[data-cashreport-table-wrap]");
  reportStart.value = monthStart();
  reportEnd.value = today();
  let reportView = "summary";
  function header(...labels) {
    const row = document.createElement("tr");
    labels.forEach(label => {
      const item = el("th", label.startsWith("#") ? "num" : "", label.replace(/^#/, ""));
      item.scope = "col";
      row.append(item);
    });
    reportHead.replaceChildren(row);
  }
  function summaryRow(item, name, className = "") {
    const row = document.createElement("tr");
    if (className) row.className = className;
    cell(row, name);
    ["opening", "income", "expense", "closing"].forEach(key => cell(row, money(item[key]), "num"));
    cell(row, String(item.in_count), "num"); cell(row, String(item.out_count), "num");
    return row;
  }
  async function loadSummary(generation) {
    header("账户", "#上期余额", "#本期收入", "#本期支出", "#本期余额", "#收入笔数", "#支出笔数");
    const data = await get(`/finance/cash/reports/summary?${query({start: reportStart.value, end: reportEnd.value})}`);
    if (generation !== reportGeneration) return;
    reportNote.textContent = "按总账里资金科目的分录统计，日记账和凭证录入的都算。";
    const rows = [];
    data.groups.forEach(group => {
      group.rows.forEach(item => rows.push(summaryRow(item, fundLabel(item))));
      rows.push(summaryRow(group, `${group.kind_text}小计`, "finance-row--subtotal"));
    });
    if (!rows.length) empty(reportRows, 7, "还没有资金账户。");
    else reportRows.replaceChildren(...rows);
    reportFoot.replaceChildren(summaryRow(data.total, "合计"));
  }
  async function loadFlows(generation) {
    header("日期", "账户", "凭证号", "摘要", "收支类型", "对方户名", "#收入", "#支出");
    const data = await get(`/finance/cash/reports/flows?${query({start: reportStart.value, end: reportEnd.value,
      account: $("[data-cashreport-account]").value, direction: $("[data-cashreport-direction]").value,
      category: $("[data-cashreport-category]").value, q: $("[data-cashreport-query]").value.trim()})}`);
    if (generation !== reportGeneration) return;
    reportNote.textContent = `共 ${data.count} 笔${data.truncated ? "（太多，只显示前面一部分，请缩小范围）" : ""}。`;
    if (!data.rows.length) empty(reportRows, 8, "没有符合条件的流水。");
    else reportRows.replaceChildren(...data.rows.map(item => {
      const row = document.createElement("tr");
      cell(row, item.posting_date); cell(row, item.display_name); cell(row, item.voucher_no); cell(row, item.summary);
      cell(row, dash(item.category_name)); cell(row, dash(item.counterparty_name));
      cell(row, item.income ? money(item.income) : "", "num"); cell(row, item.expense ? money(item.expense) : "", "num");
      return row;
    }));
    const foot = document.createElement("tr");
    cell(foot, "合计"); [1, 2, 3, 4, 5].forEach(() => cell(foot, ""));
    cell(foot, money(data.income), "num"); cell(foot, money(data.expense), "num");
    reportFoot.replaceChildren(foot);
  }
  const INCOME_COLOR = "var(--status-info)";
  const EXPENSE_COLOR = "var(--status-warn)";
  const toNumber = text => Number(units(String(text || "0").replace(/^-/, "")) ?? 0n) / 10000 * (String(text || "").startsWith("-") ? -1 : 1);
  function bars(title, items, color) {
    const box = el("section", "finance-chart");
    box.append(el("h2", "", title));
    if (!items.length) { box.append(el("p", "section-note", "没有数据。")); return box; }
    const max = Math.max(...items.map(item => Math.abs(toNumber(item.amount))), 1);
    const list = el("ul", "finance-bars");
    items.forEach(item => {
      const li = el("li");
      const track = el("span", "finance-bar-track");
      const fill = el("span", "finance-bar-fill");
      fill.style.display = "block";
      fill.style.width = `${Math.max(1, Math.abs(toNumber(item.amount)) / max * 100)}%`;
      fill.style.background = color;
      track.append(fill);
      li.append(el("span", "", item.name), track, el("span", "", money(item.amount)));
      list.append(li);
    });
    box.append(list);
    return box;
  }
  function seriesChart(data) {
    const box = el("section", "finance-chart");
    box.append(el("h2", "", `收支波动（按${data.granularity === "month" ? "月" : "日"}）`));
    if (!data.series.length) { box.append(el("p", "section-note", "这段日期没有收支。")); return box; }
    const ns = "http://www.w3.org/2000/svg";
    const width = 960, height = 240, padLeft = 64, padBottom = 28, padTop = 8;
    const max = Math.max(...data.series.flatMap(item => [toNumber(item.income), toNumber(item.expense)]), 1);
    const slot = (width - padLeft) / data.series.length;
    const barWidth = Math.max(2, Math.min(18, slot / 2 - 2));
    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
    svg.setAttribute("role", "img");
    svg.setAttribute("aria-label", `收支波动：共 ${data.series.length} 个${data.granularity === "month" ? "月" : "日"}，最大单期 ${money(String(max))}`);
    const scale = value => (height - padBottom) - (value / max) * (height - padBottom - padTop);
    const axis = document.createElementNS(ns, "line");
    Object.entries({x1: padLeft, x2: width, y1: height - padBottom, y2: height - padBottom, stroke: "var(--line-default)"}).forEach(([k, v]) => axis.setAttribute(k, v));
    svg.append(axis);
    const tick = document.createElementNS(ns, "text");
    Object.entries({x: padLeft - 6, y: padTop + 10, "text-anchor": "end", "font-size": 12, fill: "var(--text-muted)"}).forEach(([k, v]) => tick.setAttribute(k, v));
    tick.textContent = money(String(Math.round(max)));
    svg.append(tick);
    const step = Math.ceil(data.series.length / 12);
    data.series.forEach((item, index) => {
      const x = padLeft + index * slot + slot / 2;
      [[item.income, INCOME_COLOR, -barWidth - 1], [item.expense, EXPENSE_COLOR, 1]].forEach(([value, color, offset]) => {
        const rect = document.createElementNS(ns, "rect");
        const top = scale(toNumber(value));
        Object.entries({x: x + offset, y: top, width: barWidth, height: Math.max(0, height - padBottom - top), fill: color}).forEach(([k, v]) => rect.setAttribute(k, v));
        const tip = document.createElementNS(ns, "title");
        tip.textContent = `${item.bucket} 收入 ${money(item.income)} 支出 ${money(item.expense)}`;
        rect.append(tip);
        svg.append(rect);
      });
      if (index % step === 0) {
        const label = document.createElementNS(ns, "text");
        Object.entries({x, y: height - 8, "text-anchor": "middle", "font-size": 12, fill: "var(--text-muted)"}).forEach(([k, v]) => label.setAttribute(k, v));
        label.textContent = data.granularity === "month" ? item.bucket : item.bucket.slice(5);
        svg.append(label);
      }
    });
    box.append(svg);
    const legend = el("ul", "finance-chart-legend");
    [["收入", INCOME_COLOR], ["支出", EXPENSE_COLOR]].forEach(([name, color]) => {
      const li = el("li");
      const swatch = el("i");
      swatch.style.background = color;
      li.append(swatch, document.createTextNode(name));
      legend.append(li);
    });
    box.append(legend);
    return box;
  }
  async function loadAnalysis(generation) {
    const data = await get(`/finance/cash/reports/analysis?${query({start: reportStart.value, end: reportEnd.value})}`);
    if (generation !== reportGeneration) return;
    reportNote.textContent = data.note;
    const pair = el("div", "finance-chart-pair");
    pair.append(bars("收入构成（按收支类型）", data.composition.in, INCOME_COLOR), bars("支出构成（按收支类型）", data.composition.out, EXPENSE_COLOR));
    analysisBox.replaceChildren(
      bars("各账户期末余额", data.accounts.map(item => ({name: item.display_name, amount: item.closing})), "var(--text-secondary)"),
      seriesChart(data), pair);
  }
  let reportGeneration = 0;
  async function loadReport() {
    const generation = ++reportGeneration;
    reportNote.textContent = "";
    const flowsOnly = root.querySelectorAll("[data-cashreport-flow-only]");
    flowsOnly.forEach(item => { item.hidden = reportView !== "flows"; });
    analysisBox.hidden = reportView !== "analysis";
    tableWrap.hidden = reportView === "analysis";
    if (reportView === "analysis") { analysisBox.replaceChildren(el("p", "section-note", "正在读取…")); await loadAnalysis(generation); return; }
    reportFoot.replaceChildren();
    empty(reportRows, 8, "正在读取…");
    if (reportView === "summary") await loadSummary(generation);
    else await loadFlows(generation);
  }
  loaders.cashreports = async () => {
    await Promise.all([loadFunds(), loadCategories()]);
    fillFundSelect($("[data-cashreport-account]"), {blank: "全部账户"});
    const categorySelect = $("[data-cashreport-category]");
    const previous = categorySelect.value;
    categorySelect.replaceChildren(new Option("全部", ""), ...categories.map(item => new Option(`${item.name}（${item.direction === "in" ? "收" : "支"}）`, String(item.id))));
    categorySelect.value = previous;
    await loadReport();
  };
  reportButtons.forEach(item => item.addEventListener("click", () => {
    reportView = item.dataset.cashreportView;
    segment(reportButtons, reportView);
    loadReport().catch(error => say(error.message));
  }));
  $("[data-cashreport-refresh]").addEventListener("click", () => loadReport().catch(error => say(error.message)));

  // ---------- 设置：资金账户、收支类型、核对设置 ----------
  const fundRows = $("[data-fund-rows]");
  const categoryRows = $("[data-category-rows]");
  const cashSettingsForm = $("[data-cash-settings-form]");
  let cashSettings = null;
  async function loadCashSetup() {
    await Promise.all([loadFunds(true), loadCategories(true), loadAccounts()]);
    const columns = api.superAdmin ? 8 : 7;
    if (!funds.accounts.length) empty(fundRows, columns, "还没有资金账户。");
    else fundRows.replaceChildren(...funds.accounts.map(item => {
      const row = document.createElement("tr");
      if (!item.is_enabled) row.className = "finance-row--cancelled";
      cell(row, item.account_code); cell(row, item.display_name); cell(row, item.kind_text);
      cell(row, [item.bank_name, item.account_no].filter(Boolean).join(" ") || "—");
      cell(row, item.statement_opening_date ? `${item.statement_opening_date} ${money(item.statement_opening_balance)}` : "未填");
      const sourceText = ["导入 Excel"];
      if (item.kind === "platform") sourceText.push(item.platform_account_id ? `融辉：${funds.platform_accounts.find(p => p.account_id === item.platform_account_id)?.label || item.platform_account_id}` : "融辉账号未选");
      item.connector_sources.forEach(source => sourceText.push(`连接器：${source.display_name}`));
      cell(row, sourceText.join("、"));
      cell(row, item.is_enabled ? ({business:"经营专户", excluded:"日核对已排除"}[item.daily_scope] || "启用 · 待确认范围") : "停用");
      if (api.superAdmin) cell(row, "").append(button("编辑", async () => openFund(item), "ghost-btn", status));
      return row;
    }));
    const addFund = $("[data-fund-new]");
    if (addFund) addFund.title = funds.can_add_bank ? "" : "银行存款 1002 已经记过账，不能再按开户行分明细";
    const categoryColumns = api.superAdmin ? 6 : 5;
    if (!categories.length) empty(categoryRows, categoryColumns, "还没有收支类型。");
    else categoryRows.replaceChildren(...categories.map(item => {
      const row = document.createElement("tr");
      if (!item.is_active) row.className = "finance-row--cancelled";
      cell(row, item.name); cell(row, item.direction === "in" ? "收入" : "支出");
      cell(row, item.is_transfer ? "另一个资金账户（内部转账）" : `${item.counter_account} ${item.counter_name || ""}`);
      cell(row, dash(item.keywords)); cell(row, item.is_active ? "启用" : "停用");
      if (api.superAdmin) cell(row, "").append(button("编辑", async () => openCategory(item), "ghost-btn", status));
      return row;
    }));
    cashSettings = await get("/finance/cash/settings");
    cashSettingsForm.date_window_days.value = String(cashSettings.settings.date_window_days);
    cashSettingsForm.require_counterparty.checked = cashSettings.settings.require_counterparty;
    [...cashSettingsForm.elements].forEach(field => { if (field.name) field.disabled = !api.superAdmin; });
  }
  const baseSettingsLoader = loaders.settings;
  loaders.settings = async () => { await baseSettingsLoader(); await loadCashSetup(); };
  cashSettingsForm.addEventListener("submit", async event => {
    event.preventDefault();
    if (!api.superAdmin || !cashSettings) return;
    try {
      cashSettings = await send("/finance/cash/settings", {expected_revision: cashSettings.revision,
        settings: {date_window_days: Number(cashSettingsForm.date_window_days.value), require_counterparty: cashSettingsForm.require_counterparty.checked}});
      loaded.delete("bank");
      api.markSaved(cashSettingsForm); toast("核对设置已保存。");
    } catch (error) { notify(error.message); }
  });

  const fundDialog = main.querySelector("[data-fund-dialog]");
  const fundForm = fundDialog.querySelector("[data-fund-form]");
  const fundMessage = fundDialog.querySelector("[data-fund-message]");
  closers(fundDialog);
  function syncFundKind(item) {
    const kind = item ? item.kind : fundForm.kind.value;
    fundDialog.querySelectorAll("[data-fund-bank]").forEach(node => { node.hidden = kind !== "bank"; });
    fundDialog.querySelector("[data-fund-code]").hidden = Boolean(item) || kind === "bank";
    fundDialog.querySelector("[data-fund-platform]").hidden = !item || kind !== "platform";
  }
  fundForm.kind.addEventListener("change", () => syncFundKind(null));
  function openFund(item) {
    fundForm.reset();
    say("", fundMessage);
    fundDialog.querySelector("[data-fund-title]").textContent = item ? `编辑资金账户：${item.display_name}` : "新增资金账户";
    fundDialog.querySelectorAll("[data-fund-create-only]").forEach(node => { node.hidden = Boolean(item); });
    fundDialog.querySelectorAll("[data-fund-edit-only]").forEach(node => { node.hidden = !item; });
    const used = new Set(funds.accounts.map(entry => entry.account_code));
    fundForm.account_code.replaceChildren(...(accounts() || []).filter(entry => !entry.is_group && entry.is_active && ["cash", "bank", "fund"].includes(entry.account_type)
      && ["1001", "1002", "1012"].includes(entry.code.slice(0, 4)) && !used.has(entry.code)).map(entry => new Option(accountLabel(entry), entry.code)));
    fundForm.platform_account_id.replaceChildren(new Option("不绑定", ""), ...funds.platform_accounts.map(entry => new Option(entry.label, entry.account_id)));
    if (item) {
      fundForm.display_name.value = item.display_name; fundForm.bank_name.value = item.bank_name || ""; fundForm.account_no.value = item.account_no || "";
      fundForm.daily_scope.value = item.daily_scope || "unconfirmed";
      fundForm.daily_owner.value = item.daily_owner || "";
      fundForm.platform_account_id.value = item.platform_account_id || "";
      fundForm.statement_opening_date.value = item.statement_opening_date || "";
      const balance = item.statement_opening_balance;
      fundForm.statement_opening_balance.value = balance === null ? "" : plain(balance.replace(/^-/, ""));
      fundForm.statement_opening_negative.checked = Boolean(balance && balance.startsWith("-"));
      fundForm.sort_order.value = String(item.sort_order); fundForm.is_enabled.checked = item.is_enabled;
    }
    syncFundKind(item);
    fundDialog.querySelector("[data-fund-actions]").replaceChildren(button(item ? "保存" : "新增", async () => {
      const common = {display_name: fundForm.display_name.value.trim(), bank_name: fundForm.bank_name.value.trim(),
        account_no: fundForm.account_no.value.trim(), sort_order: Number(fundForm.sort_order.value || 100)};
      if (item) {
        await send(`/finance/cash/fund-accounts/${item.id}`, {...common, expected_revision: item.revision, is_enabled: fundForm.is_enabled.checked,
          statement_opening_date: fundForm.statement_opening_date.value || null,
          statement_opening_balance: fundForm.statement_opening_balance.value.trim().replace(/,/g, "") || null,
          statement_opening_negative: fundForm.statement_opening_negative.checked,
          daily_scope: fundForm.daily_scope.value, daily_owner: fundForm.daily_owner.value.trim(),
          platform_account_id: item.kind === "platform" ? (fundForm.platform_account_id.value || null) : null});
      } else {
        const body = {...common, kind: fundForm.kind.value};
        if (body.kind !== "bank") body.account_code = fundForm.account_code.value;
        await send("/finance/cash/fund-accounts", body);
        loadAccounts(true).catch(() => {});
      }
      fundDialog.close();
      invalidate();
      await loadCashSetup();
      toast(item ? "资金账户已保存。" : "资金账户已新增。");
    }, "primary-btn", fundMessage));
    fundDialog.showModal();
  }
  $("[data-fund-new]")?.addEventListener("click", () => loadCashSetup().then(() => openFund(null)).catch(error => say(error.message)));

  const categoryDialog = main.querySelector("[data-category-dialog]");
  const categoryForm = categoryDialog.querySelector("[data-category-form]");
  const categoryMessage = categoryDialog.querySelector("[data-category-message]");
  closers(categoryDialog);
  const syncCategory = () => { categoryDialog.querySelector("[data-category-counter]").hidden = categoryForm.is_transfer.checked; };
  categoryForm.is_transfer.addEventListener("change", syncCategory);
  function openCategory(item) {
    categoryForm.reset();
    say("", categoryMessage);
    categoryDialog.querySelector("[data-category-title]").textContent = item ? `编辑收支类型：${item.name}` : "新增收支类型";
    categoryDialog.querySelector("[data-category-edit-only]").hidden = !item;
    categoryForm.counter_account.replaceChildren(new Option("请选择", ""), ...postable()
      .filter(entry => !["1001", "1002", "1012"].includes(entry.code.slice(0, 4))).map(entry => new Option(accountLabel(entry), entry.code)));
    if (item) {
      categoryForm.name.value = item.name; categoryForm.direction.value = item.direction; categoryForm.is_transfer.checked = item.is_transfer;
      categoryForm.counter_account.value = item.counter_account || ""; categoryForm.keywords.value = item.keywords || "";
      categoryForm.sort_order.value = String(item.sort_order); categoryForm.is_active.checked = item.is_active;
    }
    syncCategory();
    categoryDialog.querySelector("[data-category-actions]").replaceChildren(button("保存", async () => {
      const body = {name: categoryForm.name.value.trim(), direction: categoryForm.direction.value, is_transfer: categoryForm.is_transfer.checked,
        keywords: categoryForm.keywords.value.trim(), sort_order: Number(categoryForm.sort_order.value || 0),
        is_active: item ? categoryForm.is_active.checked : true};
      if (!body.is_transfer) body.counter_account = categoryForm.counter_account.value;
      if (item) Object.assign(body, {id: item.id, expected_revision: item.revision});
      await send("/finance/cash/categories", body);
      categoryDialog.close();
      invalidate();
      await loadCashSetup();
      toast("收支类型已保存。");
    }, "primary-btn", categoryMessage));
    categoryDialog.showModal();
  }
  $("[data-category-new]")?.addEventListener("click", () => loadCashSetup().then(() => openCategory(null)).catch(error => say(error.message)));
})();
