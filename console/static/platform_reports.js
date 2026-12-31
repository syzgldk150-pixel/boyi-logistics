(() => {
  "use strict";
  const root = document.querySelector("[data-platform-reports]");
  if (!root || root.dataset.ready) return;
  root.dataset.ready = "1";
  const ui = key => root.querySelector("[data-pr-" + key + "]");
  const form = ui("form"), { account, report, date_from: first, date_to: last, waybill_no: bill } = form.elements;
  const destination = form.elements.destination;
  let specs = [], active = null, current = null, lastQuery = null;

  function state(text, error = false) {
    ui("state").textContent = text;
    ui("state").toggleAttribute("data-error", error);
  }
  function scope() {
    return { account_id: account.value, platform: account.selectedOptions[0]?.dataset.platform };
  }
  function selected() { return specs.find(s => s.report === report.value); }
  function controls() {
    const waiting = active !== null;
    root.querySelector(".pr-result").setAttribute("aria-busy", String(waiting));
    ui("submit").disabled = waiting || !selected();
    ui("reload").hidden = !account.value || waiting;
    ui("cancel").hidden = !waiting;
    ui("prev").disabled = waiting || !current || current.page <= 1;
    ui("next").disabled = waiting || !current?.has_more || current.page >= 5000;
    ui("download").hidden = waiting || !current?.rows.length;
    ui("all").hidden = waiting || !current || current.total <= current.page_size;
  }
  function clear() {
    if (active) active.abort();
    active = current = lastQuery = null;
    ui("table").tHead.replaceChildren();
    ui("table").tBodies[0].replaceChildren();
    ui("grid").hidden = ui("pager").hidden = ui("note").hidden = true;
    ui("title").textContent = selected()?.report || "查询结果";
    controls();
  }
  function fields() {
    clear();
    const item = selected();
    root.querySelectorAll("[data-pr-date]").forEach(node => { node.hidden = !item?.date_basis; });
    first.disabled = last.disabled = !item?.date_basis;
    bill.disabled = ui("bill").hidden = !item?.waybill_filter;
    bill.required = Boolean(item?.requires_waybill);
    bill.placeholder = bill.required ? "请输入完整单号" : "可选";
    bill.value = "";
    destination.disabled = ui("destination").hidden = !item?.requires_destination;
    destination.required = Boolean(item?.requires_destination);
    destination.value = "";
    ui("hint").textContent = item
      ? [item.menu, item.date_basis && (item.date_basis + " · 北京时间 · 最多 " + item.max_days + " 天"),
        item.requires_waybill && "必须填写完整运单号", item.requires_destination && "请填写目的省/市/区县全名",
        item.scope_note].filter(Boolean).join(" / ")
      : "报表按原站菜单分组。选择报表后可查看日期口径和可用条件。";
    state(item ? "请核对查询条件。" : "请选择要查询的报表。");
  }
  async function request(query, controller) {
    const response = await fetch("/harness/platform-reports", {
      method: "POST", headers: { "Content-Type": "application/json" }, credentials: "same-origin",
      cache: "no-store", redirect: "error", body: JSON.stringify({ query }), signal: controller.signal,
    });
    const reply = await response.json();
    if (!response.ok || reply.ok !== true || !reply.data) throw Error(reply.message || "原站未完成本次查询。");
    if (Object.entries(query).some(([key, value]) => reply.data[key] !== value)) throw Error("返回的账号或筛选条件不一致。");
    return reply.data;
  }
  function busy() {
    if (active) active.abort();
    active = new AbortController();
    controls();
    return active;
  }
  function valid(c) { return c === active && !c.signal.aborted && root.isConnected; }
  function done(c) { if (c === active) { active = null; controls(); } }
  function conditionError(e) {
    return e instanceof TypeError || e instanceof SyntaxError ? "连接失败或返回内容异常，请重新查询。" : e.message;
  }
  async function loadMenu() {
    report.replaceChildren(new Option(account.value ? "正在读取菜单…" : "请先选择账号", ""));
    specs = [];
    report.disabled = true;
    fields();
    if (!account.value) { state("选择账号和报表后开始查询。"); return; }
    const c = busy();
    state("正在核对账号和原站菜单…");
    try {
      const data = await request({ ...scope(), action: "list" }, c);
      if (!valid(c)) return;
      specs = data.reports;
      const groups = new Map();
      report.replaceChildren(new Option(specs.length ? "选择报表（" + data.total + "）" : "当前没有可用报表", ""));
      for (const spec of specs) {
        const title = spec.menu.split("/").slice(0, -1).join(" / ") || "查询";
        if (!groups.has(title)) {
          const group = document.createElement("optgroup");
          group.label = title;
          groups.set(title, group);
          report.append(group);
        }
        groups.get(title).append(new Option(spec.report, spec.report));
      }
      report.disabled = !specs.length;
      state(specs.length ? "原站菜单已核对，请选择报表。" : "该账号当前没有已核对的原站报表。");
    } catch (e) {
      if (valid(c)) {
        report.replaceChildren(new Option("读取失败", ""));
        state(conditionError(e), true);
      }
    } finally { done(c); }
  }
  const showValue = v => v == null ? "" : String(v);
  function render(data, query) {
    current = data;
    lastQuery = query;
    const location = data.period || (data.date_basis && { start: data.date_from, end: data.date_to });
    const when = location ? location.start + " 至 " + location.end + " · " : "";
    ui("title").textContent = data.report + " · " + data.account;
    if (data.destination) ui("title").textContent += " · " + data.destination;
    if (data.scope_note) ui("title").textContent += " · " + data.scope_note;
    state(when + (data.total ? "共 " + data.total + " 条" : "无数据") + " · 查询于 " + data.fetched_at);
    const table = ui("table");
    const head = table.tHead.insertRow();
    for (const col of data.columns) {
      const th = document.createElement("th");
      th.textContent = col.title;
      th.scope = "col";
      head.append(th);
    }
    for (const row of data.rows) {
      const tr = table.tBodies[0].insertRow();
      for (const col of data.columns) tr.insertCell().textContent = showValue(row[col.field]);
    }
    ui("grid").hidden = ui("note").hidden = !data.rows.length;
    ui("grid").scrollTop = ui("grid").scrollLeft = 0;
    ui("pager").hidden = data.total <= data.page_size;
    ui("page").textContent = data.page + " / " + Math.ceil(data.total / data.page_size);
  }
  async function queryPage(page) {
    if (active || !selected()) return;
    clear();
    const spec = selected(), query = { ...scope(), action: "query", report: report.value, page };
    if (spec.date_basis) {
      const days = 1 + (Date.parse(last.value) - Date.parse(first.value)) / 86400000;
      if (!(days >= 1 && days <= spec.max_days)) { state("请按报表的日期范围重新选择起止日期。", true); return; }
      query.date_from = first.value;
      query.date_to = last.value;
    }
    if (spec.requires_destination) query.destination = destination.value.trim();
    if (spec.waybill_filter && bill.value.trim()) query.waybill_no = bill.value.trim().toUpperCase();
    const c = busy();
    state("正在读取原站数据…");
    try {
      const data = await request(query, c);
      if (valid(c)) render(data, query);
    } catch (e) {
      if (valid(c)) state(conditionError(e), true);
    } finally { done(c); }
  }
  function csvCell(value) {
    let text = showValue(value);
    if ((/^[\s\u0000-\u001f]*[=+@\-＝＋＠－]/u.test(text) && !/^-?\d+(?:\.\d+)?$/.test(text))
        || /^0\d+$|^\d{15,}$/.test(text)) text = "'" + text;
    return '"' + text.replace(/"/g, '""') + '"';
  }
  function encode(data) {
    return data.rows.map(row => data.columns.map(c => csvCell(row[c.field])).join(",") + "\r\n").join("");
  }
  function save(data, parts, label) {
    const blob = new Blob(["\ufeff", data.columns.map(c => csvCell(c.title)).join(","), "\r\n", ...parts],
                          { type: "text/csv;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = [data.account, data.report, data.destination, data.date_from, data.date_to, label].filter(Boolean).join("-")
      .replace(/[\\/:*?"<>|]/g, "_") + ".csv";
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 30000);
  }
  function sameReport(a, b) {
    return ["platform", "account_id", "account", "report", "menu", "date_basis", "scope_note",
      "date_from", "date_to", "waybill_no", "page_size", "total", "snapshot", "max_days",
      "waybill_filter", "requires_waybill", "destination", "requires_destination"].every(key => a[key] === b[key])
      && JSON.stringify(a.columns) === JSON.stringify(b.columns)
      && JSON.stringify(a.period) === JSON.stringify(b.period);
  }
  async function exportAll() {
    const firstView = current, query = lastQuery;
    if (!firstView || active) return;
    const pages = Math.ceil(firstView.total / firstView.page_size);
    if (pages > 5000) { state("超出分页范围，请缩小查询条件再导出。", true); return; }
    const c = busy();
    let count = 0;
    const chunks = [], seen = new Set();
    try {
      for (let page = 1; page <= pages; page++) {
        if (!valid(c)) return;
        state("正在核对并导出第 " + page + " / " + pages + " 页…");
        const data = await request({ ...query, page }, c);
        if (!valid(c)) return;
        const chunk = encode(data);
        if (!sameReport(data, firstView) || !chunk || seen.has(chunk)
            || (data.page === firstView.page && chunk !== encode(firstView))) {
          throw Error("数据已变化或原站返回重复页，已停止导出。请重新查询。");
        }
        count += data.rows.length;
        chunks.push(chunk);
        seen.add(chunk);
        if (page < pages) await new Promise(resolve => setTimeout(resolve, 1000));
      }
      if (!valid(c)) return;
      if (count !== firstView.total) throw Error("明细行数与原站总数不符，未导出文件。");
      if (pages > 1) {
        state("正在复核原站第一页…");
        await new Promise(resolve => setTimeout(resolve, 1000));
        if (!valid(c)) return;
        const again = await request({ ...query, page: 1 }, c);
        if (!valid(c)) return;
        if (!sameReport(again, firstView) || encode(again) !== chunks[0]) {
          throw Error("导出期间首页已变化，已停止导出。请重新查询。");
        }
      }
      save(firstView, chunks, "全部");
      state("已核对并导出 " + count + " 条记录。");
    } catch (e) {
      if (valid(c)) state(conditionError(e), true);
    } finally { done(c); }
  }
  account.addEventListener("change", loadMenu);
  report.addEventListener("change", fields);
  [first, last, bill, destination].forEach(el => ["input", "change"].forEach(event => el.addEventListener(event, () => {
    clear();
    state("条件已变更，请重新查询。");
  })));
  form.addEventListener("submit", event => { event.preventDefault(); queryPage(1); });
  ui("reload").addEventListener("click", loadMenu);
  ui("prev").addEventListener("click", () => { if (current?.page > 1) queryPage(current.page - 1); });
  ui("next").addEventListener("click", () => { if (current?.has_more) queryPage(current.page + 1); });
  ui("download").addEventListener("click", () => { if (current) save(current, [encode(current)], "第" + current.page + "页"); });
  ui("all").addEventListener("click", exportAll);
  ui("cancel").addEventListener("click", () => {
    if (!active) return;
    active.abort();
    active = null;
    if (!specs.length) report.replaceChildren(new Option("已停止读取", ""));
    controls();
    state("已停止等待，未导出文件。");
  });
  window.addEventListener("pagehide", () => active?.abort(), { once: true });
  controls();
})();
