async () => {
  "use strict";
  // Input is JSON serialized by boyi_mcp_forms.py. Never evaluate supplied selectors, code or URLs.
  const task = /*@TRANSFER@*/null;
  const written = [];
  const stop = (reason, fields = []) => ({
    status: written.length ? "partial_check_manually" : "blocked",
    reason, fields, written, submitted: false, retry_allowed: false,
  });
  if (!task || Date.now() >= task.expires || window !== window.top) return stop("expired_or_embedded");
  const {platform, mode, before, after} = task;
  const one = (root, selector) => {
    const nodes = root.querySelectorAll(selector);
    return nodes.length === 1 ? nodes[0] : null;
  };
  const input = element => {
    if (!element || !element.offsetWidth || element.readOnly || element.disabled ||
        !["text", "number", "tel"].includes(element.type)) return null;
    return {
      read: () => element.value,
      write(value) {
        // The native setter lets React's input tracker see the change. No blur/Enter or form submit.
        const w = element.ownerDocument.defaultView;
        Object.getOwnPropertyDescriptor(w.HTMLInputElement.prototype, "value").set.call(element, value);
        element.dispatchEvent(new w.Event("input", {bubbles: true}));
      },
    };
  };
  function resolve() {
    const url = location.origin + location.pathname;
    if (platform === "ronghui" && url === "https://tms.ronghuiwl.com/module/index") {
      if (one(document, ".mini-tab-active")?.innerText.trim() !== "运单录入") return null;
      const frames = [...document.querySelectorAll("iframe")].filter(e => e.offsetWidth);
      const w = frames.length === 1 && frames[0].contentWindow;
      if (!w || w.location.origin !== location.origin || w.location.pathname !== "/widget/home" ||
          !w.mini?.get("BILL_CODE") || !w.mini.get("SEND_SITE_CODE")) return null;
      const field = id => {
        const item = w.mini.get(id);
        const node = w.document.getElementById(id + "$text");
        if (!item || item.type !== "textbox" || !input(node)) return null;
        return {
          read: () => String(item.getValue() ?? "") === node.value ? node.value : null,
          write: value => item.setValue(value),
        };
      };
      return {
        root: w.document, frame: w, number: String(w.mini.get("BILL_CODE").getValue() ?? ""),
        fields: {
          sender_name: field("SEND_MAN"), sender_phone: field("SEND_MAN_PHONE"),
          receiver_name: field("ACCEPT_MAN"), receiver_phone: field("ACCEPT_MAN_PHONE"),
          receiver_address: field("ACCEPT_MAN_ADDRESS"), goods_name_lines: field("GOODS_NAME"),
          quantity_lines: field("PIECE_NUMBER"), weight_kg: field("BILL_WEIGHT"), volume_m3: field("VOLUME"),
        },
      };
    }
    if (platform === "best" && url === "https://v5.800best.com/baseService/transOrder/networkProductOrder") {
      const panels = [...document.querySelectorAll('[role="tabpanel"][aria-hidden="false"]')]
        .filter(e => e.offsetWidth && one(e, "#sendPhone") && one(e, "#code"));
      const root = panels[0];
      if (panels.length !== 1 || ![...document.querySelectorAll('[role="tab"][aria-selected="true"]')]
        .some(e => e.offsetWidth && e.textContent.trim() === "运单录入")) return null;
      const field = selector => input(one(root, "input" + selector));
      const goods = [...root.querySelectorAll(".ant-form-item")]
        .filter(e => e.querySelector("label")?.textContent.trim() === "货物名称");
      return {
        root, number: one(root, "#code").value,
        fields: {
          sender_name: field("#sendPerson"), sender_phone: field("#sendPhone"),
          receiver_name: field("#acceptPersonDetail"), receiver_phone: field("#acceptPhone"),
          receiver_address: field("#acceptAddressDetail"),
          goods_name_lines: goods.length === 1 ? input(one(goods[0], 'input[type="text"]')) : null,
          quantity_lines: field("#amount"), weight_kg: field("#actualWeight"), volume_m3: field("#cubic"),
        },
      };
    }
    if (platform === "yunda" &&
        url === "https://kyinms.yunda56.com/ky_inms/public/index.php/business/waybill/entry/indexNew.html") {
      const number = one(document, 'input[name="LogisticsId"]');
      if (!number || !number.offsetWidth) return null;
      const field = name => input(one(document, 'input[name="' + name + '"]'));
      const combo = name => {
        const item = one(document, 'input[textboxname="' + name + '"].combogrid-f');
        if (!item || !window.jQuery?.fn?.combogrid) return null;
        const control = window.jQuery(item);
        if (!input(control.combogrid("textbox")[0])) return null;
        return {
          read: () => control.combogrid("getText") === control.combogrid("getValue")
            ? control.combogrid("getText") : null,
          write(value) {
            control.combogrid("setValue", value);
            control.combogrid("setText", value);
          },
        };
      };
      return {
        root: document, number: number.value,
        fields: {
          sender_name: combo("SenderName"), sender_phone: combo("SenderMobile"),
          receiver_name: combo("BuyerName"), receiver_phone: combo("BuyerMobile"),
          receiver_address: field("BuyerAddress"), goods_name_lines: field("ItemName"),
          quantity_lines: field("Piece"), weight_kg: field("GrossWeight"), volume_m3: field("Volume"),
        },
      };
    }
    return null;
  }
  const marker = Symbol.for("boyi.mcp.unsaved.transfer");
  /*@LABELS@*/
  /*@REVIEW@*/
  async function verifyUnused(page) {
    // Only inspect an existing, read-only native allocation. No navigation, reset or number request.
    const w = page.frame;
    if (!w || !/^(?:R[0-9]{11}|RC[0-9]{10}|200[0-9]{7})$/.test(page.number) ||
        w.mini.get("BILL_CODE").getReadOnly?.() !== true) return false;
    const endpoint = "/dataQuery/findAllByCallId?id=";
    const allocated = w.performance.getEntriesByType("resource").filter(e =>
      e.name === w.location.origin + endpoint + "FIND_TMS_BILL_CODE_BY");
    if (allocated.length !== 1 || allocated[0].responseStatus !== 200) return false;
    const response = await w.fetch(endpoint + "GET_BILL_BY_BILLCODE", {
      method: "POST", credentials: "same-origin", redirect: "error", cache: "no-store",
      signal: w.AbortSignal.timeout(7500), body: new w.URLSearchParams({BILL_CODE: page.number}),
    });
    if (response.status !== 200 || !response.headers.get("content-type")?.includes("application/json")) return false;
    const rows = await response.json();
    return Array.isArray(rows) && rows.length === 0;
  }
  try {
    const page = resolve();
    if (!page) return stop("wrong_page_or_login");
    if (mode === "review") return await review(page);
    const names = Object.keys(page.fields);
    const available = names.filter(k => page.fields[k]);
    const unused = page.number ? await verifyUnused(page) : null;
    if (page.number) {
      const check = resolve();
      if (check?.root !== page.root || check.number !== page.number) return stop("form_changed");
    }
    if (mode === "inspect") return {
      status: "inspected", platform, available, unavailable: names.filter(k => !page.fields[k]),
      has_number: !!page.number, allocation_check_empty: unused, submitted: false, written,
    };
    const keys = Object.keys(after);
    if (!["fill", "revise"].includes(mode) || !keys.includes("receiver_phone") ||
        !keys.includes("receiver_name") || keys.some(k => !available.includes(k))) return stop("unexpected_fields");
    if (page.number && !unused) return stop("number_present");
    // Only revise a draft previously populated in this same, still-open form.
    if (mode === "revise" && (typeof page.root[marker] !== "function" ||
        !page.root[marker](page, keys))) return stop("unbound_form");
    const expected = (k, current) => {
      if (mode === "revise") return current === before[k];
      return current === "" || current === after[k];
    };
    const problems = keys.filter(k => !expected(k, page.fields[k].read()));
    if (problems.length) return stop("conflicting_fields", problems);
    if (mode === "fill" && names.some(k => !keys.includes(k) && k !== "quantity_lines" &&
          page.fields[k] && page.fields[k].read() !== "")) return stop("other_draft_present");
    for (const k of keys) {
      const current = resolve();
      if (Date.now() >= task.expires || current?.root !== page.root || current.number !== page.number ||
          !current.fields[k] || !expected(k, current.fields[k].read())) return stop("changed_during_fill", [k]);
      if (current.fields[k].read() === after[k]) continue;
      written.push(k);
      current.fields[k].write(after[k]);
    }
    // Let the platform's own state settle, and reacquire controls after possible re-render.
    await new Promise(done => setTimeout(done, 500));
    const end = resolve();
    if (end?.root !== page.root || end.number !== page.number) return stop("page_changed");
    const mismatch = keys.filter(k => end.fields[k]?.read() !== after[k]);
    if (mismatch.length) return stop("readback_mismatch", mismatch);
    if (written.length) {
      // A revision must match this exact set of controls and the full previous snapshot.
      // The comparison closure never returns names, numbers or addresses.
      const snapshot = names.map(k => end.fields[k]?.read());
      page.root[marker] = (current, requested) => current.root === end.root && current.number === end.number &&
        keys.length === requested.length && keys.every(k => requested.includes(k)) &&
        names.every((k, i) => current.fields[k]?.read() === snapshot[i]);
    }
    return {
      status: "human_required", platform, written, verified_fields: keys, submitted: false,
      next_step: "核对原站地址匹配、包装、总件数、重量、费用及其余选项。仅本人决定系统价格并正式开单。",
    };
  } catch {
    return stop("form_unavailable");
  }
}
