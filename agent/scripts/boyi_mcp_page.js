async () => {
  "use strict";
  const request = /*@TRANSFER@*/null;
  const blocked = {status: "blocked", submitted: false, retry_allowed: false};
  if (!request || Date.now() >= request.expires || window !== window.top) return blocked;
  const {title, platform, labels} = request;
  const normalize = text => String(text || "").replace(/\s/g, "");
  const visible = (d, selector) => [...d.querySelectorAll(selector)].filter(x =>
    x.offsetWidth && x.offsetHeight && !x.closest('[hidden],[aria-hidden="true"]'));
  const one = list => list.length === 1 ? list[0] : null;
  const matches = text => normalize(text) === normalize(title);
  try {
    let root;
    if (platform === "best" && location.origin === "https://v5.800best.com") {
      const selected = one(visible(document, ".current > a").filter(a => a.href === location.href));
      if (!selected || !matches(selected.innerText)) return blocked;
      root = one(visible(document, ".g-container"));
    } else if (platform === "ronghui" && location.origin === "https://tms.ronghuiwl.com" &&
        location.pathname === "/module/index") {
      const tab = one(visible(document, ".mini-tab-active"));
      const frame = one(visible(document, "iframe"))?.contentWindow;
      if (!tab || !matches(tab.innerText) || frame?.location.origin !== location.origin ||
          frame.location.pathname !== "/widget/home") return blocked;
      root = frame.document;
    } else if (platform === "yunda" && location.origin === "https://kyinms.yunda56.com" &&
        location.pathname.startsWith("/ky_inms/public/index.php/business/") && matches(document.title)) {
      root = document;
    }
    if (!root || visible(root, 'input[type="password"],[role="dialog"],.mini-mask,.ant-modal-wrap').length)
      return blocked;
    const controls = visible(root, 'button,[role="button"],a.l-btn,a.mini-button,.layui-btn')
      .filter(x => !x.closest("tbody,.mini-grid-rows-view,.datagrid-body"));
    const observed = labels.map(label => {
      const candidates = controls.filter(x => normalize(x.innerText) === normalize(label));
      if (!candidates.length) return "missing";
      if (candidates.length !== 1 || labels.filter(x => normalize(x) === normalize(label)).length !== 1)
        return "ambiguous";
      const b = candidates[0];
      return (b.disabled || b.getAttribute("aria-disabled") === "true" ||
        /(?:^|\s)(?:mini-disabled|l-btn-disabled|layui-btn-disabled)(?:\s|$)/.test(b.className)) ? "disabled" : "present";
    });
    if (Date.now() >= request.expires) return blocked;
    return {status: "compared", platform, submitted: false, retry_allowed: false, comparisons: observed};
  } catch {
    return blocked;
  }
}
