// 财务第①期（2026-12-05 用户定，参照好会计/精斗云的操作流程）：
// 凭证列表按张分块、勾选批量审核/取消审核/打印；仿纸记账凭证逐格录入（回车跳格、= 找平、空格借贷互换、.. // 复制摘要、
// 科目按编码/名称/拼音首字母检索、科目下显示余额与辅助项、亿…分格金额、大写合计）；A4 一页两张打印；期初余额表。
// 金额只按字符串与万分之一整数（BigInt）计算，规则与校验全部在服务端（shared/finance）。
(() => {
  "use strict";
  const main = document.querySelector(".main-content:not([hidden])") || document;
  const root = main.querySelector("[data-finance-ledger]");
  const api = root?.financeApi;
  if (!api || root.dataset.vouchersInitialized) return;
  root.dataset.vouchersInitialized = "true";
  const {get, send, units, money, cell, say, today, thisMonth, loaders, loaded, $} = api;
  const userId = root.dataset.userId || "";
  const notify = text => (window.boyiNotify ? window.boyiNotify(text) : say(text));
  const ask = text => (window.boyiAsk ? window.boyiAsk(text) : Promise.resolve(false));

  // ---------- amounts ----------
  const signedUnits = text => {
    const value = String(text ?? "").trim().replace(/,/g, "");
    if (!value) return 0n;
    const negative = value.startsWith("-");
    const parsed = units(negative ? value.slice(1) : value);
    if (parsed === null) return null;
    return negative ? -parsed : parsed;
  };
  const unitText = value => {
    const negative = value < 0n;
    const abs = negative ? -value : value;
    return `${negative ? "-" : ""}${abs / 10000n}.${(abs % 10000n).toString().padStart(4, "0")}`;
  };
  const show = value => money(unitText(value));
  // 已记账及系统测算可精确到万分位。回填和失焦不能把原值舍入到分。
  const inputText = value => (value ? (value % 100n ? unitText(value) : show(value).replace(/,/g, "")) : "");
  // 亿千百十万千百十元角分：11 格，按分取整显示。
  const DIGIT_HEAD = "亿千百十万千百十元角分";
  function paintDigits(target, value) {
    const cents = value ? ((value < 0n ? -value : value) + 50n) / 100n : 0n;
    const text = cents ? cents.toString() : "";
    target.replaceChildren();
    target.classList.toggle("finance-digits--negative", value < 0n);
    target.classList.toggle("finance-digits--overflow", text.length > 11);
    const padded = text.length > 11 ? text : text.padStart(11, " ");
    if (text.length > 11) { target.textContent = show(value); return; }
    for (const char of padded) {
      const span = document.createElement("span");
      span.textContent = char.trim();
      target.append(span);
    }
  }
  function capital(value) {
    let cents = ((value < 0n ? -value : value) + 50n) / 100n;
    if (cents === 0n) return "零元整";
    const cn = "零壹贰叁肆伍陆柒捌玖";
    const small = ["", "拾", "佰", "仟"];
    const big = ["", "万", "亿", "万亿"];
    const integer = (cents / 100n).toString();
    const jiao = Number((cents / 10n) % 10n);
    const fen = Number(cents % 10n);
    let out = "";
    if (integer !== "0") {
      let zeros = 0;
      for (let i = 0; i < integer.length; i += 1) {
        const position = integer.length - i - 1;
        const digit = Number(integer[i]);
        if (digit === 0) zeros += 1;
        else { if (zeros) out += "零"; zeros = 0; out += cn[digit] + small[position % 4]; }
        if (position % 4 === 0 && zeros < 4) out += big[position / 4];
      }
      out += "元";
    }
    if (jiao) out += cn[jiao] + "角";
    else if (fen && integer !== "0") out += "零";
    out += fen ? `${cn[fen]}分` : "整";
    return (value < 0n ? "负" : "") + out;
  }

  // ---------- accounts: full names, pinyin initials, balances ----------
  const collator = new Intl.Collator("zh-Hans-CN-u-co-pinyin");
  const PINYIN_BOUNDS = [["a", "阿"], ["b", "八"], ["c", "嚓"], ["d", "哒"], ["e", "妸"], ["f", "发"], ["g", "旮"], ["h", "哈"],
    ["j", "讥"], ["k", "咔"], ["l", "垃"], ["m", "妈"], ["n", "拏"], ["o", "噢"], ["p", "妑"], ["q", "七"], ["r", "呥"], ["s", "扨"],
    ["t", "它"], ["w", "穵"], ["x", "夕"], ["y", "丫"], ["z", "帀"]];
  function initials(text) {
    return Array.from(text).map(char => {
      if (!/[一-鿿]/.test(char)) return char.toLowerCase();
      let letter = "";
      for (const [mark, bound] of PINYIN_BOUNDS) { if (collator.compare(char, bound) >= 0) letter = mark; else break; }
      return letter;
    }).join("");
  }
  let accountIndex = new Map();
  function indexAccounts() {
    const byCode = new Map(api.accounts().map(item => [item.code, item]));
    accountIndex = new Map();
    for (const item of byCode.values()) {
      const names = [];
      for (let node = item; node; node = node.parent_code ? byCode.get(node.parent_code) : null) names.unshift(node.name);
      const fullName = names.join("_");
      accountIndex.set(item.code, {...item, fullName, search: `${item.code} ${fullName}`.toLowerCase(), pinyin: initials(fullName)});
    }
  }
  const accountText = code => {
    const item = accountIndex.get(code);
    return item ? `${item.code} ${item.fullName}` : code || "";
  };
  const postableAccounts = () => [...accountIndex.values()].filter(item => !item.is_group && item.is_active && !item.frozen);
  function searchAccounts(query) {
    const text = query.trim().toLowerCase();
    const list = postableAccounts();
    if (!text) return list.slice(0, 50);
    return list.filter(item => item.code.startsWith(text) || item.search.includes(text) || item.pinyin.includes(text)).slice(0, 50);
  }
  const balanceCache = new Map();
  api.invalidateVoucherData = accountsChanged => {
    balanceCache.clear();
    if (accountsChanged) accountIndex.clear();
  };
  async function balancesFor(month) {
    if (!balanceCache.has(month)) {
      balanceCache.set(month, get(`/finance/reports/trial-balance?month=${encodeURIComponent(month)}`).then(data => {
        const map = new Map();
        for (const row of data.rows || []) map.set(row.code, row);
        return map;
      }).catch(() => new Map()));
    }
    return balanceCache.get(month);
  }

  // ---------- voucher list ----------
  const voucherMonth = $("[data-voucher-month]");
  const voucherStatus = $("[data-voucher-status]");
  const voucherQuery = $("[data-voucher-query]");
  const blocks = $("[data-voucher-blocks]");
  const counts = $("[data-voucher-counts]");
  const selectAll = $("[data-voucher-select-all]");
  const selectedText = $("[data-voucher-selected]");
  const batchButtons = [...root.querySelectorAll("[data-voucher-batch]")];
  voucherMonth.value = thisMonth();
  let listed = [];
  const selected = new Set();
  const selectionBar = $("[data-voucher-selectbar]");
  const viewMode = $("[data-voucher-view]");
  const compactScreen = window.matchMedia("(max-width: 767px)");
  let expanded = !compactScreen.matches, customView = false;
  const exceptions = new Set();
  const showLines = id => exceptions.has(id) ? !expanded : expanded;
  const setViewLabel = () => { viewMode.textContent = expanded ? "只看摘要" : "展开全部"; };
  function setView(value) {
    expanded = value;
    exceptions.clear();
    setViewLabel();
    blocks.querySelectorAll("[data-voucher-id]").forEach(block => block.applyView());
  }
  const responsiveView = () => { if (!customView) setView(!compactScreen.matches); };
  compactScreen.addEventListener("change", responsiveView);
  window.ConsoleUI?.onPageCleanup?.(() => compactScreen.removeEventListener("change", responsiveView));
  viewMode.addEventListener("click", () => { customView = true; setView(!expanded); });
  setViewLabel();
  const canSeeDocs = v => !["payroll","asset"].includes(v.voucher_type) || root.dataset.payrollAccess === "true";
  const documentCaption = v => v.scan_count == null ? "原始单据" : `原始单据 · ${v.scan_count} 份补传`;
  api.refreshDocumentCount = (id, count) => {
    const item = listed.find(v => v.id === id);
    if (!item) return;
    item.scan_count = count;
    const link = blocks.querySelector(`[data-voucher-id="${id}"] [data-view-documents]`);
    if (link) link.textContent = documentCaption(item);
  };
  function sumText(items) {
    const values = items.map(x => x.total_debit == null || x.total_debit === "" ? null : signedUnits(x.total_debit));
    if (values.includes(null)) return "借方合计待核对";
    return "借方合计 " + money(unitText(values.reduce((sum, n) => sum + n, 0n)));
  }

  const isReviewed = voucher => voucher.status === "submitted" && Boolean(voucher.reviewed_by);
  const isOwn = voucher => String(voucher.created_by_id || "") === userId;
  const canReview = voucher => api.canManage && voucher.status === "submitted" && (!isOwn(voucher) || api.superAdmin);
  function stateChip(voucher) {
    const chip = document.createElement("span");
    let tone = "neutral";
    let text = api.STATUS_TEXT[voucher.status] || voucher.status;
    if (voucher.status === "submitted" && voucher.error_flagged_at) { tone = "red"; text = "标错"; }
    else if (voucher.status === "submitted") { tone = isReviewed(voucher) ? "green" : "amber"; text = isReviewed(voucher) ? "已审核" : "未审核"; }
    else if (voucher.status === "cancelled") tone = "red";
    else if (voucher.status === "draft" && voucher.total_debit !== voucher.total_credit) text = "草稿 · 借贷不平";
    chip.className = `finance-chip finance-chip--${tone}`;
    chip.textContent = text;
    return chip;
  }
  const voucherLabel = voucher => voucher.voucher_no || (voucher.status === "deleted" ? `已删除 #${voucher.id}` : `草稿 #${voucher.id}`);
  function smallButton(text, handler, tone = "") {
    const item = document.createElement("button");
    item.type = "button";
    item.className = `ghost-btn finance-vblock-action${tone ? ` ghost-btn--${tone}` : ""}`;
    item.textContent = text;
    item.addEventListener("click", async () => {
      item.disabled = true;
      try { await handler(); } catch (error) { notify(error.message); } finally { item.disabled = false; }
    });
    return item;
  }
  function updateSelection() {
    const ids = listed.map(item => item.id);
    for (const id of [...selected]) if (!ids.includes(id)) selected.delete(id);
    selectedText.textContent = selected.size ? `已选 ${selected.size} 张` : "全选";
    selectionBar.hidden = !selected.size;
    selectAll.disabled = !ids.length;
    const picked = listed.filter(item => selected.has(item.id));
    $("[data-voucher-selection-summary]").textContent = selected.size ? sumText(picked) : "";
    selectAll.checked = Boolean(ids.length) && selected.size === ids.length;
    selectAll.indeterminate = selected.size > 0 && selected.size < ids.length;
    batchButtons.forEach(item => { item.disabled = !selected.size; });
    blocks.querySelectorAll("[data-voucher-id]").forEach(block => block.classList.toggle("is-selected", selected.has(Number(block.dataset.voucherId))));
  }
  const sourcePages = {
    boyi_waybill:["waybills","开单"],fixed_asset:["assets","资产变动"],payroll:["payroll","工资表"],
    transfer_template:["transfers","结转模板"],opening_balance:["opening","期初余额"],
    statement_line:["cash","日记账"],journal:["cash","日记账"],
  };
  function rememberList(id) {
    const url = new URL(location.href);
    url.searchParams.set("book_id", root.dataset.bookId);
    url.searchParams.set("period", voucherMonth.value);
    url.hash = "vouchers";
    const financeReturn = {book:root.dataset.bookId, month:voucherMonth.value, filter:lastFilter, id,
      expanded, customView, exceptions:[...exceptions], top:blocks.scrollTop, y:window.scrollY,
      advanced:$(".finance-filter-more").open};
    history.replaceState({...history.state, financeReturn}, "", url);
  }
  function restoreList() {
    const saved = history.state?.financeReturn;
    if (!saved || saved.book !== root.dataset.bookId || saved.month !== voucherMonth.value) return;
    const params = new URLSearchParams(saved.filter);
    voucherStatus.value = params.get("status") || "";
    voucherQuery.value = params.get("q") || "";
    for (const field of extraFilters) {
      const value = params.get(field.dataset.vFilter) || "";
      if (value && ["party_id","project_id"].includes(field.dataset.vFilter)) field.add(new Option("读取中…", value));
      field.value = value;
      field.dispatchEvent(new Event("boyi:sync"));
    }
    $(".finance-filter-more").open = saved.advanced;
    customView = saved.customView;
    expanded = customView ? saved.expanded : !compactScreen.matches;
    setViewLabel();
    for (const id of saved.exceptions) exceptions.add(id);
    return saved;
  }
  function focusList(saved) {
    const block = blocks.querySelector(`[data-voucher-id="${CSS.escape(String(saved.id))}"] .finance-vblock-no`);
    blocks.scrollTop = saved.top;
    window.scrollTo(0, saved.y);
    if (block) {
      block.focus({preventScroll:true});
      const rect = block.getBoundingClientRect();
      if (rect.bottom <= 0 || rect.top >= window.innerHeight) block.scrollIntoView({block:"center"});
    } else counts.textContent += " · 原凭证已不在当前结果内";
  }
  function takeReturn() {
    const state = {...history.state};
    const saved = state.financeReturn;
    delete state.financeReturn;
    history.replaceState(state, "", location.href);
    return saved;
  }
  const onResume = event => {
    if (event.persisted && history.state?.financeReturn?.book === root.dataset.bookId && !main.hidden)
      focusList(takeReturn());
  };
  window.addEventListener("pageshow", onResume);
  window.ConsoleUI?.onPageCleanup?.(() => window.removeEventListener("pageshow", onResume));
  async function goSource(voucher, tab) {
    const target = root.querySelector(`[data-tab="${tab}"]`);
    if (!target) throw new Error("当前账号没有来源页权限。");
    const month = voucher.period_month || voucher.posting_date.slice(0,7);
    const ref = String(voucher.ref_id || "");
    const destination = {assets:"assets",payroll:"payroll",cash:"cashier",waybills:"orders"}[tab];
    if (destination && location.pathname !== "/modules/finance/"+destination) {
      const query = new URLSearchParams({book_id:root.dataset.bookId, period:month, from:"vouchers"});
      if (tab === "waybills") {
        const numbers = new Set(voucher.lines.map(line => line.waybill_no).filter(Boolean));
        if (numbers.size !== 1) throw new Error("没有唯一的开单运单号，请核对原始单据。");
        query.set("number", [...numbers][0]);
      } else query.set("source", tab === "cash" ? voucher.id : ref);
      await api.leaveFor("/modules/finance/"+destination+"?"+query+(tab === "waybills" ? "" : "#"+tab),
        "查看凭证来源", () => rememberList(voucher.id));
      return;
    }
    let selector;
    if (tab === "opening" || tab === "transfers") {
      const saved = {id:voucher.id, top:blocks.scrollTop, y:window.scrollY};
      const back = $("[data-source-return]");
      back.hidden = false;
      back.onclick = () => {
        back.hidden = true;
        api.activate($('[data-tab="vouchers"]'));
        focusList(saved);
      };
    }
    if (tab === "assets") {
      api.selectAssetChanges(month);
      selector = `[data-change-id="${CSS.escape(ref.replace(/^change:/,""))}"]`;
    } else if (tab === "transfers") {
      $("[data-transfer-month]").value = month;
      selector = `[data-template-id="${CSS.escape(ref.split(":")[0])}"]`;
    } else if (tab === "payroll") {
      if (!await api.selectPayrollMonth(month)) return;
    } else if (tab === "cash") {
      await api.selectCashSource(voucher);
      selector = `[data-cash-voucher="${voucher.id}"]`;
    } else if (tab === "opening") {
      api.activate(target); return;
    }
    loaded.add(tab);
    api.activate(target);
    try { await loaders[tab](); } catch (error) { loaded.delete(tab); throw error; }
    if (target.getAttribute("aria-selected") !== "true") return;
    if (tab === "transfers") api.selectTransferSource(ref.split(":")[0]);
    if (!selector) return;
    const source = root.querySelector(`[data-panel="${tab}"] ${selector}`);
    if (!source) throw new Error("当前期间没有找到对应原单，请核对来源记录。");
    source.tabIndex = -1;
    source.focus({preventScroll:true});
    source.scrollIntoView({block:"center"});
  }
  api.focusVoucherSource=goSource;
  function renderBlock(voucher) {
    const block = document.createElement("article");
    block.className = "finance-vblock";
    block.dataset.voucherId = voucher.id;
    const head = document.createElement("div");
    head.className = "finance-vblock-head";
    const check = document.createElement("input");
    check.type = "checkbox";
    check.checked = selected.has(voucher.id);
    check.setAttribute("aria-label", `选择 ${voucherLabel(voucher)}`);
    check.addEventListener("change", () => { if (check.checked) selected.add(voucher.id); else selected.delete(voucher.id); updateSelection(); });
    const date = document.createElement("span");
    date.className = "num";
    date.textContent = voucher.posting_date;
    const link = document.createElement("button");
    link.type = "button";
    link.className = "finance-link finance-vblock-no";
    link.textContent = voucherLabel(voucher);
    link.addEventListener("click", () => openVoucher(voucher.id).catch(error => notify(error.message)));
    const attach = document.createElement("span");
    attach.className = "finance-muted";
    attach.textContent = `附单据 ${voucher.attachment_count || 0} 张`;
    const people = document.createElement("span");
    people.className = "finance-muted";
    people.textContent = `制单 ${voucher.created_by}${voucher.reviewed_by ? ` · 审核 ${voucher.reviewed_by}` : ""}`;
    const actions = document.createElement("span");
    actions.className = "finance-vblock-actions";
    const source = sourcePages[voucher.ref_type || voucher.voucher_type];
    const more = document.createElement("details");
    more.className = "finance-actions";
    const moreLabel = document.createElement("summary");
    moreLabel.textContent = "更多";
    moreLabel.setAttribute("aria-label", voucherLabel(voucher) + "的更多操作");
    const options = document.createElement("div");
    more.append(moreLabel, options);
    if (Array.isArray(source) && canSeeDocs(voucher)) options.append(smallButton("查看" + source[1], () => goSource(voucher, source[0])));
    if (api.canManage && voucher.editable && voucher.status !== "deleted") actions.append(smallButton("修改", () => openVoucher(voucher.id)));
    if (api.canManage && voucher.status !== "deleted") options.append(smallButton("复制", () => copyVoucher(voucher)));
    if (voucher.status === "submitted") options.append(smallButton("打印", () => printVouchers([voucher])));
    if (api.canManage && voucher.editable) options.append(smallButton("删除", () => deleteVoucher(voucher), "danger"));
    if (canReview(voucher)) {
      actions.append(isReviewed(voucher)
        ? smallButton("取消审核", () => reviewIds([voucher.id], "unreview"))
        : smallButton("审核", () => reviewIds([voucher.id], "review")));
    }
    const checkArea = document.createElement("label");
    checkArea.className = "finance-book-check";
    checkArea.append(check);
    const overview = document.createElement("div");
    overview.className = "finance-vblock-overview";
    const text = document.createElement("span");
    text.textContent = voucher.summary || voucher.lines?.[0]?.summary || "未填摘要";
    const amount = document.createElement("strong");
    amount.className = "num";
    const debit = money(voucher.total_debit) || "待核对", credit = money(voucher.total_credit) || "待核对";
    amount.textContent = debit === credit ? debit : `借 ${debit} / 贷 ${credit}`;
    overview.append(text, amount);
    const documents = smallButton(documentCaption(voucher), () => api.openDocuments(voucher));
    documents.dataset.viewDocuments = "";
    documents.hidden = !canSeeDocs(voucher);
    const toggle = smallButton("", () => {
      if (exceptions.has(voucher.id)) exceptions.delete(voucher.id); else exceptions.add(voucher.id);
      block.applyView();
    });
    toggle.dataset.lineToggle = "";
    toggle.setAttribute("aria-controls", "finance-lines-" + voucher.id);
    actions.prepend(documents, toggle);
    if (options.children.length) actions.append(more);
    head.append(checkArea, link, stateChip(voucher), date, attach, people, overview, actions);
    const table = document.createElement("table");
    table.className = "finance-vblock-lines";
    table.id = "finance-lines-" + voucher.id;
    block.applyView = () => {
      const show = showLines(voucher.id);
      table.hidden = !show;
      overview.hidden = show;
      toggle.textContent = show ? "收起分录" : `分录 ${voucher.lines?.length || 0} 行`;
      toggle.setAttribute("aria-expanded", String(show));
      block.classList.toggle("is-summary", !show);
    };
    block.applyView();
    const caption = document.createElement("caption");
    caption.className = "sr-only";
    caption.textContent = `${voucherLabel(voucher)} 分录`;
    const body = document.createElement("tbody");
    for (const line of voucher.lines || []) {
      const row = document.createElement("tr");
      cell(row, line.summary);
      const extra = [line.party_name, line.project_name, line.waybill_no, line.site_code, line.business_line].filter(Boolean).join(" · ");
      cell(row, `${line.account_code} ${accountIndex.get(line.account_code)?.fullName || line.account_name || ""}${extra ? ` · ${extra}` : ""}`);
      cell(row, units(line.debit) ? money(line.debit) : "", "num");
      cell(row, units(line.credit) ? money(line.credit) : "", "num");
      body.append(row);
    }
    const total = document.createElement("tr");
    total.className = "finance-vblock-total";
    const label = cell(total, "合计");
    label.colSpan = 2;
    cell(total, money(voucher.total_debit), "num");
    cell(total, money(voucher.total_credit), "num");
    body.append(total);
    const headings = document.createElement("thead");
    const hr = headings.insertRow();
    for (const title of ["摘要", "科目及辅助项", "借方", "贷方"]) {
      const heading = document.createElement("th");
      heading.scope = "col"; heading.textContent = title; hr.append(heading);
    }
    table.append(caption, headings, body);
    block.append(head, table);
    return block;
  }
  let listVersion = 0, lastFilter = "";
  const reset = $("[data-voucher-reset]");
  const extraFilters = [...root.querySelectorAll("[data-v-filter]")];
  loaders.vouchers = async () => {
    const request = ++listVersion;
    const saved = restoreList();
    const params = new URLSearchParams({month: voucherMonth.value || thisMonth(), lines: "1"});
    extraFilters.forEach(node => { if (node.value.trim()) params.set(node.dataset.vFilter,node.value.trim()); });
    if (voucherStatus.value) params.set("status", voucherStatus.value);
    if (voucherQuery.value.trim()) params.set("q", voucherQuery.value.trim());
    const used = extraFilters.filter(node => node.value.trim()).length;
    $("[data-v-filter-summary]").textContent = used ? `组合筛选 · ${used}` : "组合筛选";
    reset.hidden = !used && !voucherStatus.value && !voucherQuery.value;
    if (params.toString() !== lastFilter) selected.clear();
    lastFilter = params.toString();
    updateSelection();
    if (!blocks.children.length) blocks.replaceChildren(Object.assign(document.createElement("p"), {className: "finance-empty", textContent: "正在读取…"}));
    await Promise.all([api.loadAccounts(), api.loadParties(), api.loadProjects()]);
    indexAccounts();
    if (request !== listVersion) return;
    for (const [key, items, describe] of [["party_id",api.parties(),api.partyLabel],["project_id",api.projects(),api.projectLabel]]) {
      const select = $(`[data-v-filter="${key}"]`);
      const current = select.value;
      select.replaceChildren(new Option("全部",""),...items.map(item => new Option(describe(item),item.id)));
      if (current && !items.some(item => String(item.id) === current)) select.add(new Option("已失效档案", current));
      select.value = current;
    }
    let result;
    try { result = await get(`/finance/vouchers?${params}`); }
    catch (error) {
      if (request !== listVersion) return;
      listed = []; selected.clear(); updateSelection(); counts.textContent = "读取失败";
      blocks.replaceChildren(Object.assign(document.createElement("p"), {className:"finance-empty",textContent:error.message}));
      throw error;
    }
    if (request !== listVersion) return;
    listed = result;
    const unreviewed = listed.filter(item => item.status === "submitted" && !item.reviewed_by).length;
    const drafts = listed.filter(item => item.status === "draft").length;
    counts.textContent = `${listed.length} 张${unreviewed ? ` · 未审核 ${unreviewed}` : ""}${drafts ? ` · 草稿 ${drafts}` : ""}`;
    if (!listed.length) {
      blocks.replaceChildren(Object.assign(document.createElement("p"), {className: "finance-empty", textContent: "没有符合条件的凭证。"}));
    } else {
      blocks.replaceChildren(...listed.map(renderBlock));
    }
    updateSelection();
    if (saved && !main.hidden && api.lastPanel === "vouchers") focusList(takeReturn());
  };
  const reloadList = () => loaders.vouchers().catch(error => notify(error.message));
  $("[data-voucher-filters]").addEventListener("submit", event => { event.preventDefault(); reloadList(); });
  voucherMonth.addEventListener("change", () => { selected.clear(); reloadList(); });
  voucherStatus.addEventListener("change", reloadList);
  reset.addEventListener("click", () => {
    voucherQuery.value = voucherStatus.value = "";
    extraFilters.forEach(node => { node.value = ""; node.dispatchEvent(new Event("boyi:sync")); });
    $(".finance-filter-more").open = false;
    reloadList();
  });
  $("[data-v-filter-clear]").addEventListener("click", () => {
    extraFilters.forEach(node => { node.value = ""; }); selected.clear(); reloadList();
  });
  selectAll.addEventListener("change", () => {
    if (selectAll.checked) listed.forEach(item => selected.add(item.id)); else selected.clear();
    blocks.querySelectorAll(".finance-vblock-head input[type=checkbox]").forEach(box => { box.checked = selectAll.checked; });
    updateSelection();
  });
  batchButtons.forEach(item => item.addEventListener("click", async () => {
    const chosen = listed.filter(voucher => selected.has(voucher.id));
    item.disabled = true;
    try {
      if (item.dataset.voucherBatch === "print") await printVouchers(chosen.filter(voucher => voucher.status === "submitted"));
      else await reviewIds(chosen.map(voucher => voucher.id), item.dataset.voucherBatch);
    } catch (error) { notify(error.message); } finally { item.disabled = !selected.size; }
  }));
  $("[data-voucher-excel]").addEventListener("click", () => {
    window.location.href = `/finance/exports/journal.xlsx?book_id=${root.dataset.bookId}&month=${encodeURIComponent(voucherMonth.value || thisMonth())}`;
  });
  $("[data-voucher-renumber]")?.addEventListener("click", async () => {
    const month = voucherMonth.value || thisMonth();
    try {
      const {gaps} = await get(`/finance/vouchers/gaps?month=${encodeURIComponent(month)}`);
      if (!gaps.length) { window.BoyiFeedback?.toast?.(`${month} 没有断号。`) ?? say(`${month} 没有断号。`); return; }
      if (!await ask(`${month} 有 ${gaps.length} 个断号（${gaps.slice(0, 3).join("、")}${gaps.length > 3 ? " 等" : ""}）。按现有凭证号顺序重新编号补齐？已打印的凭证需要重新打印。`)) return;
      const result = await send(`/finance/vouchers/renumber/${month}`, {order: "number"});
      afterChange(`已整理：${result.changed.length} 张凭证改了编号。`);
    } catch (error) { notify(error.message); }
  });
  function afterChange(message) {
    if (message) window.BoyiFeedback?.toast ? window.BoyiFeedback.toast(message) : say(message);
    return reloadList();
  }
  async function reviewIds(ids, action) {
    if (!ids.length) return;
    const verb = action === "review" ? "审核" : "取消审核";
    const targets = listed.filter(v => ids.includes(v.id));
    const eligible = targets.filter(v => canReview(v) && (action === "review" ? !isReviewed(v) : isReviewed(v)));
    const scope = targets.length === ids.length
      ? `选中 ${ids.length} 张，预计可${verb} ${eligible.length} 张，${sumText(eligible)}。其余将跳过。`
      : `本次操作涉及 ${ids.length} 张凭证。`;
    if (!await ask(`${root.dataset.company} · ${verb}凭证\n${scope}\n确认${verb}？`)) return;
    const result = await send("/finance/vouchers/review", {ids, action});
    const skipped = result.skipped.map(item => `${item.voucher_no}：${item.reason}`);
    if (skipped.length) notify(`${verb} ${result.done.length} 张；未处理 ${skipped.length} 张：${skipped.slice(0, 6).join("；")}${skipped.length > 6 ? " 等" : ""}`);
    await afterChange(skipped.length ? "" : `已${verb} ${result.done.length} 张。`);
    return result;
  }
  async function deleteVoucher(voucher) {
    const text = voucher.status === "draft" ? "确定删除这张草稿凭证？"
      : `确定删除凭证 ${voucher.voucher_no}？总账中的分录会一并撤回，凭证号空出（可用“整理断号”补齐）。`;
    if (!await ask(text)) return false;
    await send(`/finance/vouchers/${voucher.id}/delete`, {expected_revision: voucher.revision});
    await afterChange("凭证已删除。");
    return true;
  }

  // ---------- voucher dialog ----------
  const dialog = main.querySelector("[data-voucher-dialog]");
  const form = dialog.querySelector("[data-voucher-form]");
  const lineRows = dialog.querySelector("[data-line-rows]");
  const message = dialog.querySelector("[data-voucher-message]");
  const actionBar = dialog.querySelector("[data-voucher-actions]");
  const stateSlot = dialog.querySelector("[data-voucher-state]");
  const numberSlot = dialog.querySelector("[data-voucher-no]");
  const people = dialog.querySelector("[data-voucher-people]");
  const balance = dialog.querySelector("[data-voucher-balance]");
  const prevButton = dialog.querySelector("[data-voucher-prev]");
  const nextButton = dialog.querySelector("[data-voucher-next]");
  dialog.querySelectorAll("[data-digit-head]").forEach(head => {
    for (const char of DIGIT_HEAD) head.append(Object.assign(document.createElement("span"), {textContent: char}));
  });
  let current = null;
  let staged=[],batchId="";
  const targetOf=v=>({id:v.id,revision:v.revision,label:v.voucher_no||"凭证草稿 #"+v.id});
  const stagedSummary=dialog.querySelector("[data-voucher-files]");
  function recordFiles(v,result) {
    const item=listed.find(x=>x.id===v.id);
    if (item?.scan_count!=null) api.refreshDocumentCount(v.id,item.scan_count+result.count);
    if (current?.id===v.id) stagedSummary.textContent="已追加 "+result.count+" 份 · "+result.pages+" 页";
  }
  function addScans(mode) {
    const opts={area:"voucher",mode};
    if (current && !dirty && !staged.length) Object.assign(opts,{target:targetOf(current),onFiled:recordFiles});
    else Object.assign(opts,{label:current?targetOf(current).label:"新凭证",picked:staged,batch:batchId,select:(pages,batch)=>{
      batchId=batch;staged=pages;
      stagedSummary.textContent=pages.length?"待保存 "+api.scanStats(pages):"";
      markDirty();
    }});
    api.openScans(opts);
  }
  dialog.querySelector("[data-voucher-upload]").onclick=()=>addScans("file");
  dialog.querySelector("[data-voucher-camera]").onclick=()=>addScans("camera");
  dialog.querySelector("[data-voucher-choose]").onclick=()=>addScans("inbox");
  $("[data-voucher-inbox]")?.addEventListener("click",()=>api.openScans({area:"voucher"}));
  $("[data-voucher-multi-scan]")?.addEventListener("click",()=>{
    const rows=listed.filter(v=>selected.has(v.id));
    if (!rows.length || rows.some(v=>!canSeeDocs(v) || !["submitted","draft"].includes(v.status))) {
      notify("请选择可查看、未作废的凭证。");return;
    }
    api.openScans({area:"voucher",targets:rows.map(targetOf),onFiled:recordFiles});
  });
  // 期末结转生成的凭证（财务第②期）：未保存前只在弹窗里，保存走 /finance/transfers/generate。
  let transfer = null;
  let editable = false;
  let dirty = false;
  api.trackEdits(() => dirty);
  const MIN_ROWS = 4;

  const sayIn = text => { message.textContent = text || ""; };
  async function closeDialog() {
    if (dirty && editable && !await ask("凭证有未保存的修改，放弃修改并关闭？")) return false;
    dirty = false;
    dialog.close();
    return true;
  }
  dialog.querySelectorAll("[data-dialog-close]").forEach(item => item.addEventListener("click", closeDialog));
  dialog.addEventListener("cancel", event => { event.preventDefault(); closeDialog(); });

  function amountCell(row, side, value) {
    const td = document.createElement("td");
    td.className = "finance-digits-cell finance-amount";
    const digits = document.createElement("span");
    digits.className = "finance-digits";
    digits.setAttribute("aria-hidden", "true");
    const input = document.createElement("input");
    input.className = "finance-amount-input";
    input.name = side;
    input.inputMode = "decimal";
    input.autocomplete = "off";
    input.setAttribute("aria-label", side === "debit" ? "借方金额" : "贷方金额");
    input.value = value ? inputText(value) : "";
    input.disabled = !editable;
    const repaint = () => paintDigits(digits, signedUnits(input.value) || 0n);
    input.addEventListener("input", () => {
      const precision = transfer ? /^(\d*\.\d{0,4}).*$/ : /^(\d*\.\d{0,2}).*$/;
      const cleaned = input.value.replace(/[^\d.]/g, "").replace(precision, "$1");
      if (cleaned !== input.value) input.value = cleaned;
      if (input.value) row.querySelector(`[name=${side === "debit" ? "credit" : "debit"}]`).value = "";
      markDirty();
    });
    input.addEventListener("blur", () => { const parsed = signedUnits(input.value); input.value = parsed ? inputText(parsed) : ""; repaint(); updateTotals(); });
    input.addEventListener("keydown", event => amountKeys(event, row, side));
    td.append(digits, input);
    row.append(td);
    repaint();
    return input;
  }
  function amountKeys(event, row, side) {
    const input = event.currentTarget;
    const other = row.querySelector(`[name=${side === "debit" ? "credit" : "debit"}]`);
    if (event.key === "=") {
      event.preventDefault();
      input.value = "";
      other.value = "";
      const totals = sums();
      const gap = side === "debit" ? totals.credit - totals.debit : totals.debit - totals.credit;
      if (gap > 0n) input.value = inputText(gap);
      else if (gap < 0n) { other.value = inputText(-gap); other.dispatchEvent(new Event("blur")); }
      input.dispatchEvent(new Event("blur"));
      input.focus();
      markDirty();
    } else if (event.key === " ") {
      event.preventDefault();
      const value = input.value || other.value;
      input.value = "";
      other.value = value;
      [input, other].forEach(field => field.dispatchEvent(new Event("blur")));
      other.focus();
      markDirty();
    }
  }
  function accountCell(row, line) {
    const td = document.createElement("td");
    td.className = "finance-account-cell";
    const wrap = document.createElement("div");
    wrap.className = "finance-combo";
    const input = document.createElement("input");
    input.className = "finance-cell-input";
    input.name = "account";
    input.autocomplete = "off";
    input.setAttribute("role", "combobox");
    input.setAttribute("aria-autocomplete", "list");
    input.setAttribute("aria-expanded", "false");
    input.setAttribute("aria-label", "会计科目（输入编码、名称或拼音首字母）");
    input.dataset.code = line.account_code || "";
    input.value = line.account_code ? accountText(line.account_code) : "";
    input.disabled = !editable;
    const list = document.createElement("ul");
    list.className = "finance-combo-list";
    list.setAttribute("role", "listbox");
    list.id = `finance-combo-${Math.random().toString(36).slice(2)}`;
    list.hidden = true;
    input.setAttribute("aria-controls", list.id);
    const balanceLine = document.createElement("span");
    balanceLine.className = "finance-account-balance";
    let options = [];
    let active = -1;
    const close = () => { list.hidden = true; input.setAttribute("aria-expanded", "false"); input.removeAttribute("aria-activedescendant"); };
    const highlight = index => {
      active = index;
      [...list.children].forEach((item, position) => item.setAttribute("aria-selected", String(position === index)));
      const chosen = list.children[index];
      if (chosen?.id) { input.setAttribute("aria-activedescendant", chosen.id); chosen.scrollIntoView({block: "nearest"}); }
    };
    const choose = item => {
      input.dataset.code = item.code;
      input.value = accountText(item.code);
      close();
      markDirty();
      refreshAccountExtras(row);
    };
    const open = () => {
      options = searchAccounts(input.dataset.code && input.value === accountText(input.dataset.code) ? "" : input.value);
      list.replaceChildren(...options.map((item, index) => {
        const option = document.createElement("li");
        option.id = `${list.id}-${index}`;
        option.setAttribute("role", "option");
        option.className = "finance-combo-option";
        const code = document.createElement("b");
        code.textContent = item.code;
        const name = document.createElement("span");
        name.textContent = item.fullName;
        option.append(code, name);
        option.addEventListener("mousedown", event => { event.preventDefault(); choose(item); });
        return option;
      }));
      if (!options.length) list.append(Object.assign(document.createElement("li"), {className: "finance-combo-empty", textContent: "没有匹配的末级科目"}));
      list.hidden = false;
      input.setAttribute("aria-expanded", "true");
      highlight(options.length ? 0 : -1);
    };
    input.addEventListener("input", () => { input.dataset.code = ""; markDirty(); open(); refreshAccountExtras(row); });
    input.addEventListener("focus", () => { if (editable) input.select(); });
    input.addEventListener("blur", () => {
      close();
      if (!input.dataset.code && input.value.trim()) {
        const exact = postableAccounts().find(item => item.code === input.value.trim());
        if (exact) choose(exact);
      }
    });
    input.addEventListener("keydown", event => {
      if (list.hidden && (event.key === "ArrowDown" || event.key === "F4")) { event.preventDefault(); open(); return; }
      if (list.hidden) return;
      if (event.key === "ArrowDown") { event.preventDefault(); highlight(Math.min(active + 1, options.length - 1)); }
      else if (event.key === "ArrowUp") { event.preventDefault(); highlight(Math.max(active - 1, 0)); }
      else if (event.key === "Escape") { event.preventDefault(); event.stopPropagation(); close(); }
      else if (event.key === "Enter" && active >= 0 && options[active]) { event.preventDefault(); event.stopPropagation(); choose(options[active]); moveNext(input); }
    });
    wrap.append(input, list);
    td.append(wrap, balanceLine);
    row.append(td);
    return input;
  }
  function auxBlock(row, line) {
    const aux = document.createElement("div");
    aux.className = "finance-aux";
    const party = document.createElement("select");
    party.className = "review-input";
    party.name = "party_id";
    party.setAttribute("aria-label", "往来单位");
    party.add(new Option("往来单位", ""));
    (api.parties() || []).filter(item => item.is_active || item.id === line.party_id)
      .forEach(item => party.add(new Option(api.partyLabel(item), String(item.id))));
    if (line.party_id && ![...party.options].some(option => option.value === String(line.party_id))) {
      party.add(new Option(line.party_name || `#${line.party_id}`, String(line.party_id)));
    }
    party.value = line.party_id ? String(line.party_id) : "";
    const field = (name, label, value, limit) => {
      const input = document.createElement("input");
      input.className = "review-input";
      input.name = name;
      input.maxLength = limit;
      input.placeholder = label;
      input.setAttribute("aria-label", label);
      input.value = value || "";
      return input;
    };
    // 财务第⑥期（2026-12-11）：分录可选项目（只列启用的；已选的停用项目照常显示）。
    const project = document.createElement("select");
    project.className = "review-input";
    project.name = "project_id";
    project.setAttribute("aria-label", "项目");
    project.add(new Option("项目", ""));
    (api.projects() || []).filter(item => item.is_active || item.id === line.project_id)
      .forEach(item => project.add(new Option(api.projectLabel(item), String(item.id))));
    if (line.project_id && ![...project.options].some(option => option.value === String(line.project_id))) {
      project.add(new Option(line.project_name || `#${line.project_id}`, String(line.project_id)));
    }
    project.value = line.project_id ? String(line.project_id) : "";
    const parts = [party, field("waybill_no", "运单号", line.waybill_no, 128), field("site_code", "网点", line.site_code, 64),
      field("business_line", "业务线", line.business_line, 64), project];
    parts.forEach(item => { item.disabled = !editable; item.addEventListener("input", markDirty); item.addEventListener("change", markDirty); });
    aux.append(...parts);
    return aux;
  }
  async function refreshAccountExtras(row) {
    const input = row.querySelector("[name=account]");
    const account = accountIndex.get(input.dataset.code);
    const aux = row.querySelector(".finance-aux");
    const hasValues = [...aux.querySelectorAll("input, select")].some(item => item.value);
    const required = account ? api.requiredAux(account) : new Set();
    const needed = Boolean(account && (account.requires_party || account.requires_waybill || required.size));
    aux.hidden = !(needed || hasValues || row.dataset.auxOpen === "true");
    aux.querySelector("[name=party_id]").required = Boolean(account?.requires_party);
    aux.querySelector("[name=waybill_no]").required = Boolean(account?.requires_waybill);
    for (const [flag, name, label] of [["requires_site", "site_code", "网点"], ["requires_business_line", "business_line", "业务线"],
      ["requires_project", "project_id", "项目"]]) {
      const control = aux.querySelector(`[name=${name}]`);
      control.required = required.has(flag);
      const text = required.has(flag) ? `${label}（必填）` : label;
      control.setAttribute("aria-label", text);
      if (control.tagName === "SELECT") control.options[0].textContent = text; else control.placeholder = text;
    }
    row.querySelector(".finance-aux-toggle").hidden = !editable || !aux.hidden;
    const slot = row.querySelector(".finance-account-balance");
    slot.textContent = "";
    if (!account || !form.posting_date.value) return;
    const balances = await balancesFor(form.posting_date.value.slice(0, 7));
    const item = balances.get(account.code);
    if (!item || input.dataset.code !== account.code) return;
    const debit = units(item.closing_debit) || 0n;
    const credit = units(item.closing_credit) || 0n;
    slot.textContent = debit || credit ? `余额 ${debit >= credit ? "借" : "贷"} ${show(debit >= credit ? debit - credit : credit - debit)}` : "余额 0.00";
  }
  function addLine(line = {}, focus = false) {
    const row = document.createElement("tr");
    row.className = "finance-vline";
    const summaryCell = document.createElement("td");
    const summary = document.createElement("textarea");
    summary.className = "finance-cell-input";
    summary.name = "summary";
    summary.rows = 2;
    summary.maxLength = 255;
    summary.value = line.summary || "";
    summary.disabled = !editable;
    summary.setAttribute("aria-label", "摘要");
    summary.addEventListener("input", () => {
      const rows = [...lineRows.children];
      const index = rows.indexOf(row);
      if (summary.value === ".." && index > 0) summary.value = rows[index - 1].querySelector("[name=summary]").value;
      else if (summary.value === "//" && index > 0) summary.value = rows[0].querySelector("[name=summary]").value;
      markDirty();
    });
    summary.addEventListener("focus", () => {
      const rows = [...lineRows.children];
      const index = rows.indexOf(row);
      if (editable && !summary.value && index > 0) {
        const previous = rows[index - 1].querySelector("[name=summary]").value;
        if (previous) { summary.value = previous; summary.select(); }
      }
    });
    summaryCell.append(summary);
    row.append(summaryCell);
    const accountInput = accountCell(row, line);
    const aux = auxBlock(row, line);
    const auxToggle = document.createElement("button");
    auxToggle.type = "button";
    auxToggle.className = "finance-aux-toggle";
    auxToggle.textContent = "＋辅助项";
    auxToggle.addEventListener("click", () => { row.dataset.auxOpen = "true"; refreshAccountExtras(row); aux.querySelector("select, input")?.focus(); });
    accountInput.closest("td").append(auxToggle, aux);
    amountCell(row, "debit", signedUnits(line.debit));
    amountCell(row, "credit", signedUnits(line.credit));
    const removeCell = document.createElement("td");
    removeCell.className = "finance-vline-remove";
    if (editable) {
      const remove = document.createElement("button");
      remove.type = "button";
      remove.className = "finance-icon-btn";
      remove.setAttribute("aria-label", "删除这一行");
      remove.tabIndex = -1;
      remove.textContent = "×";
      remove.addEventListener("click", () => {
        row.remove();
        while (lineRows.children.length < 2) addLine();
        markDirty();
        updateTotals();
      });
      removeCell.append(remove);
    }
    row.append(removeCell);
    row.addEventListener("keydown", event => {
      if (event.key !== "Enter" || event.isComposing || event.ctrlKey || event.metaKey || event.shiftKey) return;
      const target = event.target;
      if (!(target instanceof HTMLElement) || !target.matches("input, textarea, select")) return;
      event.preventDefault();
      moveNext(target);
    });
    lineRows.append(row);
    refreshAccountExtras(row);
    if (focus) summary.focus();
    return row;
  }
  const fieldsOf = () => [...lineRows.querySelectorAll("textarea, input, select")].filter(item => !item.disabled && !item.closest("[hidden]"));
  function moveNext(target) {
    const fields = fieldsOf();
    const index = fields.indexOf(target);
    if (target.name === "debit" && target.value) { // 借方已填：跳过同行贷方
      const row = target.closest("tr");
      const nextRow = row.nextElementSibling;
      if (nextRow) { nextRow.querySelector("[name=summary]").focus(); return; }
    }
    if (index >= 0 && index < fields.length - 1) { fields[index + 1].focus(); return; }
    if (editable) {
      const last = lineRows.lastElementChild;
      addLine({summary: last?.querySelector("[name=summary]").value || ""}, true);
      markDirty();
    }
  }
  function collectLines() {
    return [...lineRows.children].map(row => {
      const value = name => row.querySelector(`[name=${name}]`).value.trim();
      const party = value("party_id");
      const project = value("project_id");
      return {summary: value("summary"), account_code: row.querySelector("[name=account]").dataset.code || "",
        account_text: value("account"), party_id: party ? Number(party) : null, project_id: project ? Number(project) : null,
        waybill_no: value("waybill_no") || null,
        site_code: value("site_code") || null, business_line: value("business_line") || null,
        debit: value("debit"), credit: value("credit")};
    });
  }
  const usedLines = () => collectLines().filter(line => line.account_code || line.account_text || units(line.debit) || units(line.credit));
  function sums() {
    let debit = 0n;
    let credit = 0n;
    for (const line of collectLines()) { debit += units(line.debit) || 0n; credit += units(line.credit) || 0n; }
    return {debit, credit};
  }
  function updateTotals() {
    const {debit, credit} = sums();
    paintDigits(dialog.querySelector("[data-total-debit]"), debit);
    paintDigits(dialog.querySelector("[data-total-credit]"), credit);
    dialog.querySelector("[data-voucher-capital]").textContent = `合计：${debit === credit ? capital(debit) : `借 ${show(debit)} / 贷 ${show(credit)}`}`;
    balance.replaceChildren();
    const chip = document.createElement("span");
    if (debit === credit && debit > 0n) { chip.className = "finance-chip finance-chip--green"; chip.textContent = "借贷平衡"; }
    else if (debit === credit) { chip.className = "finance-chip finance-chip--neutral"; chip.textContent = "未填金额"; }
    else { chip.className = "finance-chip finance-chip--red"; chip.textContent = `借贷不平，差 ${show(debit > credit ? debit - credit : credit - debit)}`; }
    balance.append(chip);
  }
  function markDirty() { if (editable) dirty = true; updateTotals(); }
  form.posting_date.addEventListener("change", () => { markDirty(); [...lineRows.children].forEach(refreshAccountExtras); });
  form.attachment_count.addEventListener("input", markDirty);

  function body(post) {
    const lines = usedLines();
    const summary = lines.find(line => line.summary)?.summary || "";
    return {
      voucher_type: current?.voucher_type === "opening" ? "opening" : "manual",
      posting_date: form.posting_date.value,
      attachment_count: Math.max(0, Math.min(999, Number.parseInt(form.attachment_count.value || "0", 10) || 0)),
      summary, post,
      ...(staged.length?{scan_items:api.scanItems(staged)}:{}),
      lines: lines.map(({account_text: _text, ...line}) => line),
    };
  }
  function checkBeforeSave(post) {
    const lines = usedLines();
    if (!form.posting_date.value) return "请填写日期。";
    const unknown = lines.find(line => !line.account_code);
    if (unknown) return `科目“${unknown.account_text || "（空）"}”不是可用的末级科目，请从列表中选择。`;
    if (!post) return lines.length ? "" : "请至少填写一行分录。";
    if (lines.length < 2) return "凭证至少需要两行分录。";
    const missingAmount = lines.find(line => !units(line.debit) && !units(line.credit));
    if (missingAmount) return `科目 ${missingAmount.account_code} 没有填金额。`;
    const {debit, credit} = sums();
    if (debit !== credit) return `借贷不平：借方 ${show(debit)}，贷方 ${show(credit)}。可以先“存草稿”。`;
    for (const line of lines) {
      const account = accountIndex.get(line.account_code);
      if (account?.requires_party && !line.party_id) return `科目 ${accountText(line.account_code)} 必须选择往来单位。`;
      if (account?.requires_waybill && !line.waybill_no) return `科目 ${accountText(line.account_code)} 必须填写运单号。`;
      // 同服务端：必填网点/业务线/项目只管人工录的记账凭证（期初、结转等系统凭证不查）。
      if (transfer || current?.voucher_type === "opening" || current?.ref_type) continue;
      const required = api.requiredAux(account);
      const missing = [["requires_site", "site_code", "网点"], ["requires_business_line", "business_line", "业务线"],
        ["requires_project", "project_id", "项目"]].filter(([flag, field]) => required.has(flag) && !line[field]).map(([, , label]) => label);
      if (missing.length) return `第 ${lines.indexOf(line) + 1} 行科目 ${accountText(line.account_code)} 缺少${missing.join("、")}。`;
    }
    return "";
  }
  async function save(post) {
    const problem = checkBeforeSave(post);
    if (problem) { sayIn(problem); return null; }
    const payload = body(post);
    let saved;
    if (!current) saved = await send("/finance/vouchers", payload);
    else saved = await send(`/finance/vouchers/${current.id}`, {...payload, expected_revision: current.revision});
    dirty = false;
    afterChange("");
    return saved;
  }

  function actionButton(text, handler, className = "ghost-btn") {
    const item = document.createElement("button");
    item.type = "button";
    item.className = className;
    item.textContent = text;
    item.addEventListener("click", async () => {
      item.disabled = true;
      try { await handler(); } catch (error) { sayIn(error.message); } finally { item.disabled = false; }
    });
    return item;
  }
  const spacer = () => Object.assign(document.createElement("span"), {className: "finance-spacer"});
  const saveActions = {
    save: () => actionButton(current?.status === "submitted" ? "保存修改" : "保存", async () => {
      const saved = await save(true);
      if (saved) { await showVoucher(saved); sayIn(current.status === "submitted" ? "已保存，凭证已记入总账，等待审核。" : "草稿已保存。"); }
    }, "primary-btn"),
    saveNew: () => actionButton("保存并新增", async () => {
      const saved = await save(true);
      if (saved) { const date = form.posting_date.value; await showVoucher(null, {posting_date: date}); sayIn(`${saved.voucher_no} 已保存，可以录下一张。`); }
    }),
    savePrint: () => actionButton("保存并打印", async () => {
      const saved = await save(true);
      if (saved) { await showVoucher(saved); await printVouchers([saved]); }
    }),
    draft: () => actionButton("存草稿", async () => {
      const saved = await save(false);
      if (saved) { await showVoucher(saved); sayIn("草稿已保存，不进账。"); }
    }),
  };
  function renderActions() {
    const voucher = current;
    const items = [];
    if (transfer) {
      items.push(spacer(), actionButton("保存", async () => {
        const problem = checkBeforeSave(true);
        if (problem) { sayIn(problem); return; }
        const {voucher_type: _type, post: _post, ...payload} = body(true);
        const saved = await send("/finance/transfers/generate", {template_id: transfer.template_id, month: transfer.month,
          basis: transfer.basis, voucher: payload});
        const done = transfer.onSaved;
        transfer = null;
        dirty = false;
        afterChange("");
        await showVoucher(saved);
        sayIn("结转凭证已保存，等待审核。");
        done?.(saved);
      }, "primary-btn"));
      actionBar.replaceChildren(...items);
      return;
    }
    if (api.canManage && editable) items.push(actionButton("模板", openTemplates));
    if (api.canManage && voucher && voucher.editable && voucher.status !== "deleted") {
      items.push(actionButton("删除", async () => { if (await deleteVoucher(voucher)) { dirty = false; dialog.close(); } }, "ghost-btn ghost-btn--danger"));
    }
    if (api.canManage && voucher && voucher.status !== "deleted") items.push(actionButton("复制", () => copyVoucher(voucher)));
    items.push(spacer());
    if (voucher && canReview(voucher)) {
      const reviewed = isReviewed(voucher);
      items.push(actionButton(reviewed ? "取消审核" : "审核", async () => {
        if (!reviewed && dirty) { sayIn("有未保存的修改，请先保存再审核。"); return; }
        const result = await reviewIds([voucher.id], reviewed ? "unreview" : "review");
        if (!result) return;
        await showVoucher(await get(`/finance/vouchers/${voucher.id}`));
        if (result?.skipped.length) sayIn(result.skipped[0].reason);
      }));
    }
    if (voucher?.status === "submitted" && api.superAdmin) {
      items.push(actionButton("作废", async () => {
        const reason = await window.BoyiFeedback.prompt("作废这张凭证？凭证号保留，总账中写入反向分录，凭证显示为“已作废”。", {label: "作废原因", required: true, multiline: true, ok: "作废", tone: "danger"});
        if (!reason) return;
        await showVoucher(await send(`/finance/vouchers/${voucher.id}/cancel`, {expected_revision: voucher.revision, reason}));
        afterChange("凭证已作废。");
      }, "ghost-btn ghost-btn--danger"));
    }
    if (voucher?.status === "submitted" && api.canManage) {
      const flagged = Boolean(voucher.error_flagged_at);
      items.push(actionButton(flagged ? "取消标错" : "标错", async () => {
        let payload = {action: "clear", expected_revision: voucher.revision};
        if (!flagged) {
          const reason = await window.BoyiFeedback.prompt("把这张凭证标为有错？标错没处理的月份不能结账，改好后再取消标错。", {label: "错在哪里", required: true, multiline: true, ok: "标错"});
          if (!reason) return;
          payload = {action: "flag", reason, expected_revision: voucher.revision};
        }
        await showVoucher(await send(`/finance/vouchers/${voucher.id}/flag`, payload));
        afterChange(flagged ? "已取消标错。" : "已标错。");
      }));
    }
    if (api.canManage && editable) {
      if (!voucher || voucher.status === "draft") items.push(saveActions.draft());
      items.push(saveActions.savePrint(), saveActions.saveNew(), saveActions.save());
    } else if (voucher?.status === "submitted") {
      items.push(actionButton("打印", () => printVouchers([voucher])));
    }
    actionBar.replaceChildren(...items);
  }
  function renderPeople() {
    const voucher = current;
    const parts = [`制单人：${voucher?.created_by || "（保存时记为本人）"}`, `审核人：${voucher?.reviewed_by || "—"}`];
    if (voucher?.status === "cancelled") parts.push(`已于 ${voucher.cancelled_at} 由 ${voucher.cancelled_by} 作废：${voucher.cancel_reason}`);
    if (voucher?.error_flagged_at) parts.push(`${voucher.error_flagged_by} 于 ${voucher.error_flagged_at} 标错：${voucher.error_note}`);
    if (voucher?.status === "deleted") parts.push(`已于 ${voucher.deleted_at} 由 ${voucher.deleted_by} 删除`);
    people.textContent = parts.join("　　");
  }
  function navTargets() {
    const ids = listed.map(item => item.id);
    const index = current ? ids.indexOf(current.id) : -1;
    return {previous: index > 0 ? ids[index - 1] : null, next: index >= 0 && index < ids.length - 1 ? ids[index + 1] : null};
  }
  async function navigate(id) {
    if (!id) return;
    if (dirty && editable && !await ask("凭证有未保存的修改，放弃修改并切换？")) return;
    dirty = false;
    await openVoucher(id);
  }
  prevButton.addEventListener("click", () => navigate(navTargets().previous).catch(error => sayIn(error.message)));
  nextButton.addEventListener("click", () => navigate(navTargets().next).catch(error => sayIn(error.message)));

  async function showVoucher(voucher, preset = {}) {
    await Promise.all([api.loadAccounts(), api.loadParties(), api.loadProjects()]);
    if (!accountIndex.size) indexAccounts();
    current = voucher;
    staged=[];batchId="";stagedSummary.textContent="";
    transfer = preset.transfer || null;
    dialog.querySelector("[data-voucher-scanner]").hidden = !api.canManage || Boolean(transfer)
      || Boolean(voucher && (!canSeeDocs(voucher) || !["draft","submitted"].includes(voucher.status)));
    editable = api.canManage && (!voucher || Boolean(voucher.editable) && voucher.status !== "deleted");
    dirty = Boolean(transfer);
    stateSlot.replaceChildren(voucher ? stateChip(voucher) : Object.assign(document.createElement("span"), {className: "finance-chip finance-chip--neutral", textContent: "新凭证"}));
    numberSlot.textContent = voucher?.voucher_no ? voucher.voucher_no.split("-").pop() : (voucher ? "（草稿未编号）" : "保存后自动编号");
    numberSlot.title = voucher?.voucher_no || "";
    const originals = dialog.querySelector("[data-voucher-documents]");
    originals.hidden = !voucher || !canSeeDocs(voucher);
    originals.onclick = () => {
      if (dirty) { sayIn("请先保存当前分录，再核对原始单据。"); return; }
      api.openDocuments(voucher);
    };
    form.posting_date.value = voucher?.posting_date || preset.posting_date || api.periodDate();
    form.attachment_count.value = String(voucher?.attachment_count ?? preset.attachment_count ?? 0);
    [form.posting_date, form.attachment_count].forEach(field => { field.disabled = !editable; });
    if (transfer) form.posting_date.disabled = true; // 结转凭证日期固定为月末（同好会计）
    form.posting_date.dispatchEvent(new Event("boyi:sync"));
    dialog.querySelector("[data-voucher-keyhint]").hidden = !editable;
    lineRows.replaceChildren();
    const lines = voucher?.lines?.length ? voucher.lines : preset.lines || [];
    lines.forEach(line => addLine(line));
    while (editable && lineRows.children.length < MIN_ROWS) addLine();
    updateTotals();
    renderPeople();
    renderActions();
    const {previous, next} = navTargets();
    prevButton.disabled = !previous;
    nextButton.disabled = !next;
    sayIn("");
    if (!dialog.open) dialog.showModal();
    if (editable && !voucher) lineRows.querySelector("[name=summary]")?.focus();
  }
  async function openVoucher(id) {
    await showVoucher(await get(`/finance/vouchers/${id}`));
  }
  function copyVoucher(voucher) {
    const lines = (voucher.lines || []).map(({line_no: _no, source_line_id: _source, ...line}) => line);
    return showVoucher(null, {posting_date: api.periodDate(), attachment_count: 0, lines});
  }
  api.openVoucher = openVoucher;
  // 期末结转“生成凭证”：带出测算结果，人可改分录后保存；关闭不保存（同好会计“编辑凭证”）。
  api.openTransferVoucher = ({templateId, month, basis, postingDate, summary, lines, onSaved}) => showVoucher(null, {
    posting_date: postingDate, lines: lines.map(line => ({...line, summary: line.summary || summary})),
    transfer: {template_id: templateId, month, basis, onSaved},
  });
  $("[data-voucher-new]")?.addEventListener("click", () => showVoucher(null).catch(error => notify(error.message)));
  dialog.addEventListener("keydown", event => {
    if (!(event.ctrlKey || event.metaKey) || !editable || !api.canManage) return;
    if (event.key === "s" || event.key === "S") {
      event.preventDefault();
      actionBar.querySelector(".primary-btn")?.click();
    } else if (event.key === "Enter") {
      event.preventDefault();
      [...actionBar.querySelectorAll("button")].find(item => item.textContent === "保存并新增")?.click();
    }
  });

  // ---------- templates ----------
  const templateDialog = main.querySelector("[data-template-dialog]");
  const templateList = templateDialog.querySelector("[data-template-list]");
  const templateMessage = templateDialog.querySelector("[data-template-message]");
  templateDialog.querySelectorAll("[data-dialog-close]").forEach(item => item.addEventListener("click", () => templateDialog.close()));
  async function openTemplates() {
    templateMessage.textContent = "";
    const templates = await get("/finance/voucher-templates");
    const saveRow = document.createElement("li");
    saveRow.className = "finance-template-save";
    const name = document.createElement("input");
    name.className = "review-input";
    name.maxLength = 64;
    name.placeholder = "模板名称";
    name.setAttribute("aria-label", "模板名称");
    const saveButton = document.createElement("button");
    saveButton.type = "button";
    saveButton.className = "ghost-btn";
    saveButton.textContent = "把当前凭证存为模板";
    saveButton.addEventListener("click", async () => {
      const lines = usedLines().map(({account_text: _text, ...line}) => line);
      if (!name.value.trim() || !lines.length) { templateMessage.textContent = "请填写模板名称，并至少有一行分录。"; return; }
      try {
        const result = await send("/finance/voucher-templates", {name: name.value.trim(), summary: lines[0].summary,
          attachment_count: Number.parseInt(form.attachment_count.value || "0", 10) || 0, lines});
        templateMessage.textContent = result.replaced ? "已覆盖同名模板。" : "模板已保存。";
        await openTemplates();
      } catch (error) { templateMessage.textContent = error.message; }
    });
    saveRow.append(name, saveButton);
    const items = templates.map(template => {
      const item = document.createElement("li");
      item.className = "finance-template-item";
      const title = document.createElement("strong");
      title.textContent = template.name;
      const detail = document.createElement("span");
      detail.className = "finance-muted";
      detail.textContent = template.lines.map(line => `${line.account_code ? accountText(line.account_code) : "（未选科目）"}${line.debit ? ` 借 ${money(line.debit)}` : ""}${line.credit ? ` 贷 ${money(line.credit)}` : ""}`).join("；");
      const use = document.createElement("button");
      use.type = "button";
      use.className = "ghost-btn";
      use.textContent = "使用";
      use.addEventListener("click", () => {
        lineRows.replaceChildren();
        template.lines.forEach(line => addLine(line));
        while (lineRows.children.length < MIN_ROWS) addLine();
        if (template.attachment_count) form.attachment_count.value = String(template.attachment_count);
        markDirty();
        templateDialog.close();
        lineRows.querySelector("[name=debit]:not(:disabled)")?.focus();
      });
      const remove = document.createElement("button");
      remove.type = "button";
      remove.className = "ghost-btn ghost-btn--danger";
      remove.textContent = "删除";
      remove.addEventListener("click", async () => {
        if (!await ask(`删除模板“${template.name}”？`)) return;
        try { await send(`/finance/voucher-templates/${template.id}/delete`, {}); await openTemplates(); }
        catch (error) { templateMessage.textContent = error.message; }
      });
      const buttons = document.createElement("span");
      buttons.className = "finance-template-buttons";
      buttons.append(use, remove);
      item.append(title, detail, buttons);
      return item;
    });
    if (!items.length) items.push(Object.assign(document.createElement("li"), {className: "finance-empty", textContent: "还没有模板。"}));
    templateList.replaceChildren(saveRow, ...items);
    if (!templateDialog.open) templateDialog.showModal();
  }

  // ---------- printing: A4 portrait, two vouchers per page ----------
  const PDF = {pageW: 595.28, pageH: 841.89, scale: 2};
  const PW = Math.round(PDF.pageW * PDF.scale);
  const PH = Math.round(PDF.pageH * PDF.scale);
  const PRINT_FONT = '"Inter", "Source Han Sans SC UI", "Source Han Sans SC Common", "Source Han Sans SC", sans-serif';
  const LINES_PER_HALF = 6;
  const pfont = (size, bold) => `${bold ? 700 : 400} ${size}px ${PRINT_FONT}`;
  function fitText(ctx, text, width) {
    let value = String(text || "");
    if (ctx.measureText(value).width <= width) return value;
    while (value && ctx.measureText(`${value}…`).width > width) value = value.slice(0, -1);
    return `${value}…`;
  }
  function chunksOf(voucher) {
    const lines = voucher.lines || [];
    const parts = [];
    for (let start = 0; start < Math.max(lines.length, 1); start += LINES_PER_HALF) parts.push(lines.slice(start, start + LINES_PER_HALF));
    return parts.map((part, index) => ({voucher, lines: part, index, count: parts.length}));
  }
  function drawHalf(ctx, chunk, top) {
    const {voucher} = chunk;
    const left = 80;
    const right = PW - 80;
    const width = right - left;
    ctx.fillStyle = "#000000";
    ctx.textBaseline = "middle";
    ctx.textAlign = "center";
    ctx.font = pfont(38, true);
    ctx.fillText("记 账 凭 证", PW / 2, top + 36);
    ctx.save();
    ctx.font=pfont(20,false);
    ctx.textAlign="left";
    ctx.fillText(root.dataset.company || "",left,top+36,width*0.32);
    ctx.restore();
    ctx.fillRect(PW / 2 - 130, top + 62, 260, 3);
    ctx.fillRect(PW / 2 - 130, top + 70, 260, 3);
    ctx.font = pfont(22, false);
    const [year, month, day] = voucher.posting_date.split("-");
    ctx.textAlign = "left";
    ctx.fillText(`日期：${year}年${month}月${day}日`, left, top + 108);
    ctx.textAlign = "center";
    ctx.fillText(`凭证号：${voucher.voucher_no || "（草稿）"}${chunk.count > 1 ? `（${chunk.index + 1}/${chunk.count}）` : ""}`, PW / 2, top + 108);
    ctx.textAlign = "right";
    ctx.fillText(`附单据 ${voucher.attachment_count || 0} 张`, right, top + 108);
    const columns = [0.26, 0.42, 0.16, 0.16].map(part => part * width);
    const xs = columns.reduce((list, size) => [...list, list[list.length - 1] + size], [left]);
    const tableTop = top + 132;
    const headH = 46;
    const rowH = 44;
    const rows = LINES_PER_HALF;
    const tableH = headH + rows * rowH + rowH;
    ctx.fillStyle = "#f2f3f5";
    ctx.fillRect(left, tableTop, width, headH);
    ctx.fillStyle = "#000000";
    ctx.font = pfont(22, true);
    ctx.textAlign = "left";
    ["摘要", "会计科目", "借方金额", "贷方金额"].forEach((label, index) => ctx.fillText(label, xs[index] + 12, tableTop + headH / 2));
    ctx.font = pfont(21, false);
    chunk.lines.forEach((line, index) => {
      const y = tableTop + headH + index * rowH + rowH / 2;
      ctx.textAlign = "left";
      ctx.fillText(fitText(ctx, line.summary, columns[0] - 24), xs[0] + 12, y);
      const extra = [line.party_name, line.waybill_no].filter(Boolean).join(" / ");
      const account = `${line.account_code} ${accountIndex.get(line.account_code)?.fullName || line.account_name || ""}${extra ? `（${extra}）` : ""}`;
      ctx.fillText(fitText(ctx, account, columns[1] - 24), xs[1] + 12, y);
      ctx.textAlign = "right";
      if (units(line.debit)) ctx.fillText(money(line.debit), xs[3] - 12, y);
      if (units(line.credit)) ctx.fillText(money(line.credit), xs[4] - 12, y);
    });
    const totalY = tableTop + headH + rows * rowH + rowH / 2;
    const last = chunk.index === chunk.count - 1;
    ctx.textAlign = "left";
    ctx.font = pfont(21, true);
    ctx.fillText(last ? fitText(ctx, `合计：${capital(units(voucher.total_debit) || 0n)}`, columns[0] + columns[1] - 24) : "（接下页）", xs[0] + 12, totalY);
    ctx.textAlign = "right";
    if (last) { ctx.fillText(money(voucher.total_debit), xs[3] - 12, totalY); ctx.fillText(money(voucher.total_credit), xs[4] - 12, totalY); }
    ctx.strokeStyle = "#000000";
    ctx.lineWidth = 2;
    ctx.strokeRect(left, tableTop, width, tableH);
    for (let index = 0; index <= rows + 1; index += 1) {
      const y = tableTop + headH + index * rowH;
      ctx.beginPath(); ctx.moveTo(left, y); ctx.lineTo(right, y); ctx.stroke();
    }
    xs.slice(1, -1).forEach((x, index) => {
      ctx.beginPath(); ctx.moveTo(x, tableTop); ctx.lineTo(x, tableTop + tableH - (index < 1 ? rowH : 0)); ctx.stroke();
    });
    const signY = tableTop + tableH + 34;
    ctx.font = pfont(21, false);
    ctx.textAlign = "left";
    [["记账：", ""], ["审核：", voucher.reviewed_by || ""], ["出纳：", ""], ["制单：", voucher.created_by || ""]].forEach(([label, name], index) => {
      ctx.fillText(`${label}${name}`, left + index * (width / 4), signY);
    });
  }
  async function printVouchers(vouchers) {
    const list = vouchers.filter(Boolean);
    if (!list.length) { notify("请选择已记账的凭证打印（草稿、已删除的凭证不打印）。"); return; }
    if (!window.BoyiTablePdf?.fromImages) throw new Error("打印组件没有加载，请刷新页面后重试。");
    const full = await Promise.all(list.map(item => (item.lines ? item : get(`/finance/vouchers/${item.id}`))));
    if (!accountIndex.size) { await api.loadAccounts(); indexAccounts(); }
    const chunks = full.flatMap(chunksOf);
    if (document.fonts?.load) {
      const sample = `记账凭证日期年月日凭证号附单据张摘要会计科目借方金额贷方金额合计审核出纳制单接下页零壹贰叁肆伍陆柒捌玖拾佰仟万亿元角分整0123456789,.：（）/…${chunks.map(chunk => chunk.lines.map(line => line.summary + line.account_name + (line.party_name || "")).join("")).join("")}`;
      await Promise.all(['"Source Han Sans SC UI"', '"Source Han Sans SC Common"', '"Source Han Sans SC"', '"Inter"'].flatMap(family =>
        [400, 700].map(weight => document.fonts.load(`${weight} 20px ${family}`, sample).catch(() => []))));
    }
    const canvas = document.createElement("canvas");
    canvas.width = PW;
    canvas.height = PH;
    const ctx = canvas.getContext("2d");
    const images = [];
    for (let start = 0; start < chunks.length; start += 2) {
      ctx.fillStyle = "#ffffff";
      ctx.fillRect(0, 0, PW, PH);
      drawHalf(ctx, chunks[start], 60);
      ctx.strokeStyle = "#999999";
      ctx.lineWidth = 1;
      ctx.setLineDash([8, 8]);
      ctx.beginPath(); ctx.moveTo(40, PH / 2); ctx.lineTo(PW - 40, PH / 2); ctx.stroke();
      ctx.setLineDash([]);
      if (chunks[start + 1]) drawHalf(ctx, chunks[start + 1], PH / 2 + 60);
      const url = canvas.toDataURL("image/jpeg", 0.92);
      images.push(Uint8Array.from(atob(url.slice(url.indexOf(",") + 1)), char => char.charCodeAt(0)));
    }
    const blob = window.BoyiTablePdf.fromImages(images, {pageW: PDF.pageW, pageH: PDF.pageH, width: PW, height: PH});
    const href = URL.createObjectURL(blob);
    const name = list.length === 1 ? `记账凭证-${list[0].voucher_no}.pdf` : `记账凭证-${list.length}张.pdf`;
    const link = document.createElement("a");
    link.href = href;
    link.download = name;
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(href), 60000);
    window.BoyiFeedback?.toast?.(`已生成 ${name}（A4 一页两张），打开后打印。`);
    root.dataset.lastPrintPages = String(images.length);
    return blob;
  }
  api.printVouchers = printVouchers;

  // ---------- 期初余额 ----------
  const openingRows = $("[data-opening-rows]");
  const openingHead = $("[data-opening-head]");
  const openingTrial = $("[data-opening-trial]");
  const openingNote = $("[data-opening-note]");
  const openingMonth = $("[data-opening-month]");
  const openingSave = $("[data-opening-save]");
  const rootButtons = [...root.querySelectorAll("[data-opening-roots] [data-root]")];
  let opening = null;
  let openingRoot = "asset";
  let openingValues = new Map(); // `${code}|${party}` -> {balance, ytd_debit, ytd_credit} as BigInt
  const keyOf = (code, party) => `${code}|${party || ""}`;
  const leafRows = code => [...openingValues.entries()].filter(([key]) => key.startsWith(`${code}|`)).map(([, value]) => value);
  const accountsByCode = () => accountIndex;
  function descendantsLeaves(code) {
    return [...accountsByCode().values()].filter(item => !item.is_group && (item.code === code || item.code.startsWith(code)) && item.code.length >= code.length);
  }
  function totalsFor(account) {
    const totals = {balance: 0n, ytd_debit: 0n, ytd_credit: 0n};
    for (const leaf of descendantsLeaves(account.code)) {
      const sign = leaf.normal_balance === account.normal_balance ? 1n : -1n;
      for (const value of leafRows(leaf.code)) {
        totals.balance += sign * value.balance;
        totals.ytd_debit += value.ytd_debit;
        totals.ytd_credit += value.ytd_credit;
      }
    }
    return totals;
  }
  const yearStart = (account, totals) => (account.normal_balance === "debit"
    ? totals.balance - totals.ytd_debit + totals.ytd_credit : totals.balance + totals.ytd_debit - totals.ytd_credit);
  function openingTrialResult() {
    let debit = 0n; let credit = 0n; let ytdDebit = 0n; let ytdCredit = 0n;
    for (const [key, value] of openingValues.entries()) {
      const account = accountIndex.get(key.split("|")[0]);
      if (!account) continue;
      const net = account.normal_balance === "debit" ? value.balance : -value.balance;
      if (net > 0n) debit += net; else credit -= net;
      ytdDebit += value.ytd_debit;
      ytdCredit += value.ytd_credit;
    }
    return {debit, credit, ytdDebit, ytdCredit};
  }
  function renderTrial() {
    const result = openingTrialResult();
    const part = (label, left, rightValue) => {
      const span = document.createElement("span");
      const ok = left === rightValue;
      span.textContent = `${label} 借 ${show(left)} ${ok ? "=" : "≠"} 贷 ${show(rightValue)} `;
      const chip = document.createElement("span");
      chip.className = `finance-chip finance-chip--${ok ? "green" : "red"}`;
      chip.textContent = ok ? "平衡" : `差 ${show(left > rightValue ? left - rightValue : rightValue - left)}`;
      span.append(chip);
      return span;
    };
    const items = [Object.assign(document.createElement("strong"), {textContent: "试算平衡："}), part("期初", result.debit, result.credit)];
    if (opening?.has_ytd) items.push(part("本年累计", result.ytdDebit, result.ytdCredit));
    openingTrial.replaceChildren(...items);
  }
  const openingEditable = () => api.canManage && Boolean(opening?.editable);
  function amountInput(code, party, field, value, label) {
    const input = document.createElement("input");
    input.className = "review-input finance-opening-input";
    input.inputMode = "decimal";
    input.autocomplete = "off";
    input.value = value ? inputText(value) : "";
    input.disabled = !openingEditable();
    input.setAttribute("aria-label", label);
    input.addEventListener("change", () => {
      const parsed = signedUnits(input.value);
      if (parsed === null || (field !== "balance" && parsed < 0n)) { input.setAttribute("aria-invalid", "true"); notify(`${label}：请填写数字${field === "balance" ? "（余额在相反方向填负数）" : ""}。`); return; }
      input.removeAttribute("aria-invalid");
      const key = keyOf(code, party);
      const entry = openingValues.get(key) || {balance: 0n, ytd_debit: 0n, ytd_credit: 0n};
      entry[field] = parsed;
      openingValues.set(key, entry);
      input.value = parsed ? inputText(parsed) : "";
      refreshComputed();
    });
    return input;
  }
  function openingColumns() {
    const columns = ["科目编码", "科目名称", "方向", "期初余额"];
    if (opening?.has_ytd) columns.push("本年累计借方", "本年累计贷方", "年初余额");
    return columns;
  }
  function renderOpening() {
    rootButtons.forEach(item => item.setAttribute("aria-pressed", String(item.dataset.root === openingRoot)));
    openingHead.replaceChildren(...openingColumns().map(text => Object.assign(document.createElement("th"), {scope: "col", textContent: text})));
    const list = [...accountIndex.values()].filter(item => item.root_type === openingRoot && (item.is_active || totalsFor(item).balance))
      .sort((a, b) => a.code.localeCompare(b.code));
    const profitLoss = openingRoot === "profit_loss";
    openingRows.replaceChildren(...list.map(account => {
      const row = document.createElement("tr");
      row.dataset.code = account.code;
      row.className = account.is_group ? "finance-opening-group" : "";
      cell(row, account.code);
      const name = cell(row, "");
      name.style.paddingInlineStart = `${12 + ((account.code.length - 4) / 2) * 16}px`;
      name.textContent = account.name;
      cell(row, account.normal_balance === "debit" ? "借" : "贷");
      const totals = totalsFor(account);
      const fields = [["balance", "期初余额"]];
      if (opening?.has_ytd) fields.push(["ytd_debit", "本年累计借方"], ["ytd_credit", "本年累计贷方"]);
      const direct = !account.is_group && !account.requires_party;
      for (const [field, label] of fields) {
        const td = document.createElement("td");
        td.dataset.field = field;
        if (direct && !(profitLoss && field === "balance")) {
          td.className = "finance-opening-in";
          const value = openingValues.get(keyOf(account.code))?.[field] || 0n;
          td.append(amountInput(account.code, null, field, value, `${account.code} ${account.name} ${label}`));
        } else {
          td.className = "num finance-opening-calc";
          td.textContent = profitLoss && field === "balance" ? "—" : show(totals[field]);
        }
        row.append(td);
      }
      if (opening?.has_ytd) {
        const td = document.createElement("td");
        td.dataset.field = "year_start";
        td.className = "num finance-opening-calc";
        td.textContent = profitLoss ? "—" : show(yearStart(account, totals));
        row.append(td);
      }
      if (!account.is_group && account.requires_party) {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "finance-link finance-opening-party";
        button.textContent = openingEditable() ? "按往来单位录 ›" : "按往来单位查看 ›";
        button.addEventListener("click", () => openPartyRows(account));
        name.append(" ", button);
      }
      return row;
    }));
    renderTrial();
  }
  function refreshComputed() {
    for (const row of openingRows.querySelectorAll("tr[data-code]")) {
      const account = accountIndex.get(row.dataset.code);
      const totals = totalsFor(account);
      const profitLoss = account.root_type === "profit_loss";
      row.querySelectorAll("td.finance-opening-calc").forEach(td => {
        const field = td.dataset.field;
        if (profitLoss && (field === "balance" || field === "year_start")) return;
        td.textContent = show(field === "year_start" ? yearStart(account, totals) : totals[field]);
      });
    }
    renderTrial();
  }
  rootButtons.forEach(item => item.addEventListener("click", () => { openingRoot = item.dataset.root; renderOpening(); }));

  const partyDialog = main.querySelector("[data-opening-party-dialog]");
  const partyRows = partyDialog.querySelector("[data-opening-party-rows]");
  partyDialog.querySelectorAll("[data-dialog-close]").forEach(item => item.addEventListener("click", () => partyDialog.close()));
  let partyAccount = null;
  function partyRow(entry = {}) {
    const row = document.createElement("tr");
    const select = document.createElement("select");
    select.className = "review-input";
    select.setAttribute("aria-label", "往来单位");
    select.disabled = !openingEditable();
    select.add(new Option("选择往来单位", ""));
    (api.parties() || []).filter(item => item.is_active || item.id === entry.party_id)
      .forEach(item => select.add(new Option(api.partyLabel(item), String(item.id))));
    select.value = entry.party_id ? String(entry.party_id) : "";
    select.dataset.field = "party";
    const first = document.createElement("td");
    first.append(select);
    row.append(first);
    const fields = [["balance", "期初余额"]];
    if (opening?.has_ytd) fields.push(["ytd_debit", "本年累计借方"], ["ytd_credit", "本年累计贷方"]);
    for (const [field, label] of fields) {
      const td = document.createElement("td");
      const input = document.createElement("input");
      input.className = "review-input finance-opening-input";
      input.inputMode = "decimal";
      input.dataset.field = field;
      input.setAttribute("aria-label", label);
      input.disabled = !openingEditable();
      input.value = entry[field] ? inputText(entry[field]) : "";
      td.append(input);
      row.append(td);
    }
    const remove = document.createElement("td");
    if (openingEditable()) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "ghost-btn ghost-btn--danger";
      button.textContent = "删除";
      button.addEventListener("click", () => row.remove());
      remove.append(button);
    }
    row.append(remove);
    partyRows.append(row);
  }
  function openPartyRows(account) {
    partyAccount = account;
    partyDialog.querySelector("[data-opening-party-title]").textContent = `${account.code} ${account.fullName}：按往来单位录入`;
    const head = ["往来单位", "期初余额", ...(opening?.has_ytd ? ["本年累计借方", "本年累计贷方"] : [])];
    const actionHead = Object.assign(document.createElement("th"), {scope: "col"});
    actionHead.append(Object.assign(document.createElement("span"), {className: "sr-only", textContent: "操作"}));
    partyDialog.querySelector("[data-opening-party-head]").replaceChildren(...head.map(text => Object.assign(document.createElement("th"), {scope: "col", textContent: text})), actionHead);
    partyRows.replaceChildren();
    for (const [key, value] of openingValues.entries()) {
      const [code, party] = key.split("|");
      if (code === account.code && party) partyRow({party_id: Number(party), ...value});
    }
    if (!partyRows.children.length && openingEditable()) partyRow();
    partyDialog.querySelector("[data-opening-party-add]").hidden = !openingEditable();
    partyDialog.showModal();
  }
  partyDialog.querySelector("[data-opening-party-add]").addEventListener("click", () => partyRow());
  partyDialog.querySelector("[data-opening-party-done]").addEventListener("click", () => {
    if (!openingEditable()) { partyDialog.close(); return; }
    const entries = new Map();
    for (const row of partyRows.children) {
      const party = row.querySelector("[data-field=party]").value;
      const values = {};
      let bad = false;
      row.querySelectorAll("input[data-field]").forEach(input => {
        const parsed = signedUnits(input.value);
        if (parsed === null || (input.dataset.field !== "balance" && parsed < 0n)) bad = true;
        values[input.dataset.field] = parsed || 0n;
      });
      const entry = {balance: values.balance || 0n, ytd_debit: values.ytd_debit || 0n, ytd_credit: values.ytd_credit || 0n};
      if (bad) { notify("金额请填写数字（余额在相反方向填负数）。"); return; }
      if (!entry.balance && !entry.ytd_debit && !entry.ytd_credit) continue;
      if (!party) { notify("填了金额的行请选择往来单位。"); return; }
      if (entries.has(party)) { notify("同一个往来单位只能录一行。"); return; }
      entries.set(party, entry);
    }
    for (const key of [...openingValues.keys()]) if (key.startsWith(`${partyAccount.code}|`)) openingValues.delete(key);
    for (const [party, entry] of entries) openingValues.set(keyOf(partyAccount.code, party), entry);
    partyDialog.close();
    refreshComputed();
  });

  function fillOpening(rows) {
    openingValues = new Map();
    for (const row of rows) {
      openingValues.set(keyOf(row.account_code, row.party_id), {
        balance: signedUnits(row.balance) || 0n, ytd_debit: units(row.ytd_debit) || 0n, ytd_credit: units(row.ytd_credit) || 0n});
    }
  }
  loaders.opening = async () => {
    await Promise.all([api.loadAccounts(true), api.loadParties()]);
    indexAccounts();
    opening = await get("/finance/opening-balances");
    openingMonth.textContent = opening.start_month || "未设定";
    fillOpening(opening.rows);
    let note = "";
    if (!opening.start_month) note = "请先在“设置”中设定总账启用月。";
    else if (!opening.editable) note = `启用月 ${opening.start_month} 已封账，期初余额只能查看。`;
    else if (!opening.has_ytd) note = "启用月是 1 月，不需要填本年累计。";
    else note = `年中启用：本年累计填 ${opening.start_month.slice(0, 4)} 年 1 月至启用前一个月的发生额。`;
    if (opening.voucher) note += ` 期初凭证 ${opening.voucher.voucher_no}（${opening.voucher.reviewed ? `已审核 · ${opening.voucher.reviewed_by}` : "未审核"}）。`;
    openingNote.textContent = note;
    if (openingSave) openingSave.disabled = !openingEditable();
    const importInput = $("[data-opening-import]");
    if (importInput) importInput.disabled = !openingEditable();
    renderOpening();
  };
  openingSave?.addEventListener("click", async () => {
    const rows = [...openingValues.entries()].filter(([, value]) => value.balance || value.ytd_debit || value.ytd_credit).map(([key, value]) => {
      const [code, party] = key.split("|");
      return {account_code: code, party_id: party ? Number(party) : null, balance: unitText(value.balance),
        ytd_debit: unitText(value.ytd_debit), ytd_credit: unitText(value.ytd_credit)};
    });
    window.BoyiFeedback?.buttonBusy?.(openingSave, true);
    try {
      const result = await send("/finance/opening-balances", {rows});
      await loaders.opening();
      const text = result.trial.opening_balanced
        ? `期初余额已保存（${result.count} 行），期初凭证已记入总账，等待审核。`
        : `期初余额已保存（${result.count} 行），但试算不平衡，暂不生成期初凭证；平衡后再保存。`;
      result.trial.balanced ? (window.BoyiFeedback?.toast?.(text) ?? say(text)) : notify(text);
    } catch (error) { notify(error.message); }
    finally { window.BoyiFeedback?.buttonBusy?.(openingSave, false); }
  });
  $("[data-opening-import]")?.addEventListener("change", async event => {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    try {
      const response = await api.request("/finance/opening-balances/import", {
        method: "POST", credentials: "same-origin", body: file,
        headers: {"Content-Type": "application/octet-stream", "X-Requested-With": "XMLHttpRequest", "X-Browser-Request-UUID": crypto.randomUUID()},
      });
      const payload = await response.json().catch(() => ({}));
      if (!response.ok || !payload.ok) throw new Error(payload.message || "导入失败。");
      fillOpening(payload.data.rows);
      renderOpening();
      const errors = payload.data.errors || [];
      const text = `已读入 ${payload.data.rows.length} 行，核对后点“保存”才生效。${errors.length ? `有 ${errors.length} 行没有读入：${errors.slice(0, 5).join("；")}` : ""}`;
      errors.length ? notify(text) : (window.BoyiFeedback?.toast?.(text) ?? say(text));
    } catch (error) { notify(error.message); }
  });

  // finance.js 先于本文件激活第一个页签；若当时已打开的是这里的页签，补读一次。
  for (const name of ["vouchers", "opening"]) {
    if (loaded.has(name) && !root.querySelector(`[data-panel="${name}"]`).hidden) loaders[name]().catch(error => notify(error.message));
  }
})();
