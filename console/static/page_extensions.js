/* Declarative, generation-bound Console mounts. Packages provide no browser code. */
(function () {
  "use strict";

  const main = document.querySelector("[data-console-main]:not([hidden])");
  const root = main && main.querySelector("[data-page-extensions]");
  if (!root || root.dataset.mounted) return;
  root.dataset.mounted = "true";
  const page = root.dataset.pageExtensions;
  if (!/^[a-z_]+$/.test(page)) return;
  const endpoint = "/page-extensions/" + page;
  const el = (tag, cls, value) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (value != null) node.textContent = String(value);
    return node;
  };
  const button = (label, cls = "ghost-btn") => {
    const node = el("button", cls, label);
    node.type = "button";
    return node;
  };
  const bar = el("div", "pe-bar");
  const tabs = el("div", "pe-tabs");
  tabs.setAttribute("role", "tablist");
  tabs.setAttribute("aria-label", "页面功能");
  const actions = el("div", "pe-actions");
  const panel = el("section", "panel pe-panel");
  panel.hidden = true;
  panel.id = "pe-panel-" + page;
  const status = el("span", "pe-status");
  status.setAttribute("role", "status");
  const content = el("div", "pe-content");
  const retry = button("重新加载");
  retry.hidden = true;
  const reloadAction = button("刷新");
  reloadAction.hidden = true;
  bar.append(tabs, actions, status, retry, reloadAction);
  panel.append(content);
  root.append(bar, panel);
  let items = [], selected = "", fingerprint = "", revision = -1, generation = 0;
  let listing = null, current = null, timer = 0, lastProbe = 0, lastCheck = 0, lastData = 0;
  let initialized = false, sync = null, stale = false;
  const warehouse = page === "warehouse_monitor" && window.BoyiWarehouseTracking
    ? window.BoyiWarehouseTracking.create({ main, el, button, refresh: () => run(true) }) : null;

  function active() {
    return items.find(item => item.handle === selected);
  }

  async function request(path, payload, controller) {
    const headers = { Accept: "application/json", "X-Requested-With": "fetch" };
    const init = { cache: "no-store", credentials: "same-origin", signal: controller.signal, headers };
    if (payload) {
      init.method = "POST";
      init.body = JSON.stringify(payload);
      headers["Content-Type"] = "application/json";
      if (window.crypto && crypto.randomUUID) headers["X-Browser-Request-UUID"] = crypto.randomUUID();
    }
    const timeout = setTimeout(() => controller.abort(), payload ? 61000 : 16000);
    try {
      const response = await fetch(path, init);
      const body = await response.json().catch(() => null);
      if (!response.ok || body?.ok !== true || !body.data) {
        const error = new Error(body?.message || "插件服务暂不可用，请稍后重试。");
        error.status = response.status;
        throw error;
      }
      return body.data;
    } finally {
      clearTimeout(timeout);
    }
  }

  function summary(data) {
    const list = el("dl", "pe-summary");
    for (const [key, value] of Object.entries(data)) {
      const line = el("div");
      line.append(el("dt", "", key), el("dd", "", value === null ? "待确认" :
        typeof value === "object" ? JSON.stringify(value, null, 2) : value));
      list.append(line);
    }
    content.replaceChildren(list.children.length ? list : el("p", "pe-muted", "本次查询无数据。"));
  }

  function renderStatus(message, warning = false) {
    status.textContent = message;
    status.classList.toggle("is-warning", warning);
  }

  function displayLink(item, result) {
    if (result.view !== item.view) throw new Error("插件显示方式已变化，请重新打开。");
    if (result.view === "automation") {
      const url = new URL(result.location, location.origin);
      if (url.origin !== location.origin || url.pathname !== "/automations" ||
          !url.searchParams.get("open_task")) throw new Error("插件入口无效。");
      location.assign(url.href);
      return;
    }
    if (!result.data || typeof result.data !== "object" || Array.isArray(result.data)) throw new Error("插件结果不完整。");
    if (item.view === "warehouse" && warehouse) {
      warehouse.render(content, result.data);
      revision = result.data.revision;
      const badge = tabs.querySelector('[aria-selected="true"] .pe-count');
      if (badge) {
        badge.textContent = String(result.data.suspected);
        badge.hidden = !result.data.suspected;
      }
      renderStatus(...warehouse.connection(sync));
    } else {
      summary(result.data);
      renderStatus("已更新");
    }
  }

  async function run(manual) {
    const item = active();
    if (!item || !root.isConnected || main.hidden || (!manual && current)) return;
    if (item.view === "warehouse" && !warehouse) return;
    const inputs = item.view === "warehouse" ? warehouse.inputs() : {};
    if (current) current.abort();
    const controller = new AbortController();
    current = controller;
    const token = ++generation;
    retry.hidden = true;
    reloadAction.disabled = true;
    panel.setAttribute("aria-busy", "true");
    if (!content.children.length) window.BoyiFeedback?.loading(content, { title: "正在读取" + item.title + "…", rows: 3 });
    if (manual || !lastData) renderStatus("正在查询…");
    try {
      const result = await request(endpoint + "/open", { handle: item.handle, inputs }, controller);
      if (token !== generation || !root.isConnected || main.hidden) return;
      displayLink(item, result);
      stale = false;
      lastData = Date.now();
    } catch (error) {
      if (token !== generation || !root.isConnected || main.hidden) return;
      if ([401, 403, 409].includes(error.status)) {
        replace([]);
        await discover();
        return;
      }
      stale = true;
      retry.hidden = false;
      renderStatus("更新失败", true);
      content.replaceChildren(el("p", "pe-muted", error.name === "AbortError" ? "查询超时，请重试。" : error.message));
    } finally {
      if (generation === token) {
        current = null;
        reloadAction.disabled = false;
        panel.removeAttribute("aria-busy");
      }
    }
  }

  function select(handle) {
    generation += 1;
    current?.abort();
    current = null;
    selected = handle;
    lastData = 0;
    stale = false;
    revision = -1;
    const item = active();
    panel.hidden = !item || item.view === "automation";
    panel.removeAttribute("aria-busy");
    panel.setAttribute("aria-label", item?.title || "插件结果");
    main.classList.toggle("pe-tracking", item?.view === "warehouse");
    reloadAction.hidden = panel.hidden;
    reloadAction.disabled = false;
    retry.hidden = true;
    content.replaceChildren();
    renderStatus("");
    // Buttons expose an inline panel on the original page. Keep its tab
    // reachable when the panel and tab contributions coexist.
    const tabHandle = item?.kind === "tab" ? handle : "";
    for (const tab of tabs.children) {
      const on = tab.dataset.handle === tabHandle;
      tab.setAttribute("aria-selected", String(on));
      tab.tabIndex = on ? 0 : -1;
    }
    for (const action of actions.children) {
      action.setAttribute("aria-expanded", String(action.dataset.handle === handle));
    }
    if (item) run(true);
    schedule();
  }

  function addTab(label, handle) {
    const tab = button(label, "pe-tab");
    tab.setAttribute("role", "tab");
    tab.dataset.handle = handle;
    if (handle) {
      tab.setAttribute("aria-controls", panel.id);
      const count = el("span", "pe-count");
      count.hidden = true;
      tab.append(count);
    }
    tab.addEventListener("click", () => select(handle));
    tabs.append(tab);
  }

  function replace(next) {
    const key = JSON.stringify(next);
    if (key === fingerprint) return;
    const keep = next.some(item => item.handle === selected);
    const wasTracking = active()?.view === "warehouse";
    items = next;
    fingerprint = key;
    root.hidden = !items.length;
    actions.replaceChildren();
    tabs.replaceChildren();
    const tabItems = items.filter(item => item.kind === "tab");
    tabs.hidden = !tabItems.length;
    if (tabItems.length) addTab(warehouse ? "扫码录像" : "当前页面", "");
    for (const item of tabItems) addTab(item.title, item.handle);
    for (const item of items.filter(item => item.kind === "button")) {
      const action = button(item.title);
      action.dataset.handle = item.handle;
      action.setAttribute("aria-controls", panel.id);
      action.addEventListener("click", () => select(selected === item.handle ? "" : item.handle));
      actions.append(action);
    }
    actions.hidden = !actions.children.length;
    const live = items.find(item => item.view === "warehouse" && item.kind === "tab");
    select(keep ? selected : live && (!initialized || wasTracking) ? live.handle : "");
    if (live) initialized = true;
  }

  function validCatalog(items) {
    const seen = new Set();
    return Array.isArray(items) && items.every(item => {
      if (!item || typeof item.title !== "string" || !item.title.trim() || item.title.length > 240 ||
          typeof item.handle !== "string" || !/^[a-f0-9]{64}$/.test(item.handle) || seen.has(item.handle) ||
          !["button", "tab"].includes(item.kind) || !["summary", "automation", "warehouse"].includes(item.view) ||
          (item.view === "automation" && item.kind !== "button") ||
          (item.view === "warehouse" && !warehouse)) return false;
      seen.add(item.handle);
      return true;
    });
  }

  function unavailable() {
    const known = items.length || !root.hidden;
    replace([]);
    if (known) {
      root.hidden = false;
      renderStatus("暂时无法核验插件入口，基础功能仍可使用。", true);
      retry.hidden = false;
      // A subsequent valid empty list must also remove this warning.
      fingerprint = "";
    }
  }

  async function discover() {
    if (listing || !root.isConnected || document.hidden || main.hidden) return;
    const check = new AbortController();
    listing = check;
    lastProbe = Date.now();
    try {
      const response = await request(endpoint, null, check);
      if (listing !== check || !root.isConnected || main.hidden) return;
      if (!validCatalog(response.items)) {
        unavailable();
        return;
      }
      sync = response.sync || null;
      replace(response.items);
      lastCheck = Date.now();
      if (active()?.view === "warehouse" && !current) {
        if (!stale) renderStatus(...warehouse.connection(sync));
        if ((sync && revision !== sync.revision) || Date.now() - lastData > 90000) run(false);
      }
    } catch (error) {
      if (listing !== check || !root.isConnected || main.hidden) return;
      if ([401, 403, 409].includes(error.status)) {
        fingerprint = "";
        replace([]);
      }
      if (items.length) {
        renderStatus("插件状态无法核验，已暂停更新", true);
        if (Date.now() - lastCheck > 60000) unavailable();
      }
    } finally {
      if (listing === check) {
        listing = null;
        schedule();
      }
    }
  }

  // Restoring a cached Console tab does not start a second round of requests.
  // Keep the original deadline so repeated switches cannot starve discovery.
  function schedule() {
    clearTimeout(timer);
    if (!root.isConnected || document.hidden || main.hidden || listing) return;
    const interval = active()?.view === "warehouse" ? 8000 : 20000;
    const elapsed = Math.max(0, Date.now() - lastProbe);
    timer = setTimeout(discover, Math.max(0, interval - elapsed));
  }

  function poll() {
    clearTimeout(timer);
    discover();
  }

  root.addEventListener("keydown", event => {
    if (event.key !== "Escape" || event.isComposing || event.defaultPrevented) return;
    const detail = event.target.closest("details[open]");
    if (detail) {
      event.preventDefault();
      detail.open = false;
      detail.querySelector("summary")?.focus();
    } else if (active()?.kind === "button" && !panel.hidden) {
      event.preventDefault();
      const trigger = actions.querySelector('[aria-expanded="true"]');
      select("");
      trigger?.focus();
    }
  });
  tabs.addEventListener("keydown", event => {
    if (!["Home", "End", "ArrowRight", "ArrowLeft"].includes(event.key)) return;
    const nodes = Array.from(tabs.children);
    const index = nodes.indexOf(event.target);
    if (index < 0) return;
    event.preventDefault();
    const next = event.key === "Home" ? 0 : event.key === "End" ? nodes.length - 1 :
      (index + (event.key === "ArrowRight" ? 1 : -1) + nodes.length) % nodes.length;
    nodes[next].focus();
    nodes[next].click();
  });
  retry.addEventListener("click", () => active() ? run(true) : discover());
  reloadAction.addEventListener("click", () => run(true));
  document.addEventListener("visibilitychange", poll);
  const observer = new MutationObserver(() => {
    if (root.isConnected && !main.hidden) {
      schedule();
      return;
    }
    clearTimeout(timer);
    listing?.abort();
    listing = null;
    // An old tab must not navigate the active page when a delayed button
    // resolves. Keep completed read-only reports available when switching back.
    if (current) select("");
    if (!root.isConnected) {
      document.removeEventListener("visibilitychange", poll);
      observer.disconnect();
    }
  });
  observer.observe(main, { attributes: true, attributeFilter: ["hidden"] });
  observer.observe(main.parentElement, { childList: true });
  poll();
})();
