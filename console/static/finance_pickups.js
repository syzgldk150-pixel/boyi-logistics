// 协商的接货和其他发货费用。复用账套选择、会计角色、金额及对话框。
(() => {
  "use strict";
  const main = document.querySelector(".main-content:not([hidden])") || document;
  const api = main.querySelector("[data-finance-ledger]")?.financeApi;
  if (!api || api.installPickups) return;
  api.installPickups = ({el, bar, note, action, control, check, table, modal, accounting, month, rawFetch}) => {
    const {get, send, money, units, today, $, loaders} = api;
    const host = $("[data-panel=pickups]"), base = "/finance/driver-pickups";
    const status = {draft:"草稿", confirmed:"待结算", settled:"待付款", paid:"已付款", void:"已作废"};
    const version = ({id, revision}) => ({id, revision});
    const amount = (value) => (value / 10000n) + "." + String(value % 10000n).padStart(4, "0").slice(0, 2);
    const sum = (rows) => amount(rows.reduce((s, r) => s + units(r.amount), 0n));
    let epoch = 0, driverFilter = "", state = "", data;
    const date = label => control(label, null, today(), "date");
    const price = (label, value="") => {
      const input = control(label, null, value);
      input.inputMode = "decimal";
      return input;
    };
    const options = () => Object.fromEntries(data.drivers.map(d => [d.id,
      d.name + (d.driver_type === "temporary" ? " · 外调临时" : " · 固定")]));
    async function save(kind, body) {
      await send(base + "/" + kind, body);
      api.loaded.delete("imports");
      await load();
    }
    async function exportMonth() {
      const file = await rawFetch(base + "/export?month=" + encodeURIComponent(month.value));
      const a = el("a");
      a.href = URL.createObjectURL(await file.blob());
      a.download = month.value + "-发货费用.xlsx";
      a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 1000);
    }
    async function addDriver() {
      const result = await window.DeliveryManual.createDriver({
        request:(url, opts) => send(url, opts.body), role:"pickup"
      });
      if (result) {
        driverFilter = "";
        await load();
      }
    }
    function create() {
      const driver = control("接货司机", {"":"请选择司机", ...options()}, driverFilter);
      const day = date("业务日期"), ref = control("趟次或业务编号"), name = control("费用名称", null, "接货费");
      const fee = price("协商总价（元）"), memo = control("备注（选填）");
      ref.maxLength = 100; name.maxLength = 50; memo.maxLength = 255;
      const content = modal("新增发货费用", [driver, day, ref, name, fee, memo,
        note("每趟每类费用录一笔，可在确认后分摊到多票发货单。")], "保存草稿", async () => {
        const body = {driver_id:driver.value, business_date:day.value, reference:ref.value,
          fee_name:name.value, amount:fee.value, note:memo.value};
        await send(base + "/create", body);
        api.markSaved(content.closest("dialog"));
        if (month.value !== day.value.slice(0,7)) {
          month.value = day.value.slice(0,7);
          month.dispatchEvent(new Event("change", {bubbles:true}));
          return;
        }
        state = ""; driverFilter = driver.value; await load();
      });
    }
    // 保存后整表会重绘，原操作可能已完成，优先回到同一笔费用的明细。
    const returnToRow = (row, label) => () => {
      const actions = Array.from(host.querySelectorAll("[data-pickup-item]"))
        .filter(item => item.dataset.pickupItem === String(row.id));
      return actions.find(item => item.textContent === label) || actions[0] || host.querySelector("select,button");
    };
    function settle(rows) {
      if (!rows.length) throw new Error("请勾选待结算的费用。");
      const first = rows[0];
      if (rows.some(r => r.driver_id !== first.driver_id)) throw new Error("请只勾选同一位司机。");
      const day = date("结算日期"), total = sum(rows);
      const details = el("div", null, "finance-stack");
      details.append(note(rows.map(r => [r.reference, r.fee_name, money(r.amount) + " 元"].join(" · ")).join("\n")));
      modal("生成接货结算单", [day, note(first.driver_name + " · " + rows.length +
        " 笔 · 应付 " + money(total) + " 元。生成后费用锁定。"), details], "确认生成结算单", async () => {
        await save("settle", {items:rows.map(version), settlement_date:day.value, amount:total});
      }, returnToRow(first, "结算"));
    }
    async function pay(row) {
      const ticket = epoch, funds = await get("/finance/cash/fund-accounts");
      if (ticket !== epoch || host.hidden) return;
      const day = date("实际付款日"), ref = control("付款流水号或现金凭单号");
      const account = control("付款资金账户", {"":"请选择资金账户", ...Object.fromEntries(
        funds.accounts.filter(a => a.is_enabled).map(a => [a.account_code, a.account_code + " " + a.display_name]))}, "");
      const proof = control("附件引用（选填）");
      proof.maxLength = 255; ref.maxLength = 128;
      const lines = data.rows.filter(r => r.settlement_id === row.settlement_id);
      if (units(sum(lines)) !== units(row.payable_total)) throw new Error("结算明细不完整，请刷新核对。");
      modal("登记已付款", [note("结算单 #" + row.settlement_id + " · " + row.driver_name + " · " +
        lines.length + " 笔共 " + money(row.payable_total) + " 元。请在实际付清后登记。"),
        day, account, ref, proof], "确认已全额付款", async () => {
        await save("pay", {id:row.settlement_id, revision:row.settlement_revision, payment_date:day.value,
          account_code:account.value, amount:row.payable_total, reference:ref.value, attachment:proof.value});
      }, returnToRow(row, "登记付款"));
    }
    function allocate(row) {
      const query = control("自有或下游单号", null, "", "search"), choices = el("div", null, "finance-stack");
      const lines = el("div", null, "finance-stack"), totals = note("");
      const selected = new Map();
      const search = el("div", null, "finance-stack");
      const content = modal("分摊发货费用", [note(row.driver_name + " · " + row.fee_name + " · 协商总价 " +
        money(row.amount) + " 元。请逐票填写，确认后锁定。"), search, choices, lines, totals],
        "确认分摊", async () => {
          const items = Array.from(selected.values(), x => ({...version(x.order), amount:x.input.value}));
          if (!items.length || items.some(x => !units(x.amount) || units(x.amount) % 100n !== 0n)
            || units(sum(items)) !== units(row.amount)) throw new Error("请逐票填写正数，精确到分，合计须等于协商总价。");
          await save("allocate", {...version(row), items});
        }, returnToRow(row, "关联开单"));
      const dialog = content.closest("dialog");
      const message = content.querySelector(".finance-status");
      let lookup = 0;
      function update() {
        message.textContent = "";
        const inputs = Array.from(selected.values(), x => units(x.input.value));
        totals.textContent = inputs.some(v => !v || v % 100n !== 0n) ? "请填写每票分摊金额，精确到分。" :
          "已选 " + selected.size + " 票 · 已分摊 " + money(amount(inputs.reduce((a,b) => a+b, 0n))) + " 元";
      }
      function choose(order) {
        if (selected.has(order.id)) { message.textContent = "已添加该单。"; return; }
        const input = price(order.own_no + " · 分摊金额", selected.size ? "" : row.amount);
        selected.set(order.id, {order, input});
        input.oninput = update;
        const line = bar(input.wrap, action("移除", () => {selected.delete(order.id); line.remove(); update();}));
        lines.append(line); choices.replaceChildren(); query.value = ""; input.focus(); input.select(); update();
      }
      const lookupButton = action("查开单", async () => {
        const id = ++lookup;
        choices.replaceChildren(); message.textContent = "";
        const rows = await get(base + "/orders?number=" + encodeURIComponent(query.value.trim()));
        if (id !== lookup || !dialog.open) return;
        if (!rows.length) choices.append(note("本账套无此单，请先在开单确认中核对归属。"));
        for (const order of rows) choices.append(bar(note([order.own_no, order.open_date, order.downstream,
          order.customer, "#" + order.id].filter(Boolean).join(" · ")), action("选用", () => choose(order))));
      }, false, message);
      query.oninput = () => { ++lookup; choices.replaceChildren(); };
      query.onkeydown = e => {
        if (e.key === "Enter" && !e.isComposing && !e.repeat) { e.preventDefault(); lookupButton.click(); }
      };
      search.append(bar(query.wrap, lookupButton)); update(); query.focus();
    }
    function details(row) {
      const fields = [note([row.driver_name, row.business_date, row.reference, row.fee_name,
        money(row.amount) + " 元", status[row.status], row.note].filter(Boolean).join(" · "))];
      if (row.settlement_id) fields.push(note("结算单 #" + row.settlement_id + " · " + row.settlement_date +
        " · 应付 " + money(row.payable_total) + " 元"));
      if (row.payment_date) fields.push(note([row.payment_date, row.account_code, row.payment_reference, row.attachment]
        .filter(Boolean).join(" · ")));
      if (row.allocated_at) fields.push(note("分摊日 " + row.allocated_at.slice(0,10) + "\n" +
        row.allocations.map(a => a.open_date + " · " + a.own_no + " · " + money(a.allocated_amount) + " 元").join("\n")));
      modal("费用单 #" + row.id, fields);
    }
    function render() {
      const drivers = control("司机", {"":"全部司机", ...options()}, driverFilter);
      const filter = control("费用状态", {"":"全部状态", ...status, waiting:"待分摊"}, state);
      const toolbar = bar(drivers.wrap, filter.wrap, action("刷新", load), action("导出本月明细", exportMonth));
      if (accounting()) toolbar.append(action("新增发货费用", create, true), action("新增司机", addDriver));
      drivers.onchange = () => {driverFilter = drivers.value; render();};
      filter.onchange = () => {state = filter.value; render();};
      const rows = data.rows.filter(r => (!driverFilter || String(r.driver_id) === driverFilter) &&
        (!state || (state === "waiting" ? !r.allocated_at && ["confirmed","settled","paid"].includes(r.status) : r.status === state)));
      host.replaceChildren(toolbar);
      if (!rows.length) {host.append(note("本月当前条件下无发货费用。")); return;}
      const selected = new Set(), summary = note("");
      const eligible = rows.filter(r => r.status === "confirmed");
      const selectedRows = () => eligible.filter(r => selected.has(r.id));
      const submitBatch = action("结算所选", () => settle(selectedRows()), true);
      const batch = bar(summary, submitBatch);
      summary.setAttribute("role", "status");
      function refresh() {
        const picked = selectedRows();
        batch.hidden = !picked.length;
        const mixed = picked.some(row => row.driver_id !== picked[0].driver_id);
        submitBatch.disabled = mixed;
        summary.textContent = mixed ? "请选择同一位司机的费用，当前已选 " + picked.length + " 笔。"
          : "已选 " + picked.length + " 笔 · 应付 " + money(sum(picked)) + " 元";
      }
      const active = rows.filter(r => ["confirmed","settled","paid"].includes(r.status));
      const pending = active.filter(r => !r.allocated_at);
      host.append(note("按业务月 · 已确认 " + active.length + " 笔 " + money(sum(active)) +
        " 元 · 其中待分摊 " + pending.length + " 笔 " + money(sum(pending)) + " 元"));
      const boxes = [];
      if (accounting() && eligible.length) {
        refresh();
        if (driverFilter) toolbar.append(action("全选该司机待结算费用", () => {
          for (const {box, row} of boxes) { box.checked = true; selected.add(row.id); }
          refresh();
        }));
        host.append(batch);
      }
      const line = table(host, ["选择", "司机", "业务日期", "趟次或业务编号", "费用名称", "金额", "状态", "关联开单", "结算单", "操作"]);
      for (const row of rows) {
        const ops = [action("明细", () => details(row)),
          api.scanButton("pickup",{...version(row),label:row.reference+" · "+row.fee_name})];
        let select = "";
        if (accounting()) {
          if (row.status === "confirmed") {
            const box = check("选择 " + row.reference);
            box.onchange = () => {if (box.checked) selected.add(row.id); else selected.delete(row.id); refresh();};
            boxes.push({box, row}); select = box;
            ops.push(action("结算", () => settle([row])));
          }
          if (row.status === "draft") ops.push(action("确认费用", async () => {
            if (await window.boyiAsk("确认 " + row.driver_name + " 的" + row.fee_name + " " + money(row.amount) + " 元？"))
              await save("confirm", version(row));
          }));
          if (["draft","confirmed"].includes(row.status) && !row.allocated_at) ops.push(action("作废", async () => {
            if (await window.boyiAsk("确定作废 " + row.reference + " 的" + row.fee_name + "？", {tone:"danger"}))
              await save("void", version(row));
          }));
          if (["confirmed","settled","paid"].includes(row.status) && !row.allocated_at)
            ops.push(action("关联开单", () => allocate(row)));
          if (row.status === "settled") ops.push(action("登记付款", () => pay(row)));
        }
        for (const op of ops) op.dataset.pickupItem = String(row.id);
        line(select, row.driver_name, row.business_date, row.reference, row.fee_name, money(row.amount), status[row.status],
          row.allocations.map(a => a.own_no).join("、") || (["draft","void"].includes(row.status) ? "—" : "待分摊"),
          row.settlement_id ? "#" + row.settlement_id : "—", ops);
      }
    }
    async function load() {
      const n = ++epoch;
      if (!host.firstChild) host.append(note("正在读取发货费用…"));
      host.inert = true;
      try {
        const fresh = await get(base + "?month=" + encodeURIComponent(month.value));
        if (n !== epoch) return;
        data = fresh;
        render();
      } catch (e) {
        if (n === epoch) host.replaceChildren(note("读取发货费用失败 · " + e.message), action("重试", load));
      } finally {
        if (n === epoch) host.inert = false;
      }
    }
    loaders.pickups = load;
  };
})();
