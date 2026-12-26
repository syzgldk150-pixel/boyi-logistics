  // Read only a single visible record. Grid objects may contain more data
  // than the operator sees. Missing, masked or hidden cells are not evidence.
  function gridRecord(panel, rows, columns, fields) {
    if (!panel?.offsetWidth || rows.length !== 1) return null;
    const cells = panel.innerText.split(/[\t\r\n]+/).map(text => text.trim());
    const record = {};
    for (const [key, names] of Object.entries(fields)) {
      const col = unique(columns.filter(c => names.includes(c.field) && c.visible !== false && !c.hidden));
      const value = col && rows[0][col.field];
      if (typeof value !== "string" || !value || !cells.includes(value)) return null;
      record[key] = value;
    }
    return record;
  }

  function amendmentState(root) {
    const current = bind();
    if (!current || current.root !== root || Date.now() >= request.expires ||
        current.input.read() !== number || !current.record) return null;
    if (!current.stageOnly && (current.rows().length !== 1 ||
        current.rows()[0] !== number || Number(current.total()) !== 1)) return null;
    const record = current.record();
    if (!record || record.number !== number) return null;
    const matches = values => record.receiver_name === values.receiver_name &&
      record.receiver_phone === values.receiver_phone;
    return matches(request.before) ? "current_matches_before" :
      matches(request.after) ? "current_matches_after" : null;
  }

  function stageLocalPreview(root) {
    // No application inputs, listeners, clipboard, storage or submission.
    // A closed shadow tree keeps the temporary display out of the site's form.
    const marker = Symbol.for("boyi.mcp.amend.preview");
    if (document[marker] || !document.body) return false;
    const container = document.createElement("div");
    const shadow = container.attachShadow({mode: "closed"});
    const card = document.createElement("aside");
    card.style.cssText = "position:fixed;top:16px;right:16px;max-width:340px;z-index:2147483647;" +
      "background:white;color:#142d44;border:2px solid #175986;padding:18px;font:15px/1.6 sans-serif";
    const add = (tag, text) => {
      const element = document.createElement(tag);
      element.textContent = text;
      card.append(element);
      return element;
    };
    add("strong", "博益本机修改草稿 · 未填入原站");
    add("p", "主单尾号 " + number.slice(-4) + (request.changed === "receiver_name" ? "　收件人姓名" : "　收件人手机"));
    const value = add("output", request.after[request.changed]);
    add("p", "原单资料已核对。请本人核实收费影响后在原站操作。本草稿未提交，切换记录或到期清除。");
    const close = add("button", "清除草稿");
    close.type = "button";
    shadow.append(card);
    let watch;
    const clear = () => {
      value.textContent = "";
      container.remove();
      window.clearInterval(watch);
      window.removeEventListener("pagehide", clear);
      if (document[marker] === container) delete document[marker];
    };
    try {
      close.addEventListener("click", clear, {once: true});
      window.addEventListener("pagehide", clear, {once: true});
      document[marker] = container;
      document.body.append(container);
      if (value.textContent !== request.after[request.changed] || !card.offsetWidth ||
          amendmentState(root) !== "current_matches_before") {
        clear();
        return false;
      }
      watch = window.setInterval(() => {
        try {
          if (!container.isConnected || document.hidden ||
              amendmentState(root) !== "current_matches_before") clear();
        } catch { clear(); }
      }, 500);
      return true;
    } catch { clear(); return false; }
  }

  async function inspectAmendment(target) {
    if (purpose !== "amend" || !number || !request.before || !request.after ||
        !["receiver_name", "receiver_phone"].includes(request.changed)) return stop("invalid_amendment");
    const state = amendmentState(target.root);
    if (!state) return stop("unverified_record");
    await sleep(350);
    if (amendmentState(target.root) !== state) return stop("record_changed");
    let status = state;
    if (mode === "stage_amendment" && state === "current_matches_before") {
      if (!stageLocalPreview(target.root)) return stop("preview_unavailable");
      status = "local_preview";
    }
    return {status, platform, submitted: false, platform_write: false, retry_allowed: false,
      verified_fields: ["receiver_name", "receiver_phone"], changed_field: request.changed};
  }
