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
  window.DeliveryManual = { add, amount };
})();
