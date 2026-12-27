// 财务第②期（2026-12-05 用户对照好会计实拍定）：期末结转与结账。
// 期末结转：系统模板 / 自定义结转模版两个页签，勾选（或全选）后点“测算金额”，有金额的卡片点“生成凭证”，
// 在凭证弹窗里可改，点“保存”才入账。结账：先“马上检查”，结果分五组（共有 N 项类目，其中 M 项有风险），
// 再出现“结账 / 不结账”。规则、金额和检查全部在服务端（shared/finance），页面只显示。
(() => {
  "use strict";
  const main = document.querySelector(".main-content:not([hidden])") || document;
  const root = main.querySelector("[data-finance-ledger]");
  const api = root?.financeApi;
  if (!api || root.dataset.closeInitialized) return;
  root.dataset.closeInitialized = "true";
  const {get, send, money, cell, empty, say, thisMonth, loaders, loaded, $} = api;
  const notify = text => (window.boyiNotify ? window.boyiNotify(text) : say(text));
  const toast = text => (window.BoyiFeedback?.toast ? window.BoyiFeedback.toast(text) : say(text));
  const ask = text => (window.boyiAsk ? window.boyiAsk(text) : Promise.resolve(false));
  const el = (tag, className = "", text = "") => {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text) node.textContent = text;
    return node;
  };
  const SYSTEM_KINDS = new Set(["vat", "surtax", "income_tax", "profit_loss", "year_end", "depreciation", "asset_clearing", "payroll_accrual"]);
  const KIND_NOTE = {
    vat: "小规模纳税人：从本月含税收入里按征收率拆出增值税",
    surtax: "按增值税计提城建税、教育费附加、地方教育附加",
    income_tax: "按本年累计利润计提所得税（季末月做）",
    profit_loss: "把损益科目余额转入本年利润",
    year_end: "12 月把本年利润转入未分配利润",
    depreciation: "按固定资产卡片计提本月折旧（金额来自卡片，要改金额先在“固定资产”里做变动）",
    asset_clearing: "把固定资产清理余额转入营业外收入（净收益）或营业外支出（净损失）",
    payroll_accrual: "按本月工资表分部门计提应发工资和公司承担的社保公积金（金额来自工资表，要改金额先在“工资”里改工资表）",
    mapping: "对应结转", formula: "公式结转",
  };

  // ---------- 期末结转 ----------
  const transferMonth = $("[data-transfer-month]");
  transferMonth.value = thisMonth();
  const cards = $("[data-transfer-cards]");
  const allBox = $("[data-transfer-all]");
  const groupTabs = [...root.querySelectorAll("[data-transfer-group]")];
  const newButton = $("[data-transfer-new]");
  let group = "system";
  let measured = null; // 最近一次服务端返回
  const checked = new Set();

  const inGroup = template => (group === "system") === SYSTEM_KINDS.has(template.kind);
  const visible = () => (measured?.templates || []).filter(inGroup);

  function statusChip(template) {
    const chip = el("span", "finance-chip finance-chip--neutral");
    if (!template.is_active) chip.textContent = "已停用";
    else if (!template.applicable) chip.textContent = "本月不用做";
    else if (template.error) { chip.className = "finance-chip finance-chip--red"; chip.textContent = "设置有误"; }
    else if (!template.measured) chip.textContent = "未测算";
    else if (template.proposals.length) { chip.className = "finance-chip finance-chip--amber"; chip.textContent = "待生成凭证"; }
    else if (template.vouchers.length) { chip.className = "finance-chip finance-chip--green"; chip.textContent = "已生成"; }
    else chip.textContent = "没有要转的金额";
    return chip;
  }
  function amountLine(label, value) {
    const item = el("div", "finance-transfer-amount");
    item.append(el("span", "", label), el("strong", "", value === null || value === undefined ? "—" : money(value)));
    return item;
  }
  function renderCards() {
    const list = visible();
    groupTabs.forEach(tab => tab.setAttribute("aria-pressed", String(tab.dataset.transferGroup === group)));
    if (newButton) newButton.hidden = group !== "custom";
    const selectable = list.filter(item => item.is_active);
    allBox.checked = selectable.length > 0 && selectable.every(item => checked.has(item.id));
    allBox.indeterminate = !allBox.checked && selectable.some(item => checked.has(item.id));
    if (!list.length) {
      cards.replaceChildren(el("p", "finance-empty", group === "custom" ? "还没有自定义结转模版。" : "没有系统模板。"));
      return;
    }
    cards.replaceChildren(...list.map(template => {
      const card = el("article", "finance-transfer-card");
      card.dataset.templateId = String(template.id);
      const head = el("header", "finance-transfer-head");
      const label = el("label", "finance-check");
      const box = document.createElement("input");
      box.type = "checkbox";
      box.disabled = !template.is_active;
      box.checked = checked.has(template.id);
      box.setAttribute("aria-label", `选择 ${template.name}`);
      box.addEventListener("change", () => { box.checked ? checked.add(template.id) : checked.delete(template.id); renderCards(); });
      label.append(box, el("span", "finance-transfer-name", template.name));
      head.append(label, el("span", "finance-transfer-code", template.code), statusChip(template));
      card.append(head, el("p", "finance-transfer-note", SYSTEM_KINDS.has(template.kind) ? KIND_NOTE[template.kind] : template.kind_text));
      if (template.error) card.append(el("p", "finance-problem", template.error));
      if (template.measured && !template.error) {
        const amounts = el("div", "finance-transfer-amounts");
        amounts.append(amountLine("本月应转", template.should_total), amountLine("已转", template.already_total),
          amountLine("这次要转", template.pending_total));
        card.append(amounts);
        if (template.proposals.length > 1) {
          card.append(el("p", "finance-transfer-note", `待生成 ${template.proposals.length} 张凭证。逐张确认，每次保存后重新测算。`));
        }
      }
      if (template.vouchers.length) {
        const done = el("p", "finance-transfer-vouchers", "已生成：");
        template.vouchers.forEach((voucher, index) => {
          if (index) done.append("、");
          const link = el("button", "finance-link", `${voucher.voucher_no}${voucher.reviewed ? "（已审核）" : "（未审核）"}`);
          link.type = "button";
          link.addEventListener("click", () => api.openVoucher(voucher.id).catch(error => notify(error.message)));
          done.append(link);
        });
        card.append(done);
      }
      const actions = el("footer", "finance-transfer-actions");
      if (api.superAdmin) {
        const edit = el("button", "ghost-btn", SYSTEM_KINDS.has(template.kind) ? "规则设置" : "编辑");
        edit.type = "button";
        edit.addEventListener("click", () => openTemplate(template).catch(error => notify(error.message)));
        actions.append(edit);
        if (!SYSTEM_KINDS.has(template.kind)) {
          const remove = el("button", "ghost-btn ghost-btn--danger", "删除");
          remove.type = "button";
          remove.addEventListener("click", () => deleteTemplate(template).catch(error => notify(error.message)));
          actions.append(remove);
        }
      }
      actions.append(el("span", "finance-spacer"));
      if (api.canManage) {
        const proposal = template.proposals[0];
        const make = el("button", "primary-btn", proposal && proposal.part !== "all" ? `生成凭证（${proposal.part === "income" ? "收入" : "支出"}）` : "生成凭证");
        make.type = "button";
        make.disabled = !proposal || measured.period_status === "closed";
        make.title = !template.measured ? "先勾选并测算金额" : (!proposal ? "没有要转的金额" : "");
        make.addEventListener("click", () => generate(template, proposal).catch(error => notify(error.message)));
        actions.append(make);
      }
      card.append(actions);
      return card;
    }));
  }
  async function load(ids) {
    const month = transferMonth.value || thisMonth();
    const query = ids ? `&ids=${ids.join(",")}` : "&ids=";
    const result = await get(`/finance/transfers?month=${encodeURIComponent(month)}${query}`);
    if (ids && measured && measured.month === result.month) {
      // 只更新这次测算的卡片，其余卡片保留之前的测算结果。
      const before = new Map(measured.templates.map(item => [item.id, item]));
      result.templates = result.templates.map(item => (!item.measured && before.get(item.id)?.measured ? {...item, ...pick(before.get(item.id))} : item));
    }
    measured = result;
    const badge = $("[data-transfer-period]");
    badge.textContent = result.period_status === "closed" ? `${result.month} 已结账` : `凭证日期 ${result.posting_date}`;
    badge.className = `finance-badge ${result.period_status === "closed" ? "finance-badge--bad" : ""}`;
    renderCards();
  }
  const pick = item => ({measured: item.measured, should_total: item.should_total, already_total: item.already_total,
    pending_total: item.pending_total, proposals: item.proposals, error: item.error});
  api.selectTransferSource = id => {
    const item = measured?.templates.find(template => String(template.id) === id);
    if (item) { group = SYSTEM_KINDS.has(item.kind) ? "system" : "custom"; renderCards(); }
  };
  loaders.transfers = async () => {
    cards.replaceChildren(el("p", "finance-empty", "正在读取模板…"));
    measured = null;
    await load(null);
  };
  const measureButton = $("[data-transfer-measure]");
  measureButton.addEventListener("click", async () => {
    const ids = visible().filter(item => checked.has(item.id)).map(item => item.id);
    if (!ids.length) { notify("请勾选要测算的模版。"); return; }
    window.BoyiFeedback?.buttonBusy?.(measureButton, true, "测算中…");
    try { await load(ids); } catch (error) { notify(error.message); }
    finally { window.BoyiFeedback?.buttonBusy?.(measureButton, false); }
  });
  allBox.addEventListener("change", () => {
    visible().filter(item => item.is_active).forEach(item => (allBox.checked ? checked.add(item.id) : checked.delete(item.id)));
    renderCards();
  });
  groupTabs.forEach(tab => tab.addEventListener("click", () => { group = tab.dataset.transferGroup; renderCards(); }));
  transferMonth.addEventListener("change", () => { checked.clear(); loaders.transfers().catch(error => notify(error.message)); });

  async function generate(template, proposal) {
    await api.openTransferVoucher({
      templateId: template.id, month: measured.month, basis: template.basis, postingDate: measured.posting_date,
      summary: proposal.summary, lines: proposal.lines.map(line => ({...line, debit: line.debit || "", credit: line.credit || ""})),
      onSaved: () => {
        load([template.id]).catch(error => notify(error.message));
      },
    });
  }
  async function deleteTemplate(template) {
    if (!await ask(`删除结转模版 ${template.code} ${template.name}？已生成的凭证保留。`)) return;
    await send(`/finance/transfer-templates/${template.id}/delete`, {expected_revision: template.revision});
    toast("模版已删除。");
    await load(null);
  }

  // ---------- 模板设置弹窗 ----------
  const dialog = main.querySelector("[data-transfer-dialog]");
  const form = dialog.querySelector("[data-transfer-form]");
  const fields = dialog.querySelector("[data-transfer-fields]");
  const message = dialog.querySelector("[data-transfer-message]");
  dialog.querySelectorAll("[data-dialog-close]").forEach(item => item.addEventListener("click", () => dialog.close()));
  const accountOptions = main.querySelector("[data-account-options]");
  let editing = null;

  function input(name, labelText, value = "", attrs = {}) {
    const label = el("label", "finance-field");
    label.append(labelText);
    const field = document.createElement("input");
    field.className = "review-input";
    field.name = name;
    field.value = value ?? "";
    Object.entries(attrs).forEach(([key, item]) => field.setAttribute(key, item));
    label.append(field);
    return label;
  }
  const accountInput = (name, labelText, value) => input(name, labelText, value, {list: "finance-account-options", inputmode: "numeric", autocomplete: "off"});
  const percentInput = (name, labelText, value) => input(name, labelText, value, {inputmode: "decimal"});
  function select(name, labelText, options, value) {
    const label = el("label", "finance-field");
    label.append(labelText);
    const field = document.createElement("select");
    field.className = "review-input";
    field.name = name;
    Object.entries(options).forEach(([key, text]) => field.append(new Option(text, key, false, key === value)));
    label.append(field);
    return label;
  }
  function checkbox(name, text, value) {
    const label = el("label", "finance-check");
    const box = document.createElement("input");
    box.type = "checkbox";
    box.name = name;
    box.checked = Boolean(value);
    label.append(box, text);
    return label;
  }
  // 可增删的行表：columns = [{key, label, kind: "account" | "text" | "percent" | "select", options}]
  function rowTable(name, columns, rows, addText) {
    const wrap = el("div", "finance-transfer-rows");
    wrap.dataset.rows = name;
    const table = el("table", "finance-table finance-lines");
    const head = document.createElement("tr");
    columns.forEach(column => { const th = el("th", "", column.label); th.scope = "col"; head.append(th); });
    head.append(Object.assign(el("th"), {scope: "col"}));
    table.append(Object.assign(document.createElement("thead"), {}));
    table.tHead.append(head);
    const body = document.createElement("tbody");
    table.append(body);
    function addRow(row = {}) {
      const tr = document.createElement("tr");
      tr._extra = row;
      columns.forEach(column => {
        const td = document.createElement("td");
        let field;
        if (column.kind === "select") {
          field = document.createElement("select");
          Object.entries(column.options).forEach(([key, text]) => field.append(new Option(text, key, false, key === row[column.key])));
        } else {
          field = document.createElement("input");
          field.value = row[column.key] ?? "";
          if (column.kind === "account") { field.setAttribute("list", "finance-account-options"); field.inputMode = "numeric"; }
          if (column.kind === "percent") field.inputMode = "decimal";
        }
        field.className = "review-input";
        field.dataset.key = column.key;
        field.setAttribute("aria-label", column.label);
        td.append(field);
        tr.append(td);
      });
      const td = document.createElement("td");
      const remove = el("button", "finance-icon-btn", "×");
      remove.type = "button";
      remove.setAttribute("aria-label", "删除这一行");
      remove.addEventListener("click", () => tr.remove());
      td.append(remove);
      tr.append(td);
      body.append(tr);
    }
    rows.forEach(addRow);
    const add = el("button", "ghost-btn", addText);
    add.type = "button";
    add.addEventListener("click", () => addRow());
    const scroll = el("div", "table-wrap");
    scroll.append(table);
    wrap.append(scroll, add);
    wrap.collect = () => [...body.children].map(tr => {
      const row = {...tr._extra};
      tr.querySelectorAll("[data-key]").forEach(field => { row[field.dataset.key] = field.value.trim(); });
      return row;
    });
    return wrap;
  }
  const codes = text => String(text || "").split(/[,，\s]+/).map(item => item.trim()).filter(Boolean);

  function buildFields(template, kind) {
    const content = template?.content || {};
    const items = [];
    if (!SYSTEM_KINDS.has(kind)) {
      items.push(input("code", "模版编码", template?.code || "", {maxlength: "32", required: ""}),
        input("name", "名称", template?.name || "", {maxlength: "64", required: ""}));
      if (!template) items.push(select("kind", "结转方式", {mapping: "对应结转", formula: "公式结转"}, kind));
    }
    items.push(input("summary", "凭证摘要（可用 {月份}、{年份}）", template?.summary || "", {maxlength: "255"}));
    if (kind === "vat") {
      items.push(percentInput("rate", "征收率（%）", content.rate), input("income_accounts", "计税收入科目", (content.income_accounts || []).join(",")),
        accountInput("payable_account", "应交增值税科目", content.payable_account));
    } else if (kind === "surtax") {
      items.push(select("frequency", "计提方式", {month: "按月计提", quarter: "按季计提"}, content.frequency),
        input("base_accounts", "计税基数科目（取贷方发生额）", (content.base_accounts || []).join(",")),
        accountInput("expense_account", "税金及附加科目", content.expense_account),
        rowTable("items", [{key: "name", label: "税种"}, {key: "account_code", label: "贷方科目", kind: "account"},
          {key: "rate", label: "比率（%）", kind: "percent"}], content.items || [], "添加税种"));
    } else if (kind === "income_tax") {
      items.push(select("method", "计提方式", {small: "按小微企业标准计提", fixed: "按固定税率计提"}, content.method),
        percentInput("fixed_rate", "固定税率（%）", content.fixed_rate),
        accountInput("expense_account", "所得税费用科目", content.expense_account),
        accountInput("payable_account", "应交所得税科目", content.payable_account),
        rowTable("brackets", [{key: "upto", label: "年应纳税所得额上限（元）"}, {key: "ratio", label: "计入比例（%）", kind: "percent"},
          {key: "rate", label: "税率（%）", kind: "percent"}], content.brackets || [], "添加一档"),
        percentInput("over_ratio", "超过上限：计入比例（%）", content.over_ratio),
        percentInput("over_rate", "超过上限：税率（%）", content.over_rate));
    } else if (kind === "profit_loss") {
      items.push(checkbox("separate", "收入、支出分别生成凭证", content.separate));
    } else if (kind === "asset_clearing") {
      items.push(accountInput("clearing_account", "固定资产清理科目", content.clearing_account),
        accountInput("gain_account", "净收益转入科目", content.gain_account),
        accountInput("loss_account", "净损失转入科目", content.loss_account));
    } else if (kind === "mapping") {
      const source = content.source || {};
      items.push(accountInput("source_account", "转出科目（填上级则转它的各末级）", source.account_code),
        select("source_value", "转出金额", {balance: "期末余额", period_debit: "本期借方发生额", period_credit: "本期贷方发生额"}, source.value),
        select("source_filter", "转出范围", {none: "全部", no_site: "只转未分网点的部分", no_business_line: "只转未分业务线的部分"}, source.filter),
        rowTable("targets", [{key: "account_code", label: "转入科目（空=同转出科目）", kind: "account"}, {key: "site_code", label: "网点"},
          {key: "business_line", label: "业务线"}, {key: "ratio", label: "比例（%）", kind: "percent"}], content.targets || [{}], "添加转入行"));
    } else if (kind === "formula") {
      items.push(el("p", "section-note", "公式可用：期末余额(科目)、本期借方(科目)、本期贷方(科目)、本期净额(科目)、本年累计净额(科目)、数字和 + − × ÷ 括号；有一行可以只写“借贷差额”。"),
        rowTable("lines", [{key: "summary", label: "摘要"}, {key: "account_code", label: "科目", kind: "account"},
          {key: "direction", label: "方向", kind: "select", options: {debit: "借", credit: "贷"}}, {key: "formula", label: "金额公式"}],
        content.lines?.length ? content.lines : [{direction: "debit"}, {direction: "credit"}], "添加一行"));
    }
    items.push(checkbox("is_active", "启用", template ? template.is_active : true));
    fields.replaceChildren(...items);
    const kindSelect = fields.querySelector("select[name=kind]");
    kindSelect?.addEventListener("change", () => buildFields(null, kindSelect.value));
  }
  function contentOf(kind) {
    const value = name => form.elements[name]?.value.trim() ?? "";
    const rows = name => fields.querySelector(`[data-rows="${name}"]`)?.collect() || [];
    if (kind === "vat") return {rate: value("rate"), income_accounts: codes(value("income_accounts")), payable_account: value("payable_account")};
    if (kind === "surtax") return {frequency: value("frequency"), base_accounts: codes(value("base_accounts")), expense_account: value("expense_account"),
      items: rows("items").map(({name, account_code, rate}) => ({name, account_code, rate}))};
    if (kind === "income_tax") return {method: value("method"), fixed_rate: value("fixed_rate"), expense_account: value("expense_account"),
      payable_account: value("payable_account"), over_ratio: value("over_ratio"), over_rate: value("over_rate"),
      brackets: rows("brackets").map(({upto, ratio, rate}) => ({upto, ratio, rate}))};
    if (kind === "profit_loss") return {separate: form.elements.separate.checked};
    if (kind === "year_end" || kind === "depreciation" || kind === "payroll_accrual") return {};
    if (kind === "asset_clearing") return {clearing_account: value("clearing_account"), gain_account: value("gain_account"), loss_account: value("loss_account")};
    if (kind === "mapping") return {source: {account_code: value("source_account"), value: value("source_value"), filter: value("source_filter")},
      targets: rows("targets").map(row => ({account_code: row.account_code, site_code: row.site_code || null,
        business_line: row.business_line || null, party_id: row.party_id || null, ratio: row.ratio}))};
    return {lines: rows("lines").map(row => ({summary: row.summary, account_code: row.account_code, direction: row.direction,
      formula: row.formula, site_code: row.site_code || null, business_line: row.business_line || null, party_id: row.party_id || null}))};
  }
  async function fillAccountOptions() {
    const accounts = await api.loadAccounts();
    accountOptions.replaceChildren(...accounts.filter(item => item.is_active).map(item => new Option(api.accountLabel(item), item.code)));
  }
  async function openTemplate(template) {
    await fillAccountOptions();
    editing = template;
    message.textContent = "";
    dialog.querySelector("[data-transfer-title]").textContent = template ? `${template.name} · ${SYSTEM_KINDS.has(template.kind) ? "规则设置" : "编辑模版"}` : "新建结转模版";
    buildFields(template, template?.kind || "mapping");
    dialog.showModal();
  }
  newButton?.addEventListener("click", () => openTemplate(null).catch(error => notify(error.message)));
  form.addEventListener("submit", async event => {
    event.preventDefault();
    const kind = editing?.kind || form.elements.kind.value;
    const payload = {summary: form.elements.summary.value.trim(), is_active: form.elements.is_active.checked,
      content: contentOf(kind), sort_order: editing?.sort_order ?? 0};
    if (!SYSTEM_KINDS.has(kind)) Object.assign(payload, {code: form.elements.code.value.trim(), name: form.elements.name.value.trim()});
    if (editing) Object.assign(payload, {id: editing.id, expected_revision: editing.revision});
    else payload.kind = kind;
    const submit = form.querySelector("[type=submit]");
    submit.disabled = true;
    try {
      await send("/finance/transfer-templates", payload);
      dialog.close();
      toast("已保存，请重新测算。");
      if (editing) checked.add(editing.id);
      await load(null);
    } catch (error) { message.textContent = error.message; }
    finally { submit.disabled = false; }
  });

  // ---------- 结账 ----------
  const periodMonth = $("[data-period-month]");
  periodMonth.value = thisMonth();
  const groupsBox = $("[data-period-groups]");
  const decide = $("[data-period-decide]");
  let periodState = null;

  function badge(state, checkedNow) {
    const badgeEl = $("[data-period-badge]");
    const closed = state.status === "closed";
    badgeEl.textContent = closed ? `已结账（第 ${state.closes[0]?.version ?? state.version} 版${state.snapshot_matches === false ? "，快照与总账不一致！" : ""}）`
      : (!checkedNow ? "未结账" : (state.can_close ? "检查通过，可以结账" : "有问题要先处理"));
    badgeEl.className = `finance-badge ${closed ? (state.snapshot_matches === false ? "finance-badge--bad" : "finance-badge--ok")
      : (checkedNow ? (state.can_close ? "finance-badge--ok" : "finance-badge--bad") : "")}`;
    const reopen = $("[data-period-reopen]");
    if (reopen) reopen.disabled = !closed;
  }
  function renderHistory(state) {
    const history = $("[data-period-history]");
    if (!state.closes.length) empty(history, 6, "本月还没有结账记录。");
    else history.replaceChildren(...state.closes.map(item => {
      const row = document.createElement("tr");
      cell(row, String(item.version)); cell(row, item.status === "closed" ? "已结账" : "已反结账");
      cell(row, money(item.net_profit), "num"); cell(row, item.closed_by); cell(row, item.closed_at);
      cell(row, item.reopened_by ? `${item.reopened_by}：${item.reopen_reason}` : "");
      return row;
    }));
  }
  function renderGroups(state) {
    const priority = group => group.blocking ? 0 : group.risks ? 1 : 2;
    const sorted = [...state.groups].sort((a,b) => priority(a)-priority(b));
    groupsBox.replaceChildren(...sorted.map(groupItem => {
      const section = el("section", "finance-close-group");
      section.dataset.group = groupItem.key;
      const head = el("header", "finance-close-head");
      head.append(el("h2", "", groupItem.label),
        el("span", groupItem.blocking ? "finance-close-count finance-close-count--bad" : "finance-close-count",
          `共有 ${groupItem.total} 项类目，其中 ${groupItem.risks} 项有风险${groupItem.blocking ? `（${groupItem.blocking} 项必须先处理）` : ""}`));
      section.append(head);
      if (!groupItem.items.length) section.append(el("p", "finance-close-empty", "没有要检查的项目。"));
      const list = el("ul", "finance-close-items");
      const done = el("details", "finance-passed");
      const passed = groupItem.items.filter(item => item.ok);
      const passedList = el("ul", "finance-close-items");
      done.append(el("summary","",`已通过 ${passed.length} 项`), passedList);
      [...groupItem.items].sort((a,b) => Number(Boolean(b.blocking))-Number(Boolean(a.blocking))).forEach(item => {
        const tone = item.ok ? "ok" : (item.blocking ? "bad" : "warn");
        const li = el("li", `finance-close-item finance-close-item--${tone}`);
        const icon = el("span", "finance-close-icon", item.ok ? "✓" : "!");
        icon.setAttribute("aria-hidden", "true");
        const text = el("div", "finance-close-text");
        text.append(el("span", "finance-close-label", item.label),
          el("span", "sr-only", item.ok ? "：通过" : (item.blocking ? "：不能结账" : "：提醒")));
        if (item.detail) text.append(el("span", "finance-close-detail", item.detail));
        li.append(icon, text);
        if (!item.ok) {
          const destination = {
            no_drafts:["处理草稿", "vouchers", "draft"],
            all_reviewed:["审核凭证","vouchers","unreviewed"],
            cashflow_ready:["核对现金流","statements","cash-flow"],
            trial_balanced:["查看科目余额","trial"],
            opening_balanced:["检查期初余额","opening"],
            waybills_confirmed:["复核开单","orders","all"],
            unassigned_orders:["核对归属","orders","unassigned"]
          }[item.key] || (item.group === "transfer" && item.key !== "profit_loss_history" ? ["去期末结转","transfers"] : null);
          if (destination) {
            const [title,key,filter] = destination;
            const go = el("button","ghost-btn",title);
            go.type="button";
            go.addEventListener("click", () => {
              if (key === "orders") {
                const query = new URLSearchParams({book_id:root.dataset.bookId,period:periodMonth.value,status:filter,from:"periods"});
                api.leaveFor("/modules/finance/orders?" + query, "复核开单");
                return;
              }
              if (key === "vouchers") {
                $("[data-voucher-status]").value=filter;
                $("[data-voucher-query]").value="";
                root.querySelectorAll("[data-v-filter]").forEach(input=>{input.value="";input.dispatchEvent(new Event("boyi:sync"));});
              }
              if (key === "transfers") transferMonth.value=periodMonth.value;
              if (key === "statements") {
                $("[data-statement-kind]").value=filter;
                root.querySelectorAll("[data-statement-pl]").forEach(field=>{field.hidden=true;});
                $("[data-statement-range]").hidden=true;
              }
              loaded.delete(key);
              api.activate(api.tabs.find(tab=>tab.dataset.tab===key));
              api.returnToPeriod();
            });
            li.append(go);
          }
        }
        (item.ok ? passedList : list).append(li);
      });
      if(list.childElementCount) section.append(list);
      if(passed.length) section.append(done);
      return section;
    }));
  }
  let checkVersion = 0;
  api.returnToPeriod = () => {
    const back=$("[data-period-return]");
    back.hidden=false;
    back.onclick=async()=>{
      loaded.add("periods");
      api.activate(api.tabs.find(tab=>tab.dataset.tab==="periods"));
      back.hidden=true;
      try { await readPeriod(true); } catch (error) { notify(error.message); }
      $("[data-period-refresh]").focus();
    };
  };
  async function readPeriod(checkNow) {
    const request = ++checkVersion;
    $("[data-period-return]").hidden=true;
    decide.hidden=true;
    const commit=$("[data-period-close]");
    if (commit) commit.disabled=true;
    const month = periodMonth.value || thisMonth();
    if (checkNow) groupsBox.replaceChildren(el("p", "finance-empty", "正在检查…"));
    let received;
    try { received = await get(`/finance/periods/${month}`); }
    catch(error) {
      if (request!==checkVersion) return;
      groupsBox.replaceChildren(el("p","finance-empty","未完成检查，请重试。"));
      $("[data-period-badge]").textContent="检查失败";
      throw error;
    }
    if (request!==checkVersion || periodMonth.value!==month) return;
    periodState = received;
    badge(periodState, checkNow);
    renderHistory(periodState);
    const closed = periodState.status === "closed";
    if (closed) groupsBox.replaceChildren(el("p", "finance-empty", "本月已结账；如需修改，请先反结账。"));
    else if (checkNow) renderGroups(periodState);
    else groupsBox.replaceChildren(el("p", "finance-empty", "点“马上检查”查看本月能不能结账。"));
    decide.hidden = closed || !checkNow;
    const closeButton = $("[data-period-close]");
    if (closeButton) closeButton.disabled = !periodState.can_close;
  }
  let returningToClose = new URLSearchParams(location.search).get("recheck")==="1";
  loaders.periods = () => {
    const check = returningToClose;
    returningToClose=false;
    return readPeriod(check);
  };
  const checkButton = $("[data-period-refresh]");
  checkButton.addEventListener("click", async () => {
    window.BoyiFeedback?.buttonBusy?.(checkButton, true, "检查中…");
    try { await readPeriod(true); } catch (error) { notify(error.message); }
    finally { window.BoyiFeedback?.buttonBusy?.(checkButton, false); }
  });
  periodMonth.addEventListener("change", () => readPeriod(false).catch(error => notify(error.message)));
  $("[data-period-skip]")?.addEventListener("click", () => readPeriod(false).catch(error => notify(error.message)));
  $("[data-period-close]")?.addEventListener("click", async () => {
    const month = periodMonth.value;
    if (!periodState?.can_close || decide.hidden) return;
    const warnings=periodState.groups.reduce((n,g)=>n+g.risks,0);
    if (!await ask(`${root.dataset.company} · 确定结账 ${month}？${warnings ? "仍有 "+warnings+" 项提醒。" : ""}结账后该月不能再记账。`)) return;
    $("[data-period-close]").disabled = true;
    try {
      const result = await send(`/finance/periods/${month}/close`, {});
      loaded.clear();
      loaded.add("periods");
      await readPeriod(false);
      toast(`${month} 已结账，本月净利润 ${money(result.net_profit)}。`);
    } catch (error) { notify(error.message); await readPeriod(true).catch(() => {}); }
  });
  $("[data-period-reopen]")?.addEventListener("click", async () => {
    const month = periodMonth.value;
    const reason = await window.BoyiFeedback.prompt(`反结账 ${month}？已生成的结转凭证保留，可以删除后重新生成。`, {label: `反结账 ${month} 的原因`, required: true, multiline: true, ok: "反结账", tone: "danger"});
    if (!reason) return;
    try {
      await send(`/finance/periods/${month}/reopen`, {reason});
      loaded.clear();
      loaded.add("periods");
      await readPeriod(false);
      toast(`${month} 已反结账。`);
    } catch (error) { notify(error.message); }
  });

  // ---------- 结账检查设置（超级管理员） ----------
  const rulesDialog = main.querySelector("[data-close-rules-dialog]");
  const rulesForm = rulesDialog.querySelector("[data-close-rules-form]");
  const rulesFields = rulesDialog.querySelector("[data-close-rules-fields]");
  const rulesMessage = rulesDialog.querySelector("[data-close-rules-message]");
  rulesDialog.querySelectorAll("[data-dialog-close]").forEach(item => item.addEventListener("click", () => rulesDialog.close()));
  const LIST_FIELDS = {asset_accounts: "检查赤字的资产科目", revenue_accounts: "收入科目（算费用限额的基数）", wage_accounts: "工资科目"};
  const SINGLE_FIELDS = [["entertainment_account", "业务招待费科目"], ["entertainment_ratio", "招待费按发生额（%）"],
    ["entertainment_revenue_permille", "且不超过收入（‰）"], ["advertising_account", "广告费科目"], ["advertising_percent", "广告费不超过收入（%）"],
    ["welfare_account", "职工福利费科目"], ["welfare_percent", "福利费不超过工资（%）"],
    ["education_account", "职工教育经费科目"], ["education_percent", "教育经费不超过工资（%）"]];
  let rules = null;
  $("[data-close-rules-open]")?.addEventListener("click", async () => {
    try {
      await fillAccountOptions();
      rules = await get("/finance/close-rules");
      rulesMessage.textContent = "";
      const items = Object.entries(LIST_FIELDS).map(([key, label]) => input(key, label, rules.rules[key].join(",")));
      items.push(input("aging_days", "往来挂账超过（天）", String(rules.rules.aging_days), {inputmode: "numeric"}));
      SINGLE_FIELDS.forEach(([key, label]) => items.push(key.endsWith("_account") ? accountInput(key, label, rules.rules[key]) : percentInput(key, label, rules.rules[key])));
      rulesFields.replaceChildren(...items);
      rulesDialog.showModal();
    } catch (error) { notify(error.message); }
  });
  rulesForm.addEventListener("submit", async event => {
    event.preventDefault();
    const next = {};
    Object.keys(LIST_FIELDS).forEach(key => { next[key] = codes(rulesForm.elements[key].value); });
    next.aging_days = Number.parseInt(rulesForm.elements.aging_days.value, 10);
    SINGLE_FIELDS.forEach(([key]) => { next[key] = rulesForm.elements[key].value.trim(); });
    try {
      await send("/finance/close-rules", {rules: next, expected_revision: rules.revision});
      rulesDialog.close();
      toast("结账检查设置已保存。");
      if (!decide.hidden) await readPeriod(true);
    } catch (error) { rulesMessage.textContent = error.message; }
  });

  // 页面直接打开在这两个页签时，finance.js 已先调用过（当时还没有加载器），这里补一次。
  ["transfers", "periods"].forEach(name => {
    if (loaded.has(name) && !root.querySelector(`[data-panel="${name}"]`).hidden) loaders[name]().catch(error => notify(error.message));
  });
})();
