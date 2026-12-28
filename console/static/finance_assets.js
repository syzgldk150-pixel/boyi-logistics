// 财务第④期固定资产（2026-12-10 用户对照好会计定）：资产卡片、变动·生成凭证、折旧统计表、固定资产明细账、与总账对账，
// 以及“设置”里的资产类别。折旧金额、能否修改/清理/撤销全部由服务端（shared/finance/assets）判断，页面只显示；
// 金额只按字符串处理，不用浮点数。计提折旧和结转固定资产清理在“期末结转”页生成。
(() => {
  "use strict";
  const main = document.querySelector(".main-content:not([hidden])") || document;
  const root = main.querySelector("[data-finance-ledger]");
  const api = root?.financeApi;
  if (!api || root.dataset.assetsInitialized) return;
  root.dataset.assetsInitialized = "true";
  const {get, send, money, cell, empty, say, button, thisMonth, loaders, loaded, $, loadAccounts, loadParties,
    partyLabel, accountLabel, postable} = api;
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
  const query = params => new URLSearchParams(Object.entries(params).filter(([, value]) => value !== "" && value !== null && value !== undefined)).toString();
  const isZero = text => !text || /^-?0+(\.0+)?$/.test(String(text));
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
  const METHOD_TEXT = {straight_line: "年限平均法", double_declining: "双倍余额递减法", none: "不提折旧"};
  const invalidate = () => loaded.delete("assets");

  // ---------- shared data ----------
  let categories = null;
  async function loadCategories(force = false) {
    if (!categories || force) categories = await get("/finance/assets/categories");
    return categories;
  }
  const categoryById = id => (categories || []).find(item => item.id === Number(id));
  function fillCategories(select, selected) {
    const items = (categories || []).filter(item => item.is_active || item.id === Number(selected));
    select.replaceChildren(new Option("请选择", ""), ...items.map(item => new Option(`${item.code} ${item.name}`, String(item.id))));
    select.value = selected ? String(selected) : "";
  }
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
  const accumFilter = item => item.code.startsWith("1602");
  function fillParties(select) {
    select.replaceChildren(new Option("不选", ""), ...(api.parties() || []).filter(item => item.is_active).map(item => new Option(partyLabel(item), String(item.id))));
  }

  // ---------- 列表页 ----------
  const monthInput = $("[data-asset-month]");
  monthInput.value = thisMonth();
  const head = $("[data-asset-head]");
  const rows = $("[data-asset-rows]");
  const foot = $("[data-asset-foot]");
  const totalsBox = $("[data-asset-totals]");
  const note = $("[data-asset-note]");
  const viewButtons = [...root.querySelectorAll("[data-asset-view]")];
  const ledgerSelect = $("[data-asset-ledger-asset]");
  let view = "cards";
  let version = 0;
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
      box.append(el("dt", "", label), el("dd", "", money(value)));
      return box;
    }));
  }
  function footRow(label, values, before) {
    const row = el("tr", "finance-row--subtotal");
    const first = cell(row, label);
    first.colSpan = before;
    values.forEach(value => cell(row, value === null ? "" : money(value), "num"));
    return row;
  }
  api.selectAssetChanges = month => {
    view = "changes"; monthInput.value = month;
    api.useBusinessMonth(month);
    if (previewBox) previewBox.hidden = true;
  };
  function syncView() {
    viewButtons.forEach(item => item.setAttribute("aria-pressed", String(item.dataset.assetView === view)));
    root.querySelectorAll("[data-asset-only]").forEach(item => { item.hidden = item.dataset.assetOnly !== view; });
  }
  viewButtons.forEach(item => item.addEventListener("click", () => {
    view = item.dataset.assetView;
    syncView();
    if (previewBox) previewBox.hidden = view !== "cards" || !preview;
    loaders.assets().catch(error => say(error.message));
  }));

  async function renderCards(request) {
    const columns = [["资产编码"], ["资产名称"], ["类别"], ["使用部门"], ["开始使用"], ["录入期间"], ["折旧方法"], ["原值", true],
      ["已提/预计月份", true], ["本月折旧", true], ["期末累计折旧", true], ["净值", true], ["状态"]];
    if (api.canManage) columns.push(["操作"]);
    const count = setHead(columns);
    empty(rows, count, "正在读取…");
    const data = await get(`/finance/assets?${query({month: monthInput.value, q: $("[data-asset-query]").value.trim(),
      include_disposed: $("[data-asset-include-disposed]").checked ? "1" : ""})}`);
    if (request !== version) return;
    note.textContent = `${data.rows.length} 张卡片 · 新增次月起折旧，清理当月照提。未生成的折旧请到期末结转处理。`;
    setTotals([["原值", data.totals.original_value], ["本月折旧", data.totals.this_month], ["期末累计折旧", data.totals.accumulated_end],
      ["净值", data.totals.net_value], ["本年折旧", data.totals.year_to_date]]);
    foot.replaceChildren();
    if (!data.rows.length) { empty(rows, count, "这个月没有资产卡片。"); return; }
    rows.replaceChildren(...data.rows.map(item => {
      const row = document.createElement("tr");
      row.dataset.assetCard = String(item.id);
      cell(row, item.code); cell(row, item.name); cell(row, item.category_name); cell(row, dash(item.department));
      cell(row, item.start_date); cell(row, item.entry_month); cell(row, item.method_text);
      cell(row, money(item.original_value), "num"); cell(row, `${item.months_used} / ${item.months}`, "num");
      const pending = !item.generated && !isZero(item.this_month);
      cell(row, `${money(item.this_month)}${pending ? "（未生成）" : ""}`, "num");
      cell(row, money(item.accumulated_end), "num"); cell(row, money(item.net_value), "num");
      const state=cell(row, item.status_text);
      const files=api.scanButton("asset",{id:item.id,revision:item.revision,label:item.code+" · "+item.name});
      if (!api.canManage) state.append(files);
      if (api.canManage) {
        const actions = cell(row, "");
        actions.append(button("编辑", () => openCard(item.id), "ghost-btn", status),files);
        if (item.status === "in_use") {
          actions.append(button("变动", () => openChange(item.id), "ghost-btn", status));
          actions.append(button("清理", () => openDispose(item.id), "ghost-btn", status));
        } else {
          actions.append(button("撤销清理", () => undoLatest(item.id), "ghost-btn", status));
        }
        actions.append(button("删除", async () => {
          const detail = await get(`/finance/assets/${item.id}`);
          if (!await ask(`删除资产卡片 ${item.code} ${item.name}？`)) return;
          await send(`/finance/assets/${item.id}/delete`, {expected_revision: detail.revision});
          invalidate(); await loaders.assets(); toast("卡片已删除。");
        }, "ghost-btn ghost-btn--danger", status));
      }
      Array.from(row.cells).forEach((td,i) => { td.dataset.label = columns[i][0]; });
      const toggle = button("查看详情", () => {
        const open = row.classList.toggle("is-expanded");
        toggle.textContent = open ? "收起详情" : "查看详情";
        toggle.setAttribute("aria-expanded",String(open));
      }, "ghost-btn finance-asset-toggle", status);
      toggle.setAttribute("aria-expanded","false");
      row.cells[12].append(toggle);
      return row;
    }));
  }

  const CHANGE_FIELDS = {original_value: "原值", department: "使用部门", user_name: "使用人", location: "存放地点", method: "折旧方法",
    months: "预计使用月份", residual_rate: "残值率", expense_account: "折旧费用科目", accum_account: "累计折旧科目", category_id: "资产类别"};
  function fieldText(field, value) {
    if (value === null || value === undefined || value === "") return "空";
    if (field === "original_value") return money(value);
    if (field === "method") return METHOD_TEXT[value] || value;
    if (field === "residual_rate") return `${plain(value)}%`;
    if (field === "category_id") return categoryById(value)?.name || String(value);
    return String(value);
  }
  function changeText(item) {
    if (item.change_type === "add") return `原值 ${money(item.after.original_value)}`;
    if (item.change_type === "dispose") return `原值 ${money(item.before.original_value)}，净值 ${money(item.after.net_value)}`;
    const parts = Object.keys(CHANGE_FIELDS).filter(field => item.before && String(item.before[field] ?? "") !== String(item.after[field] ?? ""))
      .map(field => `${CHANGE_FIELDS[field]} ${fieldText(field, item.before[field])} → ${fieldText(field, item.after[field])}`);
    return parts.join("；") || "—";
  }
  async function renderChanges(request) {
    const columns = [["月份"], ["资产"], ["变动类型"], ["变动内容"], ["凭证金额", true], ["凭证"], ["说明"], ["操作人"]];
    if (api.canManage) columns.push(["操作"]);
    const count = setHead(columns);
    empty(rows, count, "正在读取…");
    totalsBox.replaceChildren(); foot.replaceChildren();
    const data = await get(`/finance/assets/changes?${query({month: monthInput.value})}`);
    if (request !== version) return;
    note.textContent = "新增卡片（购入）和原值调整在这里生成凭证；清理在清理时就生成了凭证。撤销只能撤这张卡片最近一次变动，它的凭证要未审核，会一并删除。";
    if (!data.changes.length) { empty(rows, count, "这个月没有变动。"); return; }
    rows.replaceChildren(...data.changes.map(item => {
      const row = document.createElement("tr");
      row.dataset.changeId = item.id;
      cell(row, item.period_month); cell(row, `${item.asset_code} ${item.asset_name}`); cell(row, item.change_text);
      cell(row, changeText(item)); cell(row, item.amount ? money(item.amount) : "—", "num");
      const voucherCell = cell(row, "");
      if (item.voucher) voucherCell.append(voucherLink(item.voucher.id, item.voucher.voucher_no), document.createTextNode(item.voucher.reviewed ? " · 已审核" : ""));
      else voucherCell.textContent = item.no_voucher_reason || (item.can_generate ? "未生成" : "—");
      cell(row, dash(item.note)); cell(row, item.created_by);
      if (api.canManage) {
        const actions = cell(row, "");
        if (item.can_generate) actions.append(button("生成凭证", () => openVoucherDialog(item), "ghost-btn", status));
        if (item.can_remove) {
          actions.append(button("删除凭证", async () => {
            if (!await ask(`删除凭证 ${item.voucher.voucher_no}？变动记录保留，可以重新生成。`)) return;
            const voucher = await get(`/finance/vouchers/${item.voucher.id}`);
            await send(`/finance/assets/changes/${item.id}/voucher-delete`, {expected_revision: voucher.revision});
            invalidate(); await loaders.assets(); toast("凭证已删除。");
          }, "ghost-btn ghost-btn--danger", status));
        }
        if (item.can_undo) actions.append(button("撤销", () => undoChange(item.asset_id, item.id, item.change_text), "ghost-btn", status));
      }
      return row;
    }));
  }

  const REPORT_KEYS = ["original_value", "accumulated_start", "this_month", "accumulated_end", "net_value", "year_to_date"];
  async function renderReport(request) {
    const by = $("[data-asset-report-by]").value;
    const lead = by === "category" ? [["类别编码"], ["类别名称"], ["卡片数", true]] : [["资产编码"], ["资产名称"], ["类别"], ["使用部门"]];
    const count = setHead([...lead, ["原值", true], ["期初累计折旧", true], ["本月计提折旧", true], ["期末累计折旧", true], ["净值", true], ["本年计提折旧", true]]);
    empty(rows, count, "正在读取…");
    totalsBox.replaceChildren();
    const data = await get(`/finance/assets/report?${query({month: monthInput.value, by})}`);
    if (request !== version) return;
    note.textContent = "本月计提折旧含还没生成凭证的应提数；期初累计折旧为本月初数。";
    if (!data.rows.length) { empty(rows, count, "这个月没有资产卡片。"); foot.replaceChildren(); return; }
    rows.replaceChildren(...data.rows.map(item => {
      const row = document.createElement("tr");
      if (by === "category") { cell(row, item.code); cell(row, item.name); cell(row, String(item.count), "num"); }
      else { cell(row, item.code); cell(row, item.name); cell(row, item.category_name); cell(row, dash(item.department)); }
      REPORT_KEYS.forEach(key => cell(row, money(item[key]), "num"));
      return row;
    }));
    foot.replaceChildren(footRow("合计", REPORT_KEYS.map(key => data.totals[key]), lead.length));
  }

  async function renderLedger(request) {
    const count = setHead([["月份"], ["摘要"], ["原值借方", true], ["原值贷方", true], ["原值余额", true], ["累计折旧借方", true],
      ["累计折旧贷方", true], ["累计折旧余额", true], ["净值", true]]);
    totalsBox.replaceChildren(); foot.replaceChildren();
    const list = await get(`/finance/assets?${query({month: monthInput.value, include_disposed: "1"})}`);
    if (request !== version) return;
    const previous = ledgerSelect.value;
    ledgerSelect.replaceChildren(...list.rows.map(item => new Option(`${item.code} ${item.name}`, String(item.id))));
    if (previous && list.rows.some(item => String(item.id) === previous)) ledgerSelect.value = previous;
    note.textContent = "一张卡片从录入到所选月份的原值、累计折旧变化；计提折旧只列已生成凭证的。";
    if (!ledgerSelect.value) { empty(rows, count, "这个月没有资产卡片。"); return; }
    empty(rows, count, "正在读取…");
    const data = await get(`/finance/assets/${ledgerSelect.value}/ledger?${query({month: monthInput.value,start:startInput.value})}`);
    if (request !== version) return;
    rows.replaceChildren(...data.rows.map(item => {
      const row = el("tr", item.kind === "event" ? "" : "finance-row--subtotal");
      cell(row, item.month); cell(row, item.summary);
      ["original_debit", "original_credit", "original_balance", "accum_debit", "accum_credit", "accum_balance", "net_value"].forEach(key => {
        const value = item[key];
        cell(row, key.endsWith("balance") || key === "net_value" || !isZero(value) ? money(value) : "", "num");
      });
      return row;
    }));
  }
  const startInput = $("[data-asset-ledger-start]");
  startInput.addEventListener("change", () => loaders.assets().catch(error => say(error.message)));
  const previewBox = $("[data-asset-preview]");
  let preview = null;
  let importVersion = 0;
  api.trackEdits(() => !!preview || !!(previewBox && !previewBox.hidden && $("[data-asset-confirm]")?.disabled));
  const closePreview = () => {
    importVersion++;
    preview = null;
    previewBox.hidden = true;
    previewBox.querySelector("tbody").replaceChildren();
  };
  $("[data-asset-cancel]")?.addEventListener("click", closePreview);
  $("[data-asset-template]")?.addEventListener("click", () => api.downloadExcel("/finance/exports/asset-template.xlsx").catch(error => say(error.message)));
  $("[data-asset-import]")?.addEventListener("change", async event => {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    closePreview();
    const version = importVersion;
    const confirm = $("[data-asset-confirm]");
    confirm.disabled = true;
    previewBox.hidden = false;
    $("[data-panel=assets] .finance-asset-tools").open = false;
    const info = $("[data-asset-preview-note]");
    info.textContent = "正在检查存量资产，不会写入卡片或生成凭证。";
    try {
      const response = await api.request("/finance/assets/import", {
        method: "POST", credentials: "same-origin", body: file,
        headers: {"Content-Type": "application/octet-stream", "X-Requested-With": "XMLHttpRequest", "X-Browser-Request-UUID": crypto.randomUUID()},
      });
      const result = await response.json().catch(() => ({}));
      if (version !== importVersion) return;
      if (!response.ok || !result.ok) throw new Error(result.message || "试导失败，请检查模板。");
      const data = result.data;
      const tbody = previewBox.querySelector("tbody");
      if (data.errors.length) {
        info.textContent = `共 ${data.count} 行，${data.errors.length} 行需修改。请修正后重新试导。`;
        data.errors.forEach(item => {
          const row = el("tr");
          cell(row, `第 ${item.line} 行`); cell(row, item.message).colSpan = 6;
          tbody.append(row);
        });
        return;
      }
      info.textContent = `将登记 ${data.count} 张存量卡片，原值 ${money(data.original)}，期初累计折旧 ${money(data.accumulated)}。不生成购入凭证，请与总账期初核对。`;
      data.cards.forEach(card => {
        const row = el("tr");
        for (const value of [card.code,card.name,card.entry_month,METHOD_TEXT[card.method],card.months,money(card.original_value),money(card.opening_accumulated)]) cell(row,value);
        tbody.append(row);
      });
      if (!Array.isArray(data.rows) || data.count !== data.rows.length || !data.count || !data.digest)
        throw new Error("资产卡片数量或校验信息不完整，请重新试导。");
      preview = {digest:data.digest,rows:data.rows};
      confirm.disabled = false;
    } catch (error) { if (version === importVersion) info.textContent = error.message; }
  });
  $("[data-asset-confirm]")?.addEventListener("click", async event => {
    if (!preview || event.currentTarget.disabled) return;
    const control = event.currentTarget;
    control.disabled = true;
    $("[data-asset-import]").disabled = true;
    $("[data-asset-cancel]").disabled = true;
    try {
      const result = await send("/finance/assets/import/confirm",preview);
      const dates = [...new Set(preview.rows.map(item => item.entry_month))];
      if (dates.length === 1) {
        monthInput.value = dates[0];
        api.useBusinessMonth(dates[0]);
      }
      closePreview();
      invalidate(); toast(`已登记 ${result.count} 张存量资产卡片。`);
      await loaders.assets();
    } catch (error) { say(error.message + " 请核对登记情况后重新试导。"); }
    finally { $("[data-asset-import]").disabled = false; $("[data-asset-cancel]").disabled = false; }
  });
  const excel = $("[data-asset-xlsx]");
  const print = $("[data-asset-print]");
  excel.addEventListener("click", async () => {
    const options = {month:monthInput.value};
    if (view === "cards") Object.assign(options,{q:$("[data-asset-query]").value.trim(),include_disposed:$("[data-asset-include-disposed]").checked ? "1" : ""});
    if (view === "ledger") Object.assign(options,{id:ledgerSelect.value,start:startInput.value});
    if (view === "report") options.by = $("[data-asset-report-by]").value;
    const name = {cards:"assets",report:"asset-report",ledger:"asset-ledger"}[view];
    try { await api.downloadExcel(`/finance/exports/${name}.xlsx?${query(options)}`); } catch (error) { say(error.message); }
  });
  print.addEventListener("click", async () => {
    try {
      if (!window.BoyiTablePdf?.download) throw new Error("打印组件未加载，请刷新后重试。");
      const title = {cards:"资产卡片",changes:"资产变动",report:"折旧统计表",ledger:"固定资产明细账"}[view];
      const columns = [...head.querySelectorAll("th")].filter(th => th.textContent !== "操作").map(th => ({
        label:th.textContent, width:/名称|摘要|变动内容/.test(th.textContent) ? 1.6 : 1, align:th.classList.contains("num") ? "right" : "left",
      }));
      const tableRows = [...rows.rows].map(row => [...row.cells].slice(0,columns.length).map(c => c.textContent));
      const facts = [["截止月份",monthInput.value]];
      if (view === "ledger") facts.push(["资产",ledgerSelect.selectedOptions[0].textContent],["起始月",startInput.value || "录入月"]);
      if (view === "cards") facts.push(["关键字",$("[data-asset-query]").value.trim() || "全部"]);
      const footCells = foot.rows[0]?.cells;
      const totals = footCells ? [...footCells].flatMap(c => [c.textContent,...Array(c.colSpan-1).fill("")]) : null;
      await window.BoyiTablePdf.download({title,columns,rows:tableRows,totals,facts,notes:[note.textContent]},`${title}-${monthInput.value}.pdf`);
    } catch (error) { say(error.message); }
  });
  ledgerSelect.addEventListener("change", () => loaders.assets().catch(error => say(error.message)));

  loaders.assets = async () => {
    const request = ++version;
    print.disabled = excel.disabled = true;
    excel.hidden = view === "changes";
    foot.replaceChildren(); totalsBox.replaceChildren();
    syncView();
    await Promise.all([loadCategories(), loadAccounts()]);
    if (request !== version) return;
    if (view === "cards") await renderCards(request);
    else if (view === "changes") await renderChanges(request);
    else if (view === "report") await renderReport(request);
    else await renderLedger(request);
    if (request !== version) return;
    excel.disabled = view === "ledger" && !ledgerSelect.value;
    print.disabled = !rows.rows.length || Boolean(rows.querySelector(".finance-empty"));
  };
  $("[data-asset-query]").onkeydown = event => {
    if (event.key === "Enter" && !event.isComposing) { event.preventDefault(); $("[data-asset-refresh]").click(); }
  };
  $("[data-asset-include-disposed]").onchange = () => $("[data-asset-refresh]").click();
  $("[data-asset-refresh]").addEventListener("click", () => loaders.assets().catch(error => say(error.message)));
  monthInput.addEventListener("change", () => loaders.assets().catch(error => say(error.message)));
  $("[data-asset-report-by]").addEventListener("change", () => loaders.assets().catch(error => say(error.message)));

  // ---------- 卡片弹窗 ----------
  const cardDialog = main.querySelector("[data-asset-dialog]");
  const cardForm = cardDialog.querySelector("[data-asset-form]");
  const cardMessage = cardDialog.querySelector("[data-asset-message]");
  closers(cardDialog);
  let cardCurrent = null;
  const isOriginal = () => cardForm.start_date.value && cardForm.entry_month.value && cardForm.start_date.value.slice(0, 7) < cardForm.entry_month.value;
  function syncCardKind() {
    const original = isOriginal();
    cardDialog.querySelector("[data-asset-opening]").hidden = !original;
    cardDialog.querySelector("[data-asset-recorded]").hidden = original;
    cardDialog.querySelector("[data-asset-kind-note]").textContent = original
      ? "开始使用早于录入期间：原始卡片。期初累计折旧照实填写，购入在期初余额里，不生成购入凭证。"
      : "本期新增：保存后可在“变动·生成凭证”里生成购入凭证（借 1601 固定资产，贷方科目当时选）；已在日记账或凭证里记过的请勾选下面一项。";
  }
  function applyCategory() {
    const category = categoryById(cardForm.category_id.value);
    if (!category) return;
    cardForm.method.value = category.method;
    cardForm.months.value = String(category.months);
    cardForm.residual_rate.value = plain(category.residual_rate);
    fillAccounts(cardForm.expense_account, expenseFilter, category.expense_account);
    fillAccounts(cardForm.accum_account, accumFilter, category.accum_account);
  }
  cardForm.category_id.addEventListener("change", () => { if (!cardCurrent) applyCategory(); });
  cardForm.start_date.addEventListener("change", syncCardKind);
  cardForm.entry_month.addEventListener("change", syncCardKind);
  cardDialog.querySelector("[data-asset-hint]").addEventListener("click", async () => {
    try {
      const hint = await get(`/finance/assets/opening-hint?${query({start_date: cardForm.start_date.value, entry_month: cardForm.entry_month.value,
        method: cardForm.method.value, original_value: cardForm.original_value.value.trim().replace(/,/g, ""), months: cardForm.months.value,
        residual_rate: cardForm.residual_rate.value.trim()})}`);
      cardForm.opening_accumulated.value = plain(hint.accumulated);
      say(`按卡片算，录入前已提 ${hint.months_used} 个月，参考累计折旧 ${money(hint.accumulated)}；请按实际账面核对。`, cardMessage);
    } catch (error) { say(error.message, cardMessage); }
  });
  async function openCard(assetId = null) {
    await Promise.all([loadCategories(), loadAccounts()]);
    cardCurrent = assetId ? await get(`/finance/assets/${assetId}`) : null;
    const current = cardCurrent;
    cardForm.reset();
    say("", cardMessage);
    cardDialog.querySelector("[data-asset-title]").textContent = current ? `编辑卡片 ${current.code}` : "新增卡片";
    fillCategories(cardForm.category_id, current?.category_id);
    if (current) {
      ["name", "code", "spec", "quantity", "department", "user_name", "location", "start_date", "entry_month", "method", "note"]
        .forEach(field => { cardForm[field].value = current[field] ?? ""; });
      cardForm.months.value = String(current.months);
      cardForm.residual_rate.value = plain(current.residual_rate);
      cardForm.original_value.value = plain(current.original_value);
      cardForm.opening_accumulated.value = plain(current.opening_accumulated);
      cardForm.purchase_recorded.checked = current.purchase_recorded;
      fillAccounts(cardForm.expense_account, expenseFilter, current.expense_account);
      fillAccounts(cardForm.accum_account, accumFilter, current.accum_account);
    } else {
      cardForm.entry_month.value = monthInput.value || thisMonth();
      cardForm.quantity.value = "1";
      fillAccounts(cardForm.expense_account, expenseFilter, "");
      fillAccounts(cardForm.accum_account, accumFilter, "1602");
    }
    const locked = Boolean(current && !current.fresh);
    cardDialog.querySelector("[data-asset-lock-note]").hidden = !locked;
    [...cardForm.elements].forEach(field => {
      if (field.tagName === "BUTTON" && !field.matches("[data-asset-hint]")) return;
      field.disabled = locked && !field.matches("[data-asset-basic]");
    });
    syncCardKind();
    cardDialog.querySelector("[data-asset-actions]").replaceChildren(button(current ? "保存修改" : "保存", async () => {
      let body;
      if (locked) {
        body = {name: cardForm.name.value.trim(), spec: cardForm.spec.value.trim(), quantity: cardForm.quantity.value.trim(), note: cardForm.note.value.trim()};
      } else {
        if (!cardForm.category_id.value) throw new Error("请选择资产类别。");
        body = {name: cardForm.name.value.trim(), code: cardForm.code.value.trim(), category_id: Number(cardForm.category_id.value),
          spec: cardForm.spec.value.trim(), quantity: cardForm.quantity.value.trim(), department: cardForm.department.value.trim(),
          user_name: cardForm.user_name.value.trim(), location: cardForm.location.value.trim(), start_date: cardForm.start_date.value,
          entry_month: cardForm.entry_month.value, method: cardForm.method.value, original_value: cardForm.original_value.value.trim().replace(/,/g, ""),
          months: cardForm.months.value, residual_rate: cardForm.residual_rate.value.trim(), expense_account: cardForm.expense_account.value,
          accum_account: cardForm.accum_account.value, note: cardForm.note.value.trim(),
          opening_accumulated: isOriginal() ? cardForm.opening_accumulated.value.trim().replace(/,/g, "") : "0",
          purchase_recorded: !isOriginal() && cardForm.purchase_recorded.checked};
      }
      const saved = current ? await send(`/finance/assets/${current.id}`, {...body, expected_revision: current.revision})
        : await send("/finance/assets", body);
      cardDialog.close();
      invalidate(); await loaders.assets();
      toast(current ? "卡片已保存。" : `卡片 ${saved.code} 已新增。`);
    }, "primary-btn", cardMessage));
    cardDialog.showModal();
  }
  $("[data-asset-new]")?.addEventListener("click", () => openCard().catch(error => say(error.message)));

  // ---------- 变动 ----------
  const changeDialog = main.querySelector("[data-asset-change-dialog]");
  const changeForm = changeDialog.querySelector("[data-asset-change-form]");
  const changeMessage = changeDialog.querySelector("[data-asset-change-message]");
  const typeButtons = [...changeDialog.querySelectorAll("[data-asset-change-type]")];
  const CHANGE_NOTES = {
    value: "原值调整记在所选月份，凭证在“变动·生成凭证”里生成；之后的折旧按剩余月数重新平均。计提过折旧的月份不能再调。",
    transfer: "只改卡片上的类别、部门、使用人、存放地点，不生成凭证。",
    params: "从所选月份起按新参数计提（按剩余月数重新平均）；已有累计折旧的卡片不能换累计折旧科目。",
  };
  let changeType = "value";
  closers(changeDialog);
  function syncChange() {
    typeButtons.forEach(item => item.setAttribute("aria-pressed", String(item.dataset.assetChangeType === changeType)));
    changeDialog.querySelectorAll("[data-asset-change-part]").forEach(part => { part.hidden = part.dataset.assetChangePart !== changeType; });
    changeDialog.querySelector("[data-asset-change-note]").textContent = CHANGE_NOTES[changeType];
  }
  typeButtons.forEach(item => item.addEventListener("click", () => { changeType = item.dataset.assetChangeType; syncChange(); }));
  async function openChange(assetId) {
    await Promise.all([loadCategories(), loadAccounts()]);
    const current = await get(`/finance/assets/${assetId}`);
    changeForm.reset();
    say("", changeMessage);
    changeType = "value";
    changeDialog.querySelector("[data-asset-change-title]").textContent = `变动 · ${current.code} ${current.name}`;
    changeForm.month.value = monthInput.value || thisMonth();
    changeForm.original_value.value = plain(current.original_value);
    fillCategories(changeForm.category_id, current.category_id);
    ["department", "user_name", "location", "method"].forEach(field => { changeForm[field].value = current[field] || ""; });
    changeForm.months.value = String(current.months);
    changeForm.residual_rate.value = plain(current.residual_rate);
    fillAccounts(changeForm.expense_account, expenseFilter, current.expense_account);
    fillAccounts(changeForm.accum_account, accumFilter, current.accum_account);
    syncChange();
    changeDialog.querySelector("[data-asset-change-actions]").replaceChildren(button("保存变动", async () => {
      const body = {type: changeType, month: changeForm.month.value, note: changeForm.note.value.trim(), expected_revision: current.revision};
      if (changeType === "value") body.original_value = changeForm.original_value.value.trim().replace(/,/g, "");
      else if (changeType === "transfer") Object.assign(body, {category_id: Number(changeForm.category_id.value), department: changeForm.department.value.trim(),
        user_name: changeForm.user_name.value.trim(), location: changeForm.location.value.trim()});
      else Object.assign(body, {method: changeForm.method.value, months: changeForm.months.value, residual_rate: changeForm.residual_rate.value.trim(),
        expense_account: changeForm.expense_account.value, accum_account: changeForm.accum_account.value});
      await send(`/finance/assets/${current.id}/change`, body);
      changeDialog.close();
      invalidate(); await loaders.assets();
      toast(changeType === "value" ? "原值已调整，请到“变动·生成凭证”生成凭证。" : "变动已保存。");
    }, "primary-btn", changeMessage));
    changeDialog.showModal();
  }

  async function undoChange(assetId, changeId, label) {
    const current = await get(`/finance/assets/${assetId}`);
    if (!await ask(`撤销 ${current.code} ${current.name} 的“${label}”？它生成的凭证（未审核）会一起删除。`)) return;
    await send(`/finance/assets/${assetId}/undo`, {change_id: changeId, expected_revision: current.revision});
    invalidate(); await loaders.assets(); toast("已撤销。");
  }
  async function undoLatest(assetId) {
    const current = await get(`/finance/assets/${assetId}`);
    if (!current.can_undo || !current.latest_change_id) throw new Error("这张卡片没有可撤销的变动（清理凭证已审核时要先取消审核）。");
    const latest = current.changes.find(item => item.id === current.latest_change_id);
    await undoChange(assetId, current.latest_change_id, latest?.change_text || "变动");
  }

  // ---------- 清理 ----------
  const disposeDialog = main.querySelector("[data-asset-dispose-dialog]");
  const disposeForm = disposeDialog.querySelector("[data-asset-dispose-form]");
  const disposeMessage = disposeDialog.querySelector("[data-asset-dispose-message]");
  closers(disposeDialog);
  async function openDispose(assetId) {
    const current = await get(`/finance/assets/${assetId}`);
    disposeForm.reset();
    say("", disposeMessage);
    disposeDialog.querySelector("[data-asset-dispose-title]").textContent = `清理 · ${current.code} ${current.name}`;
    disposeForm.month.value = monthInput.value || thisMonth();
    disposeDialog.querySelector("[data-asset-dispose-actions]").replaceChildren(button("清理并生成凭证", async () => {
      if (!await ask(`清理 ${current.code} ${current.name}？会生成清理凭证。`)) return;
      const saved = await send(`/finance/assets/${current.id}/dispose`, {month: disposeForm.month.value, posting_date: disposeForm.posting_date.value,
        note: disposeForm.note.value.trim(), expected_revision: current.revision});
      disposeDialog.close();
      invalidate(); await loaders.assets();
      const voucher = saved.changes.at(-1)?.voucher;
      toast(voucher ? `已清理，凭证 ${voucher.voucher_no} 已生成。` : "已清理。");
    }, "primary-btn", disposeMessage));
    disposeDialog.showModal();
  }

  // ---------- 生成凭证（新增/原值调整） ----------
  const voucherDialog = main.querySelector("[data-asset-voucher-dialog]");
  const voucherForm = voucherDialog.querySelector("[data-asset-voucher-form]");
  const voucherMessage = voucherDialog.querySelector("[data-asset-voucher-message]");
  closers(voucherDialog);
  async function openVoucherDialog(change) {
    await Promise.all([loadAccounts(), loadParties()]);
    voucherForm.reset();
    say("", voucherMessage);
    const increase = change.direction === "increase";
    voucherDialog.querySelector("[data-asset-voucher-title]").textContent = `生成凭证 · ${change.asset_code} ${change.asset_name}`;
    voucherDialog.querySelector("[data-asset-voucher-counter-label]").textContent = increase ? "贷方科目（钱从哪里付、欠谁的）" : "借方科目";
    voucherDialog.querySelector("[data-asset-voucher-note]").textContent = increase
      ? `${change.change_text}：借 1601 固定资产 ${money(change.amount)}，贷所选科目。凭证记在 ${change.period_month}。`
      : `${change.change_text}：借所选科目 ${money(change.amount)}，贷 1601 固定资产。凭证记在 ${change.period_month}。`;
    fillAccounts(voucherForm.counter_account, item => !item.code.startsWith("1601"), "");
    fillParties(voucherForm.party_id);
    voucherDialog.querySelector("[data-asset-voucher-actions]").replaceChildren(button("生成凭证", async () => {
      if (!voucherForm.counter_account.value) throw new Error("请选择对方科目。");
      const body = {counter_account: voucherForm.counter_account.value, posting_date: voucherForm.posting_date.value, summary: voucherForm.summary.value.trim()};
      if (voucherForm.party_id.value) body.party_id = Number(voucherForm.party_id.value);
      const saved = await send(`/finance/assets/changes/${change.id}/voucher`, body);
      voucherDialog.close();
      invalidate(); await loaders.assets();
      toast(`凭证 ${saved.voucher_no} 已生成。`);
    }, "primary-btn", voucherMessage));
    voucherDialog.showModal();
  }

  // ---------- 对账 ----------
  const reconcileDialog = main.querySelector("[data-asset-reconcile-dialog]");
  closers(reconcileDialog);
  $("[data-asset-reconcile]").addEventListener("click", async () => {
    try {
      const data = await get(`/finance/assets/reconcile?${query({month: monthInput.value})}`);
      reconcileDialog.querySelector("[data-asset-reconcile-title]").textContent = `与总账对账 · ${data.month}`;
      reconcileDialog.querySelector("[data-asset-reconcile-rows]").replaceChildren(...data.rows.map(item => {
        const row = document.createElement("tr");
        cell(row, item.label); cell(row, money(item.card), "num"); cell(row, item.account); cell(row, money(item.ledger), "num");
        cell(row, money(item.difference), "num"); cell(row, item.balanced ? "平衡" : "不平衡");
        return row;
      }));
      reconcileDialog.showModal();
    } catch (error) { say(error.message); }
  });

  // ---------- 设置：资产类别 ----------
  const categoryRows = $("[data-asset-category-rows]");
  const categoryDialog = main.querySelector("[data-asset-category-dialog]");
  const categoryForm = categoryDialog.querySelector("[data-asset-category-form]");
  const categoryMessage = categoryDialog.querySelector("[data-asset-category-message]");
  closers(categoryDialog);
  async function renderCategories() {
    await loadCategories(true);
    const columns = api.superAdmin ? 9 : 8;
    if (!categories.length) { empty(categoryRows, columns, "还没有资产类别。"); return; }
    categoryRows.replaceChildren(...categories.map(item => {
      const row = document.createElement("tr");
      cell(row, item.code); cell(row, item.name); cell(row, item.method_text); cell(row, String(item.months), "num");
      cell(row, `${plain(item.residual_rate)}%`, "num"); cell(row, `${item.expense_account} ${item.expense_name}`);
      cell(row, `${item.accum_account} ${item.accum_name}`); cell(row, item.is_active ? "启用" : "停用");
      if (api.superAdmin) {
        const actions = cell(row, "");
        actions.append(button("修改", () => openCategory(item), "ghost-btn", status));
        if (!item.used) {
          actions.append(button("删除", async () => {
            if (!await ask(`删除资产类别“${item.name}”？`)) return;
            await send(`/finance/assets/categories/${item.id}/delete`, {expected_revision: item.revision});
            await renderCategories(); loaded.delete("assets"); toast("类别已删除。");
          }, "ghost-btn ghost-btn--danger", status));
        }
      }
      return row;
    }));
  }
  async function openCategory(item = null) {
    await loadAccounts();
    categoryForm.reset();
    say("", categoryMessage);
    categoryDialog.querySelector("[data-asset-category-title]").textContent = item ? `修改资产类别 ${item.name}` : "新增资产类别";
    categoryForm.code.value = item?.code || "";
    categoryForm.name.value = item?.name || "";
    categoryForm.method.value = item?.method || "straight_line";
    categoryForm.months.value = item ? String(item.months) : "";
    categoryForm.residual_rate.value = item ? plain(item.residual_rate) : "5";
    categoryForm.sort_order.value = String(item?.sort_order ?? 100);
    categoryForm.is_active.checked = item ? item.is_active : true;
    fillAccounts(categoryForm.expense_account, expenseFilter, item?.expense_account || "560209");
    fillAccounts(categoryForm.accum_account, accumFilter, item?.accum_account || "1602");
    categoryDialog.querySelector("[data-asset-category-actions]").replaceChildren(button("保存", async () => {
      const body = {code: categoryForm.code.value.trim(), name: categoryForm.name.value.trim(), method: categoryForm.method.value,
        months: categoryForm.months.value, residual_rate: categoryForm.residual_rate.value.trim(), expense_account: categoryForm.expense_account.value,
        accum_account: categoryForm.accum_account.value, sort_order: Number(categoryForm.sort_order.value || 0), is_active: categoryForm.is_active.checked};
      if (item) Object.assign(body, {id: item.id, expected_revision: item.revision});
      await send("/finance/assets/categories", body);
      categoryDialog.close();
      await renderCategories(); loaded.delete("assets");
      toast("资产类别已保存。");
    }, "primary-btn", categoryMessage));
    categoryDialog.showModal();
  }
  $("[data-asset-category-new]")?.addEventListener("click", () => openCategory().catch(error => say(error.message)));
  const baseSettingsLoader = loaders.settings;
  loaders.settings = async () => { await baseSettingsLoader(); await renderCategories(); };
  syncView();
})();
