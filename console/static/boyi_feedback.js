// 后台统一的交互反馈（用户 2026-12-02：后台交互生硬，先在消息中心试改）：
//   BoyiFeedback.confirm(text, {ok, cancel, tone})  后台样式的确认框，代替浏览器自带的 confirm()，返回 Promise<boolean>；
//   BoyiFeedback.toast(text, {tone, duration})       右上角的操作结果提示，成功几秒后自动消失，失败的要手动关；
//   BoyiFeedback.ask(text, options)                  同 confirm，缺这个文件时退回 window.confirm（给共用脚本用）。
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

  function confirm(text, { ok = "确定", cancel = "取消", tone = "", title = "" } = {}) {
    openConfirm?.(false);
    return new Promise((resolve) => {
      const dialog = el("dialog", "bf-confirm");
      dialog.setAttribute("aria-label", title || "请确认");
      if (tone) dialog.dataset.tone = tone;
      const body = el("div", "bf-confirm__body");
      if (title) body.append(el("h3", "bf-confirm__title", title));
      body.append(el("p", "bf-confirm__text", text));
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
      yes.addEventListener("click", () => finish(true));
      dialog.addEventListener("cancel", (event) => { event.preventDefault(); finish(false); });
      dialog.addEventListener("click", (event) => { if (event.target === dialog) finish(false); });
      document.body.append(dialog);
      if (typeof dialog.showModal === "function") dialog.showModal(); else dialog.setAttribute("open", "");
      // 删除、撤销这类危险操作默认停在“取消”上，误按回车不会执行。
      (tone === "danger" ? no : yes).focus();
    });
  }

  function ask(text, options) {
    return window.BoyiFeedback ? confirm(text, options) : Promise.resolve(window.confirm(text));
  }

  // -- 操作结果提示 ------------------------------------------------------------------------------
  let stack = null;

  function toast(text, { tone = "success", duration } = {}) {
    if (!stack || !stack.isConnected) {
      stack = el("div", "bf-toasts");
      stack.setAttribute("role", "status");
      stack.setAttribute("aria-live", "polite");
      document.body.append(stack);
    }
    const item = el("div", "bf-toast");
    item.dataset.tone = tone;
    item.append(el("span", "bf-toast__text", text));
    const close = el("button", "bf-toast__close", "×");
    close.type = "button";
    close.setAttribute("aria-label", "关闭提示");
    item.append(close);
    const remove = () => {
      if (!item.isConnected) return;
      if (reduced()) { item.remove(); return; }
      item.classList.add("is-leaving");
      window.setTimeout(() => item.remove(), 180);
    };
    close.addEventListener("click", remove);
    stack.append(item);
    while (stack.children.length > 4) stack.firstElementChild.remove();
    const wait = duration ?? (tone === "error" ? 0 : 3200);
    if (wait > 0) window.setTimeout(remove, wait);
    return { close: remove };
  }

  window.BoyiFeedback = { confirm, ask, toast };
})();
