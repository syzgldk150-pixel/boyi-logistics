(() => {
  "use strict";

  const root = document.querySelector("[data-llm-settings]");
  if (!root) return;
  const canEdit = root.dataset.canEdit === "true";
  const feedback = root.querySelector("[data-feedback]");
  let state = {};
  let refreshing = false;
  let refreshNotice;
  let loadVersion = 0;

  const escapeHtml = (value) => String(value ?? "").replace(/[&<>'"]/g, (char) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", "'": "&#39;", '"': "&quot;",
  })[char]);

  const statusLabel = (value) => ({
    active: "正在使用",
    tested: "测试通过",
    draft: "待测试",
    inactive: "未启用",
  }[String(value || "").toLowerCase()] || "状态未知");

  const auditActionLabel = (value) => ({
    create: "新增配置",
    balance_restored: "余额充足，恢复调用",
    balance_paused: "余额不足，暂停调用",
    update: "更新配置",
    test: "测试配置",
    activate: "启用配置",
    rollback: "恢复配置",
    clear_credentials: "清除密钥",
  }[String(value || "").toLowerCase()] || "配置变更");

  function showFeedback(message, tone = "info") {
    if (!feedback) return;
    feedback.hidden = false;
    feedback.dataset.tone = tone;
    feedback.textContent = message;
  }

  async function request(path, options = {}) {
    const response = await fetch(path, {
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      ...options,
    });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok || payload.ok !== true) {
      throw new Error(payload.message || payload.error?.message || `请求失败（${response.status}）`);
    }
    return payload.data;
  }

  function renderStatus() {
    const runtime = state.runtime || {};
    const active = state.active || {};
    const title = root.querySelector("[data-active-name]");
    const meta = root.querySelector("[data-active-meta]");
    const health = root.querySelector("[data-health]");
    if (runtime.configured) {
      title.textContent = `${runtime.provider} / ${runtime.model}`;
      meta.textContent = runtime.source === "database"
        ? `数据库配置版本 #${runtime.config_version_id ?? active.id ?? "—"}，无需重启即可生效。`
        : "环境托管配置；激活首个数据库版本后将停止使用。";
    } else {
      title.textContent = "尚未配置可用模型";
      meta.textContent = "财务采集与确定性校验继续运行，AI 分析保持待处理。";
    }
    const tone = runtime.health === "ready" ? "success" : runtime.health === "error" ? "danger" : "warning";
    health.dataset.tone = tone;
    health.textContent = runtime.health === "ready" ? "运行正常" : runtime.health === "error" ? "调用异常" : "未配置";
    health.title = active.status === "active" ? `已激活版本 #${active.id}` : "";
    if (runtime.balance_blocked) {
      health.textContent = "余额不足，已暂停";
      if (runtime.provider === "deepseek") {
        meta.textContent = "暂停期间每分钟自动复查余额。充值后也可点“刷新状态”立即恢复。";
      }
    }
  }

  function renderProviders() {
    const grid = root.querySelector("[data-provider-grid]");
    if (!grid) return;
    grid.innerHTML = (state.providers || []).map((item) => `
      <article class="provider-card">
        <header><h3>${item.provider === "deepseek" ? "DeepSeek" : "GLM"}</h3><span class="llm-badge" data-tone="${item.configured ? "success" : "warning"}">${item.configured ? "已配置密钥" : "未配置密钥"}</span></header>
        <dl><dt>官方接口</dt><dd>${escapeHtml(item.base_url || "固定官方地址")}</dd><dt>密钥标识</dt><dd>${escapeHtml(item.key_hint || (item.configured ? "已配置" : "—"))}</dd></dl>
        ${canEdit && item.configured ? `<button class="llm-action" data-clear-provider="${escapeHtml(item.provider)}" data-danger="true" type="button">清除该供应商密钥</button>` : ""}
      </article>`).join("");
  }

  function renderModelOptions() {
    const list = root.querySelector("[data-model-options]");
    const provider = root.querySelector("[data-provider-select]")?.value;
    if (!list || !provider) return;
    list.innerHTML = (state.models || [])
      .filter((item) => item.provider === provider)
      .map((item) => `<option value="${escapeHtml(item.model_id)}"></option>`)
      .join("");
  }

  function testSummary(version) {
    const result = version.test_result || {};
    if (!version.tested_at) return "尚未测试";
    if (result.passed) return `${version.tested_at} · ${result.latency_ms ?? "—"} 毫秒`;
    return version.test_error_message || result.error || "测试未通过";
  }

  function renderVersions() {
    const body = root.querySelector("[data-version-list]");
    if (!body) return;
    const versions = state.versions || [];
    body.innerHTML = versions.length ? versions.map((item) => {
      const tone = item.status === "active" || item.status === "tested" ? "success" : item.status === "draft" ? "warning" : "";
      const actions = [];
      if (item.status === "draft" || item.status === "tested") {
        actions.push(`<button type="button" class="llm-action" data-action="refresh" data-id="${item.id}">刷新模型</button>`);
        actions.push(`<button type="button" class="llm-action" data-action="test" data-id="${item.id}">完整测试</button>`);
      }
      if (item.status === "tested" && item.test_result?.passed) actions.push(`<button type="button" class="llm-action" data-action="activate" data-id="${item.id}">激活</button>`);
      if (item.status === "inactive" && item.test_result?.passed) actions.push(`<button type="button" class="llm-action" data-action="rollback" data-id="${item.id}">回滚到此版本</button>`);
      return `<tr><td>#${item.id}</td><td><strong>${escapeHtml(item.provider)}</strong><br>${escapeHtml(item.model_id)}</td><td><span class="llm-badge" data-tone="${tone}">${escapeHtml(statusLabel(item.status))}</span></td><td>${escapeHtml(testSummary(item))}</td><td><div class="llm-table-actions">${actions.join("") || "—"}</div></td></tr>`;
    }).join("") : '<tr><td colspan="5">尚无数据库配置版本。</td></tr>';
  }

  function initPerformance(panel) {
    const form = panel.querySelector("[data-turn-filters]");
    const button = form.querySelector("button");
    const rows = panel.querySelector("[data-turn-rows]");
    const status = panel.querySelector("[data-turn-status]");
    const labels = { fixed: "固定处理", model: "模型处理", unclassified: "未分类", all: "合计" };
    let active;
    let previousFilter;

    function render(data, params) {
      if (data?.channel !== params.get("channel") || String(data?.hours) !== params.get("hours")) {
        throw new Error("统计范围不匹配，请刷新统计。");
      }
      const fragment = document.createDocumentFragment();
      for (const [key, label] of Object.entries(labels)) {
        const item = data.groups?.[key];
        if (!Number.isSafeInteger(item?.turns) || !Number.isSafeInteger(item?.errors)
            || (item.turns && (![item.p50_ms, item.p95_ms].every(Number.isSafeInteger)
              || !Number.isFinite(item.share_pct)))) {
          throw new Error("统计数据不完整，请刷新统计。");
        }
        const row = document.createElement("tr");
        const heading = document.createElement("th");
        heading.scope = "row";
        heading.textContent = label;
        row.append(heading);
        const share = item.share_pct == null ? "—" : item.share_pct.toFixed(1) + "%";
        for (const value of [item.turns, share, item.p50_ms, item.p95_ms, item.errors]) {
          row.insertCell().textContent = value ?? "—";
        }
        fragment.append(row);
      }
      if (data.groups.all.turns) {
        rows.replaceChildren(fragment);
        status.textContent = "";
      } else {
        rows.replaceChildren();
        status.textContent = "无数据。所选范围没有已记录的对话，可切换渠道或扩大时间范围。";
      }
    }

    async function refresh() {
      active?.abort();
      const controller = new AbortController();
      active = controller;
      const params = new URLSearchParams(new FormData(form));
      const filter = params.toString();
      const timer = setTimeout(() => controller.abort(), 12000);
      delete status.dataset.failed;
      if (filter !== previousFilter) rows.replaceChildren();
      previousFilter = filter;
      const stop = !rows.childElementCount && BoyiFeedback.loading(status, { title: "正在读取对话统计…", rows: 3 });
      BoyiFeedback.buttonBusy(button, true);
      BoyiFeedback.busy(rows, true);
      try {
        const data = await request("/settings/llm/performance?" + filter, {
          cache: "no-store", signal: controller.signal,
        });
        if (active === controller) render(data, params);
      } catch (error) {
        if (active !== controller) return;
        rows.replaceChildren();
        status.dataset.failed = "true";
        status.textContent = controller.signal.aborted ? "读取统计超时，请刷新统计。"
          : error instanceof TypeError ? "无法连接后台，请检查网络后刷新统计。" : error.message;
      } finally {
        clearTimeout(timer);
        if (stop) stop();
        if (active === controller) {
          active = null;
          BoyiFeedback.busy(rows, false);
          BoyiFeedback.buttonBusy(button, false);
        }
      }
    }

    form.addEventListener("change", refresh);
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      if (!active) refresh();
    });
    refresh();
  }

  async function loadAudit(version) {
    if (!canEdit) return;
    const container = root.querySelector("[data-audit-list]");
    const payload = await request("/settings/llm/audit");
    if (version !== loadVersion) return;
    const rows = payload.items || [];
    container.innerHTML = rows.length ? rows.map((item) => `<div class="audit-row"><span>${escapeHtml(item.created_at)}</span><strong>${escapeHtml(item.changed_by)} · ${escapeHtml(auditActionLabel(item.action))}</strong><span>${item.api_key_changed ? "密钥已变更" : "密钥未变更"}</span></div>`).join("") : "<p>暂无配置变更。</p>";
  }

  async function load() {
    const version = ++loadVersion;
    try {
      const data = await request("/settings/llm/status");
      if (version !== loadVersion) return false;
      state = data;
      renderStatus(); renderProviders(); renderVersions(); renderModelOptions();
    } catch (error) {
      if (version !== loadVersion) return false;
      showFeedback(error.message, "danger");
      root.querySelector("[data-active-name]").textContent = "模型状态不可达";
      root.querySelector("[data-active-meta]").textContent = "请重新刷新状态。";
      root.querySelector("[data-health]").textContent = "读取失败";
      root.querySelector("[data-health]").dataset.tone = "danger";
      return false;
    }
    try {
      await loadAudit(version);
    } catch {
      if (version === loadVersion) root.querySelector("[data-audit-list]").textContent = "变更记录读取失败，请重新刷新。";
    }
    return version === loadVersion;
  }

  async function refreshStatus(button) {
    if (refreshing) return;
    refreshing = true;
    refreshNotice?.close();
    BoyiFeedback.buttonBusy(button, true, "正在刷新…");
    feedback.hidden = true;
    try {
      const result = await request("/settings/llm/balance/refresh", { method: "POST", body: "{}" });
      if (!await load()) {
        refreshNotice = boyiNotify("无法确认最新模型状态，请重新刷新。");
        return;
      }
      const runtime = state.runtime || {};
      let message = "已刷新模型状态。";
      let tone = "success";
      if (result.checked) {
        const amount = Object.entries(result.totals).map(([currency, value]) =>
          `${value} ${currency === "CNY" ? "元" : "美元"}`).join("、");
        if (runtime.provider !== "deepseek" || result.config_version_id !== runtime.config_version_id
            || result.available !== !runtime.balance_blocked) {
          throw new Error("模型状态已改变，请重新刷新。");
        }
        message = `DeepSeek 可用余额 ${amount}。`;
        if (!result.available) {
          message += "余额不足，已暂停调用。";
          tone = "danger";
        } else if (runtime.health !== "ready") {
          message += "余额可用，模型仍有其他调用异常。";
          tone = "danger";
        } else {
          message += result.changed ? "已恢复 AI 调用。" : "余额可用。";
        }
      } else if (runtime.configured) {
        message += "当前供应商不支持余额查询。";
      } else {
        message += "尚未配置可用模型。";
      }
      showFeedback(message, tone);
      refreshNotice = boyiNotify(message, tone === "danger" ? "error" : "success");
    } catch (error) {
      const message = error.message || "刷新失败，请稍后重试。";
      showFeedback(message, "danger");
      refreshNotice = boyiNotify(message);
    } finally {
      BoyiFeedback.buttonBusy(button, false);
      refreshing = false;
    }
  }

  root.querySelector("[data-candidate-form]")?.addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const values = new FormData(form);
    const button = form.querySelector("[data-save-candidate]");
    button.disabled = true;
    try {
      const data = { provider: values.get("provider"), model_id: values.get("model_id") };
      const key = String(values.get("api_key") || "").trim();
      if (key) data.api_key = key;
      await request("/settings/llm/candidates", { method: "POST", body: JSON.stringify(data) });
      form.elements.api_key.value = "";
      showFeedback("候选配置已保存，当前运行配置未改变。", "success");
      await load();
    } catch (error) { showFeedback(error.message, "danger"); }
    finally { button.disabled = false; }
  });

  root.querySelector("[data-provider-select]")?.addEventListener("change", renderModelOptions);

  root.addEventListener("click", async (event) => {
    const refresh = event.target.closest("[data-refresh-page]");
    if (refresh) { await refreshStatus(refresh); return; }
    const clear = event.target.closest("[data-clear-provider]");
    const actionButton = event.target.closest("[data-action]");
    if (!clear && !actionButton) return;
    const button = clear || actionButton;
    if (clear && !await boyiAsk(`确认清除 ${clear.dataset.clearProvider} 的已保存接口密钥？`)) return;
    button.disabled = true;
    try {
      let path; let data;
      if (clear) {
        path = "/settings/llm/credentials/clear";
        data = { provider: clear.dataset.clearProvider };
      } else {
        const action = actionButton.dataset.action;
        path = `/settings/llm/${action === "refresh" ? "models/refresh" : action}`;
        data = action === "rollback" ? { config_id: Number(actionButton.dataset.id) } : { config_id: Number(actionButton.dataset.id) };
      }
      const result = await request(path, { method: "POST", body: JSON.stringify(data) });
      showFeedback(actionButton?.dataset.action === "test" && !result.passed ? "兼容性测试未通过，不能激活。" : "操作已完成。", result?.passed === false ? "danger" : "success");
      await load();
    } catch (error) { showFeedback(error.message, "danger"); }
    finally { button.disabled = false; }
  });

  load();
  const performance = root.querySelector("[data-turn-performance]");
  if (performance) initPerformance(performance);
})();
