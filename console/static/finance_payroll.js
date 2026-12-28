// 财务第⑤期工资（2026-12-10 用户对照好会计定）：工资表（逐格录入、复制上期、个税参考值可改成申报数、发放）、员工、工资统计，
// 以及“设置”里的工资科目、部门、工资项目、社保公积金。应发、社保、个税、实发和能否修改全部由服务端（shared/finance/payroll）计算，
// 页面只显示；金额只按字符串处理，不用浮点数。计提工资在“期末结转”页生成。
(() => {
  "use strict";
  const main = document.querySelector(".main-content:not([hidden])") || document;
  const root = main.querySelector("[data-finance-ledger]");
  const api = root?.financeApi;
  if (!api || root.dataset.payrollInitialized) return;
  root.dataset.payrollInitialized = "true";
  const {get, send, money, cell, empty, say, button, thisMonth, today, loaders, loaded, $, loadAccounts, accountLabel,
    postable, units} = api;
  const status = root.querySelector("[data-finance-status]");
  const toast = text => (window.BoyiFeedback?.toast ? window.BoyiFeedback.toast(text) : say(text));
  const ask = text => (window.boyiAsk ? window.boyiAsk(text) : Promise.resolve(false));
  const el = (tag, className = "", text = "") => {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text) node.textContent = text;
    return node;
  };
  const plain = text => (String(text).includes(".") ? String(text).replace(/0+$/, "").replace(/\.$/, "") : String(text));
  const dash = text => (text === null || text === undefined || text === "" ? "—" : text);
  const isZero = text => !text || units(String(text).replace(/^-/, "")) === 0n;
  const openVoucher = id => root.financeApi.openVoucher(id);
  const voucherLink = (id, label) => {
    const link = el("button", "finance-link", label || `#${id}`);
    link.type = "button";
    link.addEventListener("click", () => openVoucher(id).catch(error => say(error.message)));
    return link;
  };
  function closers(dialog) {
    const close = dialog.querySelector("form") ? api.protectDialog(dialog) : () => dialog.close();
    dialog.querySelectorAll("[data-dialog-close]").forEach(item => item.addEventListener("click", close));
  }
  const KIND_TEXT = {add: "税前加项", deduct: "税前减项", after_tax: "税后减项"};
  const invalidate = () => loaded.delete("payroll");
  function fillAccounts(select, filter, selected) {
    const items = postable().filter(filter);
    if (selected && !items.some(item => item.code === selected)) {
      const current = api.accounts().find(item => item.code === selected);
      if (current) items.push(current);
    }
    select.replaceChildren(new Option("请选择", ""), ...items.map(item => new Option(accountLabel(item), item.code)));
    select.value = selected || "";
  }
  const expenseFilter = item => item.root_type === "profit_loss" || item.root_type === "cost";
  const anyFilter = () => true;

  let setup = null;
  async function loadSetup(force = false) {
    if (!setup || force) setup = await get("/finance/payroll/setup");
    return setup;
  }
  let employees = null;
  async function loadEmployees(force = false) {
    if (!employees || force) employees = await get("/finance/payroll/employees");
    return employees;
  }

  // ---------- 页面骨架 ----------
  const monthInput = $("[data-payroll-month]");
  monthInput.value = thisMonth();
  const yearInput = $("[data-payroll-year]");
  yearInput.value = thisMonth().slice(0, 4);
  const head = $("[data-payroll-head]");
  const rows = $("[data-payroll-rows]");
  const foot = $("[data-payroll-foot]");
  const totalsBox = $("[data-payroll-totals]");
  const note = $("[data-payroll-note]");
  const createBar = root.querySelector("[data-payroll-create]");
  const addBar = root.querySelector("[data-payroll-add]");
  const addSelect = root.querySelector("[data-payroll-add-select]");
  const viewButtons = [...root.querySelectorAll("[data-payroll-view]")];
  const actionButtons = {save: root.querySelector("[data-payroll-save]"), pay: root.querySelector("[data-payroll-pay]"),
    unpay: root.querySelector("[data-payroll-unpay]"), remove: root.querySelector("[data-payroll-delete]")};
  let view = "sheet";
  let sheet = null;
  let dirty = false, saving = false, version = 0;
  const edits = $("[data-payroll-edits]"), undo = $("[data-payroll-undo]");
  const exportButton = $("[data-panel=payroll] [data-export-target]");
  const originals=button("工资表附件",()=>api.openScans({area:"payroll",
    target:{id:sheet.id,revision:sheet.revision,label:sheet.month+" 工资表"}}));
  originals.hidden=true;
  exportButton.before(originals);
  const removed = [];
  api.trackEdits(() => dirty || saving);
  function syncEdits() {
    const changed = [...rows.querySelectorAll("input")].filter(field => field.value !== field.defaultValue);
    dirty = !!(changed.length || removed.length);
    edits.hidden = !dirty; undo.hidden = !removed.length;
    exportButton.disabled = dirty;
    if (actionButtons.remove) actionButtons.remove.disabled = dirty;
    totalsBox.classList.toggle("finance-old-totals",dirty);
    $("[data-payroll-diff]").textContent = `已改 ${changed.length} 项 · 移出 ${removed.length} 人。金额、明细与合计为上次保存值，保存后重算。`;
    rows.querySelectorAll("input").forEach(field => field.classList.toggle("is-changed",field.value !== field.defaultValue));
  }
  undo.onclick = () => {
    const last = removed.pop();
    if (!last) return;
    rows.insertBefore(last.row, last.next?.isConnected ? last.next : null);
    syncEdits();
    last.row.querySelector("input")?.focus();
  };
  rows.addEventListener("keydown", event => {
    if (!event.target.matches(".finance-payroll-input") || event.isComposing || event.key !== "Enter") return;
    event.preventDefault();
    const fields = [...rows.querySelectorAll(".finance-payroll-input")];
    const target = fields[fields.indexOf(event.target) + (event.shiftKey ? -1 : 1)];
    if (target) { target.focus(); target.select(); } else actionButtons.save?.focus();
  });
  function setHead(columns) {
    const row = document.createElement("tr");
    columns.forEach(([label, numeric]) => {
      const th = el("th", numeric ? "num" : "", label);
      th.scope = "col";
      row.append(th);
    });
    head.replaceChildren(row);
    return columns.length;
  }
  function setTotals(items) {
    totalsBox.replaceChildren(...items.map(([label, value]) => {
      const box = el("div");
      box.append(el("dt", "", label), el("dd", "", value == null || value === "" ? "待核对" : money(value)));
      return box;
    }));
  }
  function syncView() {
    viewButtons.forEach(item => item.setAttribute("aria-pressed", String(item.dataset.payrollView === view)));
    root.querySelectorAll("[data-payroll-only]").forEach(item => { item.hidden = item.dataset.payrollOnly !== view; });
    if (view !== "sheet") {
      Object.values(actionButtons).forEach(item => { if (item) item.hidden = true; });
      if (createBar) createBar.hidden = true;
      if (addBar) addBar.hidden = true;
    }
  }
  viewButtons.forEach(item => item.addEventListener("click", async () => {
    if (saving || view === item.dataset.payrollView) return;
    if (dirty && !await ask("工资表有未保存的修改，离开会丢掉，继续吗？")) return;
    dirty = false;
    view = item.dataset.payrollView;
    syncView();
    loaders.payroll().catch(error => say(error.message));
  }));

  // ---------- 工资表 ----------
  function amountInput(value, label, placeholder = "") {
    const input = el("input", "review-input finance-payroll-input");
    input.inputMode = "decimal";
    input.maxLength = 16;
    input.defaultValue = input.value = isZero(value) ? "" : plain(value);
    input.placeholder = placeholder;
    input.setAttribute("aria-label", label);
    input.addEventListener("input", syncEdits);
    return input;
  }
  function detailRows(line) {
    const body = main.querySelector("[data-payroll-detail-rows]");
    const pair = (label, value) => {
      const row = document.createElement("tr");
      const th = el("th", "", label);
      th.scope = "row";
      row.append(th);
      cell(row, value, "num");
      return row;
    };
    const items = [];
    sheet.social_items.forEach(item => {
      const personal = line.personal[item.code];
      const company = line.company[item.code];
      if (personal || company) items.push(pair(item.name, `个人 ${money(personal || "0")}　公司 ${money(company || "0")}`));
    });
    const tax = line.tax_detail || {};
    items.push(pair("本年累计领薪月数", String(tax.months ?? "—")), pair("累计收入", money(tax.income)), pair("累计减除费用", money(tax.deduction)),
      pair("累计个人社保公积金", money(tax.social)), pair("累计专项附加扣除", money(tax.special)), pair("累计应纳税所得额", money(tax.taxable)),
      pair("税率 / 速算扣除数", `${dash(tax.rate)}% / ${money(tax.quick)}`), pair("累计应纳税额", money(tax.payable)),
      pair("本年已预扣", money(tax.withheld)), pair("本期应扣（参考）", money(tax.current)), pair("本期个税（最终）", money(line.tax_final)));
    body.replaceChildren(...items);
  }
  const detailDialog = main.querySelector("[data-payroll-detail-dialog]");
  closers(detailDialog);
  function openDetail(line) {
    detailDialog.querySelector("[data-payroll-detail-title]").textContent = `${line.name} ${sheet.month} 工资明细`;
    detailRows(line);
    detailDialog.showModal();
  }

  function sheetColumns() {
    const items = sheet.items.filter(item => item.is_active || Object.keys(sheet.totals).includes(`item:${item.id}`));
    return items;
  }
  async function renderSheet() {
    say("");
    const month = monthInput.value, stamp = ++version;
    note.textContent = "";
    removed.length = 0;
    setTotals([]); edits.hidden = true; totalsBox.classList.remove("finance-old-totals");
    exportButton.disabled = true;
    originals.hidden=true;
    if (createBar) createBar.hidden = true;
    if (addBar) addBar.hidden = true;
    for (const control of Object.values(actionButtons)) if (control) control.hidden = true;
    empty(rows, 1, "正在读取…");
    head.replaceChildren(); foot.replaceChildren();
    const [data] = await Promise.all([get(`/finance/payroll/sheet?month=${encodeURIComponent(month)}`), loadEmployees(true)]);
    if (stamp !== version || view !== "sheet" || month !== monthInput.value) return;
    if (data?.month !== month) { empty(rows, 1, "工资月份不一致，请重新查询。"); return; }
    sheet = data;
    api.useBusinessMonth(month);
    dirty = false;
    exportButton.disabled = !sheet.exists;
    originals.hidden=!sheet.exists;
    if (!sheet.exists) {
      setTotals([]);
      setHead([["工资表"]]);
      empty(rows, 1, sheet.can_create ? `${month} 还没有工资表。新建时带出当月在职员工（${sheet.candidates.length} 人）。`
        : `${month} 没有工资表；只能在最近一张（${sheet.latest_month}）之后新建。`);
      note.textContent = "当月计提、次月发放：工资表保存后，到“期末结转”生成“计提工资”凭证；下月在这里点“发放工资”。";
      if (createBar) createBar.hidden = !(api.canManage && sheet.can_create);
      return;
    }
    if (createBar) createBar.hidden = true;
    const items = sheetColumns();
    const editable = api.canManage && sheet.editable;
    const columns = [["工号"], ["姓名"], ["部门"], ...items.map(item => [item.name, true]), ["应发", true], ["个人社保公积金", true],
      ["公司社保公积金", true], ["专项附加扣除", true], ["个税（参考）", true], ["个税", true], ["实发", true], ["明细"]];
    if (editable) columns.push(["操作"]);
    const count = setHead(columns);
    const states = [`${sheet.lines.length} 人 · ${editable ? "可修改" : "只读"}`];
    if (sheet.accrued) states.push("已计提");
    if (sheet.paid) states.push(`已发放（${sheet.payment.posting_date}）`);
    if (!sheet.accrued) states.push("未计提");
    note.replaceChildren(el("span", "", states.join(" · ")));
    sheet.accrual_vouchers.forEach(item => { note.append(" 计提凭证 ", voucherLink(item.id, item.voucher_no)); });
    if (sheet.payment) note.append(" 发放凭证 ", voucherLink(sheet.payment.id, sheet.payment.voucher_no));
    note.append(el("span", "", editable ? "。回车到下一项，个税留空用参考值，填 0 按零申报数保存。"
      : !api.canManage ? "。当前仅可查阅。" : sheet.paid || sheet.accrued ? "。已计提或发放，工资表已锁定。" : "。只有最近一期可以修改。"));
    setTotals([["应发", sheet.totals.gross], ["个人社保公积金", sheet.totals.personal_total],
      ["公司社保公积金", addText(sheet.totals.company_social, sheet.totals.company_fund)], ["个税", sheet.totals.tax_final], ["实发", sheet.totals.net]]);
    if (!sheet.lines.length) empty(rows, count, "工资表里还没有员工。");
    else rows.replaceChildren(...sheet.lines.map(line => {
      const row = document.createElement("tr");
      row.dataset.employeeId = String(line.employee_id);
      cell(row, line.code); cell(row, line.name); cell(row, line.department_name);
      items.forEach(item => {
        const value = line.items[String(item.id)] || "";
        if (editable && item.is_active) {
          const td = cell(row, "", "num");
          const input = amountInput(value, `${line.name} ${item.name}`);
          input.dataset.itemId = String(item.id);
          td.append(input);
        } else cell(row, isZero(value) ? "" : money(value), "num");
      });
      cell(row, money(line.gross), "num"); cell(row, money(line.personal_total), "num");
      cell(row, money(addText(line.company_social, line.company_fund)), "num");
      if (editable) {
        const td = cell(row, "", "num");
        const input = amountInput(line.special_deduction, `${line.name} 专项附加扣除`);
        input.dataset.special = "1";
        td.append(input);
      } else cell(row, money(line.special_deduction), "num");
      cell(row, money(line.tax_reference), "num");
      if (editable) {
        const td = cell(row, "", "num");
        const input = amountInput(line.tax_overridden ? line.tax_final : "", `${line.name} 个税`, money(line.tax_reference));
        if (line.tax_overridden) input.defaultValue = input.value = plain(line.tax_final);
        input.dataset.tax = "1";
        td.append(input);
      } else cell(row, `${money(line.tax_final)}${line.tax_overridden ? "（已按申报数修改）" : ""}`, "num");
      const net = cell(row, money(line.net), "num");
      if (String(line.net).startsWith("-")) net.classList.add("finance-negative");
      const detail = cell(row, "");
      detail.append(button("查看", async () => openDetail(line), "ghost-btn", status));
      if (editable) {
        const actions = cell(row, "");
        actions.append(button("移出", async () => { removed.push({row,next:row.nextElementSibling}); row.remove(); syncEdits(); },
          "ghost-btn ghost-btn--danger", status));
      }
      return row;
    }));
    const total = el("tr", "finance-row--subtotal");
    const label = cell(total, "合计");
    label.colSpan = 3;
    items.forEach(item => cell(total, money(sheet.totals[`item:${item.id}`] || "0"), "num"));
    [sheet.totals.gross, sheet.totals.personal_total, addText(sheet.totals.company_social, sheet.totals.company_fund), sheet.totals.special_deduction,
      sheet.totals.tax_reference, sheet.totals.tax_final, sheet.totals.net].forEach(value => cell(total, money(value || "0"), "num"));
    cell(total, "");
    if (editable) cell(total, "");
    foot.replaceChildren(total);
    if (actionButtons.save) actionButtons.save.hidden = !editable;
    if (actionButtons.remove) { actionButtons.remove.hidden = !editable; actionButtons.remove.disabled = false; }
    if (actionButtons.pay) actionButtons.pay.hidden = !(api.canManage && sheet.accrued && !sheet.paid);
    if (actionButtons.unpay) actionButtons.unpay.hidden = !(api.canManage && sheet.paid);
    if (addBar && editable) {
      const byId = new Map(employees.map(item => [item.id, item]));
      const options = sheet.addable.map(id => byId.get(id)).filter(Boolean);
      addSelect.replaceChildren(new Option(options.length ? "请选择" : "没有可添加的在职员工", ""),
        ...options.map(item => new Option(`${item.code} ${item.name}（${item.department_name}）`, String(item.id))));
      addBar.hidden = false;
    }
  }
  function addText(a, b) {
    const left = units(a), right = units(b);
    if (left === null || right === null) return "待核对";
    const value = left + right;
    return `${value / 10000n}.${(value % 10000n).toString().padStart(4, "0")}`;
  }
  function collectLines(extra = []) {
    const lines = [...rows.querySelectorAll("tr[data-employee-id]")].map(row => {
      const line = sheet.lines.find(item => String(item.employee_id) === row.dataset.employeeId);
      const items = {};
      sheet.items.forEach(item => {
        const input = row.querySelector(`input[data-item-id="${item.id}"]`);
        const value = input ? input.value.trim() : (line?.items[String(item.id)] || "");
        if (value && !isZero(value)) items[String(item.id)] = value;
      });
      const special = row.querySelector("input[data-special]");
      const tax = row.querySelector("input[data-tax]");
      return {employee_id: Number(row.dataset.employeeId), items, special_deduction: special ? special.value.trim() : null,
        tax_final: tax && tax.value.trim() ? tax.value.trim() : null};
    });
    return [...lines, ...extra.map(id => ({employee_id: id, items: {}, special_deduction: null, tax_final: null}))];
  }
  async function saveSheet(extra = []) {
    if (saving || !sheet || sheet.month !== monthInput.value || !sheet.editable || view !== "sheet") return;
    const lines = collectLines(extra);
    if (removed.length && !await ask(`将从 ${sheet.month} 工资表移出 ${removed.length} 人，保存后共 ${lines.length} 人。继续吗？`)) return;
    const panel = $("[data-panel=payroll]");
    saving = panel.inert = true;
    try {
      await send(`/finance/payroll/sheets/${sheet.month}/save`, {lines, expected_revision: sheet.revision});
      dirty = false; removed.length = 0;
      invalidate(); await renderSheet(); loaded.add("payroll");
      return true;
    } finally { saving = panel.inert = false; }
  }
  actionButtons.save?.addEventListener("click", () => saveSheet().then(saved => {
    if (saved) toast(`工资表已保存。${sheet.lines.length} 人，实发 ${money(sheet.totals.net)} 元。`);
  }).catch(error => say(error.message)));
  root.querySelector("[data-payroll-add-button]")?.addEventListener("click", () => {
    const id = Number(addSelect.value);
    if (!id) { say("请先选择要添加的员工。"); return; }
    saveSheet([id]).then(saved => { if (saved) toast("已加入工资表。"); }).catch(error => say(error.message));
  });
  root.querySelector("[data-payroll-create-button]")?.addEventListener("click", async () => {
    try {
      await send("/finance/payroll/sheets", {month: monthInput.value, copy_previous: root.querySelector("[data-payroll-copy]").checked});
      invalidate(); await renderSheet(); loaded.add("payroll"); toast("工资表已新建。");
    } catch (error) { say(error.message); }
  });
  actionButtons.remove?.addEventListener("click", async () => {
    if (!await ask(`删除 ${sheet.month} 的工资表？`)) return;
    try {
      await send(`/finance/payroll/sheets/${sheet.month}/delete`, {expected_revision: sheet.revision});
      invalidate(); await renderSheet(); loaded.add("payroll"); toast("工资表已删除。");
    } catch (error) { say(error.message); }
  });
  actionButtons.unpay?.addEventListener("click", async () => {
    if (!await ask(`删除 ${sheet.month} 工资的发放凭证？`)) return;
    try {
      await send(`/finance/payroll/sheets/${sheet.month}/payment-delete`, {expected_revision: sheet.revision});
      invalidate(); await renderSheet(); loaded.add("payroll"); toast("发放凭证已删除。");
    } catch (error) { say(error.message); }
  });

  const payDialog = main.querySelector("[data-payroll-pay-dialog]");
  const payForm = payDialog.querySelector("[data-payroll-pay-form]");
  const payMessage = payDialog.querySelector("[data-payroll-pay-message]");
  closers(payDialog);
  actionButtons.pay?.addEventListener("click", async () => {
    try {
      const selected = sheet, stamp = version;
      const funds = await get("/finance/cash/fund-accounts");
      if (stamp !== version || selected !== sheet || view !== "sheet") return;
      payForm.reset();
      say("", payMessage);
      const enabled = (funds.accounts || []).filter(item => item.is_enabled);
      payForm.fund_account.replaceChildren(new Option("请选择", ""),
        ...enabled.map(item => new Option(`${item.display_name}（${item.account_code}）`, item.account_code)));
      payForm.posting_date.value = today() >= `${sheet.month}-01` ? today() : `${sheet.month}-01`;
      payForm.summary.value = `发放${sheet.month}工资`;
      payDialog.querySelector("[data-payroll-pay-note]").textContent =
        `应发 ${money(sheet.totals.gross)}：实发 ${money(sheet.totals.net)} 从资金账户付出，代扣个人社保公积金 ${money(sheet.totals.personal_total)}、个税 ${money(sheet.totals.tax_final)} 记为待缴。`;
      payDialog.querySelector("[data-payroll-pay-actions]").replaceChildren(button("生成发放凭证", async () => {
        if (!payForm.fund_account.value || !payForm.posting_date.value) throw new Error("请选择发放账户和日期。");
        if (sheet !== selected || stamp !== version) throw new Error("工资表已变更，请关闭后重新核对。");
        await send(`/finance/payroll/sheets/${sheet.month}/pay`, {fund_account: payForm.fund_account.value, posting_date: payForm.posting_date.value,
          summary: payForm.summary.value.trim(), expected_revision: sheet.revision});
        payDialog.close();
        invalidate(); await renderSheet(); loaded.add("payroll"); toast("发放凭证已生成。");
      }, "primary-btn", payMessage));
      payDialog.showModal();
    } catch (error) { say(error.message); }
  });

  // ---------- 员工 ----------
  async function renderEmployees() {
    const stamp = ++version;
    await Promise.all([loadEmployees(true), loadSetup()]);
    if (stamp !== version || view !== "employees") return;
    const columns = [["工号"], ["姓名"], ["部门"], ["入职"], ["离职"], ["社保公积金"], ["社保基数", true], ["公积金基数", true], ["专项附加扣除", true], ["备注"]];
    if (api.canManage) columns.push(["操作"]);
    const count = setHead(columns);
    setTotals([]); foot.replaceChildren();
    note.textContent = "派件司机不进工资表（走派件账单的司机结算单）。基数空着用“设置”里的统一基数；不报税、不代发，不登记身份证号和银行账号。";
    if (!employees.length) { empty(rows, count, "还没有员工。"); return; }
    rows.replaceChildren(...employees.map(item => {
      const row = document.createElement("tr");
      cell(row, item.code); cell(row, item.name); cell(row, item.department_name); cell(row, item.join_month); cell(row, dash(item.leave_month));
      cell(row, item.social_enabled ? "缴纳" : "不缴");
      cell(row, item.social_base ? money(item.social_base) : "统一", "num"); cell(row, item.fund_base ? money(item.fund_base) : "统一", "num");
      cell(row, money(item.special_deduction), "num"); cell(row, dash(item.note));
      if (api.canManage) {
        const actions = cell(row, "");
        actions.append(button("修改", () => openEmployee(item), "ghost-btn", status));
        if (!item.used) {
          actions.append(button("删除", async () => {
            if (!await ask(`删除员工“${item.name}”？`)) return;
            await send(`/finance/payroll/employees/${item.id}/delete`, {expected_revision: item.revision});
            await renderEmployees(); toast("员工已删除。");
          }, "ghost-btn ghost-btn--danger", status));
        }
      }
      return row;
    }));
  }
  const employeeDialog = main.querySelector("[data-employee-dialog]");
  const employeeForm = employeeDialog.querySelector("[data-employee-form]");
  const employeeMessage = employeeDialog.querySelector("[data-employee-message]");
  closers(employeeDialog);
  async function openEmployee(item = null) {
    await loadSetup();
    employeeForm.reset();
    say("", employeeMessage);
    employeeDialog.querySelector("[data-employee-title]").textContent = item ? `修改员工 ${item.name}` : "新增员工";
    const departments = setup.departments.filter(d => d.is_active || d.id === item?.department_id);
    employeeForm.department_id.replaceChildren(new Option("请选择", ""), ...departments.map(d => new Option(`${d.code} ${d.name}`, String(d.id))));
    employeeForm.code.value = item?.code || "";
    employeeForm.name.value = item?.name || "";
    employeeForm.department_id.value = item ? String(item.department_id) : (departments[0] ? String(departments[0].id) : "");
    employeeForm.join_month.value = item?.join_month || monthInput.value;
    employeeForm.leave_month.value = item?.leave_month || "";
    employeeForm.social_enabled.checked = item ? item.social_enabled : true;
    employeeForm.social_base.value = item?.social_base ? plain(item.social_base) : "";
    employeeForm.fund_base.value = item?.fund_base ? plain(item.fund_base) : "";
    employeeForm.special_deduction.value = item ? plain(item.special_deduction) : "0";
    const opening = item?.opening || {};
    employeeForm.opening_year.value = opening.year ? String(opening.year) : "";
    employeeForm.opening_months.value = opening.months !== undefined ? String(opening.months) : "";
    ["income", "social", "special", "tax"].forEach(field => { employeeForm[`opening_${field}`].value = opening[field] ? plain(opening[field]) : ""; });
    employeeForm.note.value = item?.note || "";
    employeeDialog.querySelector("[data-employee-actions]").replaceChildren(button("保存", async () => {
      const year = employeeForm.opening_year.value.trim();
      const body = {code: employeeForm.code.value.trim(), name: employeeForm.name.value.trim(), department_id: Number(employeeForm.department_id.value) || 0,
        join_month: employeeForm.join_month.value, leave_month: employeeForm.leave_month.value || null, social_enabled: employeeForm.social_enabled.checked,
        social_base: employeeForm.social_base.value.trim() || null, fund_base: employeeForm.fund_base.value.trim() || null,
        special_deduction: employeeForm.special_deduction.value.trim(), note: employeeForm.note.value.trim(),
        opening: year ? {year: Number(year), months: Number(employeeForm.opening_months.value || 0), income: employeeForm.opening_income.value.trim(),
          social: employeeForm.opening_social.value.trim(), special: employeeForm.opening_special.value.trim(), tax: employeeForm.opening_tax.value.trim()} : null};
      if (item) body.expected_revision = item.revision;
      await send(item ? `/finance/payroll/employees/${item.id}` : "/finance/payroll/employees", body);
      employeeDialog.close();
      employees = null;
      if (view === "employees") await renderEmployees();
      toast("员工已保存。");
    }, "primary-btn", employeeMessage));
    employeeDialog.showModal();
  }
  root.querySelector("[data-employee-new]")?.addEventListener("click", () => openEmployee().catch(error => say(error.message)));

  // ---------- 工资统计 ----------
  async function renderSummary() {
    const stamp = ++version;
    const count = setHead([["月份"], ["部门"], ["人数", true], ["应发", true], ["个人社保公积金", true], ["公司社保公积金", true], ["个税", true],
      ["税后减项", true], ["实发", true]]);
    empty(rows, count, "正在读取…");
    const data = await get(`/finance/payroll/summary?year=${encodeURIComponent(yearInput.value)}`);
    if (stamp !== version || view !== "summary") return;
    note.textContent = `${data.year} 年各月工资表按部门汇总（个税为最终数）。`;
    setTotals([["应发", data.total.gross], ["个人社保公积金", data.total.personal], ["公司社保公积金", data.total.company], ["个税", data.total.tax],
      ["实发", data.total.net]]);
    foot.replaceChildren();
    if (!data.rows.length) { empty(rows, count, "这一年还没有工资表。"); return; }
    rows.replaceChildren(...data.rows.map(item => {
      const row = document.createElement("tr");
      cell(row, item.month); cell(row, item.department); cell(row, String(item.people), "num");
      ["gross", "personal", "company", "tax", "after_tax", "net"].forEach(field => cell(row, money(item[field]), "num"));
      return row;
    }));
  }

  api.selectPayrollMonth = async month => {
    if (dirty && !await ask("工资表有未保存的修改，重新读取会丢掉，继续吗？")) return false;
    dirty = false; monthInput.value = month; view = "sheet";
    return true;
  };
  loaders.payroll = async () => {
    syncView(); edits.hidden = true; removed.length = 0;
    setTotals([]); note.textContent = ""; foot.replaceChildren();
    totalsBox.classList.remove("finance-old-totals");
    exportButton.disabled = false;
    originals.hidden=true;
    if (view === "sheet") await renderSheet();
    else if (view === "employees") await renderEmployees();
    else await renderSummary();
  };
  async function reload() {
    if (saving) return;
    if (dirty && !await ask("工资表有未保存的修改，重新读取会丢掉，继续吗？")) {
      monthInput.value = sheet.month;
      monthInput.dispatchEvent(new Event("boyi:sync"));
      return;
    }
    dirty = false;
    loaders.payroll().catch(error => say(error.message));
  }
  $("[data-payroll-refresh]").addEventListener("click", reload);
  monthInput.addEventListener("change", reload);
  yearInput.addEventListener("change", reload);

  // ---------- 设置：工资科目、部门、工资项目、社保公积金 ----------
  const settingsForm = $("[data-payroll-settings-form]");
  const departmentRows = $("[data-department-rows]");
  const itemRows = $("[data-payroll-item-rows]");
  const socialRows = $("[data-social-rows]");
  async function renderPayrollSettings() {
    await Promise.all([loadSetup(true), loadAccounts()]);
    ["wage_payable", "social_payable", "fund_payable", "withheld_account", "tax_account"].forEach(name => {
      fillAccounts(settingsForm.elements[name], anyFilter, setup.settings[name]);
      settingsForm.elements[name].disabled = !api.superAdmin;
    });
    const deptColumns = api.superAdmin ? 7 : 6;
    if (!setup.departments.length) empty(departmentRows, deptColumns, "还没有部门。");
    else departmentRows.replaceChildren(...setup.departments.map(item => {
      const row = document.createElement("tr");
      cell(row, item.code); cell(row, item.name); cell(row, `${item.wage_account} ${item.wage_name}`); cell(row, `${item.social_account} ${item.social_name}`);
      cell(row, dash(item.site_code)); cell(row, item.is_active ? "启用" : "停用");
      if (api.superAdmin) {
        const actions = cell(row, "");
        actions.append(button("修改", () => openDepartment(item), "ghost-btn", status));
        if (!item.used) actions.append(button("删除", async () => {
          if (!await ask(`删除部门“${item.name}”？`)) return;
          await send(`/finance/payroll/departments/${item.id}/delete`, {expected_revision: item.revision});
          await renderPayrollSettings(); toast("部门已删除。");
        }, "ghost-btn ghost-btn--danger", status));
      }
      return row;
    }));
    const itemColumns = api.superAdmin ? 5 : 4;
    if (!setup.items.length) empty(itemRows, itemColumns, "还没有工资项目。");
    else itemRows.replaceChildren(...setup.items.map(item => {
      const row = document.createElement("tr");
      cell(row, item.name); cell(row, KIND_TEXT[item.kind]); cell(row, item.account_code ? `${item.account_code} ${item.account_name}` : "—");
      cell(row, item.is_active ? "启用" : "停用");
      if (api.superAdmin) {
        const actions = cell(row, "");
        actions.append(button("修改", () => openItem(item), "ghost-btn", status));
        if (!item.used) actions.append(button("删除", async () => {
          if (!await ask(`删除工资项目“${item.name}”？`)) return;
          await send(`/finance/payroll/items/${item.id}/delete`, {expected_revision: item.revision});
          await renderPayrollSettings(); loaded.delete("payroll"); toast("工资项目已删除。");
        }, "ghost-btn ghost-btn--danger", status));
      }
      return row;
    }));
    socialRows.replaceChildren(...setup.social_items.map(item => {
      const row = document.createElement("tr");
      row.dataset.socialCode = item.code;
      cell(row, item.name);
      const input = (name, value, enabled = true) => {
        const td = cell(row, "", "num");
        const field = el("input", "review-input finance-payroll-input");
        field.name = name; field.inputMode = "decimal"; field.maxLength = 12;
        field.value = value ?? "";
        field.disabled = !api.superAdmin || !enabled;
        field.setAttribute("aria-label", `${item.name} ${{base: "统一基数", company_rate: "公司比例", personal_rate: "个人比例"}[name]}`);
        td.append(field);
      };
      input("base", item.base ? plain(item.base) : "");
      input("company_rate", item.company_rate);
      input("personal_rate", item.has_personal ? item.personal_rate : "", item.has_personal);
      const td = cell(row, "");
      const label = el("label", "finance-check");
      const box = el("input");
      box.type = "checkbox"; box.name = "is_active"; box.checked = item.is_active; box.disabled = !api.superAdmin;
      label.append(box, document.createTextNode(" 缴纳"));
      td.append(label);
      return row;
    }));
  }
  settingsForm.addEventListener("submit", async event => {
    event.preventDefault();
    try {
      const body = {expected_revision: setup.settings.revision};
      ["wage_payable", "social_payable", "fund_payable", "withheld_account", "tax_account"].forEach(name => { body[name] = settingsForm.elements[name].value; });
      await send("/finance/payroll/settings", body);
      api.markSaved(settingsForm); await renderPayrollSettings(); toast("工资科目已保存。");
    } catch (error) { say(error.message); }
  });
  root.querySelector("[data-social-save]")?.addEventListener("click", async () => {
    try {
      const items = setup.social_items.map(item => {
        const row = socialRows.querySelector(`tr[data-social-code="${item.code}"]`);
        const value = name => row.querySelector(`[name=${name}]`).value.trim() || null;
        return {code: item.code, base: value("base"), company_rate: value("company_rate"), personal_rate: item.has_personal ? value("personal_rate") : null,
          is_active: row.querySelector("[name=is_active]").checked, expected_revision: item.revision};
      });
      await send("/finance/payroll/social", {items});
      await renderPayrollSettings(); loaded.delete("payroll"); toast("社保公积金已保存。");
    } catch (error) { say(error.message); }
  });

  const departmentDialog = main.querySelector("[data-department-dialog]");
  const departmentForm = departmentDialog.querySelector("[data-department-form]");
  const departmentMessage = departmentDialog.querySelector("[data-department-message]");
  closers(departmentDialog);
  async function openDepartment(item = null) {
    await loadAccounts();
    departmentForm.reset();
    say("", departmentMessage);
    departmentDialog.querySelector("[data-department-title]").textContent = item ? `修改部门 ${item.name}` : "新增部门";
    departmentForm.code.value = item?.code || "";
    departmentForm.name.value = item?.name || "";
    fillAccounts(departmentForm.wage_account, expenseFilter, item?.wage_account || "560201");
    fillAccounts(departmentForm.social_account, expenseFilter, item?.social_account || item?.wage_account || "560201");
    departmentForm.site_code.value = item?.site_code || "";
    departmentForm.sort_order.value = String(item?.sort_order ?? 100);
    departmentForm.is_active.checked = item ? item.is_active : true;
    departmentDialog.querySelector("[data-department-actions]").replaceChildren(button("保存", async () => {
      const body = {code: departmentForm.code.value.trim(), name: departmentForm.name.value.trim(), wage_account: departmentForm.wage_account.value,
        social_account: departmentForm.social_account.value, site_code: departmentForm.site_code.value.trim() || null,
        sort_order: Number(departmentForm.sort_order.value || 0), is_active: departmentForm.is_active.checked};
      if (item) Object.assign(body, {id: item.id, expected_revision: item.revision});
      await send("/finance/payroll/departments", body);
      departmentDialog.close();
      await renderPayrollSettings(); employees = null;
      toast("部门已保存。");
    }, "primary-btn", departmentMessage));
    departmentDialog.showModal();
  }
  root.querySelector("[data-department-new]")?.addEventListener("click", () => openDepartment().catch(error => say(error.message)));

  const itemDialog = main.querySelector("[data-payroll-item-dialog]");
  const itemForm = itemDialog.querySelector("[data-payroll-item-form]");
  const itemMessage = itemDialog.querySelector("[data-payroll-item-message]");
  const itemAccount = itemDialog.querySelector("[data-payroll-item-account]");
  closers(itemDialog);
  itemForm.kind.addEventListener("change", () => { itemAccount.hidden = itemForm.kind.value !== "after_tax"; });
  async function openItem(item = null) {
    await loadAccounts();
    itemForm.reset();
    say("", itemMessage);
    itemDialog.querySelector("[data-payroll-item-title]").textContent = item ? `修改工资项目 ${item.name}` : "新增工资项目";
    itemForm.name.value = item?.name || "";
    itemForm.kind.value = item?.kind || "add";
    itemAccount.hidden = itemForm.kind.value !== "after_tax";
    fillAccounts(itemForm.account_code, anyFilter, item?.account_code || "");
    itemForm.sort_order.value = String(item?.sort_order ?? 100);
    itemForm.is_active.checked = item ? item.is_active : true;
    itemDialog.querySelector("[data-payroll-item-actions]").replaceChildren(button("保存", async () => {
      const body = {name: itemForm.name.value.trim(), kind: itemForm.kind.value, sort_order: Number(itemForm.sort_order.value || 0),
        is_active: itemForm.is_active.checked};
      if (body.kind === "after_tax") body.account_code = itemForm.account_code.value;
      if (item) Object.assign(body, {id: item.id, expected_revision: item.revision});
      await send("/finance/payroll/items", body);
      itemDialog.close();
      await renderPayrollSettings(); loaded.delete("payroll");
      toast("工资项目已保存。");
    }, "primary-btn", itemMessage));
    itemDialog.showModal();
  }
  root.querySelector("[data-payroll-item-new]")?.addEventListener("click", () => openItem().catch(error => say(error.message)));

  const baseSettingsLoader = loaders.settings;
  loaders.settings = async () => {
    // 前面的设置块读取失败时，工资设置照常显示，再把那个错误报出来。
    let failure = null;
    try { await baseSettingsLoader(); } catch (error) { failure = error; }
    await renderPayrollSettings();
    if (failure) throw failure;
  };
  syncView();
})();
