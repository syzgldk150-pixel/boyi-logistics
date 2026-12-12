// 财务第⑥期辅助核算（2026-12-11 用户对照好会计“辅助账簿”“多栏账”定）：辅助余额表（点对象名称进明细账）、辅助明细账、
// 多辅助余额表（两类交叉）、多栏账，都可导出 Excel；以及“设置”里的项目档案。数字全部由服务端（shared/finance/auxiliary）算，
// 页面只显示；金额只按字符串处理。网点、业务线按凭证里实际写过的值分组，没填的归“未指定”。
(() => {
  "use strict";
  const main = document.querySelector(".main-content:not([hidden])") || document;
  const root = main.querySelector("[data-finance-ledger]");
  const api = root?.financeApi;
  if (!api || root.dataset.auxInitialized) return;
  root.dataset.auxInitialized = "true";
  const {get, send, money, cell, empty, say, button, thisMonth, loaders, loaded, canManage, $, loadAccounts, accountLabel} = api;
  const ask = text => (window.boyiAsk ? window.boyiAsk(text) : Promise.resolve(false));
  const toast = text => (window.BoyiFeedback?.toast ? window.BoyiFeedback.toast(text) : say(text));
  const el = (tag, className = "", text = "") => {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text) node.textContent = text;
    return node;
  };
  const amount = text => (text === null || text === undefined || text === "" ? "" : money(text));
  const blankZero = text => (!text || /^-?0(\.0+)?$/.test(String(text)) ? "" : money(text));
  const CATEGORY_TEXT = {party: "往来单位", site: "网点", business_line: "业务线", project: "项目"};
  const UNASSIGNED = "~";
  // 网点和业务线可以是任意文字，选项中的保留值也可能是真实名称。
  const optionValue = key => key === null ? UNASSIGNED : String(key).replace(/^~/, "~~");
  const NOTES = {
    balance: "按凭证里实际填的值分组，没填的归“未指定”（只列要求必填或填过这一项的科目）。点对象看所选范围的全部明细，点科目只看该科目。“未指定”按具体科目查看。",
    ledger: "逐笔列出所选对象的发生额和余额；看“未指定”的明细要先选科目。",
    multi: "两个类别交叉，每个组合×科目一行。填了一项也列出，另一项显示“未指定”。点对象或科目看该组合的科目明细。",
    columns: "所选科目的每个下级（或末级）科目一栏，金额按该栏科目的余额方向记正数。",
  };
  const CLOSING_NOTE = "默认不含结转损益的凭证，否则费用、收入科目每月都会被结平成零；不含时损益类科目的期初从当年 1 月算起。起止月份要在同一年。";

  // ---------- 骨架 ----------
  const viewButtons = [...root.querySelectorAll("[data-aux-view]")];
  const category = $("[data-aux-category]");
  const second = $("[data-aux-second]");
  const keySelect = $("[data-aux-key]");
  const account = $("[data-aux-account]");
  const columnsMode = $("[data-aux-columns]");
  const startInput = $("[data-aux-start]");
  const endInput = $("[data-aux-end]");
  const ytd = $("[data-aux-ytd]");
  const closing = $("[data-aux-closing]");
  const head = $("[data-aux-head]");
  const rows = $("[data-aux-rows]");
  const foot = $("[data-aux-foot]");
  const note = $("[data-aux-note]");
  startInput.value = thisMonth();
  endInput.value = thisMonth();
  let view = "balance";
  let pair = null;
  let objectsFor = "";
  let revision = 0;
  api.invalidateAux = () => {
    revision++;
    objectsFor = "";
    if (!$('[data-panel="aux"]').hidden) refresh();
  };

  function fillAccounts() {
    const groupsOnly = view === "columns";
    const items = api.accounts().filter(item => (groupsOnly ? item.is_group : true));
    const previous = account.value;
    account.replaceChildren(...(groupsOnly ? [new Option("请选择有下级的科目", "")] : [new Option("全部科目", "")]),
      ...items.map(item => new Option(`${"　".repeat((item.code.length - 4) / 2)}${accountLabel(item)}`, item.code)));
    account.value = items.some(item => item.code === previous) ? previous : "";
  }
  function setView(next) {
    view = next;
    if (view !== "ledger") showPair(null);
    viewButtons.forEach(item => item.setAttribute("aria-pressed", String(item.dataset.auxView === view)));
    root.querySelectorAll("[data-aux-only]").forEach(node => { node.hidden = !node.dataset.auxOnly.split(" ").includes(view); });
    note.textContent = `${NOTES[view]}${CLOSING_NOTE}`;
    fillAccounts();
    head.replaceChildren(); rows.replaceChildren(); foot.replaceChildren();
  }
  function range() {
    const start = startInput.value || thisMonth();
    return {start, end: endInput.value || start};
  }
  function params(extra = {}) {
    const values = {...range(), ...extra};
    if (account.value) values.account = account.value;
    if (closing.checked) values.include_closing = "1";
    return new URLSearchParams(values);
  }
  function headRow(...labels) {
    const row = el("tr");
    labels.forEach(([text, options = {}]) => {
      const th = el("th", options.num ? "num" : "", text);
      th.scope = options.group ? "colgroup" : "col";
      if (options.colspan) th.colSpan = options.colspan;
      if (options.rowspan) th.rowSpan = options.rowspan;
      row.append(th);
    });
    return row;
  }

  // ---------- 辅助余额表 / 多辅助余额表 ----------
  const SIDES = ["opening", "period", "ytd", "closing"];
  const SIDE_TEXT = {opening: "期初余额", period: "本期发生额", ytd: "本年累计", closing: "期末余额"};
  async function renderBalance(multi, request) {
    const extra = {category: category.value};
    if (multi) extra.second = second.value;
    const data = await get(`/finance/aux/balance?${params(extra)}`);
    if (request !== revision) return;
    const sides = SIDES.filter(side => side !== "ytd" || ytd.checked);
    const names = data.category_names;
    head.replaceChildren(
      headRow(...names.map(name => [name, {rowspan: 2}]), ["科目", {rowspan: 2}], ...sides.map(side => [SIDE_TEXT[side], {colspan: 2, group: true}])),
      headRow(...sides.flatMap(() => [["借方", {num: true}], ["贷方", {num: true}]])),
    );
    const width = names.length + 1 + sides.length * 2;
    if (!data.rows.length) { empty(rows, width, "所选期间没有发生额。"); foot.replaceChildren(); return; }
    const sameGroup = (a, b) => names.every((_, index) => a[`key${index + 1}`] === b[`key${index + 1}`]);
    const subtotals = new Map(data.subtotals.map(item => [item.key1, item]));
    const out = [];
    data.rows.forEach((item, index) => {
      const row = el("tr");
      names.forEach((_, position) => {
        const label = item[`label${position + 1}`];
        const td = cell(row, "");
        if (multi || (item.key1 !== null && (index === 0 || !sameGroup(data.rows[index - 1], item)))) {
          const link = el("button", "finance-link", label);
          link.type = "button";
          link.title = `看 ${label} 的明细账`;
          link.addEventListener("click", () => drill(item, multi ? item.account_code : account.value));
          td.append(link);
        } else if (multi || index === 0 || !sameGroup(data.rows[index - 1], item)) td.textContent = label;
        else td.classList.add("finance-cont");
      });
      const code = `${item.account_code} ${item.account_name}`;
      {
        const link = el("button", "finance-link", code);
        link.type = "button";
        link.title = `看 ${item.label1} 在 ${code} 的明细账`;
        link.addEventListener("click", () => drill(item, item.account_code));
        cell(row, "").append(link);
      }
      sides.forEach(side => { cell(row, blankZero(item[`${side}_debit`]), "num"); cell(row, blankZero(item[`${side}_credit`]), "num"); });
      out.push(row);
      const next = data.rows[index + 1];
      if (!multi && (!next || !sameGroup(next, item))) {
        const subtotal = subtotals.get(item.key1);
        const total = el("tr", "finance-row--subtotal");
        names.forEach(() => cell(total, "", "finance-cont"));
        cell(total, "小计");
        sides.forEach(side => { cell(total, blankZero(subtotal[`${side}_debit`]), "num"); cell(total, blankZero(subtotal[`${side}_credit`]), "num"); });
        out.push(total);
      }
    });
    rows.replaceChildren(...out);
    const total = el("tr");
    const label = cell(total, "合计");
    label.colSpan = names.length + 1;
    sides.forEach(side => { cell(total, amount(data.totals[`${side}_debit`]), "num"); cell(total, amount(data.totals[`${side}_credit`]), "num"); });
    foot.replaceChildren(total);
  }
  function drill(item, scope = account.value) {
    showPair(view === "multi" ? {second:second.value,second_key:item.key2,label:item.label2} : null);
    setView("ledger");
    account.value = scope;
    objectsFor = "";
    refresh(optionValue(item.key1));
  }

  // ---------- 辅助明细账 ----------
  async function loadObjects(request, selected) {
    const signature = `${category.value}|${range().start}|${range().end}|${account.value}|${closing.checked}`;
    if (objectsFor === signature && keySelect.options.length) return;
    const previous = selected ?? keySelect.value;
    const data = await get(`/finance/aux/balance?${params({category: category.value})}`);
    if (request !== revision) return;
    const seen = new Map();
    data.rows.forEach(item => seen.set(optionValue(item.key1), item.label1));
    // 期间里没有发生额的往来单位、项目也能选（看期初）。
    if (category.value === "project") {
      ((await api.loadProjects()) || []).forEach(item => { if (!seen.has(String(item.id))) seen.set(String(item.id), api.projectLabel(item)); });
    } else if (category.value === "party") {
      ((await api.loadParties()) || []).forEach(item => { if (!seen.has(String(item.id))) seen.set(String(item.id), item.name); });
    }
    if (request !== revision) return;
    if (pair && previous === UNASSIGNED && !seen.has(previous)) seen.set(previous, "未指定");
    keySelect.replaceChildren(new Option("请选择", ""), ...[...seen].map(([key, label]) => new Option(label, key)));
    keySelect.value = seen.has(previous) ? previous : "";
    objectsFor = signature;
  }
  function voucherCell(row, item) {
    const td = cell(row, "");
    if (!item.voucher_no) return;
    const link = el("button", "finance-link", item.voucher_no);
    link.type = "button";
    link.addEventListener("click", () => api.openVoucher(item.voucher_id).catch(error => say(error.message)));
    td.append(link);
  }
  function ledgerLine(item, middle, columns = []) {
    const row = el("tr", item.kind === "entry" ? "" : "finance-row--subtotal");
    cell(row, item.posting_date);
    voucherCell(row, item);
    middle.forEach(text => cell(row, text));
    cell(row, item.summary);
    const side = item.kind === "entry" ? blankZero : amount;
    cell(row, item.kind === "opening" ? "" : side(item.debit), "num");
    cell(row, item.kind === "opening" ? "" : side(item.credit), "num");
    cell(row, item.direction);
    cell(row, amount(item.balance), "num");
    columns.forEach(column => cell(row, blankZero(item.columns?.[column.code]), "num"));
    return row;
  }
  function ledgerParams() {
    const extra = pair ? {second: pair.second, ...(pair.second_key === null ? {second_unassigned: "1"} : {second_key: pair.second_key})} : {};
    return params({category: category.value, ...extra, ...(keySelect.value === UNASSIGNED
      ? {unassigned: "1"} : {key: keySelect.value.replace(/^~~/, "~")})});
  }
  async function renderLedger(request, selected) {
    await loadObjects(request, selected);
    if (request !== revision) return;
    head.replaceChildren(headRow(["日期"], ["凭证号"], ["科目"], ["摘要"], ["借方", {num: true}], ["贷方", {num: true}], ["方向"], ["余额", {num: true}]));
    foot.replaceChildren();
    if (!keySelect.value) { empty(rows, 8, `请选择${CATEGORY_TEXT[category.value]}。`); return; }
    const data = await get(`/finance/aux/ledger?${ledgerParams()}`);
    if (request !== revision) return;
    if (pair && data.label) note.textContent = data.label + " · " + NOTES.ledger + CLOSING_NOTE;
    rows.replaceChildren(...data.rows.map(item => ledgerLine(item, [item.account_code ? `${item.account_code} ${item.account_name}` : ""])));
  }

  // ---------- 多栏账 ----------
  async function renderColumns(request) {
    head.replaceChildren(); foot.replaceChildren();
    if (!account.value) { empty(rows, 7, "请选一个有下级科目的科目。"); return; }
    const data = await get(`/finance/aux/multi-column?${params({columns: columnsMode.value})}`);
    if (request !== revision) return;
    head.replaceChildren(headRow(["日期"], ["凭证号"], ["摘要"], ["借方", {num: true}], ["贷方", {num: true}], ["方向"], ["余额", {num: true}],
      ...data.columns.map(column => [`${column.code} ${column.name}`, {num: true}])));
    rows.replaceChildren(...data.rows.map(item => ledgerLine(item, [], data.columns)));
  }

  const exportButton = $("[data-aux-export]");
  async function refresh(selected, reloadAccounts = false) {
    const request = ++revision;
    note.textContent = NOTES[view] + CLOSING_NOTE;
    exportButton.disabled = true;
    head.replaceChildren();
    empty(rows, 8, "正在读取…");
    foot.replaceChildren();
    try {
      if (reloadAccounts || !api.accounts().length) {
        await loadAccounts();
        if (request !== revision) return;
        setView(view);
      }
      if (view === "balance") await renderBalance(false, request);
      else if (view === "multi") await renderBalance(true, request);
      else if (view === "ledger") await renderLedger(request, selected);
      else await renderColumns(request);
      if (request === revision) {
        loaded.add("aux");
        exportButton.disabled = false;
      }
    } catch (error) {
      if (request !== revision) return;
      loaded.delete("aux");
      objectsFor = "";
      head.replaceChildren();
      empty(rows, 8, `读取失败：${error.message}`);
    }
  }
  const presets = $("[data-aux-presets]");
  let saved = [];
  let presetsReady = false;
  let presetRequest = 0;
  function showPair(value) {
    pair = value;
    const clear = $("[data-aux-clear-pair]");
    clear.hidden = !value;
    clear.textContent = value ? `${CATEGORY_TEXT[value.second]} · ${value.label || value.second_key || "未指定"} × 清除` : "";
  }
  $("[data-aux-clear-pair]").addEventListener("click", () => { showPair(null); objectsFor = ""; refresh(); });
  function filters() {
    const result = {...range(), view, category: category.value, account: account.value, columns: columnsMode.value,
      include_closing: closing.checked ? "1" : "0", ytd: ytd.checked ? "1" : "0"};
    if (view === "multi") result.second = second.value;
    if (view === "ledger") {
      if (!keySelect.value) throw new Error("请选择辅助对象。");
      result.key = keySelect.value === UNASSIGNED ? null : keySelect.value.replace(/^~~/, "~");
      if (pair) { result.second = pair.second; result.second_key = pair.second_key; }
    }
    return result;
  }
  async function applyPreset(item) {
    const data = item.filters;
    category.value = data.category || "site";
    if (data.second) second.value = data.second;
    startInput.value = data.start; endInput.value = data.end;
    ytd.checked = data.ytd === "1"; closing.checked = data.include_closing === "1";
    columnsMode.value = data.columns || "children";
    setView(data.view);
    account.value = data.account || "";
    if (data.account && !account.value) {
      revision++; exportButton.disabled = true;
      empty(rows, 8, "方案中的科目已不可用，请调整筛选。"); return;
    }
    showPair(view === "ledger" && data.second ? {second: data.second, second_key: data.second_key} : null);
    keySelect.replaceChildren();
    objectsFor = "";
    await refresh(view === "ledger" ? optionValue(data.key) : undefined);
  }
  async function readPresets(selectId, initial = false) {
    const id = ++presetRequest;
    const current = revision;
    const items = await get("/finance/query-presets");
    if (id !== presetRequest) return;
    saved = items;
    presetsReady = true;
    presets.replaceChildren(new Option("选择个人方案", ""), ...saved.map(it => new Option((it.is_default ? "默认 · " : "") + it.name, it.id)));
    const standard = saved.find(it => it.is_default);
    if (selectId) presets.value = String(selectId);
    if (initial && current === revision && standard && !root.querySelector('[data-panel="aux"]').hidden) {
      presets.value = String(standard.id);
      await applyPreset(standard);
    }
  }
  presets.addEventListener("change", () => {
    const item = saved.find(it => String(it.id) === presets.value);
    if (item) applyPreset(item).catch(error => say(error.message));
  });
  root.querySelectorAll("[data-preset-action]").forEach(node => node.addEventListener("click", async () => {
    node.disabled = true;
    try {
      let action = node.dataset.presetAction;
      const selected = saved.find(it => String(it.id) === presets.value);
      if (action !== "create" && !selected) throw new Error("请先选择个人方案。");
      if (action === "default" && selected.is_default) action = "unset";
      const body = action === "create" ? {action, filters: filters()} : {action, id:selected.id};
      if (action === "create" || action === "rename") {
        body.name = await window.BoyiFeedback.prompt(action === "create" ? "保存当前筛选条件" : "重命名方案", {label:"个人方案名称",required:true,ok:"保存"});
        if (!body.name) return;
      }
      if (action === "delete" && !await ask("确认删除当前个人方案？")) return;
      const result = await send("/finance/query-presets",body);
      await readPresets(action === "delete" ? null : result.id);
      toast(action === "delete" ? "已删除个人方案。" : "已保存个人方案。");
    } catch (error) { say(error.message); } finally { node.disabled = false; }
  }));
  loaders.aux = async () => {
    const current = revision;
    if (!presetsReady) {
      try {
        await loadAccounts();
        if (current !== revision) return;
        await readPresets(null, true);
      } catch (error) { say("个人方案读取失败：" + error.message); }
    }
    if (current === revision) await refresh(undefined, true);
  };

  viewButtons.forEach(item => item.addEventListener("click", () => { setView(item.dataset.auxView); refresh(); }));
  $("[data-aux-refresh]").addEventListener("click", () => { objectsFor = ""; refresh(); });
  [category, second, account, startInput, endInput, closing, columnsMode, ytd].forEach(control => {
    control.addEventListener("change", () => {
      objectsFor = "";
      if (control === category) { showPair(null); keySelect.replaceChildren(); }
      refresh();
    });
  });
  keySelect.addEventListener("change", () => refresh());

  exportButton.addEventListener("click", async () => {
    let url;
    if (view === "columns") {
      if (!account.value) { say("请先选一个有下级科目的科目。"); return; }
      url = `/finance/exports/multi-column.xlsx?${params({columns: columnsMode.value})}`;
    } else if (view === "ledger") {
      if (!keySelect.value) { say(`请先选择${CATEGORY_TEXT[category.value]}。`); return; }
      url = `/finance/exports/aux-ledger.xlsx?${ledgerParams()}`;
    } else {
      const extra = {category: category.value};
      if (view === "multi") extra.second = second.value;
      if (ytd.checked) extra.ytd = "1";
      url = `/finance/exports/aux-balance.xlsx?${params(extra)}`;
    }
    exportButton.disabled = true;
    const request = revision;
    try { await api.downloadExcel(url); } catch (error) { say(error.message); }
    finally { if (request === revision) exportButton.disabled = false; }
  });

  // ---------- 设置：项目档案 ----------
  const projectRows = $("[data-project-rows]");
  const projectDialog = main.querySelector("[data-project-dialog]");
  const projectForm = projectDialog?.querySelector("[data-project-form]");
  const projectMessage = projectDialog?.querySelector("[data-project-message]");
  projectDialog?.querySelectorAll("[data-dialog-close]").forEach(item => item.addEventListener("click", () => projectDialog.close()));
  async function renderProjects() {
    const columns = canManage ? 5 : 4;
    empty(projectRows, columns, "正在读取…");
    const items = await api.loadProjects(true);
    if (!items.length) { empty(projectRows, columns, "还没有项目。"); return; }
    projectRows.replaceChildren(...items.map(item => {
      const row = el("tr");
      cell(row, item.code); cell(row, item.name); cell(row, item.note || "");
      cell(row, item.is_active ? "启用" : "已停用");
      if (canManage) {
        const actions = cell(row, "");
        const edit = el("button", "ghost-btn", "编辑");
        edit.type = "button";
        edit.addEventListener("click", () => openProject(item));
        actions.append(edit);
      }
      return row;
    }));
  }
  function openProject(item) {
    const editing = Boolean(item);
    projectDialog.querySelector("[data-project-title]").textContent = editing ? `编辑项目 ${item.code}` : "新增项目";
    projectForm.reset();
    projectForm.code.value = item?.code || "";
    projectForm.name.value = item?.name || "";
    projectForm.note.value = item?.note || "";
    projectForm.is_active.checked = item ? item.is_active : true;
    say("", projectMessage);
    const actionsBox = projectDialog.querySelector("[data-project-actions]");
    const run = async (work, message) => {
      try {
        await work();
        projectDialog.close();
        await renderProjects();
        toast(message);
      } catch (error) { say(error.message, projectMessage); }
    };
    const items = [];
    if (editing && !item.used) {
      items.push(button("删除", () => run(async () => {
        if (!await ask(`确定删除项目“${item.name}”？`)) throw new Error("已取消。");
        await send(`/finance/projects/${item.id}/delete`, {expected_revision: item.revision});
      }, "项目已删除。"), "ghost-btn ghost-btn--danger", projectMessage));
    }
    items.push(el("span", "finance-spacer"));
    items.push(button("保存", () => run(() => {
      if (!projectForm.name.value.trim()) throw new Error("请填写项目名称。");
      const body = {code: projectForm.code.value.trim(), name: projectForm.name.value.trim(), note: projectForm.note.value.trim(),
        is_active: projectForm.is_active.checked};
      if (editing) Object.assign(body, {id: item.id, expected_revision: item.revision});
      return send("/finance/projects", body);
    }, editing ? "项目已保存。" : "项目已新增。"), "primary-btn", projectMessage));
    actionsBox.replaceChildren(...items);
    projectDialog.showModal();
    projectForm.name.focus();
  }
  $("[data-project-new]")?.addEventListener("click", () => openProject(null));
  const baseSettingsLoader = loaders.settings;
  loaders.settings = async () => { await baseSettingsLoader(); await renderProjects(); };
})();
