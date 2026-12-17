// 司机结算手工单。电脑和扫码共用，所有金额均由经办人明确填写。
(() => {
  "use strict";
  const fields = {
    settlement_weight: "结算重量（kg）", delivery_fee: "派送费", value_added_total: "增值费",
    extra_fee: "其他增值费", to_pay_amount: "到付"
  };
  const amount = (raw) => {
    if (!/^\d{1,7}(\.\d{1,4})?$/.test(raw)) return null;
    const [whole, fraction = ""] = raw.split(".");
    const value = BigInt(whole) * 10000n + BigInt(fraction.padEnd(4, "0"));
    return value <= 10000000000n ? value : null;
  };
  const show = (value) => `${value / 10000n}.${String(value % 10000n).padStart(4, "0").replace(/(\d\d)0{1,2}$/, "$1")}`;
  function add({ driver, draft, code, date, request }) {
    return new Promise((resolve) => {
      const dialog = document.createElement("dialog");
      dialog.className = "delivery-manual";
      dialog.setAttribute("aria-label", "手动新增结算行");
      dialog.innerHTML = `<form novalidate><h2>手动新增结算行</h2><p data-manual-context></p>
        <p>请核对实际派送情况。此单只用于司机结算，不计入融辉收入。没有的费用请填 0。</p>
        <div class="delivery-manual-grid">
          <label>运单号<input name="tracking_number" maxlength="64" autocomplete="off" required></label>
          <label>计费日期<input type="date" name="arrival_date" required></label>
          ${Object.entries(fields).map(([key, label]) => `<label>${label}<input name="${key}" inputmode="decimal" required autocomplete="off"></label>`).join("")}
          <label>其他增值费原因<input name="extra_fee_reason" maxlength="200" placeholder="有此项时必填"></label>
        </div>
        <p data-manual-total aria-live="polite"></p><p role="alert" hidden></p>
        <footer><button type="button" class="ghost-btn" data-manual-close>取消</button>
          <button type="submit" class="primary-btn">核对并存入</button></footer></form>`;
      const form = dialog.querySelector("form");
      const error = form.querySelector("[role=alert]");
      const context = `司机 ${driver.name} · ${draft ? `草稿「${draft.name}」` : "未分组运单"}`;
      form.querySelector("[data-manual-context]").textContent = context;
      form.elements.tracking_number.value = code || "";
      form.elements.tracking_number.readOnly = Boolean(code);
      form.elements.arrival_date.value = date || "";
      const total = () => {
        const values = ["delivery_fee", "value_added_total", "extra_fee"].map((key) => amount(form.elements[key].value.trim()));
        return values.includes(null) ? "待计算" : show(values.reduce((a, b) => a + b)) + " 元";
      };
      const update = () => { form.querySelector("[data-manual-total]").textContent = `应付合计 ${total()}（不含到付）`; };
      form.addEventListener("input", update);
      update();
      let busy = false;
      let saved = null;
      dialog.addEventListener("cancel", (event) => { if (busy) event.preventDefault(); });
      dialog.addEventListener("close", () => { dialog.remove(); resolve(saved); }, { once: true });
      form.querySelector("[data-manual-close]").onclick = () => { if (!busy) dialog.close(); };
      form.onsubmit = async (event) => {
        event.preventDefault();
        if (busy || event.isComposing) return;
        const body = Object.fromEntries(new FormData(form));
        body.tracking_number = body.tracking_number.trim().toUpperCase();
        error.hidden = true;
        try {
          if (!body.tracking_number || !body.arrival_date) throw new Error("请填写单号和计费日期。");
          for (const key of Object.keys(fields)) {
            body[key] = body[key].trim();
            if (amount(body[key]) == null) throw new Error(`请填写${fields[key]}，限 0 至 100 万，最多 4 位小数。`);
          }
          if (amount(body.extra_fee) > 0n && !body.extra_fee_reason.trim()) throw new Error("请填写其他增值费原因。");
          busy = true;
          form.inert = true;
          if (!await boyiAsk(`${context}\n${body.tracking_number} · ${body.arrival_date} · ${body.settlement_weight} kg\n派送费 ${body.delivery_fee}，增值费 ${body.value_added_total}，其他增值费 ${body.extra_fee}，应付 ${total()}，到付 ${body.to_pay_amount} 元。\n已人工核实由该司机派送，确认存入手工单？`, { ok: "确认存入" })) return;
          saved = await request("/finance/delivery-bills/driver-manual", { method: "POST", write: true,
            body: { ...body, driver_id: driver.id, ...(draft ? { draft_id: draft.id, draft_revision: draft.revision } : {}), confirmed: true } });
          dialog.close();
        } catch (failure) { error.hidden = false; error.textContent = failure.message; }
        finally { busy = false; form.inert = false; }
      };
      document.body.append(dialog);
      dialog.showModal();
    });
  }
  // 弹层只处理单张手填、司机档案。批量录入后的派费与增值费在原表按单编辑。
  function formDialog(title, content, submit, setup, action) {
    return new Promise((resolve) => {
      const dialog = document.createElement("dialog");
      dialog.className = "delivery-manual";
      dialog.setAttribute("aria-label", title);
      dialog.innerHTML = `<form novalidate><h2>${title}</h2>${content}<p role="alert" hidden></p><footer>
        <button class="ghost-btn" type="button" data-close>取消</button>
        <button class="primary-btn" type="submit">${submit}</button></footer></form>`;
      const form = dialog.querySelector("form");
      const error = form.querySelector("[role=alert]");
      let saved = null;
      dialog.addEventListener("close", () => { dialog.remove(); resolve(saved); }, { once: true });
      dialog.addEventListener("cancel", (event) => { if (form.inert) event.preventDefault(); });
      form.querySelector("[data-close]").onclick = () => dialog.close();
      form.onsubmit = async (event) => {
        event.preventDefault();
        if (form.inert || event.isComposing) return;
        try {
          form.inert = true;
          saved = await action(Object.fromEntries(new FormData(form)));
          dialog.close();
        } catch (failure) { error.hidden = false; error.textContent = failure.message; }
        finally { form.inert = false; }
      };
      setup(form);
      document.body.append(dialog);
      dialog.showModal();
    });
  }
  function createDriver({ request, role = "both", driver = null }) {
    return formDialog(driver ? "司机档案" : "新增司机", `
      <label>司机姓名<input name="name" maxlength="40" autocomplete="off" required></label>
      <label>司机类型<select name="driver_type"><option value="fixed">固定司机</option><option value="temporary">外调临时司机</option></select></label>
      <label>业务范围<select name="service_role"><option value="both">派件和接货</option><option value="delivery">仅派件</option><option value="pickup">仅接货</option></select></label>`,
      driver ? "保存档案" : "新增司机", (form) => {
        form.elements.name.value = driver?.name || "";
        form.elements.driver_type.value = driver?.driver_type || "fixed";
        form.elements.service_role.value = driver?.service_role || role;
      }, (body) => {
        body.name = body.name.trim();
        if (!body.name) throw new Error("请填写司机姓名。");
        return request(`/finance/delivery-bills/drivers${driver ? "/" + driver.id : ""}`, { method: "POST", write: true,
          body: { ...body, ...(driver ? { expected_revision: driver.revision } : {}) } });
      });
  }

  function fill(row) {
    return formDialog("人工填费", `<p data-waybill></p><p>派送费和增值费没有时填 0。未填完可暂存，填齐并保存后计入结算。</p>
      <div class="delivery-manual-grid">
        <label>派送费（元）<input name="delivery_fee" inputmode="decimal" autocomplete="off"></label>
        <label>增值费（元）<input name="value_added_total" inputmode="decimal" autocomplete="off"></label>
        <label>计费日期<input type="date" name="arrival_date"></label>
        <label>其他增值费（元）<input name="extra_fee" inputmode="decimal" autocomplete="off"></label>
        <label>其他增值费原因<input name="extra_fee_reason" maxlength="200"></label>
      </div>`, "确定", (form) => {
        form.querySelector("[data-waybill]").textContent = row.tracking_number + (row.ronghui_amount == null
          ? " · 融辉暂无派送结算" : ` · 融辉实结 ${row.ronghui_amount} 元`);
        for (const field of form.elements) if (field.name) field.value = row[field.name] ?? "";
      }, (data) => {
        const patch = {};
        const changes = ["delivery_fee", "value_added_total", "extra_fee"];
        for (const field of changes) {
          const value = data[field].trim();
          if (!value && row[field] == null) continue;
          if (amount(value) == null) throw new Error(`请核对${fields[field]}，最多 4 位小数。`);
          if (row[field] == null || amount(value) !== amount(String(row[field]))) patch[field] = value;
        }
        if (data.arrival_date && data.arrival_date !== row.arrival_date) patch.arrival_date = data.arrival_date;
        const reason = amount(data.extra_fee) ? data.extra_fee_reason.trim() : "";
        if (amount(data.extra_fee) && !reason) throw new Error("请填写其他增值费原因。");
        if ("extra_fee" in patch || reason !== (row.extra_fee_reason || "")) {
          patch.extra_fee = data.extra_fee;
          patch.extra_fee_reason = reason;
        }
        return patch;
      });
  }
  function preview(row, changes) {
    const merged = { ...row, ...changes, ...(changes.arrival_date ? { date_source: "manual" } : {}) };
    const values = ["delivery_fee", "value_added_total", "extra_fee"].map((key) => amount(String(merged[key])));
    merged.manual_pending = !merged.arrival_date || values.includes(null);
    merged.payable_total = merged.manual_pending ? null : show(values.reduce((a, b) => a + b));
    return merged;
  }

  async function query(request, codes, driverId) {
    const bill = await request("/finance/delivery-bills/query", {
      method: "POST", body: { codes, manual_pricing: true, ...(driverId ? { preview_driver_id: driverId } : {}) }
    });
    if ((bill.preview_driver_id ?? null) !== (driverId || null) || !bill.snapshot_id ||
        bill.manual_rows?.length !== codes.length || bill.manual_rows.some((row, i) => row.tracking_number !== codes[i]))
      throw new Error("人工填费单号或司机与查询结果不一致，请重新核对。");
    return bill;
  }
  async function store(request, driver, draft, bill, items) {
    const result = await request("/finance/delivery-bills/driver-manual", { method: "POST", write: true,
      body: { driver_id: driver.id, snapshot_id: bill.snapshot_id, confirmed: true, items,
        ...(draft ? { draft_id: draft.id, draft_revision: draft.revision } : {}) } });
    const saved = new Map(result.items?.map((item) => [item.tracking_number, item]));
    if (result.driver_id !== driver.id || saved.size !== items.length || items.some((item) => !saved.has(item.tracking_number)))
      throw new Error("保存结果与所选单号不符，请在司机结算中核对。");
    return saved;
  }
  window.DeliveryManual = { add, amount, createDriver, fill, preview, query, store };
})();
