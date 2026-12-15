// 问题件 AI 建议回复：客户服务和消息中心共用的同一个组件（用户 2026-12-02：两边是一套问题件处理，不做两份）。
// 请求 /customer-service/problems/ai-suggest，显示判断、起草的回复、提示和依据；起草的回复填进空的回复框，
// 发送回复时由页面带上 suggestionId()，回复会存进案例库供 AI 学习。
(function () {
  "use strict";

  const TIER_TEXT = { L0: "新问题", L1: "AI 建议", L2: "按模板", L3: "自动处理" };

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = String(text);
    return node;
  }

  function note(kind, text) {
    return el("p", `customer-service-ai-note${kind ? ` customer-service-ai-note--${kind}` : ""}`, text);
  }

  function requestId() {
    return window.crypto?.randomUUID ? window.crypto.randomUUID() : `${Date.now()}-${Math.random().toString(16).slice(2)}`;
  }

  // The problem as the original platform knows it (2026-12-04: one source, read live): business account,
  // platform id and direction; waybill and registration day help the Agent find it on the platform.
  function identity(item) {
    const out = {};
    ["platform", "account_id", "external_id", "source_direction", "waybill_no", "registered_at"].forEach((key) => {
      if (item && item[key]) out[key] = String(item[key]);
    });
    return out;
  }

  function tierLabel(scenario) {
    if (!scenario) return "";
    if (scenario.locked) return `${scenario.name || ""} · 必须人工确认`;
    return `${scenario.name || "未分类"} · ${TIER_TEXT[scenario.tier] || scenario.tier || ""}`;
  }

  // Mount into ``box``. Options:
  //   fetch(url, init)   the page's request function (defaults to window.fetch)
  //   auto               start at once (default true); otherwise show a "生成 AI 建议" button
  //   replyText()        the reply box's current text
  //   fillReply(text, explicit)   put text into the reply box, distinguishing a click from automatic fill
  //   onResult(data)     called with the suggestion (or null while loading / on failure)
  //   fetchImpl          alias of fetch
  function mount(box, item, options = {}) {
    const fetchImpl = options.fetch || options.fetchImpl || window.fetch.bind(window);
    const state = { status: "idle", data: null, error: "", request: 0 };
    box.classList.add("problem-ai");
    box.setAttribute("aria-live", "polite");

    const fill = (text, force) => {
      const current = String(options.replyText?.() || "").trim();
      if (!force && current) return false;
      options.fillReply?.(text, force);
      return true;
    };

    function head(extra) {
      const row = el("div", "problem-ai-head");
      row.append(el("span", "problem-ai-title", "AI 建议回复"));
      if (extra) row.append(extra);
      return row;
    }

    function button(text, onClick) {
      const node = el("button", "ghost-btn problem-ai-btn", text);
      node.type = "button";
      node.addEventListener("click", onClick);
      return node;
    }

    function paint() {
      if (state.status === "idle") {
        box.replaceChildren(head(button("生成 AI 建议", load)));
        return;
      }
      if (state.status === "loading") {
        box.replaceChildren(head(el("span", "customer-service-ai-meta", "AI 正在查运单、扫描、轨迹和知识库，约需 10–40 秒……")));
        return;
      }
      if (state.status === "error") {
        box.replaceChildren(head(button("重试", load)), note("error", `${String(state.error).replace(/[。.！!\s]+$/u, "")}。不影响你直接回复。`));
        return;
      }
      const data = state.data || {};
      const scenario = data.scenario || {};
      const nodes = [head(button("重新生成", () => load(true))),
        el("p", "customer-service-ai-meta", `判断为「${tierLabel(scenario)}」，把握 ${Math.round(Number(data.confidence || 0) * 100)}%。${data.reason || ""}`)];
      if (data.reply) {
        const draft = el("div", "problem-ai-reply");
        draft.append(el("p", "problem-ai-reply-text", data.reply));
        // 回复框里已有别的内容时直接替换，就地给“撤销”（2026-12-02 用户定“直接做加撤销”，不再先弹确认框；
        // 客服页的处理框是弹窗，弹窗外的提示点不到，所以撤销放在这里）。
        draft.append(button("用这段回复", () => {
          const previous = String(options.replyText?.() || "");
          draft.querySelector(".problem-ai-undo")?.remove();
          fill(data.reply, true);
          if (!previous.trim() || previous.trim() === data.reply.trim()) return;
          const line = el("p", "problem-ai-undo");
          line.append(el("span", "", "已替换回复框里原来的内容。"));
          const undo = el("button", "problem-ai-undo-btn", "撤销");
          undo.type = "button";
          undo.addEventListener("click", () => {
            if (String(options.replyText?.() || "").trim() !== data.reply.trim()) {
              line.replaceChildren(el("span", "", "回复框已经改过，不能撤销了。"));
              return;
            }
            options.fillReply?.(previous, true);
            line.replaceChildren(el("span", "", "已恢复原来的内容。"));
          });
          line.append(undo);
          draft.append(line);
          undo.focus();
        }));
        nodes.push(draft);
      }
      if (data.template) nodes.push(note("", `已按模板「${data.template.name}」第 ${data.template.version} 版生成。适用条件：${(data.template.conditions || []).join("；")}。不适用时直接改写，你的修改会被记录。`));
      if (data.template_not_followed) nodes.push(note("warn", "这类问题有模板，但这次 AI 没有按模板生成，请核对后再发送。"));
      if (scenario.locked) nodes.push(note("", "这类问题涉及赔付或责任认定，AI 只给参考，必须由你确认后发送。"));
      if (scenario.tier === "L0") nodes.push(note("warn", `这类问题 AI 还在学习（已有 ${scenario.case_count || 0} 个案例，满 3 个后开始代写回复），请你填写回复，发送后会存为案例。`));
      else if (!data.reply) nodes.push(note("", "证据不足，AI 没有起草回复，请你填写。"));
      if ((data.unavailable || []).length) nodes.push(note("", `以下信息这次没有取到：${data.unavailable.join("；")}`));
      const facts = [...(data.evidence || []),
        ...(data.knowledge || []).map((row) => ({ ...row, source: `知识库 · ${row.source || ""}` }))];
      const cases = data.cases || [];
      if (facts.length || cases.length) {
        const more = el("details", "problem-ai-more");
        if (cases.some((row) => row.cited)) more.open = true;
        more.append(el("summary", "customer-service-ai-meta",
          `AI 查到的情况（${facts.length} 条${cases.length ? `，参考 ${cases.length} 个相似案例` : ""}）`));
        const list = el("ul", "customer-service-ai-evidence");
        facts.forEach((row) => {
          const li = el("li", row.cited ? "is-cited" : "");
          li.append(el("span", "", `${row.source || ""}${row.cited ? " · 已引用" : ""}`), el("span", "", row.text || ""));
          list.append(li);
        });
        cases.forEach((row) => {
          const li = el("li", row.cited ? "is-cited" : "");
          li.append(el("span", "", `案例 ${row.created_at || ""}${row.cited ? " · 已参考" : ""}`),
            el("span", "", `${row.scenario || ""}｜${row.problem || ""}\n回复：${row.reply || ""}`));
          list.append(li);
        });
        more.append(list);
        nodes.push(more);
      }
      box.replaceChildren(...nodes);
    }

    async function load(force = false) {
      const request = ++state.request;
      state.status = "loading";
      state.data = null;
      options.onResult?.(null);
      paint();
      try {
        const response = await fetchImpl("/customer-service/problems/ai-suggest", {
          method: "POST", credentials: "same-origin",
          headers: { "Content-Type": "application/json", Accept: "application/json", "X-Browser-Request-UUID": requestId() },
          body: JSON.stringify({ item: identity(item), ...(force === true ? { force_regenerate: true } : {}) }),
        });
        const data = await response.json().catch(() => ({}));
        if (!response.ok || data.ok === false) throw new Error(data.message || data.error?.message || `AI 建议暂不可用（${response.status}）`);
        if (request !== state.request) return;
        state.status = "ok";
        state.data = data.data || {};
        if (state.data.reply) fill(state.data.reply, false);
        options.onResult?.(state.data);
      } catch (error) {
        if (request !== state.request) return;
        state.status = "error";
        state.error = error.message || "AI 建议暂不可用";
        options.onResult?.(null);
      }
      if (box.isConnected) paint();
    }

    const controller = {
      suggestionId: () => (state.status === "ok" && state.data?.suggestion_id) || null,
      data: () => (state.status === "ok" ? state.data : null),
      // Re-attach to a new box (the message center re-renders the card), keeping the result.
      attach(next) { box = next; box.classList.add("problem-ai"); box.setAttribute("aria-live", "polite"); paint(); return controller; },
      cancel() { state.request += 1; },
      load,
    };
    if (options.auto === false) paint(); else load();
    return controller;
  }

  window.ProblemAI = { mount, tierLabel, TIER_TEXT };
})();
