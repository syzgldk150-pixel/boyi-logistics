(() => {
  "use strict";
  const main = document.querySelector(".main-content:not([hidden])") || document;
  const desk = main.querySelector("[data-label-desk]");
  if (!desk || desk.dataset.initialized) return;
  desk.dataset.initialized = "true";
  const request = window.ConsoleUI?.pageRequest?.() || window.fetch.bind(window);
  const form = desk.querySelector("#label-lookup");
  const input = form.querySelector("[data-label-number]");
  const next = form.querySelector("[data-label-next]");
  const query = main.querySelector("[data-label-query]");
  const status = desk.querySelector("[data-label-status]");
  const loading = desk.querySelector("[data-label-loading]");
  const match = desk.querySelector("[data-label-match]");
  const result = desk.querySelector("[data-label-result]");
  const actions = [...result.querySelectorAll("[data-label-kind]")];
  const original = desk.querySelector("[data-label-original]");
  const source = desk.querySelector("[data-label-origin]");
  const openOriginal = desk.querySelector("[data-label-open]");
  const platformNames = { ronghui: "融辉", yunda: "韵达", best: "百世" };
  const numberFormat = /^[A-Za-z0-9-]{4,40}$/;
  let current = null, pending = null, opening = false, previewId = 0;

  function message(text, error = false) {
    status.classList.toggle("is-error", error);
    status.textContent = text;
  }

  function reset() {
    pending?.abort();
    pending = null;
    current = null;
    previewId++;
    loading.replaceChildren();
    if (original) {
      original.hidden = true;
      source.replaceChildren();
    }
    match.hidden = result.hidden = loading.hidden = true;
    window.BoyiFeedback.buttonBusy(query, false);
    message("等待查询");
  }

  function showOriginal(info, number) {
    if (!info) {
      message("无数据。请核对单号，确认运单已同步到寄件运单查询。");
      return;
    }
    const choices = info.platforms;
    if (info.query_number !== number || typeof info.number !== "string" || !numberFormat.test(info.number)
        || !Array.isArray(choices) || !choices.length || new Set(choices).size !== choices.length
        || !choices.every(p => typeof p === "string" && Object.hasOwn(platformNames, p))
        || (choices.length > 1 && info.number !== number)) {
      throw new Error("原站或单号未核实，请重新查询。");
    }
    const fixed = choices.length === 1;
    if (!original) {
      message(fixed ? "需到" + platformNames[choices[0]] + "原站核实运单。" : "本地无数据。");
      return;
    }
    current = info;
    original.querySelector("[data-label-original-number]").textContent = info.number;
    if (!fixed) source.add(new Option("请选择", ""));
    for (const p of choices) source.add(new Option(platformNames[p], p));
    source.disabled = fixed;
    openOriginal.disabled = !fixed;
    original.hidden = false;
    message(fixed ? "请核对平台单号，到原站确认标签。" : "本地无数据。请确认输入的是平台主单号，再选择原站。");
  }

  function show(row, number) {
    if (!row || row.waybill_no !== number || !Number.isSafeInteger(row.id) || row.id <= 0
        || !["ronghui", "yunda"].includes(row.platform) || row.platform_name !== platformNames[row.platform]
        || typeof row.platform_no !== "string" || !numberFormat.test(row.platform_no)
        || (row.source !== "manual" && (row.source !== row.platform || row.platform_no !== number))
        || !Array.isArray(row.label_types) || (row.label_types.includes("receipt") && row.receipt_required !== true)) {
      throw new Error("运单信息不完整或与查询单号不符，请重新查询。");
    }
    current = row;
    const platform = result.querySelector("[data-label-platform]");
    platform.className = "status " + (row.platform === "ronghui" ? "status-ready" : "status-uploaded");
    platform.textContent = row.platform_name;
    result.querySelector("[data-label-platform-no]").textContent = row.platform_no;
    result.querySelector("[data-label-date]").textContent = row.open_date || "待核实";
    result.querySelector("[data-label-destination]").textContent = row.destination_site || "待核实";
    result.querySelector("[data-label-quantity]").textContent = String(row.quantity ?? "").trim() || "待核实";
    result.querySelector("[data-label-receipt]").textContent = row.receipt_required === true ? "需要" :
      row.receipt_required === false ? "无需" : "待核实";
    for (const button of actions) button.hidden = !row.label_types.includes(button.dataset.labelKind);
    match.hidden = result.hidden = false;
    if (actions.length && actions.every(button => button.hidden)) {
      message("这票运单暂无可用的原站标签，请到原站核对。", true);
    } else {
      message(actions.length ? "请核对平台单号和件数，再选择要打印的标签。" : "已查到平台运单。");
    }
  }

  async function lookup(event) {
    event.preventDefault();
    if (pending || opening) return;
    reset();
    const number = input.value.trim();
    if (!numberFormat.test(number)) {
      message("请输入一个完整单号，限 4 至 40 位字母、数字或短横线。", true);
      input.focus();
      return;
    }
    const controller = new AbortController();
    pending = controller;
    const timer = window.setTimeout(() => controller.abort(), 15000);
    window.BoyiFeedback.buttonBusy(query, true);
    loading.hidden = false;
    window.BoyiFeedback.loading(loading, { title: "正在查询运单…", rows: 1 });
    message("正在匹配单号");
    try {
      const response = await request("/electronic-labels/lookup?" + new URLSearchParams({ number }), {
        headers: { Accept: "application/json" }, cache: "no-store", signal: controller.signal,
      });
      const data = await response.json().catch(() => null);
      if (pending !== controller || input.value.trim() !== number) return;
      if (response.redirected || response.status === 401) throw new Error("登录已失效，请重新登录后查询。");
      if (!response.ok || data?.ok !== true) {
        throw new Error(data?.message || (response.status === 403 ? "没有查询权限。" : "运单读取失败，请重新查询。"));
      }
      if (data.waybill === null) showOriginal(data.original, number);
      else show(data.waybill, number);
      if (window.matchMedia("(max-width: 767px)").matches && !main.hidden) {
        desk.querySelector("#label-title").focus({ preventScroll: true });
        desk.querySelector(".customer-service-list-panel").scrollIntoView({ block: "start" });
      } else if (document.activeElement === input) input.select();
    } catch (error) {
      if (pending === controller) {
        message(controller.signal.aborted ? "查询超时，请重新查询。" :
          (error instanceof TypeError ? "查询失败，请检查网络后重试。" : error.message), true);
      }
    } finally {
      window.clearTimeout(timer);
      if (pending === controller) {
        pending = null;
        loading.hidden = true;
        loading.replaceChildren();
        window.BoyiFeedback.buttonBusy(query, false);
      }
    }
  }

  async function openLabel(button) {
    const row = current;
    if (opening || !row || main.hidden) return;
    const direct = button === openOriginal;
    const number = input.value.trim();
    let target;
    if (direct) {
      const platform = source.value;
      if (number !== row.query_number || !row.platforms?.includes(platform)) return;
      target = { platform, number: row.number, kind: platform === "best" ? "main" : "child",
        queryNumber: number, originalOnly: true, chooseSite: row.platforms.length > 1 };
      if (row.manual_id) Object.assign(target, { id: row.manual_id, source: "manual" });
    } else {
      const kind = button.dataset.labelKind;
      if (number !== row.waybill_no || !row.label_types?.includes(kind)) return;
      target = { id: row.id, source: row.source, platform: row.platform, number: row.platform_no, queryNumber: number };
      if (kind !== "main") target.kind = kind;
    }
    const id = ++previewId;
    const report = (text, error = false) => {
      if (current === row && previewId === id && desk.isConnected) message(text, error);
    };
    opening = true;
    query.disabled = next.disabled = input.readOnly = true;
    window.BoyiFeedback.buttonBusy(button, true, "正在打开…");
    for (const action of actions) action.disabled = true;
    if (direct) source.disabled = true;
    report("正在打开" + platformNames[target.platform] + "原站标签…");
    try {
      const open = direct ? window.BoyiPlatformLabel?.openOriginal : window.BoyiPlatformLabel?.openForWaybill;
      if (!open) throw new Error("标签打印组件未加载，请刷新后重试。");
      await open(target, report);
    } catch (error) {
      report(error.message || "未能打开原站标签，请核对后重试。", true);
    } finally {
      opening = false;
      query.disabled = next.disabled = input.readOnly = false;
      window.BoyiFeedback.buttonBusy(button, false);
      for (const action of actions) action.disabled = false;
      if (direct) source.disabled = row.platforms.length === 1;
    }
  }

  form.addEventListener("submit", lookup);
  input.addEventListener("input", reset);
  input.addEventListener("keydown", event => {
    if (event.key === "Enter" && (event.isComposing || event.repeat || event.keyCode === 229)) event.preventDefault();
  });
  next.addEventListener("click", () => {
    input.value = "";
    reset();
    input.focus();
  });
  source?.addEventListener("change", () => {
    previewId++;
    openOriginal.disabled = !current?.platforms?.includes(source.value);
    message("请核对平台和单号，到原站确认标签。");
  });
  for (const button of [...actions, openOriginal].filter(Boolean)) {
    button.addEventListener("click", () => openLabel(button));
    button.addEventListener("keydown", event => {
      if (event.key === "Enter" && event.repeat) event.preventDefault();
    });
  }
  if (window.matchMedia("(pointer: fine)").matches && document.activeElement === document.body) {
    input.focus({ preventScroll: true });
  }
})();
