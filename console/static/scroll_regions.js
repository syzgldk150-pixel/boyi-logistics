// 横向滚动区可用键盘访问（2026-12-03，DESIGN.md §10「横向滚动区」）。
// 类名含 table-wrap 的容器或写了 data-scroll-region 的元素，实际出现横向滚动时
// 加 tabindex="0"、role="region" 和读屏名称；不再滚动时撤掉本脚本加的属性。页面自己写了 tabindex 的不动。
(function () {
  "use strict";

  const SELECTOR = '[class*="table-wrap"], [data-scroll-region]';
  const MARK = "scrollRegionAuto";
  let scheduled = false;

  function headingOf(block) {
    if (!block) return "";
    const labelledBy = block.getAttribute("aria-labelledby");
    return block.getAttribute("aria-label")
      || (labelledBy && document.getElementById(labelledBy)?.textContent)
      || block.querySelector("h1, h2, h3, h4, legend")?.textContent
      || "";
  }

  function baseLabel(element) {
    if (element.dataset.scrollLabel) return element.dataset.scrollLabel;
    const table = element.querySelector("table");
    const caption = table?.querySelector("caption")?.textContent || table?.getAttribute("aria-label");
    if (caption) return caption;
    // 从外层（不含自身）逐级找带标题的区块
    let block = element.parentElement?.closest("section, [role='tabpanel'], form, dialog, .card, .panel");
    while (block) {
      const text = headingOf(block);
      if (text.trim()) return text;
      block = block.parentElement?.closest("section, [role='tabpanel'], form, dialog, .card, .panel");
    }
    return "表格";
  }

  function labelFor(element) {
    const base = baseLabel(element).replace(/\s+/g, " ").trim().slice(0, 40) || "表格";
    let label = `${base}（可左右滑动）`;
    const used = new Set(Array.from(document.querySelectorAll("[role='region'][aria-label]"), (node) => node.getAttribute("aria-label")));
    for (let n = 2; used.has(label); n += 1) label = `${base} ${n}（可左右滑动）`;  // 读屏名称不能重名
    return label;
  }

  function update(element) {
    const scrolls = element.scrollWidth > element.clientWidth + 1 && getComputedStyle(element).overflowX !== "hidden";
    const added = element.dataset[MARK];
    if (scrolls && !added && !element.hasAttribute("tabindex")) {
      const mine = ["tabindex"];
      element.tabIndex = 0;
      if (!element.hasAttribute("role")) { element.setAttribute("role", "region"); mine.push("role"); }
      if (!element.hasAttribute("aria-label") && !element.hasAttribute("aria-labelledby")) {
        element.setAttribute("aria-label", labelFor(element));
        mine.push("aria-label");
      }
      element.dataset[MARK] = mine.join(" ");
    } else if (!scrolls && added) {
      added.split(" ").forEach((name) => element.removeAttribute(name));  // 只撤自己加的
      delete element.dataset[MARK];
    }
  }

  function run() {
    scheduled = false;
    document.querySelectorAll(SELECTOR).forEach(update);
  }

  function schedule() {
    if (scheduled) return;
    scheduled = true;
    requestAnimationFrame(run);
  }

  function start() {
    schedule();
    window.addEventListener("resize", schedule);
    // 对话框打开（showModal 只改 open 属性）、区块取消 hidden 时内容才有宽度，也要重新判断（2026-12-03）。
    new MutationObserver(schedule).observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ["open", "hidden"] });
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();
