// 新湘对账：只展示服务端核对后的区间账单。下载使用同一次查询，不重算金额。
(() => {
  "use strict";
  const root = document.querySelector("[data-xinxiang]");
  if (!root || root.dataset.initialized) return;
  root.dataset.initialized = "true";
  const $ = (selector) => root.querySelector(selector);
  const tabs = $(".pb-modules");
  const active = tabs.querySelector("[aria-current=page]");
  tabs.scrollLeft = Math.max(0, active.getBoundingClientRect().right - tabs.getBoundingClientRect().right + 4);
  const form = $("#xinxiang-query");
  const start = $("#xx-start");
  const end = $("#xx-end");
  const dateError = $("#xx-date-error");
  const query = root.closest("main").querySelector("[data-xx-query]");
  const downloads = root.querySelectorAll(".xx-exports button");
  const status = $("[data-xx-status]");
  const summary = $("[data-xx-summary]");
  const totalLabel = $(".xx-total > span");
  const warning = $("[data-xx-warning]");
  const message = $("[data-xx-message]");
  const table = $(".pb-table-wrap");
  const body = $("tbody");
  const columns = Array.from(root.querySelectorAll("thead th"), (th) => th.textContent);
  const request = window.ConsoleUI.pageRequest();
  const feedback = window.BoyiFeedback;
  let current = null;
  let stopLoading;
  let rows = [];

  function element(tag, text, className) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    node.textContent = text;
    return node;
  }

  function announce(text) {
    status.hidden = !text;
    status.textContent = text;
  }

  function announceLoading(progress) {
    announce(rows.length ? `${progress} 下方为上次查询结果，暂不能导出。` : progress);
  }

  function disableExports(disabled) {
    for (const button of downloads) button.disabled = disabled;
  }

  function clearResult() {
    rows = [];
    body.replaceChildren();
    message.replaceChildren();
    warning.replaceChildren();
    table.hidden = summary.hidden = warning.hidden = true;
    disableExports(true);
    announce("");
  }

  function showMessage(kind, title, detail) {
    const box = element("div", "", "pb-empty");
    box.dataset.kind = kind;
    box.append(element("b", title), element("span", detail));
    if (kind === "error") {
      const retry = element("button", "重试", "ghost-btn");
      retry.type = "button";
      retry.addEventListener("click", () => form.requestSubmit());
      box.append(retry);
    }
    message.replaceChildren(box);
  }

  function setBusy(active) {
    totalLabel.textContent = active && !summary.hidden ? "上次结账金额（元）" : "结账金额（元）";
    feedback.buttonBusy(query, active);
    feedback.busy(table, active);
    if (!active) stopLoading?.();
  }

  function reset() {
    current?.controller.abort();
    window.clearTimeout(current?.timer);
    current = null;
    setBusy(false);
    for (const button of downloads) feedback.buttonBusy(button, false);
    clearResult();
  }
  window.ConsoleUI.onPageCleanup(reset);

  function dateChanged() {
    reset();
    const problem = !start.value || !end.value ? "请选择开始和结束日期。"
      : start.value > end.value ? "结束日期不能早于开始日期。" : "";
    dateError.textContent = problem;
    dateError.hidden = !problem;
    query.disabled = Boolean(problem);
    showMessage("idle", "选择寄件日期后点击“查询”", "所选期间的运单将合并为一张结账单。");
  }
  form.addEventListener("input", dateChanged);
  form.addEventListener("change", dateChanged);

  // 长账单只分批绘制，汇总和导出文件始终涵盖整段日期的全部明细。
  function appendRows() {
    const first = body.rows.length;
    if (first >= rows.length) return;
    const fragment = document.createDocumentFragment();
    for (const row of rows.slice(first, first + 100)) {
      const tr = document.createElement("tr");
      for (const field of columns) {
        const value = row[field];
        const empty = value == null || value === "";
        const td = element("td", empty ? "—" : value);
        if (empty) td.classList.add("pb-null");
        else if (["件数", "结算重量", "录单运费", "到付款"].includes(field)) td.classList.add("num");
        tr.appendChild(td);
      }
      fragment.appendChild(tr);
    }
    body.appendChild(fragment);
  }
  table.addEventListener("scroll", () => {
    if (table.scrollTop + table.clientHeight >= table.scrollHeight - 150) appendRows();
  });

  function present(data) {
    clearResult();
    if (!Array.isArray(data.rows) || !Array.isArray(data.errors)
        || data.rows.some((row) => !row || columns.some((field) => typeof row[field] !== "string"))) {
      throw new Error("账单格式异常，请重试。");
    }
    if (data.status === "empty" && !data.rows.length && !data.errors.length) {
      showMessage("empty", "无数据", "所选日期内没有符合条件的运单，请调整寄件日期。");
      return;
    }
    if (data.status === "incomplete") {
      warning.textContent = ["账单数据不完整，暂不能结算或导出。", ...data.errors].join("\n");
      warning.hidden = false;
    } else if (data.status === "ready" && data.rows.length && !data.errors.length
        && data.summary?.orders === data.rows.length && data.completed_days === data.total_days) {
      for (const node of summary.querySelectorAll("[data-field]")) {
        const value = String(data.summary[node.dataset.field] ?? "");
        if (!/^-?\d+(?:\.\d+)?$/.test(value)) throw new Error("账单汇总不完整，请重新查询。");
        const [whole, fraction] = value.split(".");
        node.textContent = whole.replace(/\B(?=(\d{3})+(?!\d))/g, ",") + (fraction ? "." + fraction : "");
      }
      summary.hidden = false;
      disableExports(false);
    } else {
      throw new Error(data.errors.join("；") || "账单未能完整返回，请重新查询。");
    }
    rows = data.rows;
    const count = data.status === "ready" ? "共" : "可核对";
    announce(`${data.start} 至 ${data.end}　${count} ${rows.length} 单`);
    table.hidden = !rows.length;
    table.scrollTop = table.scrollLeft = 0;
    appendRows();
  }

  async function get(action, params, job) {
    const signal = AbortSignal.any([job.controller.signal, AbortSignal.timeout(60000)]);
    const response = await request(`/finance/xinxiang/${action}?${new URLSearchParams(params)}`, {
      credentials: "same-origin", cache: "no-store", headers: { "X-Requested-With": "XinxiangReconciliation" }, signal,
    });
    if (response.status === 403 || response.status === 401 || response.redirected) {
      if (job === current) clearResult();
      throw new Error("需要财务查看权限，请检查登录状态或联系管理员。");
    }
    if (job === current && action === "export" && [404, 409].includes(response.status)) {
      clearResult();  // 预览已失效或未通过下载校验，需要重新查询。
    }
    if (response.ok && action === "export") {
      const mime = params.format === "pdf" ? "application/pdf"
        : "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet";
      if (response.headers.get("Content-Type")?.split(";")[0].trim().toLowerCase() === mime) {
        return response.blob();
      }
    }
    const payload = await response.json().catch(() => null);
    if (!response.ok || !payload?.ok || !payload.data || action === "export") {
      throw new Error(payload?.message || "没有收到有效的账单数据，请重新查询。");
    }
    return payload.data;
  }

  function failure(error) {
    if (error.name === "AbortError" || error.name === "TimeoutError") return "请求超时，请重试。";
    return error instanceof TypeError ? "无法连接对账服务，请检查网络后重试。" : error.message;
  }

  async function load(job) {
    if (job !== current) return;
    try {
      const data = job.id ? await get("progress", { id: job.id }, job)
        : await get("query", { start: job.start, end: job.end }, job);
      if (job !== current) return;
      if (!data.id || (job.id && data.id !== job.id) || data.start !== job.start || data.end !== job.end) {
        throw new Error("返回的账单与本次查询不符，请重试。");
      }
      job.id = data.id;
      if (data.status === "running") {
        announceLoading(`正在读取韵达运单，已核对 ${data.completed_days} / ${data.total_days} 天。`);
        job.timer = window.setTimeout(() => load(job), 1500);
        return;
      }
      present(data);
    } catch (error) {
      if (job !== current) return;
      clearResult();
      showMessage("error", "账单查询失败", failure(error));
    }
    setBusy(false);
  }

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    if (query.disabled) return;
    current = { start: start.value, end: end.value, controller: new AbortController() };
    setBusy(true);
    disableExports(true);
    if (rows.length) {
      announceLoading("正在重新查询。");
    } else {
      warning.hidden = true;
      table.hidden = false;
      stopLoading = feedback.loading(message, { title: "正在核对寄件和填仓运单…" });
    }
    load(current);
  });

  async function exportBill(event) {
    const job = current;
    const download = event.currentTarget;
    const format = download.dataset.format;
    if (download.disabled || !job?.id) return;
    feedback.buttonBusy(download, true, "导出中…");
    disableExports(true);
    query.disabled = true;
    try {
      const params = format === "pdf" ? { id: job.id, format } : { id: job.id };
      const blob = await get("export", params, job);
      if (job !== current) return;
      if (!blob.size) throw new Error("未收到导出文件，请重新查询。");
      const link = document.createElement("a");
      link.download = `新湘对账_${job.start}_${job.end}.${format}`;
      link.href = URL.createObjectURL(blob);
      link.click();
      window.setTimeout(() => URL.revokeObjectURL(link.href), 1000);
    } catch (error) {
      if (job === current) {
        if (summary.hidden) showMessage("denied", "无法查看本次账单", failure(error));
        else window.boyiNotify(failure(error));
      }
    } finally {
      if (job === current) {
        query.disabled = false;
        feedback.buttonBusy(download, false);
        disableExports(summary.hidden);
      }
    }
  }

  for (const button of downloads) button.addEventListener("click", exportBill);
})();
