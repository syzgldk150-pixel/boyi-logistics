// 两个派件结算入口只筛选已渲染的运单行，勾选、编辑和金额仍使用原始草稿。
window.DeliveryDraftSearch = function (host, list, codeOf) {
  host.innerHTML = `<div class="draft-search-field">
    <button type="button" data-draft-search-open aria-label="搜索草稿单号" aria-expanded="false" title="搜索草稿单号">
      <i data-feather="search" aria-hidden="true"></i>
    </button>
    <input type="search" data-draft-search-input hidden aria-label="搜索草稿单号" placeholder="输入单号或尾号"
      autocomplete="off" spellcheck="false" enterkeyhint="search">
  </div><span data-draft-search-status role="status"></span>`;
  window.ConsoleUI.refreshIcons(host);
  const button = host.querySelector("button");
  const input = host.querySelector("input");
  const status = host.querySelector("[data-draft-search-status]");
  const term = () => input.value.trim().toUpperCase();

  function filter() {
    const query = term();
    let count = 0;
    for (const row of list.children) {
      const hidden = Boolean(query) && !codeOf(row).toUpperCase().includes(query);
      if (row.hidden !== hidden) row.hidden = hidden;
      if (!hidden) count += 1;
    }
    const result = count ? `匹配 ${count} / ${list.childElementCount} 单` : "没有匹配的单号";
    status.textContent = query ? `${result}，仍按整份草稿结算` : "";
  }
  function collapse() {
    input.value = "";
    input.hidden = true;
    button.setAttribute("aria-expanded", "false");
  }
  button.addEventListener("click", () => {
    input.hidden = false;
    button.setAttribute("aria-expanded", "true");
    input.focus();
  });
  input.addEventListener("input", filter);
  host.addEventListener("focusout", (event) => {
    if (host.contains(event.relatedTarget) || term()) return;
    // 按下时失焦，等点击目标确定后再收起，避免换行使按钮或勾选框移出指针下方。
    if (document.querySelector(":active")) {
      document.addEventListener("click", () => {
        if (!host.contains(document.activeElement) && !term()) collapse();
      }, { capture: true, once: true });
    } else collapse();
  });
  input.addEventListener("keydown", (event) => {
    if (event.key !== "Escape" || event.isComposing || event.repeat) return;
    event.preventDefault();
    if (input.value) {
      input.value = "";
      filter();
    } else {
      collapse();
      button.focus();
    }
  });

  // 扫码页重绘列表时保持同一份草稿的筛选，新扫或重复扫到隐藏的单号时显示该单。
  let currentDraft;
  return {
    redraw(draftId) {
      host.hidden = !draftId || !list.childElementCount;
      if (draftId !== currentDraft || host.hidden) {
        currentDraft = draftId;
        collapse();
        status.textContent = "";
      } else if (term()) filter();
    },
    reveal(code) {
      if (!code.includes(term())) {
        collapse();
        filter();
      }
    },
  };
};
