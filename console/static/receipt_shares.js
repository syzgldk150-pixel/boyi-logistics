// Customer share links (spec ⑩a / ⑩b). All dynamic text is written with textContent.
(() => {
  "use strict";
  const page = document.querySelector(".main-content:not([hidden]) [data-share-page]") || document.querySelector("[data-share-page]");
  const source = page?.closest(".main-content")?.querySelector("#share-listing") || document.getElementById("share-listing");
  if (!page || !source) return;
  const scope = page.closest(".main-content") || document;
  const $ = (selector) => scope.querySelector(selector);
  const $$ = (selector) => Array.from(scope.querySelectorAll(selector));
  let listing = JSON.parse(source.textContent || "{}");
  const request = window.ConsoleUI?.pageRequest ? window.ConsoleUI.pageRequest() : window.fetch.bind(window);

  const rows = $("[data-share-rows]");
  const toast = $("[data-share-toast]");
  const createDialog = $("[data-share-create-dialog]");
  const customerDialog = $("[data-share-customer-dialog]");
  const renewDialog = $("[data-share-renew-dialog]");
  let toastTimer = 0;

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = String(text);
    return node;
  }

  function showToast(message, kind = "") {
    if (!toast) return;
    toast.textContent = message;
    toast.dataset.kind = kind;
    toast.hidden = false;
    window.clearTimeout(toastTimer);
    toastTimer = window.setTimeout(() => { toast.hidden = true; }, 3200);
  }

  async function post(url, body) {
    const requestId = window.crypto?.randomUUID?.();
    if (!requestId) throw new Error("浏览器未提供安全请求标识。");
    const response = await request(url, {
      method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", Accept: "application/json", "X-Browser-Request-UUID": requestId },
      body: JSON.stringify({ ...body, request_id: requestId }),
    });
    const payload = await response.json().catch(() => null);
    if (!response.ok || payload?.ok !== true) throw new Error(payload?.message || "操作失败，请重试。");
    return payload.data;
  }

  async function getJSON(url) {
    const response = await request(url, { credentials: "same-origin", headers: { Accept: "application/json" } });
    const payload = await response.json().catch(() => null);
    if (!response.ok || payload?.ok !== true) throw new Error(payload?.message || "读取失败，请重试。");
    return payload.data;
  }

  async function reload() {
    listing = await getJSON("/receipts/shares/data");
    render();
  }

  function linkText(url, code) {
    return code ? `${url}\n访问码：${code}` : url;
  }

  async function copyText(text) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch (_error) {
      const area = el("textarea");
      area.value = text;
      area.style.position = "fixed";
      area.style.opacity = "0";
      document.body.appendChild(area);
      area.select();
      const copied = document.execCommand("copy");
      area.remove();
      return copied;
    }
  }

  // ---- list ----------------------------------------------------------------
  function visibleShares() {
    const keyword = ($("[data-share-search]")?.value || "").trim().toLowerCase();
    const state = $("[data-share-state-filter]")?.value || "";
    return (listing.shares || []).filter((share) =>
      (!state || share.state === state)
      && (!keyword || [share.customer_name, share.customer_code, share.url].some((value) => String(value || "").toLowerCase().includes(keyword))));
  }

  function twoLines(main, sub) {
    const cell = el("td");
    cell.append(el("span", "share-cell-main", main), el("span", "share-cell-sub", sub));
    cell.title = `${main} ${sub}`.trim();
    return cell;
  }

  function opButton(label, handler, disabled = false) {
    const button = el("button", "", label);
    button.type = "button";
    button.disabled = disabled;
    button.addEventListener("click", handler);
    return button;
  }

  function render() {
    const shares = visibleShares();
    $("[data-share-count]").textContent = `共 ${(listing.shares || []).length} 条`;
    $("[data-share-unconfigured]").hidden = Boolean(listing.configured);
    rows.replaceChildren();
    for (const share of shares) {
      const row = el("tr");
      const link = el("td");
      link.append(spaceLink(share, share.url ? share.url.replace(/^https?:\/\//, "") : "打开共享空间", "link"));
      const customer = twoLines(share.customer_name, share.customer_code);
      customer.firstChild.replaceChildren(spaceLink(share, share.customer_name, "name"));
      const kinds = el("td", "share-kinds", share.image_types_text);
      const stateCell = el("td");
      stateCell.append(el("span", `share-state share-state--${share.state}`, share.state_label));
      const refreshNote = share.refresh_message ? `${share.last_refreshed_text || "未刷新"} · ${share.refresh_message}` : "等待首次刷新";
      stateCell.title = refreshNote;
      const ops = el("td");
      const box = el("div", "share-ops");
      box.append(opButton("复制", async () => {
        const copied = await copyText(linkText(share.url, share.access_code));
        const note = share.access_code ? "链接和访问码已复制"
          : (share.has_access_code ? "链接已复制（这条链接的访问码无法找回，如需告知客户请重置）" : "链接已复制");
        showToast(copied ? note : "复制失败，请手动复制。", copied ? "" : "error");
      }, !share.url));
      if (page.dataset.shareEdit === "1") {
        if (share.state === "active") box.append(opButton("停用", () => act(share, "disable", "停用后客户立即无法打开这条链接，确定停用？")));
        else if (share.state === "expired") box.append(opButton("续期", () => openRenew(share)));
        else box.append(opButton("启用", () => act(share, "enable")));
        box.append(opButton("重置", () => act(share, "reset", "重置后旧链接立即失效，需要把新链接重新发给客户。确定重置？"), !listing.configured));
      }
      const count = spaceLink(share, `管理 · ${share.item_count} 张图片`, "items");
      if (!share.item_count || ["error","partial"].includes(share.refresh_state)) count.classList.add("needs-action");
      ops.append(count, box);
      row.append(
        customer, link,
        twoLines(share.naming_label, share.naming_template), kinds,
        el("td", "", share.expires_text), el("td", "", `${share.view_count} 次`), stateCell,
        el("td", "", share.last_viewed_text || "—"), ops);
      row.title = `共 ${share.item_count} 张图片；${refreshNote}`;
      rows.append(row);
    }
    const empty = $("[data-share-empty]");
    empty.hidden = shares.length > 0;
    empty.querySelector(".share-empty-title").textContent = listing.shares.length ? "没有符合筛选的链接" : "还没有共享链接";
    scope.querySelector(".share-table").hidden = !empty.hidden;
    window.ConsoleUI?.refreshIcons?.();
  }

  async function act(share, action, confirmText = "", extra = {}) {
    if (confirmText && !await boyiAsk(confirmText)) return;
    try {
      await post(`/receipts/shares/${share.id}/${action}`, { record_version: share.record_version, ...extra });
      await reload();
      const renewed = extra.expires_days === 0 ? "已改为长期有效" : `已续期 ${extra.expires_days} 天`;
      showToast({ disable: "链接已停用", enable: "链接已启用", renew: renewed, reset: "链接已重置，请复制新链接" }[action] || "已更新");
    } catch (error) {
      showToast(error.message, "error");
      reload().catch(() => {});
    }
  }

  $("[data-share-search]")?.addEventListener("input", render);
  $("[data-share-state-filter]")?.addEventListener("change", render);

  // ---- dialogs ---------------------------------------------------------------
  function bindClose(dialog) {
    dialog.querySelectorAll("[data-share-close]").forEach((button) => button.addEventListener("click", () => dialog.close()));
    dialog.addEventListener("click", (event) => { if (event.target === dialog) dialog.close(); });
  }
  bindClose(createDialog);
  bindClose(customerDialog);
  bindClose(renewDialog);

  function feedback(node, message, kind = "") {
    if (!node) return;
    node.textContent = message;
    node.dataset.kind = kind;
  }

  // ---- ⑩b create -------------------------------------------------------------
  const customerSelect = $("[data-share-customer]");
  const templateInput = $("[data-share-template]");
  const example = $("[data-share-example]");
  const createFeedback = $("[data-share-create-feedback]");
  const createSubmit = $("[data-share-create-submit]");
  let exampleTimer = 0;

  function fillCustomers(select, forEditing = false) {
    select.replaceChildren();
    if (forEditing) select.append(new Option("选择已有客户进行修改…", ""));
    for (const customer of listing.customers || []) {
      if (!customer.is_active) continue;
      select.append(new Option(`${customer.name}（${customer.code}）`, String(customer.id)));
    }
    if (!forEditing && !select.options.length) select.append(new Option("请先在“客户与规则”里添加客户", ""));
  }

  function selectedKinds() {
    return $$("[data-share-kind]").filter((box) => box.checked).map((box) => box.value);
  }

  function updateCreateState() {
    const ok = Boolean(customerSelect.value) && selectedKinds().length > 0 && listing.configured;
    createSubmit.disabled = !ok;
  }

  function refreshExample() {
    window.clearTimeout(exampleTimer);
    exampleTimer = window.setTimeout(async () => {
      const customer = (listing.customers || []).find((item) => String(item.id) === customerSelect.value);
      const params = new URLSearchParams({ template: templateInput.value, short_name: customer?.short_name || "" });
      try {
        example.textContent = (await getJSON(`/receipts/shares/naming-example?${params}`)).example;
        feedback(createFeedback, "生成后可在列表随时停用或重置");
      } catch (error) {
        example.textContent = "—";
        feedback(createFeedback, error.message, "error");
      }
    }, 250);
  }

  function openCreate() {
    fillCustomers(customerSelect);
    const kinds = $("[data-share-kinds]");
    kinds.replaceChildren();
    for (const kind of listing.defaults.image_kinds) {
      const label = el("label");
      const box = el("input");
      box.type = "checkbox";
      box.value = kind.value;
      box.checked = true;
      box.dataset.shareKind = "";
      box.addEventListener("change", updateCreateState);
      label.append(box, document.createTextNode(` ${kind.label}`));
      kinds.append(label);
    }
    const chips = $("[data-share-chips]");
    chips.replaceChildren();
    for (const field of listing.defaults.naming_fields) {
      const chip = el("button", "", field);
      chip.type = "button";
      chip.addEventListener("click", () => {
        const start = templateInput.selectionStart ?? templateInput.value.length;
        const end = templateInput.selectionEnd ?? start;
        templateInput.setRangeText(`{${field}}`, start, end, "end");
        templateInput.focus();
        refreshExample();
      });
      chips.append(chip);
    }
    // Sharing with the same customer again starts from their latest link's settings.
    applyPrevious();
    $("[data-share-code]").value = "";
    feedback(createFeedback, listing.configured ? "生成后可在列表随时停用或重置" : "服务器尚未配置共享链接密钥", listing.configured ? "" : "error");
    updateCreateState();
    refreshExample();
    createDialog.showModal();
  }

  function applyPrevious() {
    const previous = (listing.shares || []).find((share) => String(share.customer_id) === customerSelect.value);
    templateInput.value = previous?.naming_template || listing.defaults.naming_template;
    if (previous) $$("[data-share-kind]").forEach((box) => { box.checked = previous.image_types.includes(box.value); });
  }

  function chosenExpiryDays() {
    const value = scope.querySelector('input[name="expires_days"]:checked').value;
    return value === "custom" ? Number($("[data-share-custom-days-input]").value) : Number(value);
  }

  $$('input[name="expires_days"]').forEach((radio) => radio.addEventListener("change", () => {
    $("[data-share-custom-days]").hidden = scope.querySelector('input[name="expires_days"]:checked').value !== "custom";
  }));

  // ---- renew ---------------------------------------------------------------
  let renewing = null;
  function openRenew(share) {
    renewing = share;
    $("[data-share-renew-target]").textContent = `${share.customer_name} · 当前${share.expires_text}`;
    scope.querySelector('input[name="renew_mode"][value="days"]').checked = true;
    $("[data-share-renew-days]").value = "30";
    $("[data-share-renew-feedback]").textContent = "";
    renewDialog.showModal();
  }
  $("[data-share-renew-days]").addEventListener("focus", () => {
    scope.querySelector('input[name="renew_mode"][value="days"]').checked = true;
  });
  $("[data-share-renew-form]").addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!renewing) return;
    const forever = scope.querySelector('input[name="renew_mode"]:checked').value === "forever";
    const days = forever ? 0 : Number($("[data-share-renew-days]").value);
    if (!forever && !(Number.isInteger(days) && days >= 1 && days <= 3650)) {
      feedback($("[data-share-renew-feedback]"), "请填 1–3650 之间的整数天数。", "error");
      return;
    }
    renewDialog.close();
    await act(renewing, "renew", "", { expires_days: days });
  });

  customerSelect.addEventListener("change", () => { applyPrevious(); updateCreateState(); refreshExample(); });
  templateInput.addEventListener("input", refreshExample);
  $$('input[name="scope"]').forEach((radio) => radio.addEventListener("change", () => {
    $("[data-share-dates]").hidden = scope.querySelector('input[name="scope"]:checked').value !== "by_date";
  }));
  $("[data-share-code-random]").addEventListener("click", async () => {
    try {
      $("[data-share-code]").value = (await getJSON("/receipts/shares/access-code")).access_code;
    } catch (error) {
      feedback(createFeedback, error.message, "error");
    }
  });
  $$("[data-share-open-create]").forEach((button) => button.addEventListener("click", openCreate));

  $("[data-share-create-form]").addEventListener("submit", async (event) => {
    event.preventDefault();
    if (createSubmit.disabled) return;
    createSubmit.disabled = true;
    try {
      const data = await post("/receipts/shares", {
        customer_id: Number(customerSelect.value),
        scope: scope.querySelector('input[name="scope"]:checked').value,
        date_from: $("[data-share-date-from]").value, date_to: $("[data-share-date-to]").value,
        image_types: selectedKinds(),
        expires_days: chosenExpiryDays(),
        access_code: $("[data-share-code]").value.trim(),
        naming_template: templateInput.value.trim(),
      });
      const copied = await copyText(linkText(data.share.url, data.access_code));
      createDialog.close();
      await reload();
      showToast(copied ? (data.access_code ? "链接和访问码已复制" : "链接已复制") : "链接已生成，请在列表中复制");
    } catch (error) {
      feedback(createFeedback, error.message, "error");
    } finally {
      updateCreateState();
    }
  });

  // ---- customers and waybill rules ---------------------------------------------
  const customerPick = $("[data-share-customer-pick]");
  const rulesBox = $("[data-share-rules]");
  const customerFeedback = $("[data-share-customer-feedback]");

  const advanced = $("[data-share-rule-advanced]");
  const advancedPanel = $("[data-share-advanced-panel]");
  let previewVersion = 0;

  function setAdvanced(open) {
    advanced.setAttribute("aria-expanded", String(open));
    advancedPanel.hidden = !open;
  }

  function rulesChanged() {
    previewVersion++;
    feedback(customerFeedback, "规则已修改，请重新试算。");
  }

  function addRule(rule = { field: "sender_name", op: "contains", value: "" }) {
    const fields = listing.defaults.match_fields;
    const row = el("div", "share-rule");
    const group = el("select");
    group.setAttribute("aria-label", "字段分组");
    for (const title of new Set(fields.map(item => item.group))) group.append(new Option(title, title));
    const field = el("select");
    field.dataset.shareRuleField = "";
    field.setAttribute("aria-label", "匹配字段");
    const op = el("select");
    op.dataset.shareRuleOp = "";
    op.setAttribute("aria-label", "匹配方式");
    op.append(new Option("包含", "contains"), new Option("等于", "eq"), new Option("正则匹配", "regex"));
    const value = el("input");
    value.setAttribute("aria-label", "匹配内容");
    value.maxLength = 120;
    value.value = rule.value;
    value.autocomplete = "off";
    value.spellcheck = false;

    function fillFields() {
      field.replaceChildren();
      for (const item of fields) {
        if (item.group === group.value) field.append(new Option(item.label, item.value));
      }
    }
    function updateField(changed) {
      const item = fields.find(candidate => candidate.value === field.value);
      if (changed && op.value !== "regex") op.value = item.default_op;
      const regex = op.value === "regex";
      value.minLength = regex ? 1 : item.min_length;
      value.classList.toggle("share-pattern", regex);
      if (regex) {
        value.placeholder = "输入正则表达式";
        value.setAttribute("aria-describedby", "share-regex-help");
      } else {
        value.removeAttribute("aria-describedby");
        value.placeholder = item.choices.length ? item.choices.join("、")
          : item.min_length === 2 ? "至少 2 个字"
          : item.value === "goods_name_lines" ? "输入货物品名"
          : item.value === "open_date" ? "年-月-日" : "输入匹配内容";
      }
    }

    group.value = fields.find(item => item.value === rule.field).group;
    fillFields();
    field.value = rule.field;
    op.value = rule.op;
    updateField(false);
    group.addEventListener("change", () => { fillFields(); updateField(true); });
    field.addEventListener("change", () => updateField(true));
    op.addEventListener("change", () => updateField(false));
    const remove = el("button", "", "×");
    remove.type = "button";
    remove.setAttribute("aria-label", "删除这条规则");
    remove.addEventListener("click", () => {
      const next = row.nextElementSibling || row.previousElementSibling;
      row.remove();
      rulesChanged();
      (next?.querySelector("select") || $("[data-share-rule-add]")).focus();
    });
    row.append(group, field, op, value, remove);
    rulesBox.append(row);
    return row;
  }

  function currentMatch() {
    return {
      mode: scope.querySelector('input[name="match_mode"]:checked').value,
      conditions: Array.from(rulesBox.children).map((row) => {
        const field = row.querySelector("[data-share-rule-field]");
        const op = row.querySelector("[data-share-rule-op]");
        const value = row.querySelector("input").value;
        return { field: field.value, op: op.value, value: op.value === "regex" ? value : value.trim() };
      }),
    };
  }

  function loadCustomer() {
    previewVersion++;
    setAdvanced(false);
    const customer = (listing.customers || []).find((item) => String(item.id) === customerPick.value);
    $("[data-share-customer-mode]").textContent = customer ? `正在修改：${customer.name}` : "新建客户";
    $("[data-share-customer-name]").value = customer?.name || "";
    $("[data-share-customer-short]").value = customer?.short_name || "";
    scope.querySelector(`input[name="match_mode"][value="${customer?.match.mode || "any"}"]`).checked = true;
    rulesBox.replaceChildren();
    (customer?.match.conditions || [undefined]).forEach((rule) => addRule(rule));
    feedback(customerFeedback, customer ? `客户编码 ${customer.code}` : "保存后即可为这个客户生成链接");
  }

  function refreshCustomerSwitch() {
    const hasCustomers = (listing.customers || []).some((item) => item.is_active);
    $("[data-share-customer-switch]").hidden = !hasCustomers;
  }

  function openCustomers() {
    if (createDialog.open) createDialog.close();
    fillCustomers(customerPick, true);
    refreshCustomerSwitch();
    loadCustomer();
    $("[data-share-senders]").replaceChildren();
    $("[data-share-sender-keyword]").value = "";
    customerDialog.showModal();
    window.ConsoleUI?.refreshIcons?.();
  }

  customerPick.addEventListener("change", loadCustomer);
  $("[data-share-customer-new]").addEventListener("click", () => {
    customerPick.value = "";
    loadCustomer();
    $("[data-share-customer-name]").focus();
  });
  customerDialog.addEventListener("close", () => { previewVersion++; });
  rulesBox.addEventListener("input", rulesChanged);
  $$('input[name="match_mode"]').forEach(radio => radio.addEventListener("change", rulesChanged));
  $("[data-share-rule-add]").addEventListener("click", () => {
    addRule().querySelector("select").focus();
    rulesChanged();
  });
  advanced.addEventListener("click", () => setAdvanced(advancedPanel.hidden));
  $("[data-share-add-regex]").addEventListener("click", () => {
    const blank = Array.from(rulesBox.children).find(row => !row.querySelector("input").value.trim());
    const row = blank || addRule({ field: "remark", op: "regex", value: "" });
    const op = row.querySelector("[data-share-rule-op]");
    op.value = "regex";
    op.dispatchEvent(new Event("change"));
    row.querySelector("input").focus();
    rulesChanged();
  });
  $$("[data-share-open-customers]").forEach((button) => button.addEventListener("click", openCustomers));

  $("[data-share-lookup]").addEventListener("change", e => {
    $("[data-share-sender-keyword]").placeholder = e.target.value ? "输入完整运单号" : "输入发货人名称的一部分";
    $("[data-share-senders]").replaceChildren();
  });
  $("[data-share-sender-search]").addEventListener("click", async () => {
    const list = $("[data-share-senders]");
    list.replaceChildren();
    try {
      const platform = $("[data-share-lookup]").value;
      const found = await getJSON(`/receipts/shares/senders?${new URLSearchParams({ q: $("[data-share-sender-keyword]").value.trim(),platform })}`);
      if (!found.length) list.append(el("li", "", "没有找到发货人"));
      for (const item of found) {
        const line = el("li");
        if (platform) {
          line.append(el("strong","",item.sender_name || "发货人未填"),
            el("span","",item.sender_phone ? "尾号 " + item.sender_phone.slice(-4) : "无电话"));
          const facts = ["sender_name","sender_phone"].filter(k => (item[k] || "").trim().length >= 2 && !item[k].includes("*"));
          line.append(opButton(facts.length === 2 ? "按姓名和电话核对" : "使用可核实字段", () => {
            rulesBox.replaceChildren();
            scope.querySelector('input[name="match_mode"][value="all"]').checked = true;
            for (const key of facts) addRule({field:key,op:"eq",value:item[key]});
            $("[data-share-rule-preview]").click();
          }, !facts.length));
          list.append(line);
          continue;
        }
        line.append(el("strong", "", item.sender_name), el("span", "", `${item.sender_phone || "无电话"} · ${item.waybills} 单`),
          opButton("按名称加规则", () => {
            addRule({ field: "sender_name", op: "eq", value: item.sender_name });
            rulesChanged();
          }));
        list.append(line);
      }
    } catch (error) {
      feedback(customerFeedback, error.message, "error");
    }
  });

  const previewButton = $("[data-share-rule-preview]");
  previewButton.addEventListener("click", async () => {
    const version = ++previewVersion;
    feedback(customerFeedback, "正在试算…");
    try {
      const data = await post("/receipts/shares/preview", { match: currentMatch(), customer_id: Number(customerPick.value)||null });
      if (version !== previewVersion) return;
      feedback(customerFeedback, `当前规则匹配 ${data.matching_waybills}${data.capped ? "+" : ""} 张运单${data.sample.length ? "，例如 " + data.sample.join("、") : ""}`);
    } catch (error) {
      if (version === previewVersion) feedback(customerFeedback, error.message, "error");
    }
  });

  const customerSubmit = $("[data-share-customer-submit]");
  $("[data-share-customer-form]").addEventListener("submit", async (event) => {
    event.preventDefault();
    if (customerSubmit.disabled) return;
    previewVersion++;
    previewButton.disabled = true;
    customerSubmit.disabled = true;
    customerSubmit.textContent = "保存中…";
    feedback(customerFeedback, "正在保存…");
    try {
      const customer_id = Number(customerPick.value) || null, match = currentMatch();
      const existing = listing.customers.find(c => c.id === customer_id);
      let preview_key;
      if (existing && JSON.stringify(existing.match) !== JSON.stringify(match) && listing.shares.some(link => link.customer_id === customer_id)) {
        const impact = await post("/receipts/shares/preview", {customer_id,match});
        const delta = impact.capped ? "超过 5,000 票，无法列出完整增减数" : `增加 ${impact.added} 票，移出 ${impact.removed} 票`;
        const example = impact.sample.length ? "。样例 " + impact.sample.join("、") : "";
        if (!await boyiAsk(`将更新「${existing.name}」的 ${impact.link_count} 条链接。按客户规则试算共 ${impact.matching_waybills}${impact.capped ? "+" : ""} 票，${delta}${example}。各链接仍按日期和审核范围筛选。确定保存并刷新？`)) {
          feedback(customerFeedback, "尚未保存，可继续核对。");
          return;
        }
        if (customer_id !== Number(customerPick.value) || JSON.stringify(match) !== JSON.stringify(currentMatch())) throw new Error("规则已变更，请重新核对。");
        preview_key = impact.preview_key;
      }
      const data = await post("/receipts/shares/customers", {
        customer_id, preview_key,
        name: $("[data-share-customer-name]").value.trim(),
        short_name: $("[data-share-customer-short]").value.trim(),
        match,
      });
      await reload();
      fillCustomers(customerPick, true);
      refreshCustomerSwitch();
      customerPick.value = String(data.customer_id);
      loadCustomer();
      if (data.pending) {
        feedback(customerFeedback, `规则已保存，${data.pending} 条链接暂未受理刷新，请查看共享空间。`, "warn");
      } else if (Number(data.matching_waybills) > 0) {
        feedback(customerFeedback, `✓ 已保存，当前规则匹配 ${data.matching_waybills} 张运单`, "success");
      } else {
        feedback(customerFeedback, "已保存，但目前没有匹配到运单。请核对匹配条件并重新试算。", "warn");
      }
    } catch (error) {
      feedback(customerFeedback, error.message, "error");
    } finally {
      previewButton.disabled = false;
      customerSubmit.disabled = false;
      customerSubmit.textContent = "保存客户";
    }
  });

  // Private space. Use the internal id only, never the public link or its visit counter.
  const space = $("[data-share-space]"), index = $("[data-share-index]");
  const gallery = $("[data-space-images]"), preview = $("[data-space-preview]"), orders = $("[data-space-dialog]");
  const kindLabel = k => listing.defaults.image_kinds.find(item => item.value === k)?.label || k;
  const platformLabel = k => ({ ronghui: "融辉", yunda: "韵达", boyi: "博益" }[k] || k);
  let current = null, lastStats = {}, tab = "visible", pageNo = 1, listTop = 0, generation = 0, timer = 0;
  let orderEpoch = 0, picked = null, working = false, lastTrigger = "";
  const line = (label, value) => {
    const item = el("span");
    item.append(el("span", "share-hint", label), el("strong", "", value));
    return item;
  };

  function spaceLink(share, label, mark) {
    const a = el("a", "space-link", label);
    a.href = "/receipts/shares?space=" + share.id;
    a.dataset.spaceLink = share.id + "-" + mark;
    a.title = "进入后台共享空间";
    a.addEventListener("click", event => {
      if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey || event.button) return;
      event.preventDefault();
      lastTrigger = a.dataset.spaceLink;
      enterSpace(share);
    });
    return a;
  }

  function enterSpace(share) {
    if (!current) listTop = window.scrollY;
    current = { ...share };
    index.hidden = true;
    space.hidden = false;
    tab = "visible";
    pageNo = 1;
    lastStats = {};
    $("[data-space-title]").textContent = share.customer_name;
    $("[data-space-title]").focus({ preventScroll: true });
    $("[data-space-filter]").reset();
    $("[data-space-clear]").hidden = true;
    for (const date of $$("[data-space-from],[data-space-to]")) date.dispatchEvent(new Event("boyi:sync"));
    for (const selector of ["[data-space-kind]", "[data-order-kind]"]) {
      const control = $(selector);
      if (!control) continue;
      control.replaceChildren(new Option(selector === "[data-space-kind]" ? "全部图片" : "选择图片类型", ""));
      for (const kind of share.image_types) control.add(new Option(kindLabel(kind), kind));
    }
    window.ConsoleUI?.updatePageQuery?.("space", String(share.id));
    window.scrollTo(0, 0);
    readSpace();
  }

  async function leaveSpace() {
    const id = current?.id;
    current = null;
    ++generation;
    window.clearTimeout(timer);
    window.ConsoleUI?.updatePageQuery?.("space", "");
    index.hidden = false;
    space.hidden = true;
    gallery.replaceChildren();
    try { await reload(); } catch (e) { showToast("列表未更新，" + e.message, "error"); }
    if (current) return;
    const target = $(`[data-space-link="${lastTrigger || id + '-name'}"]`);
    target?.focus({ preventScroll: true });
    window.scrollTo(0, listTop);
  }

  function diagnosis(s, data) {
    const parts = [];
    if (!s.matched) {
      if (data.scope === "by_date" && s.outside_date !== 0)
        parts.push("这段日期内没有匹配运单，请先核对链接的开单日期范围。");
      else parts.push("当前规则没有命中运单。请核对发货人或货物品名，再试算规则。");
    }
    if (data.scope === "by_date") parts.push(`开单日期 ${data.date_from} 至 ${data.date_to}，${s.outside_date == null ? "按日期筛选" : s.outside_date + " 票在范围外"}。`);
    if (data.scope === "approved") parts.push(`仅审核通过，${s.unapproved} 票未通过或未找到审核记录。`);
    if (s.unsigned) parts.push(`未签收 ${s.unsigned} 票。`);
    if (s.unlinked) parts.push(`未绑定可取图平台 ${s.unlinked} 票。`);
    if (s.unchecked) parts.push(`尚未取图 ${s.unchecked} 票。`);
    if (s.failed) parts.push(`取图失败 ${s.failed} 票，可查看运单补查。`);
    if (s.no_images) parts.push(`平台上次未返回图片 ${s.no_images} 票。`);
    if (s.matched && s.archived && !s.visible) parts.push("已有归档，请核对图片类型和已移出记录。");
    if (s.matched && current.image_types.includes("sender_label")) parts.push("寄件单需手动补传。");
    if (s.capped) parts.push("仅统计最新 5,000 票及本链接人工维护的运单，可按平台和完整单号精确核对。");
    return parts.join(" ");
  }

  function showStatus(data) {
    const s = lastStats = { ...lastStats, ...data.stats };
    current.record_version = data.record_version;
    current.active = data.active;
    $("[data-space-status]").textContent = data.active ? "生效中 · 客户只读" : "未生效 · 仅供后台查看";
    $("[data-space-stats]").replaceChildren(line("匹配运单", s.matched + (s.capped ? "+" : "") + " 票"),
      line("可取图运单", s.fetchable + " 票"), line("已归档", s.archived + " 张"), line("共享中", s.visible + " 张"));
    const reason = $("[data-space-reason]");
    reason.textContent = diagnosis(s, data);
    reason.hidden = !reason.textContent;
    reason.classList.toggle("needs-action", !s.visible || Boolean(s.failed));
    const states = { pending: "等待首次刷新", queued: "已提交刷新", running: "正在取图", ok: "上次刷新完成", partial: "部分完成", error: "刷新异常" };
    const state = data.refresh_state;
    $("[data-space-reload]").hidden = Boolean(data.active && $("[data-space-refresh]") && state === "ok");
    $("[data-space-progress]").textContent = [states[state] || "尚无刷新记录", data.last_refreshed,
      ["error", "partial"].includes(state) ? data.refresh_message : ""].filter(Boolean).join(" · ");
    for (const b of $$("[data-space-tab]")) {
      const removed = b.dataset.spaceTab === "removed";
      b.textContent = removed ? "已移出 " + s.hidden : "共享中 " + s.visible;
      b.setAttribute("aria-pressed", String(b.dataset.spaceTab === tab));
    }
    for (const b of $$("[data-space-add],[data-space-refresh]")) b.hidden = !data.active;
    if ($("[data-space-refresh]")) $("[data-space-refresh]").disabled = state === "running" || state === "queued";
  }

  function imageURL(item, thumb) {
    const p = new URLSearchParams({id: current.id, image: item.image_id, tab});
    if (thumb) p.set("thumb", "1");
    return "/receipts/shares/image?" + p;
  }

  function imageTile(item) {
    const tile = el("article", "space-tile"), title = platformLabel(item.platform) + " · " + item.waybill_no;
    const image = el("img");
    image.loading = "lazy";
    image.alt = kindLabel(item.kind) + " · " + item.waybill_no;
    const view = opButton("", () => {
      $("[data-space-label]").textContent = title + " · " + kindLabel(item.kind);
      const full = $("[data-space-full]"), status = $("[data-space-load]");
      status.textContent = "正在读取原图…";
      full.onload = () => { status.textContent = ""; };
      full.onerror = () => { status.textContent = "图片读取失败或已被移出，请重新读取。"; };
      full.src = imageURL(item, false);
      preview.showModal();
    });
    view.className = "space-thumb";
    view.setAttribute("aria-label", "查看原图 " + title);
    view.append(image);
    image.onerror = () => { view.textContent = "缩略图读取失败，查看原图"; };
    image.src = imageURL(item, true);
    const details = el("div", "space-caption");
    details.append(el("strong", "", title));
    if (item.shipment_no) details.append(el("span", "share-hint", "发货单 " + item.shipment_no));
    details.append(el("span", "share-hint", [kindLabel(item.kind), item.is_upload ? "本链接补传" : "平台归档", item.doc_date].filter(Boolean).join(" · ")));
    if (page.dataset.shareEdit === "1" && current.active) {
      const hide = tab === "visible";
      const button = opButton(hide ? "移出本链接" : "恢复到本链接", async () => {
        const selected = current;
        if (working || (hide && !await boyiAsk(`从「${selected.customer_name}」这条链接移出 ${title} 的${kindLabel(item.kind)}？原始档案保留，可恢复。`))) return;
        if (selected !== current) return;
        await mutate(hide ? "hide" : "restore", {image_id:item.image_id}, hide ? "已移出，原始档案保留" : "已恢复到本链接");
      });
      button.className = "share-link-btn" + (hide ? " needs-action" : "");
      details.append(button);
    }
    tile.append(view, details);
    return tile;
  }

  async function readSpace(brief = false, attempt = 0) {
    if (!current) return;
    const ticket = ++generation;
    window.clearTimeout(timer);
    const note = $("[data-space-feedback]");
    const query = new URLSearchParams({id: current.id, tab, page: pageNo, q: $("[data-space-keyword]").value.trim(),
      kind: $("[data-space-kind]").value, from: $("[data-space-from]").value, to: $("[data-space-to]").value});
    if (brief && lastStats.matched != null) query.set("brief", "1");
    if (!attempt) {
      gallery.replaceChildren();
      $("[data-space-pages]").hidden = true;
      feedback(note, "正在读取共享图片…");
      if (!brief) {
        $("[data-space-stats]").replaceChildren();
        for (const selector of ["[data-space-reason]", "[data-space-progress]", "[data-space-status]"]) $(selector).textContent = "";
        for (const b of $$("[data-space-add],[data-space-refresh]")) b.hidden = true;
      }
    }
    try {
      const data = await getJSON("/receipts/shares/space?" + query);
      if (ticket !== generation) return;
      if (data.total && pageNo > Math.ceil(data.total / 24)) { pageNo = Math.ceil(data.total / 24); return readSpace(); }
      showStatus(data);
      gallery.replaceChildren(...data.items.map(imageTile));
      const filtered = ["q", "kind", "from", "to"].some(k => query.get(k));
      $("[data-space-clear]").hidden = !filtered;
      feedback(note, data.total ? `共 ${data.total} 张${filtered ? "符合筛选" : ""}` :
        filtered ? "没有符合筛选的图片，请调整或清除筛选。" : tab === "removed" ? "没有已移出的图片。" : "本链接当前没有可见图片。");
      $("[data-space-pages]").hidden = data.total <= 24;
      $("[data-space-range]").textContent = `${pageNo} / ${Math.ceil(data.total / 24)}`;
      $("[data-space-prev]").disabled = pageNo <= 1;
      $("[data-space-next]").disabled = pageNo * 24 >= data.total;
      if (["pending","queued","running"].includes(data.refresh_state) && attempt < 10) {
        timer = window.setTimeout(() => {
          if (current && !working && !orders?.open && !preview.open && !customerDialog.open) readSpace(false, attempt + 1);
        }, Math.min(3000 + 1000 * attempt, 10000));
      }
    } catch (e) {
      if (ticket !== generation) return;
      $("[data-space-reload]").hidden = false;
      feedback(note, "读取失败，请重新读取。" + e.message, "error");
      gallery.replaceChildren();
    }
  }

  async function mutate(action, body, message) {
    if (working || !current) return;
    working = true;
    const selected = current;
    try {
      await post(`/receipts/shares/${selected.id}/${action}`, {record_version: selected.record_version, ...body});
      if (selected === current) showToast(message);
    } catch (e) { showToast(e.message, "error"); }
    finally {
      working = false;
      if (selected === current) await readSpace();
    }
  }

  bindClose(preview);
  preview.addEventListener("close", () => $("[data-space-full]").removeAttribute("src"));
  $("[data-space-back]").addEventListener("click", leaveSpace);
  $("[data-space-refresh]")?.addEventListener("click", () => mutate("refresh", {}, "已请求刷新，请查看取图状态"));
  $("[data-space-reload]").addEventListener("click", () => readSpace());
  $("[data-space-prev]").addEventListener("click", () => { --pageNo; readSpace(true); });
  $("[data-space-next]").addEventListener("click", () => { ++pageNo; readSpace(true); });
  $("[data-space-filter]").addEventListener("submit", e => { e.preventDefault(); pageNo=1; readSpace(true); });
  const filters = $("[data-space-filter]");
  const toggleClear = () => {
    $("[data-space-clear]").hidden = ![...filters.querySelectorAll("input[type=search],input[type=date],select")].some(f => f.value.trim());
  };
  filters.addEventListener("input", toggleClear);
  filters.addEventListener("change", toggleClear);
  $("[data-space-clear]").addEventListener("click", () => {
    for (const selector of ["[data-space-keyword]","[data-space-kind]","[data-space-from]","[data-space-to]"]) {
      $(selector).value = "";
      $(selector).dispatchEvent(new Event("boyi:sync"));
    }
    toggleClear();
    pageNo = 1;
    readSpace(true);
  });
  for (const b of $$("[data-space-tab]")) b.addEventListener("click", () => {
    tab = b.dataset.spaceTab;
    pageNo = 1;
    readSpace(true);
  });
  window.ConsoleUI?.onPageCleanup?.(() => { ++generation; ++orderEpoch; window.clearTimeout(timer); });

  if (orders) {
    const files = $("[data-order-files]"), type = $("[data-order-kind]"), submit = $("[data-order-upload]");
    const note = $("[data-order-note]"), recheck = $("[data-order-recheck]"), list = $("[data-order-rows]");
    function ready() {
      submit.disabled = working || !picked || !type.value || !files.files.length;
      recheck.disabled = working;
    }
    async function findOrders() {
      const ticket = ++orderEpoch;
      picked = null;
      files.value = "";
      recheck.hidden = $("[data-order-fields]").hidden = true;
      list.replaceChildren();
      ready();
      feedback(note, "正在核对运单…");
      try {
        const q = $("[data-order-keyword]").value.trim(), platform = $("[data-order-platform]").value;
        const data = await getJSON("/receipts/shares/space?" + new URLSearchParams({view:"orders",id:current.id,q,platform}));
        if (ticket !== orderEpoch) return;
        feedback(note, !data.orders.length ? "没有符合本链接规则的运单，请先核对匹配条件和共享范围。" :
          data.more ? "显示前 30 票，输入运单号可缩小范围。" : "请选择一票运单。");
        for (const row of data.orders) {
          const title = platformLabel(row.platform) + " · " + row.waybill_no;
          const button = opButton("", () => {
            picked = row;
            files.value = "";
            $("[data-order-fields]").hidden = false;
            recheck.hidden = !row.can_recheck;
            $("[data-order-picked]").textContent = "已选 " + title;
            for (const b of list.children) b.setAttribute("aria-pressed", String(b === button));
            feedback(note, "请选择类型和图片" + (row.can_recheck ? "，也可向平台补查缺图。" : "。"));
            ready();
          });
          button.append(el("strong","",title), el("span","share-hint", [row.day,row.status].filter(Boolean).join(" · ")));
          button.setAttribute("aria-pressed","false");
          list.append(button);
        }
      } catch (e) { if (ticket === orderEpoch) feedback(note, e.message, "error"); }
    }
    function openOrders() {
      $("[data-space-customer]").textContent = current.customer_name + " · 仅影响本链接";
      $("[data-order-filter]").reset();
      type.value = "";
      orders.showModal();
      findOrders();
    }
    $("[data-space-add]").addEventListener("click", openOrders);
    $("[data-order-filter]").addEventListener("submit", e => {e.preventDefault(); findOrders();});
    $("[data-order-filter]").addEventListener("input", () => {
      ++orderEpoch;
      picked = null;
      recheck.hidden = $("[data-order-fields]").hidden = true;
      list.replaceChildren();
      feedback(note, "请点击查找，核对运单。");
      ready();
    });
    orders.querySelector("[data-share-close]").addEventListener("click", () => { if (!working) orders.close(); });
    orders.addEventListener("cancel", e => { if (working) e.preventDefault(); });
    orders.addEventListener("close", () => {
      ++orderEpoch;
      files.value = "";
      if (current) readSpace();
    });
    type.addEventListener("change", ready);
    files.addEventListener("change", ready);
    recheck.addEventListener("click", async () => {
      if (!picked || working) return;
      working = true;
      ready();
      try {
        const data = await post(`/receipts/shares/${current.id}/recheck`, {
          record_version: current.record_version, platform:picked.platform, waybill_no:picked.waybill_no,
        });
        showToast(data.accepted ? "已提交补查，可查看刷新进度。" : "补查已记录，等待定时任务。");
        orders.close();
      } catch (e) { feedback(note, e.message, "error"); }
      finally { working = false; ready(); }
    });
    submit.addEventListener("click", async () => {
      if (working || submit.disabled) return;
      const items = Array.from(files.files);
      const meta = {platform:picked.platform, waybill_no:picked.waybill_no, kind:type.value};
      if (!await boyiAsk(`将 ${items.length} 张${kindLabel(type.value)}补传到「${current.customer_name}」的运单 ${meta.waybill_no}？客户将能立即查看。`)) return;
      working = true;
      for (const node of orders.querySelectorAll("input,button,select")) node.disabled = true;
      let completed = 0;
      try {
        for (const file of items) {
          if (!file.size || file.size > 20 * 1024 * 1024) throw new Error("每张图片需大于 0 且不超过 20 MB。");
          feedback(note, `正在上传 ${completed+1} / ${items.length}，请勿关闭页面。`);
          const id = crypto.randomUUID();
          const response = await request(`/receipts/shares/${current.id}/upload`, {
            method:"POST", credentials:"same-origin", body:file,
            headers:{"Content-Type":"application/octet-stream","X-Browser-Request-UUID":id,
              "X-Document-Metadata":encodeURIComponent(JSON.stringify({...meta,request_id:id,record_version:current.record_version}))},
          });
          const out = await response.json().catch(() => null);
          if (!response.ok || !out?.ok) throw new Error(out?.message || "未确认保存结果，请先重新读取。");
          current.record_version = out.data.record_version;
          ++completed;
        }
        showToast(`已补传 ${completed} 张图片。`);
        tab = "visible";
        pageNo = 1;
        orders.close();
      } catch (e) {
        files.value = "";
        feedback(note, `已成功 ${completed} 张，其余未确认。${e.message} 请核对后只选择缺少的图片。`, "error");
      } finally {
        working = false;
        for (const node of orders.querySelectorAll("input,button,select")) node.disabled = false;
        ready();
      }
    });
  }
  $("[data-space-rules]")?.addEventListener("click", () => {
    openCustomers();
    customerPick.value = String(current.customer_id);
    loadCustomer();
  });
  customerDialog.addEventListener("close", () => { if (current) readSpace(); });
  function openFromLocation() {
    const id = new URL(location.href).searchParams.get("space");
    const share = listing.shares.find(row => String(row.id) === id);
    if (share && current?.id !== share.id) enterSpace(share);
    else if (!id && current) leaveSpace();
    else if (id && !share) showToast("共享链接不存在或没有访问权限。", "error");
  }
  scope.addEventListener("console:querychange", openFromLocation);

  render();
  openFromLocation();
})();
