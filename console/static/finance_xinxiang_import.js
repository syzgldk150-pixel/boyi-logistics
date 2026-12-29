// 账单和凭证金额始终来自服务端。页面只选择账套内的入账科目和复核范围。
(() => {
  "use strict";
  const main = document.querySelector(".main-content:not([hidden])") || document;
  const root = main.querySelector("[data-finance-ledger]");
  const api = root?.financeApi;
  if (!api || api.showXinxiang) return;
  const endpoint = "/finance/imports/xinxiang";
  const modes = {new:"首次入账", delta:"补扣与退款"};
  const labels = {...modes, pending:"待核实", posted:"已入账"};
  const {get, send, money, exactMoney} = api;

  api.showXinxiang = async (ui, host, toolbar, context) => {
    const {el, bar, control, action, note, modal, table, state, month, accounting, allocating, pair, disclosure} = ui;
    const {active, paginate, edit, busy, discardImport} = context;
    const list = await get(endpoint + "?month=" + month.value);
    if (!active()) return;
    toolbar.classList.add("xx-source-bar");
    const choices = control("结账期间", {"":"请选择结账单"}, "");
    for (const bill of list.items) {
      choices.add(new Option("#" + bill.id + "　" + bill.date_from + " 至 " + bill.date_to + " · " +
        bill.summary.orders + " 票 · " + (bill.origin === "excel" ? "Excel" : "系统"), bill.id));
    }
    const chosen = state.xinxiangId || (list.items.length === 1 ? String(list.items[0].id) : "");
    choices.value = chosen;
    state.xinxiangId = choices.value;
    const reload = async (id = state.xinxiangId) => {
      if (!active() || !await discardImport()) return;
      state.xinxiangId = String(id);
      state.page = 1;
      await ui.refreshImports();
    };
    choices.onchange = () => {
      const target = choices.value;
      choices.value = state.xinxiangId;
      reload(target).catch(error => api.say(error.message));
    };
    const current = list.items.find(b => String(b.id) === choices.value);
    const yunda = new URL("/modules/finance/yunda-bills", location.origin);
    if (current) yunda.search = new URLSearchParams({book_id:ui.book().id, xinxiang_id:current.id,
      account_id:current.account, start:current.date_from, end:current.date_to});
    toolbar.append(choices.wrap);
    const pull = action("重新拉取实扣", async () => {
      if (!current || !active() || !await discardImport() || !active()) return;
      busy(true);
      try {
        const result = await send(endpoint + "/refresh", {id:current.id});
        if (!active()) return;
        if (result.id !== current.id) throw new Error("结账单不一致，请重新读取。");
      } finally {
        busy(false);
      }
      if (active()) await ui.refreshImports();
    });
    if (current) toolbar.append(allocating() ? pull : action("刷新", () => reload()));
    toolbar.append(action("去新湘对账", () => api.leaveFor("/modules/finance/xinxiang", "查看新湘对账")));
    if (current) toolbar.append(action("查看韵达明细", () => api.leaveFor(yunda.href, "查看韵达对账单")));
    if (allocating()) toolbar.append(action("Excel 补录", () => upload(list.accounts)));
    host.replaceChildren(toolbar);
    if (!choices.value) {
      host.append(note(chosen ? "本期找不到所选结账单，请核对账套和会计期间。" : list.items.length ?
        "选择本期已导入的结账单，核对实扣或查看原凭证。" : "本期没有新湘结账单。可从新湘对账导入，或补录原始 Excel。"));
      return;
    }

    async function upload(accounts) {
      if (!await discardImport()) return;
      const account = control("韵达业务账号", {"":"请选择账号"}, "");
      for (const id of accounts) account.add(new Option(id, id));
      if (accounts.length === 1) account.value = accounts[0];
      const file = control("原始结账单", null, null, "file");
      file.accept = ".xlsx";
      const target = ui.book();
      modal("Excel 补录新湘结账单", [account, file,
        note("选择新湘对账导出的 .xlsx 原表。导入到「" + target.name + "」后自动查韵达扣款和退款，确认后才记账。")],
      "核对并导入", async () => {
        const input = file.files[0];
        if (!account.value || !input) throw new Error("请选择韵达账号和原始结账单。");
        if (!/\.xlsx$/i.test(input.name) || !input.size || input.size > 10 * 1024 ** 2) {
          throw new Error("请选择 10 MB 以内的 .xlsx 文件。");
        }
        const response = await api.request(endpoint + "/excel", {method:"POST", body:input,
          headers:{"X-Yunda-Account":encodeURIComponent(account.value)}});
        const result = await response.json().catch(() => ({}));
        if (!response.ok || !result.ok) throw new Error(result.message || "未能读取 Excel，请核对文件和权限。");
        if (!active()) return;
        const source = result.data;
        if (!await window.boyiAsk("将 " + source.start + " 至 " + source.end + " 的 " + source.summary.orders +
          " 票导入「" + target.name + "」？录单口径合计 " + money(source.summary.total) + " 元，导入后自动匹配韵达实扣。",
          {ok:"导入待核对"})) return false;
        if (!active()) return;
        const staged = await send(endpoint, {preview_id:source.id, origin:"excel"});
        if (!active()) return;
        ui.useBusinessMonth(staged.end.slice(0, 7));
        state.xinxiangId = String(staged.id);
        state.page = 1;
        await ui.refreshImports();
      });
    }

    const detailUrl = endpoint + "?id=" + encodeURIComponent(choices.value);
    host.append(note("正在读取结账单和实扣明细…"));
    const bill = await get(detailUrl);
    if (!active()) return;
    if (String(bill.id) !== choices.value || bill.rows.length !== bill.summary.orders) {
      throw new Error("结账单与所选范围不符，请重新读取。");
    }
    const {counts, totals, sync} = bill;
    host.replaceChildren(toolbar);
    if (sync?.status === "running") {
      pull.disabled = true;
      const progress = note("正在按 " + bill.summary.orders + " 票运单号拉取韵达扣款和退款。可离开本页，稍后回来核对。");
      progress.setAttribute("role", "status");
      host.append(progress);
      async function follow() {
        let delay = 1200;
        while (active()) {
          await new Promise(resolve => setTimeout(resolve, delay));
          if (!active()) return;
          const result = await get(detailUrl + "&status=1");
          if (!active()) return;
          if (result.id !== bill.id || !result.sync) throw new Error("拉取状态不一致，请重新读取。");
          if (result.sync.status !== "running") return ui.refreshImports();
          delay = Math.min(5000, delay + 800);
        }
      }
      follow().catch(() => {
        if (active()) host.replaceChildren(toolbar, note("未能读取拉取进度，重新读取不会重复导入。"),
          action("重新读取", () => reload()));
      });
      return;
    }
    if (sync?.status === "failed") {
      const problem = note("实扣拉取未完成。" + sync.message + " 原有流水仅供查阅，本次不能记账。");
      problem.classList.add("finance-problem");
      problem.setAttribute("role", "alert");
      host.append(problem);
    } else if (sync?.status === "complete") {
      const stamp = sync.fetched_at ? " · " + sync.fetched_at : "";
      const result = sync.transactions ? "韵达返回 " + sync.transactions + " 笔扣退，匹配 " + sync.matched +
        " 票，本次新增 " + sync.added + " 笔" : sync.fetched_at ? "韵达未查到对应流水" : "没有可拉取的运单，请核对归属";
      host.append(note(result + stamp));
    }
    host.append(note("韵达账号 " + bill.account + " · 共 " + bill.summary.orders + " 票 · 录单口径合计 " +
      money(bill.summary.total) + " 元 · 首次入账 " + counts.new + " 票 · 补扣与退款 " + counts.delta +
      " 票 · 已入账 " + counts.posted + " 票 · 待核实 " + counts.pending + " 票"));
    for (const p of bill.postings) {
      host.append(note("关联凭证 " + p.voucher_no + " · 结账单 #" + p.statement_id + " · " + modes[p.mode] +
        " " + p.total.orders + " 票 · 整张凭证应收" + (p.mode === "delta" ? "调整" : "") + " " + money(p.total.total) + " 元"));
    }
    const form = el("div", null, "finance-stack xx-ledger");
    host.append(form);
    if (counts.pending && sync?.status !== "failed") {
      const warning = note("本次不含 " + counts.pending + " 票待核实运单。请按明细核对原因，核实后可重新拉取实扣。");
      warning.classList.add("finance-problem");
      host.append(warning);
    }
    const search = control("查询运单", null, "", "search");
    const status = control("核对状态", {"":"全部状态", ...labels}, "");
    const rows = el("div", null, "xx-rows");
    const renderRows = () => {
      rows.replaceChildren();
      const filtered = bill.rows.filter(r => (!status.value || r.status === status.value) &&
        (!search.value.trim() || r.number.includes(search.value.trim())));
      paginate(rows, filtered, (section, page) => {
        const add = table(section, ["运单号", "件数", "结算重量（kg）", "录单运费", "韵达实扣", "差额", "流水", "核对状态", "关联凭证"]);
        for (const row of page) {
          const vouchers = row.vouchers.map(v => action(v.voucher_no, () => api.openVoucher(v.id)));
          if (row.order_id) vouchers.push(action("普通开单 #" + row.order_id, () => api.leaveFor(
            "/modules/finance/orders?" + new URLSearchParams({book_id:ui.book().id, period:row.day.slice(0, 7),
              number:row.number}), "核对普通开单")));
          const charges = row.charges.map(f => pair(f.business_date + " · " + f.label + " " + exactMoney(f.amount) +
            " 元", (f.serial || f.line_key) + (f.xinxiang_posting_id ? " · 已入账" : "")));
          add(pair(row.number, row.day + " · " + row.picker), row.pieces, row.weight, exactMoney(row.recorded),
            row.actual === null ? "待核实" : exactMoney(row.actual), exactMoney(row.difference),
            charges.length ? disclosure(charges.length + " 笔", ...charges) : "—",
            pair(labels[row.status], row.reason || (row.status === "delta" ? "本次 " + exactMoney(row.outstanding) + " 元" : "")),
            vouchers.length ? vouchers : "—");
        }
      });
    };
    const filter = () => {state.page = 1; renderRows();};
    status.onchange = search.oninput = filter;
    const filters = bar(status.wrap, search.wrap);
    if (Object.keys(totals).length) filters.append(note("筛选只影响明细显示，按上方整批金额制证。"));
    host.append(filters, rows);
    renderRows();
    const groups = Object.keys(totals);
    if (!groups.length) {
      if (sync?.status !== "failed") {
        form.append(note(counts.pending ? "暂无可记账金额。实扣不明时不会采用录单价。" : "已全部入账，可在明细中查看关联凭证。"));
      }
      return;
    }
    const mode = control("本次处理", Object.fromEntries(groups.map(k => [k,
      k === "new" ? modes.new : modes.delta + " · 原凭证 " + totals[k].original_no])),
      totals.new ? "new" : groups[0]);
    const area = el("div", null, "finance-stack");
    if (groups.length > 1) form.append(bar(mode.wrap));
    form.append(area);
    const accountData = accounting() ? await Promise.all([api.loadAccounts(), api.loadParties(), api.loadProjects()]) : [];
    if (!active()) return;
    const [, parties, projects] = accountData;
    const unique = predicate => {
      const matches = parties.filter(p => p.is_active && predicate(p));
      return matches.length === 1 ? matches[0].id : null;
    };
    const showMode = () => {
      const kind = mode.value, first = kind === "new", total = totals[kind];
      area.replaceChildren();
      const report = el("dl", null, "finance-order-totals xx-ledger-amount");
      const metric = (label, value, detail) => {
        const group = el("div");
        group.append(el("dt", label), el("dd", value + " 元"), el("dd", detail, "finance-order-detail"));
        report.append(group);
      };
      metric(first ? "本次应收" : "应收调整", money(total.total), total.orders + " 票 · 整批合计");
      metric(first ? "运费实扣" : "新增流水净额", exactMoney(total.cost), first ? "已扣除退款" : "仅调整运费");
      if (first) {
        metric("主单成本", money(total.order_fee), total.orders + " 票 × " + bill.rates.order + " 元");
        metric("子单成本", money(total.piece_fee), total.pieces + " 件 × " + bill.rates.piece + " 元");
        metric("开单提成", total.weight_fee, total.weight + " kg × " + bill.rates.weight + " 元");
      }
      area.append(report);
      if (total.carry) area.append(note("包含前批舍入差额 " + total.carry + " 元，整张结账单合计保留两位小数。"));
      if (!first) area.append(note("本次只调整原凭证 " + total.original_no + " 的运费，面单和提成不重复收取。"));
      if (api.units(total.total) === 0n) {
        area.append(note("本次合计为 0.00 元，无需生成凭证。"));
        return;
      }
      if (!accounting()) return;
      const original = total.options;
      const account = (label, types, value) => {
        const accounts = api.postable().filter(a => types.includes(a.account_type));
        const options = Object.fromEntries(accounts.map(a => [a.code, api.accountLabel(a)]));
        return control(label, {"":"请选择科目", ...options}, value);
      };
      const standard = (code, name) => api.postable().some(a => a.code === code && a.name === name) ? code : "";
      const prepay = standard("112301", "平台预存");
      const customer = ui.partySelect("新湘往来单位", parties, original?.party_id ?? unique(p => p.name === "新湘"));
      const platform = ui.partySelect("平台往来单位", parties,
        original ? original.platform_party_id : unique(p => p.platform_code === "yunda"));
      const day = control("入账日期", null, first && bill.end.startsWith(month.value) ? bill.end : api.periodDate(), "date");
      const debit = account("应收科目", ["receivable"], original?.debit ?? standard("112201", "月结客户"));
      const credits = ["receivable", "fund", "other", "payable", "income"];
      const freight = account("运费对应科目", credits, original?.freight ?? prepay);
      // Main and sub labels are separately purchased. Do not assume they use the freight prepayment account.
      const materials = account("面单对应科目", [...credits, "cost", "expense"], "");
      const commission = account("提成收入科目", ["income"], "");
      const hasCommission = first && /[1-9]/.test(total.weight_fee);
      const fields = [day, customer, debit, platform, freight];
      if (first) fields.push(materials);
      if (hasCommission) fields.push(commission);
      const aux = [
        control("网点", null, ""), control("业务线", null, ""),
        control("项目", {"":"请选择项目", ...Object.fromEntries(projects.filter(p => p.is_active)
          .map(p => [p.id, api.projectLabel(p)]))}, ""),
      ];
      const options = bar(...[...fields, ...aux].map(f => f.wrap));
      options.classList.add("finance-import-options");
      const confirm = ui.toggle("已核对本次 " + total.orders + " 票实扣、退款和应收金额", false);
      function sync() {
        const selected = fields.filter(f => [debit, freight, materials, commission].includes(f)).map(f => f.value);
        const required = new Set(api.postable().filter(a => selected.includes(a.code)).flatMap(a => [...api.requiredAux(a)]));
        aux.forEach((f, i) => {f.wrap.hidden = !required.has(api.AUX_FLAGS[i][0]);});
      }
      let generation = 0;
      options.onchange = () => {generation++; confirm.checked = false; edit(true); sync();};
      confirm.onchange = () => {generation++; edit(true);};
      sync();
      const submit = action("预览凭证", async () => {
        if (!confirm.checked) throw new Error("请先核对本次实扣、退款和应收金额。");
        if (!customer.value) throw new Error("请选定新湘往来单位，缺少档案时先到“往来核销”添加。");
        if (!day.value || !debit.value || !freight.value || (first && !materials.value) || (hasCommission && !commission.value)) {
          throw new Error("请填写入账日期并选齐相关科目。");
        }
        const current = generation;
        const item = {id:bill.id, revision:bill.revision, mode:kind, amount:total.total, confirmed:true,
          posting_date:day.value, debit:debit.value, freight:freight.value, party_id:Number(customer.value),
          platform_party_id:platform.value ? Number(platform.value) : null,
          ...(first ? {labels:materials.value, commission:commission.value} : {}),
          site_code:aux[0].wrap.hidden ? null : aux[0].value, business_line:aux[1].wrap.hidden ? null : aux[1].value,
          project_id:aux[2].wrap.hidden || !aux[2].value ? null : Number(aux[2].value)};
        const [part] = await send("/finance/imports/preview", {kind:"xinxiang", items:[item]});
        if (!active() || !submit.isConnected || current !== generation) return;
        const panel = el("div", null, "finance-stack xx-preview");
        panel.append(el("strong", ui.book().company + " · " + part.day + " · " + part.voucher.summary),
          note("本次 " + money(total.total) + " 元，确认后生成未审核凭证。待核实和已入账的金额不计入本次。"));
        const add = table(panel, ["科目", "往来单位", "摘要", "借方", "贷方"]);
        for (const line of part.voucher.lines) {
          const ledger = api.accounts().find(a => a.code === line.account_code);
          add(ledger ? api.accountLabel(ledger) : line.account_code, parties.find(p => p.id === line.party_id)?.name,
            line.summary.replace(part.voucher.summary + " · ", ""), exactMoney(line.debit), exactMoney(line.credit));
        }
        const uuid = crypto.randomUUID();
        const preview = modal("新湘结账单 · 凭证预览", [panel], "确认记账", async () => {
          if (!active() || current !== generation) throw new Error("预览已变化，请关闭后重新核对。");
          busy(true);
          try {
            const result = await send("/finance/imports/commit", {kind:part.kind, items:part.items, digest:part.digest}, uuid);
            api.invalidateReports("/finance/vouchers");
            edit(false);
            if (active()) {
              await ui.refreshImports();
              api.say(result.voucher_no + " 已记账，等待审核。");
            }
          } finally { busy(false); }
        }, () => host.querySelector("[data-xx-voucher]") || choices);
        preview.closest("dialog").classList.add("fo-wide");
      }, true);
      submit.dataset.xxVoucher = "";
      area.append(options, bar(confirm.wrap, submit));
    };
    let selectedGroup = mode.value;
    mode.onchange = async () => {
      const next = mode.value;
      mode.value = selectedGroup;
      if (!await discardImport() || !active()) return;
      mode.value = selectedGroup = next;
      showMode();
    };
    showMode();
  };
})();
