// 派件账单 · 手机扫码分单结算（用户 2026-12-02）。
// 连续扫主单条形码（ZXing，本地 vendor/zxing-library-0.23.0.min.js，只认一维码，主单上的二维码是下单链接、不认），
// 每扫到一单“嘀”一声、画面变绿，并在列表里实时显示单号和派费（应付司机＝派送费＋增值费）。派费由 Agent 按单号
// 查派件账单得出（要实时读融辉结算，几秒钟），查询期间扫到的单下一批一起查。
// “分给司机并结算”：重新按全部单号查一次 → 没分配的分给所选司机 → 能确认的确认 → 用这些单生成司机结算单。
// 不在账单里、已分给别的司机、已在结算单里、确认不了的单只列出来，不处理（用户 2026-12-02 选）。
// 页面不计算金额规则：金额都来自 Agent，这里只按万分之一的整数求和显示。
(function () {
  const main = document.querySelector(".main-content:not([hidden])") || document;
  const root = main.querySelector("[data-delivery-scan]");
  if (!root) return;
  const $ = (selector) => root.querySelector(selector);
  const canManage = root.dataset.canManage === "true";
  const requestPage = window.ConsoleUI?.pageRequest?.() || window.fetch.bind(window);
  const els = {
    draftBox: $("[data-ds-drafts]"), draft: $("[data-ds-draft]"), draftHint: $("[data-ds-draft-hint]"),
    pricing: $("[data-ds-pricing]"), driverType: $("[data-ds-driver-type]"),
    driver: $("[data-ds-driver]"), newWrap: $("[data-ds-new-wrap]"), newName: $("[data-ds-new-name]"),
    driverNote: $("[data-ds-driver-note]"), video: $("[data-ds-video]"), flash: $("[data-ds-flash]"),
    idle: $("[data-ds-idle]"), start: $("[data-ds-start]"), stop: $("[data-ds-stop]"), camError: $("[data-ds-cam-error]"),
    toast: $("[data-ds-toast]"), manual: $("[data-ds-manual]"), count: $("[data-ds-count]"), sum: $("[data-ds-sum]"),
    totalNote: $("[data-ds-total-note]"), list: $("[data-ds-list]"), empty: $("[data-ds-empty]"),
    last: $("[data-ds-last]"), refresh: $("[data-ds-refresh]"), clear: $("[data-ds-clear]"), go: $("[data-ds-go]"), save: $("[data-ds-save]"), goNote: $("[data-ds-go-note]"), result: $("[data-ds-result]"),
  };
  const draftSearch = window.DeliveryDraftSearch($("[data-draft-search]"), els.list, (row) => row.dataset.dsItem);
  const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[ch]);
  // 单号规则与 Agent 的 parse_codes 一致：字母、数字、连字符；条码里再要求至少 6 位、含数字，挡住误读的碎片。
  const CODE = /^[A-Z0-9-]{1,64}$/;
  const SCAN_CODE = /^(?=.*\d)[A-Z0-9-]{6,64}$/;

  // -- 金额：服务器给的字符串（最多 4 位小数）按万分之一整数求和，显示两位小数（四舍五入） --------------------
  const NUMERIC = /^-?\d{1,15}(\.\d{1,8})?$/;
  function units(value) {
    const raw = String(value ?? "").trim();
    if (!NUMERIC.test(raw)) return null;
    const negative = raw.startsWith("-");
    const [whole, frac = ""] = raw.replace("-", "").split(".");
    const amount = BigInt(whole || "0") * 10000n + BigInt((frac + "0000").slice(0, 4));
    return negative ? -amount : amount;
  }
  function money(amount) {
    if (amount == null) return "—";
    const negative = amount < 0n;
    let cents = (negative ? -amount : amount) / 100n;
    if (((negative ? -amount : amount) % 100n) >= 50n) cents += 1n;
    const digits = cents.toString().padStart(3, "0");
    const body = `${digits.slice(0, -2).replace(/\B(?=(\d{3})+(?!\d))/g, ",")}.${digits.slice(-2)}`;
    return negative && cents > 0n ? `-${body}` : body;
  }

  async function request(url, { method = "GET", body = null } = {}) {
    const headers = { "X-Requested-With": "XMLHttpRequest" };
    let payload = body;
    if (method === "POST") {
      headers["Content-Type"] = "application/json";
      const requestId = crypto.randomUUID();
      headers["X-Browser-Request-UUID"] = requestId;
      payload = JSON.stringify({ ...(body || {}), request_id: requestId });
    }
    const response = await requestPage(url, { method, credentials: "same-origin", headers, body: payload }).catch(() => {
      throw new Error(method === "POST" && !url.endsWith("/query")
        ? "网络中断，提交结果未知，请先在司机结算中核对。"
        : "网络中断，未取得查询结果，请恢复连接后重试。");
    });
    const data = await response.json().catch(() => ({}));
    if (response.status === 403) throw new Error(data.message || "当前账号没有权限进行这个操作。");
    if (!response.ok || !data.ok) {
      const error = new Error(data.message || data.error?.message || "请求没有完成，请稍后重试。");
      error.code = data.error_code || data.error?.code || "";
      throw error;
    }
    return data.data;
  }

  // -- 提示：嘀一声＋变绿（扫到新单）、低音两声（重复或不是单号） ---------------------------------------------
  let audio = null;
  function unlockAudio() {
    try {
      audio = audio || new (window.AudioContext || window.webkitAudioContext)();
      if (audio.state === "suspended") audio.resume();
    } catch (_error) { audio = null; }
  }
  function beep(frequency, duration, delay = 0) {
    if (!audio) return;
    const start = audio.currentTime + delay;
    const tone = audio.createOscillator();
    const gain = audio.createGain();
    tone.type = "square";
    tone.frequency.value = frequency;
    gain.gain.setValueAtTime(0.18, start);
    gain.gain.exponentialRampToValueAtTime(0.001, start + duration);
    tone.connect(gain).connect(audio.destination);
    tone.start(start);
    tone.stop(start + duration);
  }
  let toastTimer = 0;
  function toast(text, tone = "ok") {
    els.toast.hidden = false;
    els.toast.dataset.tone = tone;
    els.toast.textContent = text;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { els.toast.hidden = true; }, 2200);
  }
  function signal(kind, text) {
    if (kind === "ok") { beep(1760, 0.09); navigator.vibrate?.(60); } else { beep(330, 0.08); beep(330, 0.08, 0.13); }
    els.flash.dataset.tone = kind;
    els.flash.classList.remove("is-on");
    void els.flash.offsetWidth; // 重新触发动画
    els.flash.classList.add("is-on");
    toast(text, kind);
  }

  // -- 司机 ---------------------------------------------------------------------------------------------
  let drivers = [];
  function chosenDriver() {
    const value = els.driver.value;
    if (value === "new") return { id: null, isNew: true, name: els.newName.value.trim(), own_rule_count: 0 };
    return drivers.find((driver) => String(driver.id) === value) || null;
  }
  async function loadDrivers() {
    try {
      const data = await request("/finance/delivery-bills/drivers");
      drivers = (data.drivers || []).filter((driver) => driver.status === "active" && driver.service_role !== "pickup");
      els.driver.innerHTML = '<option value="">请选择司机</option>'
        + drivers.map((driver) => `<option value="${driver.id}">${esc(driver.name)}${driver.driver_type === "temporary" ? "（临时）" : ""}</option>`).join("")
        + (canManage ? '<option value="new">＋ 新司机…</option>' : "");
    } catch (error) {
      els.driver.innerHTML = '<option value="">司机读取失败</option>';
      toast(error.message, "warn");
    }
    syncDriver();
  }
  function pricingHint() {
    const manual = els.pricing?.value === "manual";
    els.driverNote.hidden = !manual && !chosenDriver()?.id;
    els.driverNote.textContent = manual
      ? "扫码后可查看融辉派送费和明细。点“填写费用”录入司机费用，也可先保存待填单。切换方式不影响已扫单。"
      : "按所选司机和首次到货日预览。无到货记录时按融辉结算日计费。";
  }
  els.pricing?.addEventListener("change", pricingHint);
  function syncDriver(reprice = false) {
    const driver = chosenDriver();
    closeUndo();
    for (const [code, entry] of entries) if (entry.saved) entries.delete(code);
    draft = null;
    drafts = [];
    draftProblem = "";
    draftSeq += 1; draftLoading = false;
    els.draftBox.hidden = !driver?.id;
    els.newWrap.hidden = els.driver.value !== "new";
    pricingHint();
    if (reprice) {
      els.result.hidden = true;
      // 换司机时替换待查对象，旧请求即使稍后返回，也不能覆盖新司机的价格。
      waiting.length = 0;
      for (const [code, entry] of entries) {
        if (entry.state === "absent" || entry.row?.driver_id != null || entry.row?.status === "confirmed") continue;
        entries.set(code, { code, state: "loading", manual: entry.manual, changes: entry.changes });
        waiting.push(code);
      }
      lookup();
    }
    if (driver?.id) readDraft(null).catch(showDraftError);
    draw();
  }
  els.driver.addEventListener("change", () => syncDriver(true));
  els.newName.addEventListener("input", draw);

  // -- 已扫的单与实时查询 ----------------------------------------------------------------------------------
  // entries：单号 → { code, state: "loading" | "row" | "absent" | "error", row?, reason? }，按扫码顺序。
  const entries = new Map();
  const waiting = [];
  let lookingUp = false;
  let running = false; // 正在分给司机/确认/结算
  let undoClear = null; // “已清空 N 单 · 撤销”提示
  function closeUndo() { undoClear?.close(); undoClear = null; }

  // 草稿中的单直接读确认记录，不请求融辉。续扫成功后才把新单从临时列表移入草稿。
  let drafts = [];
  let draft = null;
  let renderedDrafts = null;
  let draftSeq = 0;
  let draftLoading = false;
  let draftProblem = "";
  const newEntries = () => [...entries.values()].filter((e) => !e.saved);
  function draftPost(action, fields = {}) {
    drawDrafts();
    return request("/finance/delivery-bills/driver-drafts", {
      method: "POST", body: { action, driver_id: chosenDriver().id,
        ...(action === "create" ? {} : { draft_id: draft.id, expected_revision: draft.revision }), ...fields }
    });
  }

  function drawDrafts() {
    const busy = running || draftLoading;
    els.driver.disabled = running || Boolean(draft && newEntries().length);
    if (els.pricing) els.pricing.disabled = running;
    els.draft.disabled = busy;
    if (renderedDrafts !== drafts) {
      els.draft.replaceChildren(new Option("不分组", ""),
        ...drafts.map((d) => new Option(`${d.name} · ${d.item_count} 单`, String(d.id))));
      renderedDrafts = drafts;
    }
    els.draft.value = String(draft?.id || "");
    for (const button of els.draftBox.querySelectorAll("[data-ds-draft-action]")) {
      const action = button.dataset.dsDraftAction;
      button.hidden = action !== "reload" && (!canManage || (action !== "create" && !draft));
      button.disabled = busy;
    }
    els.draftHint.textContent = draftProblem || (draftLoading ? "正在读取草稿…" : draft
      ? `「${draft.name}」已存 ${draft.item_count} 单，另有 ${newEntries().length} 单未存入。可续扫，等增值费到账后刷新金额。`
      : "按月分组可新建草稿，之后可续扫。");
    els.save.textContent = draft ? "确认并加入草稿" : "分配并确认，暂不结算";
    els.go.textContent = draft ? "生成结算单" : "分给司机并结算";
    els.clear.textContent = draft ? "清空新扫" : "清空";
    els.clear.disabled = running || !newEntries().length;
    els.start.disabled = running;
    els.manual.querySelector("button").disabled = running;
  }

  function showDraftError(error) {
    draftProblem = `${error.message} 请重读草稿核对，未存入的单保留在本页。`;
    toast(draftProblem, "warn");
    draw();
  }
  async function readDraft(id) {
    const driver = chosenDriver();
    if (!driver?.id) return;
    const seq = ++draftSeq;
    draftLoading = true; draftProblem = ""; draw();
    try {
      const query = new URLSearchParams({ driver_id: String(driver.id) });
      if (id) query.set("draft_id", String(id));
      const data = await request(`/finance/delivery-bills/driver-settlements/candidates?${query}`);
      if (seq !== draftSeq) return;
      const next = id ? data.drafts?.find((d) => d.id === id) : null;
      const lines = [...data.confirmed, ...(data.manual_pending || [])];
      if (id && (!next || next.item_count !== lines.length)) throw new Error("草稿已变化。");
      const unsaved = newEntries();
      closeUndo();
      entries.clear();
      drafts = data.drafts || [];
      draft = next;
      if (next) for (const line of lines) {
        const row = { ...line, item_revision: line.revision, status: line.manual_pending ? "pending" : "confirmed", driver_id: driver.id,
          draft_id: next.id, draft_name: next.name, no_delivery_fee: !line.manual_pending && line.delivery_fee == null };
        entries.set(line.tracking_number, { code: line.tracking_number, state: "row", saved: true, row });
      }
      for (const entry of unsaved) if (!entries.has(entry.code)) entries.set(entry.code, entry);
    } catch (error) {
      if (seq === draftSeq) throw error;
    } finally {
      if (seq === draftSeq) { draftLoading = false; draw(); }
    }
  }

  async function manageDraft(action, value) {
    if (running || draftLoading || !chosenDriver()?.id) return;
    if (!canManage && !["open", "reload"].includes(action)) return;
    // 弹窗需要记住仍可聚焦的触发按钮，发出请求时再禁用控件。
    running = true; stopCamera();
    try {
      if (["create", "open", "delete"].includes(action) && draft && newEntries().length) {
        toast("还有未存入的单，请先保存草稿，或处理未完成的运单后再切换。", "warn");
        return;
      }
      let id = draft?.id;
      if (action === "create" || action === "rename") {
        const name = await window.BoyiFeedback.prompt(action === "create" ? "新建结算草稿" : "重命名结算草稿",
          { label: "草稿名称", value: action === "rename" ? draft.name : "", maxLength: 60, required: true, ok: "保存" });
        if (!name?.trim()) return;
        const result = await draftPost(action, { name: name.trim() });
        id = result.id;
      } else if (action === "delete") {
        if (!await boyiAsk(`删除「${draft.name}」？${draft.item_count} 单将回到司机名下的未分组列表，保留确认金额。`)) return;
        await draftPost(action);
        id = null;
      } else if (action === "remove") {
        if (!await boyiAsk(`从「${draft.name}」移出 ${value.code}？运单和确认金额都会保留。`)) return;
        await draftPost(action, { items: [{ tracking_number: value.code, revision: value.row.item_revision }] });
      } else if (action === "open") id = value;
      els.result.hidden = true;
      els.toast.hidden = true;
      await readDraft(id);
    } catch (error) {
      if (error.code === "FINANCE_NOT_FOUND") {
        await readDraft(null).catch(showDraftError);
      }
      showDraftError(error);
    } finally {
      running = false; draw();
    }
  }
  els.draft.addEventListener("change", () => manageDraft("open", Number(els.draft.value) || null));
  els.draftBox.addEventListener("click", (event) => {
    const button = event.target.closest("[data-ds-draft-action]");
    if (button) manageDraft(button.dataset.dsDraftAction);
  });

  function addCode(raw, fromCamera) {
    if (running) return false;
    const code = String(raw || "").trim().toUpperCase();
    if (!(fromCamera ? SCAN_CODE : CODE).test(code)) {
      if (fromCamera) return false; // 摄像头读到的碎片不提示
      toast(`“${code.slice(0, 20)}”不是有效单号，只能是字母、数字和连字符。`, "warn");
      return false;
    }
    draftSearch.reveal(code);
    if (entries.has(code)) {
      signal("dup", `${code} 已经扫过了`);
      highlight(code);
      return false;
    }
    closeUndo(); // 清空后又扫了新单，就不再提供“撤销清空”，免得新旧单混在一起
    entries.set(code, { code, state: "loading", manual: els.pricing?.value === "manual" });
    waiting.push(code);
    signal("ok", `扫到 ${code}`);
    draw();
    highlight(code);
    lookup();
    return true;
  }

  async function queryCodes(codes, driver) {
    const id = driver?.id ?? null;
    const bill = await request("/finance/delivery-bills/query", {
      method: "POST", body: { codes, ...(id == null ? {} : { preview_driver_id: id }) }
    });
    if ((bill.preview_driver_id ?? null) !== id) throw new Error("未取得所选司机的派费，请重新查询。");
    return bill;
  }

  async function lookup() {
    if (lookingUp || !waiting.length) return;
    lookingUp = true;
    const manual = Boolean(entries.get(waiting[0])?.manual);
    let n = 1;
    while (n < waiting.length && n < 200 && Boolean(entries.get(waiting[n])?.manual) === manual) n++;
    const batch = waiting.splice(0, n);
    const asked = new Map(batch.map((code) => [code, entries.get(code)]));
    try {
      if (manual) {
        const bill = await window.DeliveryManual.query(request, batch, chosenDriver()?.id);
        for (const row of bill.manual_rows) {
          const code = row.tracking_number;
          if (entries.get(code) !== asked.get(code)) continue;
          const changes = asked.get(code)?.changes || {};
          entries.set(code, { code, state: "row", manual: true, changes, row: window.DeliveryManual.preview(row, changes) });
        }
        return;
      }
      const bill = await queryCodes(batch, chosenDriver());
      const rows = new Map((bill.rows || []).map((row) => [row.tracking_number, row]));
      const absent = new Map((bill.codes?.absent || []).map((item) => [item.tracking_number, item.reason]));
      const unsettled = new Map((bill.unsettled || []).map((row) => [row.tracking_number, row]));
      const missing = new Map((bill.missing_in_arrival || []).map((row) => [row.tracking_number, row]));
      let manualCount = 0;
      for (const code of batch) {
        if (entries.get(code) !== asked.get(code)) continue; // 查询期间已移除或切换草稿
        if (rows.has(code)) entries.set(code, { code, state: "row", row: rows.get(code), snapshot: bill.snapshot_id });
        else if (absent.has(code) || unsettled.has(code) || missing.has(code)) {
          const reason = absent.get(code) || missing.get(code)?.reason || "大祥S站没有这单的付派送费";
          entries.set(code, { code, state: "absent", reason, retry: missing.has(code), date: unsettled.get(code)?.arrival_date });
          manualCount += 1;
        } else entries.set(code, { code, state: "error", reason: "账单核对结果不完整，请重试。" });
      }
      if (manualCount) {
        // 读码成功与结算核对是两个结果，保留刚扫到的单号，另响低音提醒人工核实。
        const subject = batch.length === 1 ? `扫到 ${batch[0]}，` : `${manualCount} 单`;
        beep(330, 0.12, 0.15);
        toast(`${subject}需人工确认，请核对后手动存入。`, "warn");
      }
    } catch (error) {
      for (const code of batch) if (entries.get(code) === asked.get(code)) entries.set(code, { ...asked.get(code), code, state: "error", reason: error.message });
    } finally {
      lookingUp = false;
      draw();
      if (waiting.length) lookup();
    }
  }

  // 按当前所选司机判断每单能不能处理；不能处理的写明原因（只列出来）。
  function classify(entry, driver) {
    if (entry.state === "loading") return { ok: false, wait: true, tag: "查询中…" };
    if (entry.state === "error") return { ok: false, tag: "查询失败", reason: entry.reason, retry: true };
    if (entry.state === "absent") return { ok: false, tag: "不在账单里", reason: entry.reason.replace(/[。.]$/, "") + "，需人工确认", retry: entry.retry };
    const row = entry.row;
    if (row.settlement_id != null) return { ok: false, tag: "已结算", reason: `已在结算单 #${row.settlement_id} 里` };
    const mine = driver && driver.id != null && row.driver_id === driver.id;
    if (row.driver_id != null && !mine) return { ok: false, tag: "已分给别人", reason: `已分给 ${row.driver_name || "别的司机"}` };
    if (row.draft_id && !entry.saved) return { ok: false, tag: "已有草稿", reason: `已在「${row.draft_name}」中` };
    if (entry.manual && row.item_revision != null) return { ok: false, tag: "已有记录", reason: "请核对司机结算，不能重复存入。" };
    if (row.manual_pending) return { ok: false, fill: true, tag: entry.saved || entry.stored ? "已保存 · 待填" : "人工费待填",
      reason: (row.problems || []).filter((msg) => !msg.includes("日期待填") || !row.arrival_date).join(" ") };
    if (entry.manual) return { ok: true, tag: "人工填费 · 待保存" };
    if (entry.saved) return { ok: true, tag: row.entry_source === "manual" ? "手工单 · 已存入草稿" : "已存入草稿" };
    if (row.status === "confirmed") return { ok: true, tag: "已确认" };
    if (!row.can_confirm) {
      const why = (row.problems || []).join("；") || "这单现在不能确认";
      return { ok: false, tag: "确认不了", reason: why };
    }
    return { ok: true, tag: mine ? "待确认" : row.driver_id == null ? "待分配" : "待确认" };
  }

  // 每单金额（用户 2026-12-03）：到付（融辉“派到付款”取反，没有为 0）、派送费（自提单不算）、增值费
  // （融辉结算明细里设置为增值费的类型，默认付上楼费收入/付卸货费/付清点费收入，没有为 0）、
  // 其他增值费（人工录入，默认 0，算进派费）。
  function amountParts(row) {
    const delivery = row.no_delivery_fee ? "自提不算" : row.delivery_fee == null ? (row.entry_source === "manual" ? "待填" : "待计算") : money(units(row.delivery_fee));
    return [["到付", money(units(row.to_pay_amount) ?? 0n)], ["派送费", delivery],
      ["增值费", row.entry_source === "manual" && row.value_added_total == null ? "待填" : money(units(row.value_added_total) ?? 0n)], ["其他增值费", money(units(row.extra_fee) ?? 0n)]];
  }
  function pricingNote(row) {
    const date = row.date_source === "settlement" ? `按融辉结算日计费 ${row.arrival_date}`
      : row.date_source === "manual" ? `人工指定日期 ${row.arrival_date}` : `到货 ${row.arrival_date}`;
    const rule = row.delivery_rule_effective_from
      ? ` · ${row.delivery_rule_driver_id == null ? "默认" : "司机"}规则 ${row.delivery_rule_effective_from} 起` : "";
    return row.arrival_date ? `<p class="ds-hint">${esc(date + rule)}</p>` : "";
  }
  // 两种录入方式都只展示平台“付派送费”，整票收入仍由财务核对。
  function siteFee(row) {
    const fee = units(row.ronghui_delivery_fee);
    if (fee != null) return `融辉派送费 ${money(fee)} 元`;
    if (row.ronghui_delivery_fee === null && Array.isArray(row.ronghui_types)) return "融辉暂无派送结算";
    return "融辉派送费待核对";
  }

  function siteDetails(row, open) {
    const label = esc(siteFee(row));
    const parts = row.ronghui_types;
    if (!Array.isArray(parts) || !parts.length) return `<p class="ds-hint">${label}</p>`;
    return `<details class="ds-ronghui"${open ? " open" : ""}>
      <summary><span>${label}</span><span class="ds-detail-link">明细</span></summary>
      <dl>${parts.map((part) => {
        const amount = units(part.amount);
        const date = part.date ? (part.count > 1 ? "最近 " : "") + part.date : "";
        const note = [part.count > 1 ? `${part.count} 笔` : "", date].filter(Boolean).join(" · ");
        return `<div><dt>${esc(part.type)}${note ? `<small>${esc(note)}</small>` : ""}</dt>
          <dd>${amount == null ? "待核对" : money(amount) + " 元"}</dd></div>`;
      }).join("")}</dl>
    </details>`;
  }
  function canAddManual(entry) {
    if (entry.manual || entry.row?.entry_source === "manual") return false;
    return entry.state === "absent" || (entry.state === "row" && entry.row.date_source === "settlement"
      && entry.row.status === "pending" && !entry.row.can_confirm && entry.row.item_revision == null);
  }
  // 其他增值费只能在确认前、没进结算单时改（与电脑上的派件账单同一规则）。
  function extraEditable(entry) {
    return canManage && entry.state === "row" && entry.row.entry_source !== "manual" && entry.row.status !== "confirmed" && entry.row.settlement_id == null;
  }
  function extraForm(entry) {
    const row = entry.row;
    return `<form class="ds-extra" data-ds-extra-form="${esc(entry.code)}" novalidate>
      <label>其他增值费（元）<input name="amount" inputmode="decimal" autocomplete="off" value="${esc(Number(row.extra_fee || 0) ? String(row.extra_fee).replace(/\.?0+$/, "") : "0")}"></label>
      <label>原因<input name="reason" maxlength="200" autocomplete="off" placeholder="金额大于 0 时必填" value="${esc(row.extra_fee_reason || "")}"></label>
      <div class="ds-extra-actions"><button type="submit" class="ds-btn ds-btn--primary">保存</button>
        <button type="button" class="ds-btn" data-ds-extra-cancel="${esc(entry.code)}">取消</button></div></form>`;
  }

  function draw() {
    const driver = chosenDriver();
    drawDrafts();
    let count = 0; let sum = 0n; let loading = 0; let missingFee = 0;
    const items = [];
    const expanded = new Set([...els.list.querySelectorAll(".ds-ronghui[open]")].map((el) => el.closest("[data-ds-item]").dataset.dsItem));
    for (const entry of [...entries.values()].reverse()) { // 最新扫的在最上面
      const verdict = classify(entry, driver);
      const fee = entry.state === "row" ? units(entry.row.payable_total) : null;
      if (verdict.wait) loading += 1;
      if (verdict.ok) {
        count += 1;
        if (fee == null) missingFee += 1; else sum += fee;
      }
      items.push(`<li data-ds-item="${esc(entry.code)}" data-ok="${verdict.ok}"${verdict.wait ? ' data-wait="true"' : ""}>
        <div class="ds-item-main"><b class="ds-code">${esc(entry.code)}</b>
          <span class="ds-fee">${verdict.wait ? "…" : fee == null ? "—" : `${money(fee)}`}<small>${verdict.wait || fee == null ? "" : " 元"}</small></span></div>
        ${entry.state === "row" ? `<dl class="ds-amounts">${amountParts(entry.row).map(([label, value]) =>
          `<div><dt>${label}</dt><dd>${esc(value)}</dd></div>`).join("")}</dl>
          ${pricingNote(entry.row)}
          ${siteDetails(entry.row, expanded.has(entry.code))}
          ${entry.row.extra_fee_reason ? `<p class="ds-extra-reason">其他增值费原因：${esc(entry.row.extra_fee_reason)}</p>` : ""}
          ${entry.editing && extraEditable(entry) ? extraForm(entry) : ""}` : ""}
        <div class="ds-item-sub"><span class="ds-tag" data-ok="${verdict.ok}">${esc(verdict.tag)}</span>
          ${verdict.reason ? `<span class="ds-reason">${esc(verdict.reason)}</span>` : ""}
          ${canManage && (verdict.fill || (entry.manual && verdict.ok)) ? `<button type="button" class="ds-link" data-ds-fill="${esc(entry.code)}">填写费用</button>` : ""}
          ${canManage && canAddManual(entry) ? `<button type="button" class="ds-link" data-ds-manual-add="${esc(entry.code)}">手动存入</button>` : ""}
          ${verdict.retry ? `<button type="button" class="ds-link" data-ds-retry="${esc(entry.code)}">重试</button>` : ""}
          ${!entry.editing && extraEditable(entry) ? `<button type="button" class="ds-link" data-ds-extra="${esc(entry.code)}">其他增值费</button>` : ""}
          ${!entry.saved || canManage ? `<button type="button" class="ds-remove" data-ds-remove="${esc(entry.code)}" aria-label="${entry.saved ? "移出" : "删除"} ${esc(entry.code)}">${entry.saved ? "移出" : "删除"}</button>` : ""}</div></li>`);
    }
    els.list.innerHTML = items.join("");
    draftSearch.redraw(draft?.id);
    const latest = [...entries.values()].pop();
    els.last.hidden = !latest;
    if (latest) {
      const verdict = classify(latest, driver);
      const facts = latest.state === "row" ? [
        ...amountParts(latest.row).map(([label, value]) => `${label} ${value}`),
        latest.row.date_source === "settlement" ? "按融辉结算日计费 " + latest.row.arrival_date : "", siteFee(latest.row)
      ].filter(Boolean) : [];
      els.last.dataset.ok = String(verdict.ok);
      els.last.innerHTML = `<b>${esc(latest.code)}</b><span>${verdict.wait ? "查询派费中…"
        : facts.length ? facts.map((fact) => `<span class="ds-last-part">${esc(fact)}</span>`).join(" · ")
        : esc(verdict.reason || verdict.tag)}</span>`;
    }
    els.empty.hidden = entries.size > 0;
    els.count.textContent = String(count - missingFee);
    const failedCount = [...entries.values()].filter((entry) => entry.state === "error").length;
    const amount = missingFee || (!count && (loading || failedCount)) ? "待核对" : money(sum);
    els.sum.textContent = amount;
    const driverLabel=driver?.name || "待选司机";
    $("[data-ds-chosen]").textContent = driverLabel + (draft ? " · " + draft.name : "");
    $("[data-ds-back-to-actions]").textContent=`${driverLabel} · ${count-missingFee} 单 · ${amount}　返回核对 ↑`;
    root.dataset.hasScans = String(Boolean(entries.size));
    const notes = [`已扫 ${entries.size} 单`];
    if (loading) notes.push(`${loading} 单正在查派费`);
    if (missingFee) notes.push(`${missingFee} 单派费还算不出来（不计入合计）`);
    if (failedCount) notes.push(`${failedCount} 单查询失败，未计入合计`);
    const fillCount = [...entries.values()].filter((entry) => classify(entry, driver).fill).length;
    if (fillCount) notes.push(`${fillCount} 单待填，未计入合计`);
    const excluded = entries.size - count - loading - failedCount - fillCount;
    if (excluded>0) notes.push(`${excluded} 单不符合条件，已排除`);
    els.totalNote.textContent = notes.join(" · ");
    if (fillCount) els.save.textContent = draft ? "加入草稿，保留待填" : "保存待填，暂不结算";
    const problem = !canManage ? "当前账号只能查看，不能分给司机和结算。"
      : !driver ? "先选择司机。"
      : driver.isNew && !driver.name ? "请填写新司机的名字。"
      : loading ? "等派费查完再结算。"
      : missingFee ? "请重新查询缺少应付金额的单。"
      : !count && !fillCount ? "没有可以结算的单。" : "";
    els.refresh.hidden = !canManage || !refreshable().length;
    els.refresh.disabled = running || loading > 0;
    const pending = newEntries();
    const busy = running || draftLoading || Boolean(draft && draftProblem);
    els.go.disabled = Boolean(problem) || busy || Boolean(fillCount) || Boolean(draft && pending.length);
    els.save.disabled = Boolean(problem) || busy || !pending.some((entry) =>
      !entry.stored && (classify(entry, driver).ok || classify(entry, driver).fill));
    els.goNote.textContent = problem || (fillCount ? "待填单可先保存，补齐计费日期、派送费和增值费后再结算。"
      : draft && pending.length ? "先把新扫的单加入草稿，再整份生成结算单。" : "");
  }

  // 已确认（先保存过）、还没进结算单的单：可以刷新金额。
  function refreshable() {
    return [...entries.values()].filter((entry) => (draft ? entry.saved : !entry.row?.draft_id)
      && entry.state === "row" && entry.row.entry_source !== "manual" && entry.row.status === "confirmed"
      && entry.row.settlement_id == null).map((entry) => entry.code);
  }
  function revealResult() {
    if (els.result.hidden || !els.result.dataset.tone) return;
    // 扫码提示有定时隐藏，先收起以免核对金额时整页跳动。
    clearTimeout(toastTimer);
    els.toast.hidden = true;
    const block = els.result.offsetHeight > window.innerHeight / 2 ? "start" : "center";
    els.result.scrollIntoView({ block, inline: "nearest", behavior: "instant" });
  }
  els.refresh.addEventListener("click", async () => {
    const codes = refreshable();
    if (!codes.length || running) return;
    running = true;
    window.BoyiFeedback?.buttonBusy(els.refresh, true);
    draw();
    try {
      const result = await window.DeliveryRefresh.run(codes, (url, body) => request(url, { method: "POST", body }), (bill) => {
        for (const row of bill.rows || []) {
          if (!draft && entries.has(row.tracking_number)) entries.set(row.tracking_number, { code: row.tracking_number, state: "row", row, snapshot: bill.snapshot_id });
        }
      });
      if (draft) await readDraft(draft.id);
      els.result.hidden = false;
      els.result.dataset.tone = result.failed ? "warn" : "ok";
      els.result.innerHTML = window.DeliveryRefresh.html(result);
    } catch (error) {
      if (draft) showDraftError(error);
      els.result.hidden = false;
      els.result.dataset.tone = "warn";
      els.result.textContent = "刷新没有完成，请核对金额。" + (draft ? draftProblem : error.message);
    } finally {
      running = false;
      window.BoyiFeedback?.buttonBusy(els.refresh, false);
      draw();
      revealResult();
    }
  });

  function highlight(code) {
    const item = els.list.querySelector(`[data-ds-item="${CSS.escape(code)}"]`);
    if (!item) return;
    item.classList.add("is-new");
    setTimeout(() => item.classList.remove("is-new"), 1200);
  }

  els.list.addEventListener("click", async (event) => {
    if (running) return;
    const fill = event.target.closest("[data-ds-fill]");
    if (fill && canManage && !draftLoading && !draftProblem) {
      const entry = entries.get(fill.dataset.dsFill);
      if (!entry) return;
      running = true;
      stopCamera();
      draw();
      try {
        const changes = await window.DeliveryManual.fill(entry.row, siteFee(entry.row));
        if (!changes || !Object.keys(changes).length) return;
        if (entry.saved || entry.stored) {
          const driver = chosenDriver();
          if (!driver?.id || driver.id !== entry.row.driver_id) throw new Error("司机归属已变化，请核对。");
          const next = window.DeliveryManual.preview(entry.row, changes);
          if (!await boyiAsk(`保存 ${entry.code} 的修改？${next.manual_pending ? "该单仍待填。" : "确认后应付 " + money(units(next.payable_total)) + " 元。"}`)) return;
          const result = await request("/finance/delivery-bills/driver-edits", { method: "POST", body: {
            driver_id: driver.id, ...(entry.saved ? { draft_id: draft.id, draft_revision: draft.revision } : {}),
            items: [{ tracking_number: entry.code, revision: entry.row.item_revision, changes }] } });
          if (entry.saved) await readDraft(draft.id);
          else {
            const saved = result.changes?.[0];
            if (!saved || saved.tracking_number !== entry.code || units(saved.payable_total) !== units(next.payable_total))
              throw new Error("保存结果已变化，请在司机结算里重新核对。");
            entry.row = { ...next, status: next.manual_pending ? "pending" : "confirmed",
              revision: entry.row.item_revision + 1, item_revision: entry.row.item_revision + 1 };
          }
        } else {
          entry.changes = { ...entry.changes, ...changes };
          entry.row = window.DeliveryManual.preview(entry.row, changes);
        }
      } catch (error) { if (entry.saved) showDraftError(error); else toast(error.message, "warn"); }
      finally { running = false; draw(); }
      return;
    }
    const manual = event.target.closest("[data-ds-manual-add]");
    if (manual && canManage && !draftLoading && !draftProblem) {
      const entry = entries.get(manual.dataset.dsManualAdd);
      const driver = chosenDriver();
      if (!driver?.id) { toast("请先选一位已有司机。", "warn"); return; }
      if (!entry || !canAddManual(entry)) return;
      running = true;
      stopCamera();
      draw();
      try {
        const saved = await window.DeliveryManual.add({ driver, draft, code: entry.code, date: entry.date || entry.row?.arrival_date, request });
        if (!saved) return;
        if (draft) await readDraft(draft.id);
        else entries.delete(entry.code);
        els.result.hidden = false;
        els.result.dataset.tone = "ok";
        els.result.textContent = `${entry.code} 已手动存入${draft ? `「${draft.name}」` : `${driver.name}的未分组运单`}，应付 ${saved.payable_total} 元。`;
      } catch (failure) { showDraftError(failure); }
      finally { running = false; draw(); }
      return;
    }
    const remove = event.target.closest("[data-ds-remove]");
    if (remove) {
      if(running)return;
      const entry = entries.get(remove.dataset.dsRemove);
      if (entry?.saved) { manageDraft("remove", entry); return; }
      entries.delete(remove.dataset.dsRemove);
      const index = waiting.indexOf(remove.dataset.dsRemove);
      if (index >= 0) waiting.splice(index, 1);
      draw();
      if (entry) offerUndo([entry], els.result.hidden, `已移出 ${entry.code}`);
      return;
    }
    const edit = event.target.closest("[data-ds-extra], [data-ds-extra-cancel]");
    if (edit) {
      const entry = entries.get(edit.dataset.dsExtra || edit.dataset.dsExtraCancel);
      if (entry) entry.editing = Boolean(edit.dataset.dsExtra);
      draw();
      if (entry?.editing) els.list.querySelector(`[data-ds-extra-form="${CSS.escape(entry.code)}"] input`)?.focus();
      return;
    }
    const retry = event.target.closest("[data-ds-retry]");
    if (retry) {
      entries.set(retry.dataset.dsRetry, { ...entries.get(retry.dataset.dsRetry), state: "loading" });
      waiting.push(retry.dataset.dsRetry);
      draw();
      lookup();
    }
  });
  // 保存其他增值费：用这单所在的那次查询结果（30 分钟内有效），过期了就重新查这单再保存。
  els.list.addEventListener("submit", async (event) => {
    const form = event.target.closest("[data-ds-extra-form]");
    if (!form) return;
    event.preventDefault();
    const entry = entries.get(form.dataset.dsExtraForm);
    if (!entry || entry.state !== "row" || running) return;
    const amount = form.elements.amount.value.trim() || "0";
    const reason = form.elements.reason.value.trim();
    if (!/^\d{1,7}(\.\d{1,4})?$/.test(amount)) { toast("其他增值费请填 0 或正数，最多 4 位小数。", "warn"); return; }
    if (Number(amount) > 0 && !reason) { toast("填了其他增值费，请写明原因。", "warn"); form.elements.reason.focus(); return; }
    const button = form.querySelector("button[type=submit]");
    button.disabled = true;
    try {
      const result = await request("/finance/delivery-bills/extra-fee", { method: "POST", body: {
        snapshot_id: entry.snapshot, tracking_number: entry.code, fingerprint: entry.row.fingerprint, amount, reason } });
      for (const row of result.bill.rows || []) {
        const current = entries.get(row.tracking_number);
        if (current?.state === "row" && current.snapshot === entry.snapshot) {
          entries.set(row.tracking_number, { ...current, row, snapshot: result.bill.snapshot_id, editing: false });
        }
      }
      toast(`${entry.code} 其他增值费已保存`, "ok");
    } catch (error) {
      if (entries.get(entry.code) !== entry) return;
      if (error.code === "DELIVERY_SNAPSHOT_EXPIRED" || error.code === "DELIVERY_BILL_CHANGED") {
        entries.set(entry.code, { code: entry.code, state: "loading" });
        waiting.push(entry.code);
        lookup();
        toast(`${error.message} 已重新读取这单，请再保存一次。`, "warn");
      } else {
        toast(error.message, "warn");
        button.disabled = false;
        return;
      }
    }
    draw();
  });
  els.manual.addEventListener("submit", (event) => {
    event.preventDefault();
    if (running) return;
    unlockAudio();
    const input = els.manual.elements.code;
    for (const part of input.value.split(/[\s,，;；]+/).filter(Boolean)) addCode(part, false);
    input.value = "";
    input.focus({preventScroll:true});
  });
  // 清空：直接清，提示里给“撤销”（2026-12-02 用户定“直接做加撤销”，不再先弹确认框）。
  els.clear.addEventListener("click", () => {
    const saved = newEntries();
    if (running || !saved.length) return;
    const resultHidden = els.result.hidden;
    for (const entry of saved) entries.delete(entry.code);
    waiting.length = 0;
    els.result.hidden = true;
    draw();
    offerUndo(saved,resultHidden,`已清空 ${saved.length} 单`);
  });
  function offerUndo(saved, resultHidden, message) {
    closeUndo();
    undoClear = window.BoyiFeedback.undo(message, () => {
      undoClear = null;
      const later = [...entries.values()];
      entries.clear();
      for (const entry of [...saved, ...later]) {
        if (entries.has(entry.code)) continue;
        entries.set(entry.code, entry);
        // 清空时还没查完的单：查询结果已被丢掉，重新排队查。
        if (entry.state === "loading" && !waiting.includes(entry.code)) waiting.push(entry.code);
      }
      els.result.hidden = resultHidden;
      draw();
      lookup();
    });
  }

  // -- 摄像头扫码 -------------------------------------------------------------------------------------------
  let stream = null;
  let timer = 0;
  let reader = null;
  let lastCode = ""; let lastAt = 0; let pauseUntil = 0;
  const canvas = document.createElement("canvas");

  function makeReader() {
    const Z = window.ZXing;
    if (!Z) throw new Error("扫码组件没有加载，请刷新页面。");
    const hints = new Map();
    hints.set(Z.DecodeHintType.POSSIBLE_FORMATS, [Z.BarcodeFormat.CODE_128, Z.BarcodeFormat.CODE_39]);
    hints.set(Z.DecodeHintType.TRY_HARDER, true);
    const multi = new Z.MultiFormatReader();
    multi.setHints(hints);
    return multi;
  }

  function scanFrame() {
    const video = els.video;
    if (!stream || video.readyState < 2 || Date.now() < pauseUntil) return;
    const width = video.videoWidth; const height = video.videoHeight;
    if (!width || !height) return;
    // 只看画面中间（瞄准框附近）一条，速度快，也少读到别处的码。
    const cropW = Math.round(width * 0.9); const cropH = Math.round(height * 0.45);
    canvas.width = cropW; canvas.height = cropH;
    const context = canvas.getContext("2d", { willReadFrequently: true });
    context.drawImage(video, (width - cropW) / 2, (height - cropH) / 2, cropW, cropH, 0, 0, cropW, cropH);
    const Z = window.ZXing;
    try {
      const bitmap = new Z.BinaryBitmap(new Z.HybridBinarizer(new Z.HTMLCanvasElementLuminanceSource(canvas)));
      const text = reader.decodeWithState(bitmap).getText();
      const now = Date.now();
      if (text === lastCode && now - lastAt < 2500) return; // 镜头还停在同一张单上
      lastCode = text; lastAt = now;
      if (addCode(text, true)) pauseUntil = now + 700;
    } catch (_notFound) {
      // 这一帧没找到条形码，继续下一帧
    } finally {
      reader?.reset?.();
    }
  }

  async function startCamera() {
    unlockAudio();
    els.camError.hidden = true;
    if (!navigator.mediaDevices?.getUserMedia) {
      showCamError("这个浏览器不能打开摄像头。请用 iPhone 自带的 Safari 打开本页（网址要是 https）。");
      return;
    }
    try {
      reader = reader || makeReader();
      stream = await navigator.mediaDevices.getUserMedia({
        audio: false, video: { facingMode: { ideal: "environment" }, width: { ideal: 1920 }, height: { ideal: 1080 } } });
      els.video.srcObject = stream;
      await els.video.play().catch(() => {});
      root.classList.add("is-scanning");
      els.idle.hidden = true; els.stop.hidden = false;
      els.video.parentElement.scrollIntoView({ block: "start" });
      clearInterval(timer);
      timer = setInterval(scanFrame, 160);
    } catch (error) {
      stopCamera();
      const denied = error && (error.name === "NotAllowedError" || error.name === "SecurityError");
      showCamError(denied ? "没有摄像头权限。请在 Safari 地址栏左边的“大小”菜单 → 网站设置里允许使用相机，再点“打开摄像头扫码”。"
        : `摄像头打开失败：${error.message || error.name || "未知原因"}`);
    }
  }
  function stopCamera() {
    clearInterval(timer); timer = 0;
    if (stream) stream.getTracks().forEach((track) => track.stop());
    stream = null;
    els.video.srcObject = null;
    root.classList.remove("is-scanning");
    els.idle.hidden = false; els.stop.hidden = true;
  }
  function showCamError(text) { els.camError.hidden = false; els.camError.textContent = text; }
  els.start.addEventListener("click", startCamera);
  els.stop.addEventListener("click", stopCamera);
  const stopHidden = () => { if (document.hidden || main.hidden) stopCamera(); };
  document.addEventListener("visibilitychange", stopHidden);
  const visibility = new MutationObserver(stopHidden);
  if (main !== document) visibility.observe(main, {attributes:true, attributeFilter:["hidden"]});
  const resume = $("[data-ds-resume]");
  const actions = $(".ds-actions");
  const observer = new IntersectionObserver(([entry]) => {
    resume.hidden = entry.isIntersecting || entry.boundingClientRect.bottom >= 0;
  }, {threshold:0});
  observer.observe(actions);
  $("[data-ds-back-to-actions]").onclick = () => {
    $("[data-ds-total]").scrollIntoView({block:"center"});
    (els.go.disabled ? els.save : els.go).focus({preventScroll:true});
  };
  window.ConsoleUI?.onPageCleanup?.(()=>{
    observer.disconnect(); visibility.disconnect(); document.removeEventListener("visibilitychange", stopHidden);
    stopCamera(); closeUndo();
  });

  // -- 分给司机 → 确认 → 生成结算单 --------------------------------------------------------------------------
  function chunks(list, size = 200) { const out = []; for (let i = 0; i < list.length; i += size) out.push(list.slice(i, i + size)); return out; }

  async function finishSettlement(driver, lines, failures) {
    const settlement = await request("/finance/delivery-bills/driver-settlements", { method: "POST", body: {
      driver_id: driver.id, ...(draft ? { draft_id: draft.id, draft_revision: draft.revision } : { note: "手机扫码" }),
      items: lines.map((row) => ({ tracking_number: row.tracking_number, revision: row.revision })) } });
    if (draft) {
      drafts = drafts.filter((d) => d.id !== draft.id);
      draft = null;
      entries.clear();
    }
    els.result.hidden = false;
    const settled = new Set(lines.map((row) => row.tracking_number));
    for (const code of settled) {
      const entry = entries.get(code);
      if (entry?.row) entry.row = { ...entry.row, settlement_id: settlement.id };
    }
    els.result.dataset.tone = failures.length ? "warn" : "ok";
    els.result.innerHTML = `<h2>已生成结算单 #${esc(settlement.id)}</h2>
      <p>${esc(driver.name)}：${esc(settlement.item_count)} 单，应付 <b>${esc(money(units(settlement.payable_total)))}</b> 元。</p>
      <p><button type="button" class="ghost-btn" data-ds-settlement-pdf>导出 PDF 结算单</button></p>
      <p class="ds-hint">PDF 可直接转发给司机作为结账依据；在电脑上“派件账单 → 司机结算”里可以看明细、导出、标记已付款。</p>
      ${failures.length ? `<p>${failures.length} 单没处理成：</p><ul>${failures.slice(0, 20).map((item) =>
        `<li>${esc(item.tracking_number)}（${esc(item.stage)}）：${esc(item.message)}</li>`).join("")}</ul>` : ""}`;
    signal("ok", `结算单 #${settlement.id} 已生成`);
    // 2026-12-03：生成后可直接导出派件运费结算单 PDF（读结算单快照，与电脑上同一份）。
    els.result.querySelector("[data-ds-settlement-pdf]")?.addEventListener("click", async (event) => {
      const button = event.currentTarget;
      window.BoyiFeedback?.buttonBusy(button, true);
      try {
        const detail = await request(`/finance/delivery-bills/driver-settlements/${settlement.id}`);
        await window.BoyiDeliverySettlementPdf.download(detail);
      } catch (error) {
        window.boyiNotify ? window.boyiNotify(`PDF 没能生成：${error?.message || error}`) : signal("error", "PDF 没能生成");
      } finally {
        window.BoyiFeedback?.buttonBusy(button, false);
      }
    });
  }

  function sameFees(before, after) {
    return before.arrival_date === after.arrival_date && (before.date_source ?? "arrival") === (after.date_source ?? "arrival")
      && ["delivery_fee", "value_added_total", "extra_fee", "payable_total"].every(
        (key) => units(before[key]) === units(after[key]));
  }

  // 重新查询时同时核对网点派费。最终的司机结算清单只核对司机金额和计费日期。
  function sameQuote(before, after) {
    return sameFees(before, after) && units(before.ronghui_delivery_fee) === units(after.ronghui_delivery_fee);
  }

  // “先保存”只分配并确认，之后可在电脑上结算。
  async function process(settle) {
    let driver = chosenDriver();
    if (!driver || !canManage || running || draftLoading || (draft && draftProblem)) return;
    if (draft && settle && newEntries().length) return;
    const selected = [...entries.values()].filter((entry) => (settle || (!entry.saved && !entry.stored))
      && (classify(entry, driver).ok || (!settle && classify(entry, driver).fill)));
    if (!selected.length || (settle && [...entries.values()].some((entry) => classify(entry, driver).fill))) return;
    const allCodes = selected.map((entry) => entry.code);
    const manual = selected.filter((entry) => entry.manual);
    const codes = selected.filter((entry) => !entry.manual && !entry.stored).map((entry) => entry.code);
    const preview = new Map(selected.map((entry) => [entry.code, entry.row]));
    const prices = selected.filter(entry => !entry.row.manual_pending).map(entry => units(entry.row.payable_total));
    if (prices.includes(null)) { toast("应付金额未取得，请重新查询后核对。", "warn"); return; }
    const sum = prices.reduce((total, price) => total + price, 0n);
    const incomplete = selected.filter((entry) => entry.row.manual_pending).length;
    const failures = [...entries.values()].filter((entry) => entry.state === "error")
      .map((entry) => ({ tracking_number: entry.code, stage: "查询", message: entry.reason }));
    const excluded = [...entries.values()].filter(entry=>!selected.includes(entry) && !classify(entry, driver).ok);
    const reasons = [...new Set(excluded.map(e=>classify(e, driver).tag))].join("、");
    const skipped = excluded.length ? `\n另有 ${excluded.length} 单未计入（${reasons}）。` : "";
    const question = manual.length || selected.some((entry) => entry.stored)
      ? `${settle ? "生成结算单" : "保存运单"}给${driver.name}？共 ${selected.length} 单，可结算 ${selected.length - incomplete} 单，应付 ${money(sum)} 元。${incomplete ? "另有 " + incomplete + " 单待填，不计入金额。" : ""}${draft ? "将存入「" + draft.name + "」。" : ""}`
      : draft ? (settle
      ? `将「${draft.name}」整份生成结算单？司机${driver.name}，共 ${codes.length} 单，应付 ${money(sum)} 元。生成后需先退回草稿才能刷新金额。`
      : `将 ${codes.length} 单分给${driver.name}，应付 ${money(sum)} 元，确认后加入「${draft.name}」？未能确认的单仍留在扫描列表。`)
      : settle
      ? `把 ${codes.length} 单分给“${driver.name}”、确认，并生成结算单（派费合计约 ${money(sum)} 元）？\n`
        + "生成后运单锁定，未付款、未入账时超级管理员可在电脑端退回草稿修改。"
      : `把 ${codes.length} 单分给“${driver.name}”并确认，派费合计约 ${money(sum)} 元，暂不生成结算单？\n`
        + "之后在电脑上“派件账单 → 司机结算”里点这位司机就能看到并结算；想改可以先撤销确认。";
    running = true; stopCamera(); closeUndo();
    if (!await boyiAsk(question + skipped)) { running = false; draw(); return; }
    draw();
    let manualSaved = "";
    const step = (text) => { els.result.hidden = false; els.result.dataset.tone = ""; els.result.innerHTML = `<p>${esc(text)}</p>`; };
    try {
      if (draft && settle) {
        step("正在生成草稿结算单…");
        await finishSettlement(driver, codes.map((code) => entries.get(code).row), failures);
        return;
      }
      if (driver.isNew) {
        step("正在新建司机…");
        const created = await request("/finance/delivery-bills/drivers", { method: "POST", body: { name: driver.name, driver_type: els.driverType.value, service_role: "delivery" } });
        await loadDrivers();
        els.driver.value = String(created.id); syncDriver();
        driver = chosenDriver() || { id: created.id, name: driver.name };
      }
      if (manual.length) {
        step("正在复核人工填费单的融辉实结和归属…");
        const data = await window.DeliveryManual.query(request, manual.map((entry) => entry.code), driver.id);
        let changed = false;
        for (const [index, row] of data.manual_rows.entries()) {
          const entry = manual[index];
          const next = window.DeliveryManual.preview(row, entry.changes);
          if (row.item_revision != null || !sameQuote(entry.row, next)
              || ["to_pay_amount", "ronghui_amount", "settlement_weight"].some((key) => units(next[key]) !== units(entry.row[key]))) changed = true;
          entry.row = next;
        }
        if (changed) throw new Error("人工单的日期、融辉派送费或实结金额、重量或归属有变化，请重新核对。");
        const saved = await window.DeliveryManual.store(request, driver, draft, data,
          manual.map((entry) => ({ tracking_number: entry.code, changes: entry.changes })));
        manualSaved = `人工填费已保存 ${manual.length} 单。`;
        for (const entry of manual) {
          const line = saved.get(entry.code);
          entry.manual = false;
          entry.stored = true;
          entry.row = { ...entry.row, ...line, item_revision: line.revision, driver_id: driver.id,
            status: line.manual_pending ? "pending" : "confirmed" };
        }
        if (draft) await readDraft(draft.id);
        if (!codes.length && !settle) {
          step(`已保存 ${manual.length} 单${draft ? "到「" + draft.name + "」" : ""}，${incomplete} 单待填，应付 ${money(sum)} 元。${skipped}`);
          els.result.dataset.tone = failures.length ? "warn" : "ok";
          return;
        }
      }
      if (codes.length) step(`正在重新读取这 ${codes.length} 单的账单（要实时读融辉，十几秒）…`);
      // 每次分配都会重建服务端快照。用初次展示的逐单金额核对，不能只比较总数。
      let bill, rows;
      const updateBill = (next) => {
        bill = next;
        rows = new Map(bill.rows.map((row) => [row.tracking_number, row]));
        const changed = [];
        for (const code of codes) {
          const row = rows.get(code);
          entries.set(code, row ? { code, state: "row", row, snapshot: bill.snapshot_id }
            : { code, state: "absent", reason: "这次读取时已不在派件账单里" });
          if (!row || !sameQuote(preview.get(code), row) || !classify(entries.get(code), driver).ok) changed.push(code);
        }
        if (changed.length) {
          els.result.dataset.tone = "warn";
          els.result.textContent = `${manualSaved}${changed.length} 单的计费日期、来源、金额或账单状态有变化（${changed.slice(0, 3).join("、")}）。已暂停，请核对最新列表后再提交。`;
          els.result.scrollIntoView({ block: "center" });
          return false;
        }
        return true;
      };
      if (codes.length && !updateBill(await queryCodes(codes, driver))) return;
      const toAssign = codes.filter((code) => rows.get(code).driver_id == null);
      if (toAssign.length) {
        step(`正在把 ${toAssign.length} 单分给 ${driver.name}…`);
        for (const part of chunks(toAssign)) {
          const result = await request("/finance/delivery-bills/assign", { method: "POST", body: {
            snapshot_id: bill.snapshot_id, driver_id: driver.id,
            items: part.map((code) => ({ tracking_number: code, fingerprint: rows.get(code).fingerprint })) } });
          if (!updateBill(result.bill)) return;
          failures.push(...result.results.filter((item) => !item.ok).map((item) => ({ ...item, stage: "分给司机" })));
        }
      }
      const toConfirm = codes.filter((code) => {
        const row = rows.get(code);
        return row && row.driver_id === driver.id && row.status !== "confirmed" && row.can_confirm;
      });
      if (toConfirm.length) {
        step(`正在确认 ${toConfirm.length} 单…`);
        for (const part of chunks(toConfirm)) {
          const result = await request("/finance/delivery-bills/confirm", { method: "POST", body: {
            snapshot_id: bill.snapshot_id,
            items: part.map((code) => ({ tracking_number: code, fingerprint: rows.get(code).fingerprint })) } });
          if (!updateBill(result.bill)) return;
          failures.push(...result.results.filter((item) => !item.ok).map((item) => ({ ...item, stage: "确认" })));
        }
      }
      if (!settle) {
        const saved = codes.filter((code) => rows.get(code)?.driver_id === driver.id && rows.get(code)?.status === "confirmed");
        if (!saved.length) throw new Error("自动计费的运单未能确认，请核对归属和金额。");
        if (draft) {
          const id = draft.id;
          const result = await draftPost("add", { items: saved.map((code) => ({
            tracking_number: code, revision: rows.get(code).item_revision
          })) });
          await readDraft(id);
          if (!draft || draft.id !== result.id || !saved.every((code) => entries.get(code)?.saved)) {
            throw new Error("保存后草稿内容已变更，请重读草稿。");
          }
          const left = newEntries().length;
          els.result.dataset.tone = left ? "warn" : "ok";
          els.result.innerHTML = `<h2>「${esc(draft.name)}」已存入 ${saved.length + manual.length} 单</h2>
            <p>共 ${draft.item_count} 单，还没有生成结算单。${left ? `另有 ${left} 单未存入，请检查列表。` : "可以新建草稿继续扫码。"}</p>`;
          signal("ok", `已存入 ${saved.length + manual.length} 单`);
          return;
        }
        const savedSum = saved.reduce((total, code) => total + (units(rows.get(code).payable_total) ?? 0n), 0n);
        els.result.dataset.tone = failures.length ? "warn" : "ok";
        els.result.innerHTML = `<h2>已保存 ${esc(saved.length + manual.length)} 单</h2>
          <p>${esc(driver.name)}：${incomplete ? incomplete + " 单待填，" : "已分给他并确认，"}应付合计 <b>${esc(money(savedSum + manual.reduce((n, e) => n + (units(e.row.payable_total) ?? 0n), 0n)))}</b> 元，还没有生成结算单。</p>
          <p class="ds-hint">在电脑上“派件账单 → 司机结算”里点“${esc(driver.name)}”就能看到这些单，勾选后生成结算单；也可以在账单里按司机筛选查看。</p>
          ${failures.length ? `<p>${failures.length} 单没处理成：</p><ul>${failures.slice(0, 20).map((item) =>
            `<li>${esc(item.tracking_number)}（${esc(item.stage)}）：${esc(item.message)}</li>`).join("")}</ul>` : ""}`;
        signal("ok", `已保存 ${saved.length + manual.length} 单`);
        return;
      }
      step("正在生成结算单…");
      const candidates = await request(`/finance/delivery-bills/driver-settlements/candidates?${new URLSearchParams({ driver_id: String(driver.id) })}`);
      const wanted = new Set(allCodes);
      const lines = (candidates.confirmed || []).filter((row) => wanted.has(row.tracking_number));
      if (!lines.length) throw new Error("这些单都没能确认，没有生成结算单。");
      if (lines.length !== wanted.size || lines.some((line) => !sameFees(preview.get(line.tracking_number), line))) {
        throw new Error("待结算单数、金额或计费日期来源已变化，未生成结算单。请重新查询后核对。");
      }
      await finishSettlement(driver, lines, failures);
    } catch (error) {
      els.result.hidden = false;
      if (draft) showDraftError(error);
      els.result.dataset.tone = "error";
      els.result.innerHTML = `<h2>没有完成</h2><p>${esc(manualSaved + error.message)}</p>
        ${failures.length ? `<ul>${failures.slice(0, 20).map((item) => `<li>${esc(item.tracking_number)}（${esc(item.stage)}）：${esc(item.message)}</li>`).join("")}</ul>` : ""}
        <p class="ds-hint">已分配或确认的单会保留。请先核对司机结算，再重试未完成的部分。</p>`;
    } finally {
      running = false;
      draw();
      revealResult();
    }
  }
  els.go.addEventListener("click", () => process(true));
  els.save.addEventListener("click", () => process(false));

  loadDrivers();
  draw();
})();
