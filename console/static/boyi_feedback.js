// 后台统一的交互反馈（用户 2026-12-02：后台交互生硬，先在消息中心试改）：
//   BoyiFeedback.confirm(text, {ok, cancel, tone})  后台样式的确认框，代替浏览器自带的 confirm()，返回 Promise<boolean>；
//   BoyiFeedback.toast(text, {tone, duration, action}) 右上角的操作结果提示，成功几秒后自动消失，失败的要手动关；
//                                                    action = {label, run} 在提示里放一个文字按钮。
//   BoyiFeedback.undo(text, onUndo, {duration})      “直接做加撤销”（2026-12-02 用户定，参照 Ant Design）：能完全恢复的小操作
//                                                    直接执行，提示里给“撤销”，默认留 1 分钟。返回 {close}。
//                                                    弹窗里的操作不要用它（弹窗打开时页面其余部分不能点），在弹窗里就地给“撤销”。
//   BoyiFeedback.ask(text, options)                  同 confirm，缺这个文件时退回 window.confirm（给共用脚本用）。
//   BoyiFeedback.prompt(text, {label, value, placeholder, required, multiline, maxLength, ok, cancel, tone})
//                                                    带输入框的确认框（2026-12-03 代替浏览器自带 prompt()），返回 Promise：
//                                                    点确定得到填写的文字（已去掉首尾空格），取消得到 null；required 时空着点确定
//                                                    会在输入框下面提示，不关闭。
// 动态内容只用 textContent 写入；系统设置“减少动态效果”时不做动画。
(function () {
  "use strict";
  if (window.BoyiFeedback) return;

  const reduced = () => window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = String(text);
    return node;
  }

  // -- 确认框 ------------------------------------------------------------------------------------
  let openConfirm = null;

  function confirm(text, options = {}) {
    return openBox(text, options, null);
  }

  function prompt(text, { label = "", value = "", placeholder = "", required = false, multiline = false, maxLength = 500, ...options } = {}) {
    return openBox(text, options, { label, value, placeholder, required, multiline, maxLength });
  }

  // 确认框与带输入框的确认框共用一套：field 为空时返回 true/false，有 field 时返回文字或 null。
  function openBox(text, { ok = "确定", cancel = "取消", tone = "", title = "" } = {}, field) {
    openConfirm?.(false);
    return new Promise((resolve) => {
      const dialog = el("dialog", "bf-confirm");
      dialog.setAttribute("aria-label", title || (field ? "请填写" : "请确认"));
      if (tone) dialog.dataset.tone = tone;
      const body = el("div", "bf-confirm__body");
      if (title) body.append(el("h3", "bf-confirm__title", title));
      const textId = `bf-text-${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`;
      const textNode = el("p", "bf-confirm__text", text);
      textNode.id = textId;
      body.append(textNode);
      let input = null;
      let error = null;
      if (field) {
        input = el(field.multiline ? "textarea" : "input", "bf-confirm__input");
        if (!field.multiline) input.type = "text";
        else input.rows = 3;
        input.value = field.value || "";
        if (field.placeholder) input.placeholder = field.placeholder;
        if (field.maxLength) input.maxLength = field.maxLength;
        input.dataset.bfInput = "";
        input.setAttribute("aria-label", field.label || text);
        input.setAttribute("aria-describedby", textId);
        if (field.required) input.required = true;
        error = el("p", "bf-confirm__error");
        error.id = `${textId}-error`;
        error.hidden = true;
        body.append(input, error);
      }
      const foot = el("div", "bf-confirm__foot");
      const no = el("button", "ghost-btn bf-confirm__cancel", cancel);
      no.type = "button";
      no.dataset.bfCancel = "";
      const yes = el("button", `primary-btn bf-confirm__ok${tone === "danger" ? " is-danger" : ""}`, ok);
      yes.type = "button";
      yes.dataset.bfOk = "";
      foot.append(no, yes);
      dialog.append(body, foot);
      const opener = document.activeElement;
      let settled = false;
      const finish = (answer) => {
        if (settled) return;
        if (field && answer) {
          const typed = input.value.trim();
          if (field.required && !typed) {
            error.textContent = "请填写后再确定。";
            error.hidden = false;
            input.setAttribute("aria-invalid", "true");
            input.setAttribute("aria-describedby", `${textId} ${error.id}`);
            input.focus();
            return;
          }
          answer = typed;
        } else if (field) answer = null;
        settled = true;
        openConfirm = null;
        const close = () => { if (dialog.open) dialog.close(); dialog.remove(); };
        if (reduced()) close();
        else { dialog.classList.add("is-leaving"); window.setTimeout(close, 120); }
        if (opener?.isConnected) opener.focus({ preventScroll: true });
        resolve(answer);
      };
      openConfirm = finish;
      no.addEventListener("click", () => finish(false));
      input?.addEventListener("input", () => {
        if (error.hidden) return;
        error.hidden = true;
        input.removeAttribute("aria-invalid");
        input.setAttribute("aria-describedby", textId);
      });
      input?.addEventListener("keydown", (event) => {
        // 单行回车即确定；多行用 Ctrl/⌘ + 回车，免得换行时误提交。
        if (event.key === "Enter" && !event.isComposing && (!field.multiline || event.ctrlKey || event.metaKey)) {
          event.preventDefault();
          finish(true);
        }
      });
      yes.addEventListener("click", () => finish(true));
      dialog.addEventListener("cancel", (event) => { event.preventDefault(); finish(false); });
      // 点遮罩关闭只用于纯确认框；有输入框时不关，免得填了一半的字丢掉。
      dialog.addEventListener("click", (event) => { if (!field && event.target === dialog) finish(false); });
      document.body.append(dialog);
      if (typeof dialog.showModal === "function") dialog.showModal(); else dialog.setAttribute("open", "");
      // 有输入框时焦点放在输入框；删除、撤销这类危险操作默认停在“取消”上，误按回车不会执行。
      if (input) { input.focus(); input.select(); } else (tone === "danger" ? no : yes).focus();
    });
  }

  function ask(text, options) {
    return window.BoyiFeedback ? confirm(text, options) : Promise.resolve(window.confirm(text));
  }

  // -- 操作结果提示 ------------------------------------------------------------------------------
  let stack = null;
  const svg = (path) => `<svg viewBox="0 0 12 12" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">${path}</svg>`;
  const TOAST_ICONS = {
    success: svg('<path d="M2.5 6.2 5 8.6l4.5-5"/>'),
    error: svg('<path d="M6 2.8v3.8M6 9.2h.01"/>'),
    info: svg('<path d="M6 5.4v3.8M6 2.8h.01"/>'),
  };

  function toast(text, { tone = "success", duration, action } = {}) {
    if (!stack || !stack.isConnected) {
      stack = el("div", "bf-toasts");
      stack.setAttribute("role", "status");
      stack.setAttribute("aria-live", "polite");
      document.body.append(stack);
    }
    const item = el("div", "bf-toast");
    item.dataset.tone = tone;
    const icon = el("span", "bf-toast__icon");
    icon.setAttribute("aria-hidden", "true");
    icon.innerHTML = TOAST_ICONS[tone] || TOAST_ICONS.success;  // 固定的内置图标，不含页面内容
    item.append(icon, el("span", "bf-toast__text", text));
    const remove = () => {
      if (!item.isConnected) return;
      if (reduced()) { item.remove(); return; }
      item.classList.add("is-leaving");
      window.setTimeout(() => item.remove(), 200);
    };
    if (action && action.label && typeof action.run === "function") {
      const button = el("button", "bf-toast__action", action.label);
      button.type = "button";
      button.addEventListener("click", () => { remove(); action.run(); });
      item.append(button);
    }
    const close = el("button", "bf-toast__close", "×");
    close.type = "button";
    close.setAttribute("aria-label", "关闭提示");
    item.append(close);
    close.addEventListener("click", remove);
    stack.append(item);
    while (stack.children.length > 4) stack.firstElementChild.remove();
    const wait = duration ?? (tone === "error" ? 0 : 3200);
    if (wait > 0) window.setTimeout(remove, wait);
    return { close: remove };
  }

  // -- 慢查询的等待状态 --------------------------------------------------------------------------
  // loading(container, {title, detail, rows})：容器里还没有结果时，放几行灰色占位和“已等 N 秒”，
  //   容器内容被页面换掉后计时自动停止。返回 stop()。
  // busy(container, on)：已有结果时保留旧内容（不变灰，只暂时不能点），读完再换（不先清空、不加进度线）。
  function loading(container, { title = "正在读取…", detail = "", rows = 4 } = {}) {
    if (!container) return () => {};
    const box = el("div", "bf-loading");
    box.setAttribute("role", "status");
    const head = el("div", "bf-loading__head");
    head.append(el("b", "", title));
    const timer = el("span", "bf-loading__timer", "");
    head.append(timer);
    box.append(head);
    if (detail) box.append(el("p", "bf-loading__detail", detail));
    const lines = el("div", "bf-loading__rows");
    lines.setAttribute("aria-hidden", "true");
    for (let index = 0; index < rows; index += 1) {
      const line = el("div", "bf-loading__row");
      [18, 26, 14, 22].forEach((width) => {
        const bar = el("span", "bf-skeleton");
        bar.style.width = `${width + ((index * 7 + width) % 9)}%`;
        line.append(bar);
      });
      lines.append(line);
    }
    box.append(lines);
    container.replaceChildren(box);
    const started = Date.now();
    const tick = window.setInterval(() => {
      if (!box.isConnected) { window.clearInterval(tick); return; }
      const seconds = Math.round((Date.now() - started) / 1000);
      if (seconds >= 3) timer.textContent = `已等 ${seconds} 秒`;
    }, 1000);
    return () => window.clearInterval(tick);
  }

  function busy(container, on) {
    if (!container) return;
    container.classList.toggle("bf-busy", Boolean(on));
    container.setAttribute("aria-busy", String(Boolean(on)));
  }

  // buttonBusy(button, on, label)：按钮进行中——禁用、文字前小转圈、文字换成 label（默认“查询中…”），结束恢复原文字。
  function buttonBusy(button, on, label = "查询中…") {
    if (!button) return;
    const textNode = Array.from(button.childNodes).find((node) => node.nodeType === Node.TEXT_NODE && node.textContent.trim())
      || Array.from(button.querySelectorAll("span")).find((node) => !node.children.length && node.textContent.trim());
    if (on) {
      if (!button.classList.contains("bf-btn-busy")) {
        button.dataset.bfWasDisabled = String(button.disabled);
        if (textNode) {
          button.dataset.bfIdleText = textNode.textContent;
          textNode.textContent = `${textNode.textContent.match(/^\s*/)[0]}${label}`;
        }
      }
      button.classList.add("bf-btn-busy");
      button.setAttribute("aria-busy", "true");
      button.disabled = true;
    } else {
      if (button.classList.contains("bf-btn-busy") && textNode && button.dataset.bfIdleText !== undefined) {
        textNode.textContent = button.dataset.bfIdleText;
      }
      if (button.classList.contains("bf-btn-busy")) button.disabled = button.dataset.bfWasDisabled === "true";
      delete button.dataset.bfIdleText;
      delete button.dataset.bfWasDisabled;
      button.classList.remove("bf-btn-busy");
      button.removeAttribute("aria-busy");
    }
  }

  function undo(text, onUndo, { duration = 60000 } = {}) {
    return toast(text, { tone: "success", duration, action: { label: "撤销", run: onUndo } });
  }

  window.BoyiFeedback = { confirm, prompt, ask, toast, undo, loading, busy, buttonBusy };
  // 页面脚本直接用的两个简写（2026-12-02 全站替换浏览器自带的 confirm()/alert()）：
  //   boyiAsk(text, options)  删除、作废、停用、清空、撤销、封账一类自动按危险操作处理（红色按钮，默认停在“取消”）；
  //   boyiNotify(text, tone)  操作失败等提示，默认 error（不自动消失）。
  const DANGER = /删除|作废|停用|清空|撤销|清除|封账|卸载/;
  window.boyiAsk = (text, options = {}) => confirm(text, { tone: DANGER.test(String(text)) ? "danger" : "", ...options });
  window.boyiNotify = (text, tone = "error") => toast(text, { tone });
})();
