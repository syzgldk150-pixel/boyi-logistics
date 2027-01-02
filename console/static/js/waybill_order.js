/* Host-owned, same-origin human order desk. No credentials, draft storage or carrier URLs. */
(() => {
  "use strict";
  const fields = [
    "sender_name", "sender_phone", "sender_address", "receiver_name", "receiver_phone", "receiver_address",
    "goods_name_lines", "package_type_lines", "quantity_lines", "weight_kg", "volume_m3", "remark",
    "destination_site", "delivery_method", "payment_method", "receipt_required",
  ];
  const phases = {
    draft: "待补资料", quoted: "已询价", selected: "待确认", quoting: "查询中", failed: "未完成",
    checking: "复核中", submitting: "平台受理中", unknown: "待查原单", link_pending: "待关联", issued: "已出单",
  };
  const carriers = { ronghui: "融辉", yunda: "韵达", best: "百世" };
  const amounts = ["insurance_amount", "cod_amount"];
  const lookupOnly = new Set(["unknown", "submitting", "link_pending"]);
  const byField = name => document.getElementById("field_" + name);
  const getText = name => String(byField(name)?.value || "").trim();
  const node = (tag, cls, text) => {
    const el = document.createElement(tag);
    if (cls) el.className = cls;
    if (text !== undefined) el.textContent = text;
    return el;
  };
  const button = (text, callback, primary = false) => {
    const el = node("button", (primary ? "primary-btn" : "ghost-btn") + " order-btn", text);
    el.type = "button";
    el.addEventListener("click", callback);
    return el;
  };
  const focusOn = (el, block = "start") => {
    if (!el) return;
    el.focus({ preventScroll: true });
    el.scrollIntoView({ block, inline: "nearest" });
  };
  const money = value => "¥" + value;
  const comparableAmount = value => String(value).replace(/(\.\d*?)0+$/, "$1").replace(/\.$/, "").replace(/^0+(?=\d)/, "");
  const formatTime = value => {
    const d = new Date(value);
    return Number.isNaN(d.getTime()) ? "" : d.toLocaleString("zh-CN", { hour12: false });
  };
  function validateQuoteRequest(values) {
    if ((values.receiver_address || "").length < 5) return "请填写完整的收件地址。";
    for (const key of ["weight_kg", "volume_m3"]) {
      const name = key === "weight_kg" ? "重量（公斤）" : "实际体积（立方米）";
      if (byField(key)?.validity?.badInput || !/^[0-9]{1,8}(?:\.[0-9]{1,6})?$/.test(values[key] || "")
          || !(Number(values[key]) > 0)) return "请填写大于零的" + name + "。";
    }
    return "";
  }
  function readFields() {
    const data = {};
    for (const key of fields) {
      const el = byField(key);
      if (!el) continue;
      if (el.type === "checkbox") data[key] = el.checked;
      else if (getText(key)) {
        data[key] = getText(key);
      }
    }
    return data;
  }
  function rawLines(lines) {
    const el = node("div", "order-lines");
    for (const line of lines) el.append(node("div", "", line));
    return el;
  }
  function offerTitle(row) {
    return [row.label, row.product && !row.label.includes(row.product) ? row.product : "", row.service_name]
      .filter(Boolean).join(" · ");
  }
  function renderProvider(provider, view, perform) {
    const section = node("section", "order-provider");
    section.tabIndex = -1;
    section.dataset.carrier = provider.platform;
    section.setAttribute("aria-label", provider.name + "报价");
    const top = node("div", "order-row");
    const choices = Object.values(provider.notices).flatMap(n => n.choices || []);
    const pending = choices.length && !provider.offers.length;
    const badge = pending ? "待选服务" : provider.error ? "未取到价格" : provider.offers.length + " 项方案";
    top.append(node("h3", "", provider.name),
      node("span", "order-pill " + (pending ? "is-warning" : provider.error ? "is-error" : "is-ok"), badge));
    section.append(top);
    if (provider.error) section.append(node("p", "order-status is-error", provider.error));
    const offers = node("div", "order-offers");
    for (const row of provider.offers) {
      const selected = row.id === view.selected;
      const line = node("div", "order-offer");
      const about = node("div", "order-offer-name");
      about.append(node("span", "", offerTitle(row)),
        node("span", "order-caption", [row.delivery, row.site || "网点待核对"].join(" · ")));
      line.append(about, node("strong", "order-price", money(row.amount)));
      if (selected) line.append(node("span", "order-picked", "已选"));
      else if (view.editable) {
        const choose = button("选择", () => perform("select", { offer: row.id }));
        choose.setAttribute("aria-label", "选择" + provider.name + " " + offerTitle(row) + " " + row.delivery);
        line.append(choose);
      }
      offers.append(line);
    }
    if (offers.childElementCount) section.append(offers);
    const siteNotes = [];
    for (const [mode, notice] of Object.entries(provider.notices)) {
      const ticket = node("div", "order-ticket" + (notice.lines.length ? " has-notice" : ""));
      const scope = notice.scope === "ticket" ? "本票" : notice.scope === "site" ? "网点" : "待核实";
      ticket.append(node("strong", "", mode + " · 加收信息（" + scope + "）"));
      if (notice.lines.length) {
        for (const text of notice.lines) ticket.append(node("div", "", text));
      } else {
        ticket.append(node("div", "", notice.scope === "ticket" ? "原站未显示本票提示" : "未取得本票加收提示"));
      }
      if (notice.site) siteNotes.push(mode + "网点  " + notice.site);
      siteNotes.push(...notice.site_details);
      for (const option of notice.choices) {
        const picked = notice.selected === option.value;
        const select = button((picked ? "已选 · " : "选服务并查价 · ") + option.label,
          () => perform("service", { choice: option.value }));
        select.disabled = picked || !view.editable || view.phase === "quoting";
        ticket.append(select);
      }
      section.append(ticket);
    }
    if (!Object.keys(provider.notices).length) section.append(node("div", "order-caption", "加收信息未核实"));
    if (provider.warnings.length) section.append(node("div", "order-warning", provider.warnings.join("\n")));
    const all = [...new Set([...siteNotes, ...provider.details])];
    if (all.length) {
      const details = node("details", "order-detail");
      details.open = true;
      details.append(node("summary", "", "网点与计费明细"), rawLines(all));
      section.append(details);
    } else section.append(node("p", "order-caption", "未取得网点明细"));
    return section;
  }
  const readImage = file => new Promise((resolve, reject) => {
    if (!file || !file.size || file.size > 8 * 1024 * 1024 || !/^image\/(png|jpeg|webp)$/.test(file.type)) {
      reject(new Error("请选择不超过 8 MB 的 JPG、PNG 或 WebP 图片。"));
      return;
    }
    const reader = new FileReader();
    reader.onerror = () => reject(new Error("图片读取失败，请重新选择。"));
    reader.onload = () => resolve(String(reader.result).split(",")[1]);
    reader.readAsDataURL(file);
  });
  function mount({ form, request, requestId, savedId, savedMode, savedReady, validateManual, previewSaved, sync, clearErrors,
                   resetForm, clearAddressContext }) {
    const root = form.closest("[data-manual-workbench]");
    const $ = selector => root.querySelector(selector);
    const panel = $("[data-quote-panel]");
    if (!panel || panel.dataset.mounted) return;
    panel.dataset.mounted = "1";
    const summary = $("[data-order-status]");
    const results = $("[data-order-results]");
    const decision = $("[data-order-decision]");
    const flash = $("[data-order-flash]");
    const reviewBar = $("[data-order-review]");
    const reviewText = $("[data-order-review-summary]");
    const reviewNext = $("[data-order-review-next]");
    const history = $("[data-order-history]");
    const messageBox = $("[data-order-message]");
    const messageInput = $("[data-order-message-input]");
    const messageApply = $("[data-order-message-apply]");
    const messageError = $("[data-order-message-error]");
    const settings = $("[data-order-settings]");
    const imageFile = $("[data-order-image]");
    const commands = name => $('[data-order-command="' + name + '"]');
    const api = async (params, id = requestId()) => {
      const reply = await request(panel.dataset.orderEndpoint, {
        method: "POST", cache: "no-store",
        headers: { "Content-Type": "application/json", "X-Browser-Request-UUID": id },
        body: JSON.stringify(params),
      }, params.action === "confirm" ? 410000 : 185000);
      if (!reply?.ok || !reply.data || typeof reply.data !== "object") throw new Error("未能核实本次返回，请先刷新状态。");
      return reply.data;
    };
    let current = null, scanner;
    let busy = false, filling = false, dirty = false, blocked = false, refreshing = false;
    let epoch = 0, timer = 0, pending = false, creation = null, heldFunds = false;
    const read = () => readFields();
    const manual = () => Object.fromEntries([...fields, ...amounts, "open_date", "freight_fee", "transfer_fee"]
      .map(key => ["field_" + key, key === "receipt_required" ? (byField(key).checked ? "1" : "0") : getText(key)]));
    const printRequested = () => Boolean(form.querySelector("[name=auto_print]")?.checked);
    const preview = async id => {
      try { await previewSaved(id); }
      catch (_) { note("已保存，打印预览未打开。请只重开预览，勿重复保存或开单。", true); }
    };
    const review = () => heldFunds || amounts.some(key => getText(key) && !/^0+(\.0+)?$/.test(getText(key)));
    const snapshot = () => JSON.stringify([read(), review()]);
    const priceKey = data => JSON.stringify([data.receiver_address, data.weight_kg, data.volume_m3]);
    let last = snapshot(), priced = "", flight = null;
    const ref = () => ({ id: current.id, version: current.version });
    const note = (message, error = false) => {
      flash.hidden = !message;
      flash.textContent = message || "";
      flash.classList.toggle("is-error", error);
    };
    const status = (message, error = false, changed = false) => {
      summary.textContent = message;
      summary.classList.toggle("is-error", error);
      summary.classList.toggle("is-changed", changed);
    };
    const prompt = "填好收件地址、重量和体积后自动询价。";
    const lock = () => busy || blocked || savedMode() === "editing" || (savedId && !savedReady())
      || (current && !current.editable);
    const controls = () => {
      for (const op of ["save", "quote", "image"]) commands(op).disabled = Boolean(lock()) || (op === "image" && Boolean(savedId));
      commands("quote").disabled ||= Boolean(flight);
      commands("image").disabled ||= Boolean(flight);
      commands("text").disabled = Boolean(savedId || flight || lock());
      commands("camera").disabled = Boolean(savedId || flight || !scanner || (lock() && !commands("camera").matches('[aria-expanded="true"]')));
      scanner?.update();
      commands("recent").disabled = busy;
      commands("refresh").disabled = Boolean(busy || flight);
      commands("next").hidden = Boolean(savedId) || !current;
      commands("next").disabled = busy;
      $("[data-order-foot]").hidden = !current;
      $("[data-order-reprice]").textContent = current?.providers?.length ? "重新询价" : "查询报价";
      for (const area of [results, decision]) area.inert = busy;
      panel.setAttribute("aria-busy", String(busy));
      if (dirty) {
        delete panel.dataset.orderPrefill;
        for (const btn of decision.querySelectorAll("button")) btn.disabled = true;
      }
      // Only a reference is exposed on the signed desk. The active-tab helper
      // must request the exact current selection from this session before fill.
      if (!dirty && !lock() && !savedId && !review() && current?.phase === "selected"
          && Object.hasOwn(carriers, current.prefill_platform) && last === snapshot()) {
        panel.dataset.orderPrefill = JSON.stringify({ id: current.id, version: current.version,
          offer: current.selected, platform: current.prefill_platform });
      } else delete panel.dataset.orderPrefill;
    };
    const resetView = (hint = "待询价") => {
      delete panel.dataset.orderPrefill;
      results.replaceChildren();
      decision.replaceChildren();
      decision.hidden = true;
      for (const item of root.querySelectorAll("[data-quote-provider]")) {
        item.disabled = true;
        item.querySelector("strong").textContent = hint;
      }
      $("[data-order-stamp]").textContent = "";
    };
    const apply = (data, differentTicket) => {
      if (savedId) return;
      // Check every value off-form first. A select can reject an option, and a number
      // input can silently empty itself when a card contains text instead of a value.
      const changes = [];
      for (const key of fields) {
        const el = byField(key);
        if (!el) continue;
        if (el.type === "checkbox") {
          changes.push([el, "checked", data[key] === true]);
          continue;
        }
        const value = key === "delivery_method" && data[key] === "派送" ? "送货" : data[key] ?? "";
        const probe = el.cloneNode(true);
        probe.value = value;
        if (probe.value !== value) {
          const label = el.labels?.[0]?.textContent.trim() || "开单字段";
          throw new Error("这票的「" + label + "」无法在当前表单完整显示。已保留原表单，请回原记录核实。");
        }
        changes.push([el, "value", value]);
      }
      filling = true;
      try {
        if (differentTicket || getText("receiver_address") !== (data.receiver_address || "")) {
          clearAddressContext(differentTicket);
        }
        for (const [el, property, value] of changes) el[property] = value;
        clearErrors();
        sync();
        byField("receiver_address")?.dispatchEvent(new Event("change", { bubbles: true }));
      } finally {
        filling = false;
        last = snapshot();
      }
    };
    let reviewQueue = [], reviewIndex = 0;
    const showRecognition = view => {
      const info = view?.recognition;
      const pendingFields = [], suggestions = [];
      for (const key of fields) {
        const el = byField(key);
        if (!el) continue;
        delete el.dataset.orderOcr;
        if (info?.status !== "done" || savedId || !view.editable) continue;
        if (info.uncertain?.includes(key) && !getText(key)) {
          el.dataset.orderOcr = "uncertain";
          pendingFields.push(el);
        } else if (info.suggested?.includes(key) && getText(key) && getText(key) === view.fields[key]) {
          el.dataset.orderOcr = "suggested";
          suggestions.push(el);
        }
      }
      const queue = [...pendingFields, ...suggestions];
      if (queue.length !== reviewQueue.length || queue.some((el, i) => el !== reviewQueue[i])) reviewIndex = 0;
      reviewQueue = queue;
      reviewBar.hidden = !queue.length;
      if (!queue.length) return;
      const engine = info.engine === "paddle" ? "PaddleOCR" : "千问";
      const uncertain = pendingFields.length ? "，另有 " + pendingFields.length + " 项读不清" : "";
      reviewText.textContent = engine + " 识别建议 " + suggestions.length + " 项" + uncertain + "，请对照原单核实。";
    };
    reviewNext.addEventListener("click", () => {
      if (!reviewQueue.length) return;
      focusOn(reviewQueue[reviewIndex++ % reviewQueue.length], "center");
    });
    let openingLabel = false;
    const openIssuedLabel = async (view, kind) => {
      const receipt = view.receipt;
      if (openingLabel || current !== view || blocked || !receipt || view.phase !== "issued" || !view.manual_id) return;
      openingLabel = true;
      const report = (text, error) => {
        if (current === view) note(text, error);
      };
      report("正在核对原站运单…");
      try {
        if (!window.BoyiPlatformLabel?.openForWaybill) throw new Error("打印组件未加载，请刷新页面。");
        await window.BoyiPlatformLabel.openForWaybill({
          id: view.manual_id, source: "manual", queryNumber: view.manual_number, issued: true,
          platform: receipt.platform, number: receipt.number, kind,
        }, report);
      } catch (error) {
        report((error.message || "未能打开标签。") + " 请核对原单，勿重复开单。", true);
      } finally {
        openingLabel = false;
      }
    };
    const addLabelActions = view => {
      const platform = view.receipt.platform;
      if (view.phase !== "issued" || !view.manual_id || !Object.hasOwn(carriers, platform)) return;
      if (platform === "best") {
        decision.append(button("百世运单补打", () => openIssuedLabel(view, "main")));
      } else {
        decision.append(button("打印子单标签", () => openIssuedLabel(view, "child"), true),
          button("打印原站主面单", () => openIssuedLabel(view, "main")));
        if (view.fields.receipt_required) {
          decision.append(button("打印回单标签", () => openIssuedLabel(view, "receipt")));
        }
      }
      const download = node("a", "order-caption", "下载原页助手");
      download.href = "/ocr/browser-extension.zip";
      download.download = "";
      decision.append(download);
    };
    const showDecision = view => {
      const picked = (view.providers || []).flatMap(p => p.offers).find(o => o.id === view.selected);
      if (view.receipt) {
        const r = view.receipt;
        decision.append(node("strong", "", carriers[r.platform] + " · " + r.number),
          node("span", "", "平台系统价 " + money(r.system_price)));
        addLabelActions(view);
      } else if (picked) {
        decision.append(node("strong", "", "已选 " + carriers[picked.platform] + " · " + money(picked.amount)),
          node("div", "", [offerTitle(picked), picked.delivery, picked.site].filter(Boolean).join(" · ")));
        if (picked.surcharges.length) {
          decision.append(node("div", "order-warning", "加收信息\n" + picked.surcharges.join("\n")));
        }
      }
      if (view.review_reason && view.review_reason !== view.blocked) {
        decision.append(node("div", "order-warning", view.review_reason));
      }
      if (view.manual_id) {
        decision.append(node("div", "order-caption", "博益单 " + (view.manual_number || "已保存")));
        if (view.phase === "issued" || (!view.receipt && view.phase === "draft")) {
          decision.append(button("重新打开博益单预览", () => preview(view.manual_id)));
        }
      }
      if (view.phase === "selected" && picked) {
        if (view.blocked) decision.append(node("div", "order-warning", view.blocked));
        if (view.can_estimate || view.can_recheck) {
          const calculate = button(view.can_recheck ? "按实际件数复核韵达" : "按本票资料核价",
            () => perform("estimate", { offer: picked.id }));
          calculate.disabled = dirty || blocked || review();
          decision.append(calculate);
        }
        if (!dirty && (view.final || view.recheck)) {
          const final = view.final || view.recheck;
          const label = view.recheck ? "韵达复核价 " : "平台开单价 ";
          if (view.recheck) {
            decision.append(node("div", "", final.pieces + " 件 · " + final.delivery + " · " + final.site));
          }
          decision.append(node("strong", "order-price", label + money(final.amount)),
            node("div", "order-caption", "计费重量 " + (final.chargeable_weight ? final.chargeable_weight + " kg" : "原站未返回")));
          if (comparableAmount(final.amount) !== comparableAmount(picked.amount) || JSON.stringify(final.surcharges) !== JSON.stringify(picked.surcharges)) {
            decision.append(node("div", "order-warning", "与试算价 " + money(picked.amount) + " 或加收提示有差异，请核对。"));
          }
          decision.append(rawLines(final.details.length ? final.details : ["原站未返回费用明细"]),
            rawLines(final.surcharges.length ? final.surcharges : ["原站未显示本票加收提示"]),
            node("div", "", view.recheck ? "本次只复核价格，未领号、未提交。" :
              view.manual_id ? "将复用原博益单，仅提交所选平台。" : "确认后先保存博益单，再提交所选平台。"));
        }
        const submit = button("确认开平台单", () => perform("confirm", { offer: picked.id }), true);
        submit.classList.add("order-confirm");
        submit.disabled = !view.can_confirm || !view.final || dirty || blocked || review();
        decision.append(submit);
        if (picked.platform === view.prefill_platform && !savedId && !review()) {
          const help = node("div", "order-caption",
            "如需原站预填，请用浏览器的「博益原站预填」扩展接收本票，再到本人已打开的独立录入页填入。");
          const download = node("a", "", "下载预填扩展");
          download.href = "/ocr/order-prefill.zip";
          download.download = "";
          help.append(" ", download);
          decision.append(help);
        }
      }
      if (lookupOnly.has(view.phase)) {
        decision.append(button(view.phase === "link_pending" ? "只核对本地关联" : "只查询原单",
          () => perform("reconcile"), true));
      }
      decision.hidden = !decision.childElementCount;
    };
    const render = view => {
      resetView(view?.phase === "quoting" ? "查询中" : "待询价");
      showRecognition(view);
      if (!view) { status(prompt); controls(); return; }
      const missing = view.missing || [];
      const progress = view.phase === "quoting" ?
        "已返回 " + (view.providers?.length || 0) + "/3 家，有报价即可选择。" : "";
      const summaryText = view.message || progress || (view.providers?.length
        ? (missing.length ? "还需补齐" + missing.join("、") + "。" : phases[view.phase] + "，请核对报价和网点。")
        : "资料已暂存。可以从本人飞书私聊或后台继续。");
      status(summaryText, view.phase === "failed" || view.phase === "unknown", Boolean(view.changed));
      if (view.notification) note(view.notification, true);
      showDecision(view);
      for (const provider of view.providers || []) {
        const item = Array.from(root.querySelectorAll("[data-quote-provider]"))
          .find(el => el.dataset.quoteProvider === provider.platform);
        if (!item) continue;
        const count = provider.offers.length;
        const service = Object.values(provider.notices).some(n => n.choices?.length);
        const prices = item.querySelector("strong");
        prices.replaceChildren();
        if (!count) prices.textContent = service ? "待选服务" : "未取到价格";
        for (const offer of provider.offers) {
          prices.append(node("span", "", (count > 1 ? offer.delivery + " " : "") + money(offer.amount)));
        }
        item.disabled = false;
        results.append(renderProvider(provider, view, perform));
      }
      $("[data-order-stamp]").textContent = [phases[view.phase], view.at && formatTime(view.at)].filter(Boolean).join(" · ");
      controls();
    };
    const cancelSchedule = () => {
      if (!timer) return false;
      clearTimeout(timer);
      timer = 0;
      return true;
    };
    const changedElsewhere = message => {
      blocked = true;
      cancelSchedule();
      pending = false;
      resetView("待刷新");
      status(message, true);
      note(message, true);
      controls();
    };
    const confirmSwitch = async (message, options) => {
      // A queued save must not outlive the old ticket while the operator is deciding.
      const resume = cancelSchedule();
      const start = epoch;
      const accepted = await window.boyiAsk(message, options);
      // The feedback component resolves before its closing animation releases focus.
      const closing = document.querySelector("dialog.bf-confirm.is-leaving[open]");
      if (closing) await new Promise(resolve => closing.addEventListener("close", resolve, {once: true}));
      if (start !== epoch || busy) return false;
      if (!accepted && resume) schedule();
      return accepted;
    };
    const confirmReplace = async () => !dirty || await confirmSwitch("当前输入还未保存。加载最新资料会替换开单字段，是否继续？",
      { ok: "加载最新资料", tone: "danger" });
    const display = (view, replace) => {
      if (!view?.id || !Number.isInteger(view.version) || !view.fields || view.kind !== "order") {
        throw new Error("本票资料不完整，请从开单记录重新核对。");
      }
      if (replace) {
        apply(view.fields, view.id !== current?.id);
        heldFunds = Boolean(view.financial_review && !amounts.some(k => getText(k)));
      }
      if (current?.id !== view.id) flight = null;
      current = view;
      if (!savedId) {
        form.inert = Boolean(view.manual_id);
        if (view.manual_number) byField("waybill_no").value = view.manual_number;
      }
      priced = view.providers?.length || view.phase === "quoting" ? priceKey(view.fields) : "";
      creation = null;
      dirty = false;
      blocked = false;
      last = snapshot();
      render(view);
    };
    const refresh = async (quiet = false) => {
      if (!current || busy || refreshing || flight || (quiet && (dirty || blocked || document.hidden))) return;
      if (!quiet && !await confirmReplace()) return;
      const start = epoch;
      const key = current.id;
      refreshing = true;
      try {
        const view = await api({ action: "status", id: key });
        if (busy || current?.id !== key || start !== epoch || view.version < current.version) return;
        if (!quiet || current.version !== view.version || current.editable !== view.editable) {
          if (quiet && JSON.stringify(view.fields) !== JSON.stringify(current.fields)) {
            changedElsewhere("另一入口更新了资料，请刷新本票核对。");
            return;
          }
          display(view, !quiet);
          note(quiet ? "已同步另一入口的最新状态。" : "已读取最新记录。");
        }
      } catch (error) {
        if (!busy && key === current?.id && start === epoch && (!quiet || current.can_confirm)) {
          changedElsewhere(error.message);
        }
      } finally {
        refreshing = false;
      }
    };
    const ensureDraft = async data => {
      if (current) return;
      const params = { action: "start", fields: data, financial_review: review() };
      if (savedId && savedReady() && savedMode() === "locked") params.manual_id = Number(savedId);
      if (!creation) creation = { params, id: requestId() };
      current = await api(creation.params, creation.id);
      creation = null;
      if (!current.id || !current.version || current.kind !== "order") throw new Error("无法核实开单草稿。");
      controls();
    };
    const schedule = () => {
      cancelSchedule();
      if (blocked || savedId || current?.editable === false) return;
      const ready = !validateQuoteRequest(read());
      if (!ready && !current && !busy) return;
      if (busy || flight) { pending = true; return; }
      timer = window.setTimeout(() => {
        timer = 0;
        perform(ready && priced !== priceKey(read()) ? "quote" : "save", {}, true);
      }, 850);
    };
    // The pending POST owns the round. Only signed status reads are polled.
    // Neither a progress read nor a late final response writes into the form.
    async function query(params, data) {
      const run = { key: priceKey(data), id: params.id, request: requestId() };
      flight = run;
      priced = run.key;
      const active = () => flight === run && current?.id === run.id && !blocked;
      const merge = view => {
        if (!active() || view.id !== run.id || view.version <= current.version) return;
        if (view.round && view.round !== run.request) {
          changedElsewhere("另一入口已更新本票，请刷新后核对。");
          return;
        }
        current = view;
        if (priceKey(read()) !== run.key) return;
        render(view);
      };
      let poll;
      const update = async () => {
        if (!active()) return;
        if (!busy && !document.hidden && priceKey(read()) === run.key) {
          try {
            const view = await api({ action: "status", id: run.id });
            if (!busy && view.round === run.request) merge(view);
          } catch (_) { /* The original signed POST still carries the final outcome. */ }
        }
        if (active()) poll = window.setTimeout(update, 420);
      };
      poll = window.setTimeout(update, 320);
      try {
        const view = await api(params, run.request);
        while (busy && active()) await new Promise(resolve => window.setTimeout(resolve, 40));
        if (!active()) return;
        merge(view);
        if (!dirty && current.phase !== "quoting" && !view.message &&
            window.matchMedia("(max-width: 999px)").matches) note("本轮报价已返回，请查看三家报价。");
        return current;
      } catch (error) {
        if (active()) changedElsewhere(error.message + " 请先刷新本票。");
      } finally {
        window.clearTimeout(poll);
        if (flight === run) {
          flight = null;
          controls();
          if (pending && !blocked && !flight) { pending = false; schedule(); }
        }
      }
    }
    async function perform(action, extra = {}, automatic = false) {
      if (busy || blocked || (action !== "reconcile" && lock())) return;
      if (flight && !["select", "save", "save_boyi"].includes(action)) return;
      cancelSchedule();
      const data = read();
      const validation = validateQuoteRequest(data);
      if (action === "quote" && validation) { status(validation, true); return; }
      if (action === "save" && !(current && automatic) &&
          !Object.keys(data).some(k => k !== "receipt_required" && data[k])) {
        note("请先填写本票资料。", true);
        return;
      }
      const choosing = action === "select" && current && priced === priceKey(data);
      if (!choosing && !["save", "quote", "recognize", "save_boyi"].includes(action) && (!current || dirty || last !== snapshot())) {
        changedElsewhere("资料已变动，请刷新本票并重新询价。");
        return;
      }
      if (action === "confirm" && (!current?.can_confirm || !current.final || extra.offer !== current.selected || review())) return;
      if (action === "save_boyi" || (action === "confirm" && !current.manual_id)) {
        sync();
        if (!form.reportValidity() || !validateManual()) return;
        extra.manual_form = manual();
        if (action === "confirm") extra.auto_print = printRequested();
      }
      busy = true;
      const start = ++epoch;
      if (["quote", "service", "recognize"].includes(action)) resetView("处理中");
      note("");
      const working = { quote: "正在查询三家系统价…", service: "正在按所选服务重新询价…",
        estimate: current?.can_recheck ? "正在按实际件数复核韵达…" : "正在按本票资料核价…", save_boyi: "正在保存博益单…",
        save: "正在暂存开单资料…", select: "正在核对方案…", confirm: "正在复核并提交，请勿重复操作。",
        reconcile: "只在核对已提交的原单…", recognize: "正在识别图片，已有字段优先。" };
      status(working[action]);
      if (action === "recognize") note(working[action]);
      form.inert = action === "confirm" || action === "save_boyi";
      controls();
      try {
        const existed = Boolean(current);
        await ensureDraft(data);
        if (epoch !== start) { pending = true; return; }
        if (!existed && savedId && !current.editable) {
          display(current, false);
          note("已打开本票已有记录，未重复发起。");
          return current;
        }
        let view;
        if (action === "quote" || action === "service") {
          dirty = false;
          const args = action === "quote" ? { fields: data, financial_review: review() } : extra;
          return query({ action, ...ref(), ...args }, data);
        }
        if (action === "save") {
          view = !existed && !savedId && action === "save" && JSON.stringify(current.fields) === JSON.stringify(data) ? current :
            await api({ action, ...ref(), fields: data, financial_review: review() });
        } else {
          if ((action === "recognize" || choosing) && existed && dirty) {
            current = await api({ action: "save", ...ref(), fields: data, financial_review: review() });
            if (epoch !== start) { pending = true; return; }
          }
          view = await api({ action, ...ref(), ...extra });
        }
        if (epoch !== start) {
          current = view;
          if (view.editable) pending = true;
          else changedElsewhere("本票进入了出单处理，请先刷新状态。");
          return;
        }
        if (action === "save_boyi") {
          flight = null;
          pending = false;
          if (!view.manual_id) throw new Error("博益单未核实，请先刷新。");
        }
        display(view, action === "recognize");
        if (action === "save_boyi" && printRequested()) await preview(view.manual_id);
        if (view.preview_id && view.preview_id === view.manual_id && view.phase === "issued" && view.receipt &&
            ["confirm", "reconcile"].includes(action)) {
          const accepted = await window.boyiAsk("平台已出单，是否打开原站核对并打印标签？",
            { ok: "打开原站", cancel: "暂不打印" });
          if (accepted) await openIssuedLabel(view, view.receipt.platform === "best" ? "main" : "child");
        }
        if (action === "recognize") {
          note(view.message, view.recognition?.status === "failed");
          if (view.recognition?.status === "done" && !validateQuoteRequest(read())) pending = true;
        }
        if (action === "save" && !automatic) note("开单草稿已保存，未生成博益单。");
        if (["confirm", "select", "reconcile", "service"].includes(action)) focusOn($("#order-panel-title"));
        return view;
      } catch (error) {
        if (current) changedElsewhere(error.message + " 请先刷新本票。");
        else {
          status(error.message, true);
          note(error.message, true);
          resetView("未查询");
        }
      } finally {
        busy = false;
        form.inert = Boolean(current?.manual_id && !savedId);
        controls();
        if (pending && !blocked && !flight) { pending = false; schedule(); }
      }
    }
    function change(event) {
      if (filling || savedMode() !== "new" || event.isComposing) return;
      const key = event.target?.id?.replace(/^field_/, "");
      if (!fields.includes(key) && !amounts.includes(key)) return;
      if (amounts.includes(key)) heldFunds = false;
      const now = snapshot();
      if (now === last) return;
      last = now;
      showRecognition(current);
      epoch++;
      dirty = true;
      if (current?.editable === false || blocked) {
        if (!busy) note("本票已锁定。需要录入下一票，请点击「新开一票」。", true);
        return;
      }
      const reprice = priceKey(read()) !== priced;
      if (reprice) resetView();
      else {
        if (current?.final || current?.recheck) {
          decision.replaceChildren();
          showDecision(current);
        }
        if (key === "delivery_method" && current?.selected) {
          const offer = current.providers.flatMap(p => p.offers).find(o => o.id === current.selected);
          if (getText(key) && getText(key).replace("送货", "派送") !== offer?.delivery) {
            render({ ...current, selected: "", phase: flight ? "quoting" : "quoted" });
          }
        }
        controls();
      }
      note("");
      const missing = validateQuoteRequest(read());
      status(missing || (reprice ? "资料已变动，准备重新询价…" : "计价条件未变，保留本轮报价。"));
      schedule();
    }
    let historyGeneration = 0;
    const currentHistory = generation => history.open && generation === historyGeneration;
    const load = async (id, generation, fromLink = false) => {
      if (busy || !await confirmReplace() || !currentHistory(generation)) return;
      scanner?.pause();
      cancelSchedule();
      const start = ++epoch;
      busy = true;
      controls();
      try {
        const view = await api({ action: "status", id });
        if (start !== epoch || !currentHistory(generation)) return;
        if (view.id !== id || (fromLink && !view.from_codex)) {
          throw new Error("未核实本人这票草稿，请从开单记录核对。");
        }
        if (savedId && Number(view.manual_id) !== Number(savedId)) {
          throw new Error("当前正在查看已保存的博益单，请在新的录入页打开其他票。");
        }
        if (current?.id !== id && [...amounts, "freight_fee", "transfer_fee"].some(k => getText(k)) && !savedId) {
          throw new Error("当前表单有手工费用，请在新的录入页打开其他票。");
        }
        display(view, true);
        const needsInput = validateQuoteRequest(read());
        note(view.from_codex && view.phase === "draft"
          ? "已载入 Codex 草稿。" + (needsInput || "核对资料后，点「查询报价」查看三家系统价。")
          : "已载入本人记录。正式开单前请核对收发信息和价格。");
        history.close();
        focusOn($("#order-panel-title"));
      } catch (error) {
        if (start !== epoch || !currentHistory(generation)) return;
        const box = $("[data-order-history-body]");
        box.replaceChildren(node("p", "order-error", error.message));
      } finally { busy = false; controls(); }
    };
    const recent = async () => {
      const generation = ++historyGeneration;
      const body = $("[data-order-history-body]");
      body.replaceChildren(node("p", "order-note", "正在读取本人记录…"));
      history.showModal();
      try {
        const { items } = await api({ action: "list" });
        if (!currentHistory(generation)) return;
        body.replaceChildren();
        if (!items.length) body.append(node("p", "order-note", "暂无开单记录。"));
        for (const row of items) {
          const open = node("button", "order-row order-history-item");
          open.type = "button";
          const about = [row.from_codex && "Codex", row.number, row.recipient, row.goods].filter(Boolean).join(" · ");
          open.append(node("span", "", about || "待补资料"), node("span", "order-pill", phases[row.phase] || "待核对"));
          open.addEventListener("click", () => load(row.id, generation));
          body.append(open);
        }
      } catch (error) {
        if (currentHistory(generation)) body.replaceChildren(node("p", "order-error", error.message));
      }
    };
    const next = async () => {
      if (busy || savedId) return;
      if (!await confirmSwitch("开始下一票会清空当前表单，已暂存的开单记录仍可查看。是否继续？", { ok: "新开一票" })) return;
      epoch++;
      dirty = false;
      blocked = false;
      heldFunds = false;
      pending = false;
      flight = creation = current = null;
      form.inert = false;
      priced = "";
      filling = true;
      try {
        resetForm();
        clearAddressContext(true);
        clearErrors();
        sync();
      } finally { filling = false; }
      last = snapshot();
      render(null);
      note("");
      scanner?.newTicket();
      focusOn(byField("sender_name"), "center");
    };
    const stamp = () => savedId || lock() ? "" : JSON.stringify([epoch, current?.id, current?.version, snapshot()]);
    let pasteGeneration = 0, pasteStamp = "", resumeAfterPaste = false;
    const pasteError = message => {
      messageInput.setAttribute("aria-invalid", String(Boolean(message)));
      messageError.hidden = !message;
      messageError.textContent = message;
    };
    const openMessage = () => {
      if (!stamp() || messageBox.open) return;
      scanner?.pause();
      pasteGeneration++;
      pasteStamp = stamp();
      resumeAfterPaste = cancelSchedule();
      pasteError("");
      messageInput.value = "";
      messageInput.readOnly = false;
      messageApply.disabled = true;
      messageBox.showModal();
      messageInput.focus();
    };
    messageInput.addEventListener("input", () => {
      pasteError("");
      messageApply.disabled = messageInput.readOnly || !messageInput.value.trim();
    });
    messageBox.addEventListener("close", () => {
      pasteGeneration++;
      window.BoyiFeedback?.buttonBusy?.(messageApply, false);
      messageInput.value = "";
      if (resumeAfterPaste && pasteStamp === stamp()) schedule();
      resumeAfterPaste = false;
    });
    messageApply.addEventListener("click", async () => {
      const text = messageInput.value.trim();
      if (!text || messageInput.readOnly || !messageBox.open || messageApply.disabled) return;
      const generation = ++pasteGeneration;
      const valid = () => messageBox.open && generation === pasteGeneration;
      const stale = "表单已变化，请关闭后重新核对本票。";
      if (!pasteStamp || pasteStamp !== stamp()) { pasteError(stale); return; }
      pasteError("");
      messageInput.readOnly = true;
      messageApply.disabled = true;
      window.BoyiFeedback?.buttonBusy?.(messageApply, true, "正在识别…");
      try {
        const parsed = await api({ action: "parse_text", text });
        if (!valid()) return;
        if (pasteStamp !== stamp()) throw new Error(stale);
        const incoming = parsed.fields;
        if (!incoming || typeof incoming !== "object" || !Object.keys(incoming).length ||
            Object.keys(incoming).some(k => !fields.includes(k) || k === "payment_method" || !byField(k))) {
          throw new Error("未取得可核对的客户资料，请检查原文。");
        }
        const before = read();
        // Never splice a second customer or shipment into an unrelated draft.
        const sameParty = ["receiver_name", "receiver_phone", "receiver_address"].every(k =>
          incoming[k] && before[k] === incoming[k]);
        const hasTicket = current || Object.keys(before).some(k => !k.startsWith("sender_") && before[k]) ||
          [...amounts, "freight_fee", "transfer_fee"].some(k => getText(k));
        if (hasTicket && !sameParty) throw new Error("表单已有本票资料，未混入新消息。请在空白表单办理另一票。");
        for (const [key, value] of Object.entries(incoming)) {
          const visible = key === "delivery_method" && value === "派送" ? "送货" : value;
          if (before[key] && before[key] !== visible) throw new Error("消息与已填资料有冲突，未覆盖任何字段。请先核对原单。");
        }
        const merged = { ...before, ...incoming };
        apply(merged, false);
        ++epoch;
        dirty = true;
        resumeAfterPaste = false;
        messageBox.close();
        resetView();
        const missing = validateQuoteRequest(read());
        const reminder = parsed.check_service ? "原文要求送货上门，请核对服务范围与加收条件。" : "";
        if (missing) {
          const completeContact = ["receiver_name", "receiver_phone", "receiver_address"].every(k => incoming[k]);
          if (completeContact) {
            const start = epoch + 1;
            const view = await perform("save", {}, true);
            if (!view || start !== epoch || blocked) return;
          }
          status(missing);
          note((completeContact ? "已暂存本人草稿。" : "已填入可识别资料。") + reminder + missing);
          focusOn(byField(!read().receiver_address ? "receiver_address" : !read().weight_kg ? "weight_kg" : "volume_m3"), "center");
        } else {
          const start = epoch + 1;
          const view = await perform("quote");
          if (view?.providers?.length && epoch === start && !blocked) {
            note("已填入客户资料，请核对三家报价。" + reminder);
            focusOn($("#order-panel-title"));
          }
        }
      } catch (error) {
        if (valid()) pasteError(error.message);
      } finally {
        if (valid()) {
          window.BoyiFeedback?.buttonBusy?.(messageApply, false);
          messageInput.readOnly = false;
          messageApply.disabled = !messageInput.value.trim();
        }
      }
    });
    const recognize = async (file, when, applicable = () => true) => {
      const image = await readImage(file);
      if (!applicable() || !when || stamp() !== when) throw new Error("本票资料已变动，图片未使用，请核对后重拍。");
      return perform("recognize", {image});
    };
    if (!savedId && window.BoyiOrderScanner) {
      scanner = window.BoyiOrderScanner.mount({root, stamp, recognize, focusOn, trigger: commands("camera")});
    }
    const handlers = {
      quote: () => perform("quote"), save: () => perform("save"), recent, next,
      refresh: () => refresh(), text: openMessage, image: () => imageFile.click(),
      jump: () => focusOn($("#order-panel-title")),
      settings: () => window.BoyiOrderBenchmark.open(settings, { api, node, button, readImage }),
    };
    for (const [key, handle] of Object.entries(handlers)) commands(key).addEventListener("click", handle);
    for (const item of root.querySelectorAll("[data-order-close]")) {
      item.addEventListener("click", () => item.closest("dialog").close());
    }
    for (const item of root.querySelectorAll("[data-quote-provider]")) {
      item.addEventListener("click", () => {
        const section = Array.from(results.children).find(el => el.dataset.carrier === item.dataset.quoteProvider);
        focusOn(section);
      });
    }
    imageFile.addEventListener("change", async () => {
      const file = imageFile.files[0];
      imageFile.value = "";
      if (!file) return;
      scanner?.pause();
      try { await recognize(file, stamp()); }
      catch (error) { note(error.message, true); }
    });
    // Once there is a draft both save buttons must use its single server-side
    // binding. An ordinary unquoted manual form keeps the independent POST.
    form.addEventListener("submit", event => {
      if (savedId || (!current && !creation)) return;
      event.preventDefault();
      event.stopImmediatePropagation();
      if (current?.manual_id || busy || blocked || !current) {
        note("请先核对本票保存状态，勿重复保存。", true);
        return;
      }
      perform("save_boyi");
    }, true);
    for (const type of ["input", "change", "compositionend"]) form.addEventListener(type, change);
    form.addEventListener("boyi:manual-mode", () => {
      if (savedMode() === "editing" || (savedId && savedReady())) {
        cancelSchedule();
        ++epoch;
        flight = current = null;
        priced = "";
        dirty = blocked = pending = false;
        last = snapshot();
        render(null);
        status(savedMode() === "editing" ? "请先保存博益单修改。" : "已保存的博益单，点击查询报价即可从这票发起。");
      }
      controls();
    });
    document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(true); });
    window.addEventListener("focus", () => refresh(true));
    window.setInterval(() => {
      if (!flight && current?.phase === "quoting" && !root.hidden) refresh(true);
    }, 700);
    window.setInterval(() => {
      if (current && current.phase !== "issued" && !root.hidden && root.getClientRects().length) refresh(true);
    }, 15000);
    if (savedId) status("请先核对原博益单，点击查询报价即可从这票发起。");
    controls();
    // A link opens the signed owner's existing draft only. It grants no access
    // and cannot cause a save, quote, service selection or submission.
    const draft = /^#draft=([a-f0-9]{8}-[a-f0-9]{4}-5[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12})$/.exec(location.hash);
    if (draft && !savedId && !current && !dirty && window === window.top) {
      const generation = ++historyGeneration;
      $("[data-order-history-body]").replaceChildren(node("p", "order-note", "正在核对本人草稿…"));
      history.showModal();
      load(draft[1], generation, true);
    }
  }
  window.BoyiOrderDesk = { mount };
})();
