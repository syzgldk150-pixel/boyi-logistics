/* Only the host renders controls, plays LAN video and formats evidence.
 * The installed plugin alone classifies a move, crossing or mixed pallet. */
(function () {
  "use strict";
  const states = { piece: "单件确认", pallet: "随托确认", last_seen: "最后可见", unknown: "去向待核",
    border: "交界待核", moving: "搬运中", split: "已拆托", loaded: "已装车" };
  const kinds = { pickup: "取托", move: "搬运", drop: "落托", relocate: "二次落位",
    split: "拆托", load: "装车", last_seen: "最后可见", gap: "采样中断" };
  const time = value => String(value || "").slice(0, 19).replace("T", " ");
  const short = value => time(value).slice(5);
  const today = () => new Date(Date.now() + 8 * 3600000).toISOString().slice(0, 10);
  const number = value => Number.isSafeInteger(value) && value >= 0;
  const videoEnabled = main => main.querySelector("[data-wm-video-note]")?.dataset.configured === "true";

  async function play(point, code, source, say) {
    const at = time(point.at);
    if (!/^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d$/.test(at) || !Number.isInteger(point.camera) ||
        point.camera < 1 || point.camera > 7) return say("证据时间或机位不完整。", true);
    const win = window.open("", "_blank");
    if (!win) return say("浏览器未允许新标签页，请允许后重试。", true);
    win.opener = null;
    window.BoyiFeedback?.buttonBusy(source, true, "正在打开");
    try {
      const response = await fetch("/warehouse-monitor/video-link", {
        credentials: "same-origin", cache: "no-store", headers: { Accept: "application/json", "X-Requested-With": "fetch" },
      });
      const body = await response.json();
      if (!response.ok || !body.ok || !body.data?.video_link) throw new Error();
      const url = new URL(body.data.video_link);
      if (!["https:", "http:"].includes(url.protocol) || !url.pathname.endsWith("/open")) throw new Error();
      if (/^[a-z0-9]{6,32}$/i.test(code)) {
        url.searchParams.set("code", code);
        url.searchParams.set("scan", at);
      } else {
        url.searchParams.set("date", at.slice(0, 10));
        url.searchParams.set("time", at.slice(11, 16));
      }
      url.searchParams.set("channel", String(point.camera));
      win.location.replace(url.href);
      say("回放已打开，请核对 " + point.camera + " 号机位与 " + at + " 的画面。");
    } catch (_) {
      win.close();
      say("录像入口暂不可用，请检查仓库网络和录像配置。", true);
    } finally {
      window.BoyiFeedback?.buttonBusy(source, false);
    }
  }

  function create({ main, el, button, refresh }) {
    const form = main.querySelector("[data-wm-form]");
    const codeField = main.querySelector("[data-wm-code]");
    const dayField = main.querySelector("[data-wm-day-date]");
    let code = codeField?.value.trim() || "";
    let date = dayField?.value || today();
    let filter = "all", lastRequest = "", expanded = new Set();
    function byDay(day) {
      code = "";
      date = day || today();
      filter = "all";
      if (codeField) codeField.value = "";
      const url = new URL(location.href);
      url.searchParams.delete("code");
      history.replaceState(null, "", url);
      refresh();
    }
    form?.addEventListener("warehouse:lookup", event => {
      code = event.detail.code;
      filter = "all";
      refresh();
    });
    dayField?.addEventListener("change", () => {
      if (dayField.value) date = dayField.value;
      if (!code) refresh();
    });
    function inputs() {
      return { code, day: code ? "" : date };
    }
    function connection(sync) {
      if (!sync) return ["同步状态暂不可用", true];
      if (!sync.last_contact) return ["尚未收到仓库同步", true];
      const elapsed = Date.parse(sync.as_of) - Date.parse(sync.last_contact);
      if (!Number.isFinite(elapsed) || elapsed < -1000 || elapsed > 45000) {
        return ["同步可能离线 · 上次联络 " + short(sync.last_contact), true];
      }
      return ["同步正常 · " + time(sync.last_contact).slice(11), false];
    }

    function render(container, report) {
      if (!Array.isArray(report.items) || !Array.isArray(report.gaps) || !Array.isArray(report.candidates) ||
          ![report.total, report.suspected, report.pending, report.unlinked, report.omitted].every(number) ||
          report.items.length + report.omitted !== report.total || !report.as_of ||
          report.code !== code.toUpperCase() || report.day !== inputs().day) {
        throw new Error("追踪结果与当前查询不一致，请重试。");
      }
      const request = JSON.stringify(inputs());
      const changed = request !== lastRequest;
      if (changed) expanded = new Set();
      lastRequest = request;
      const focusId = container.contains(document.activeElement) ? document.activeElement.dataset.focusId : null;
      const heading = el("div", "wt-heading");
      const title = el("div", "wt-title");
      title.append(el("h2", "", code ? "货物轨迹 · " + report.code : date + " 卸车复核"));
      title.append(el("p", "pe-muted", "截至 " + time(report.as_of) + " · 仅展示疑点，临时借位请现场判断。"));
      heading.append(title);
      const tools = el("div", "wt-tools");
      if (code) {
        const all = button("查看当天卸车");
        all.addEventListener("click", () => byDay(dayField?.value || date));
        tools.append(all);
      } else if (!dayField) {
        const picker = el("input", "wm-day-input");
        picker.type = "date";
        picker.setAttribute("aria-label", "卸车日期");
        picker.max = today();
        picker.value = date;
        picker.addEventListener("change", () => { if (picker.value) byDay(picker.value); });
        tools.append(picker);
      }
      const filters = el("div", "wt-filters");
      filters.setAttribute("role", "group");
      filters.setAttribute("aria-label", "筛选追踪结果");
      const notice = el("p", "wt-notice");
      notice.setAttribute("role", "status");
      function say(message, warn = false) {
        notice.hidden = !message;
        notice.textContent = message;
        notice.classList.toggle("is-warning", warn);
      }
      say("");
      const rows = el("div", "wt-rows");
      const pendingStates = ["unknown", "border", "split", "last_seen", "moving"];
      for (const [key, label, count] of [["all", "全部", report.total], ["alerts", "疑似异常", report.suspected],
        ["pending", "待确认", report.pending]]) {
        const b = button(label + " " + count, "wt-filter");
        b.dataset.filter = key;
        b.dataset.focusId = "filter-" + key;
        b.addEventListener("click", () => { filter = key; draw(); });
        filters.append(b);
      }
      tools.append(filters);
      heading.append(tools);

      function evidence(point, barcode, prefix = "") {
        const line = el("li", "wt-event");
        const info = el("div", "wt-event-info");
        const zones = point.zones.length > 1 ? point.zones.join(" / ") + "交界" : point.zones[0];
        const kind = point.kind === "last_seen" && point.link === "unknown" ? "失去可见证据" : kinds[point.kind];
        info.append(el("b", "", prefix + (kind || "待核") + (zones ? " · " + zones : "")));
        info.append(el("span", "pe-muted", time(point.at) + " · " + point.camera + " 号机位"));
        line.append(info);
        if (videoEnabled(main)) {
          const playButton = button("看录像");
          playButton.setAttribute("aria-label", "回看 " + point.camera + " 号机位 " + time(point.at));
          playButton.dataset.focusId = "play-" + point.event;
          playButton.addEventListener("click", () => play(point, barcode, playButton, say));
          line.append(playButton);
        }
        if (/^[a-f0-9]{64}$/.test(point.event) && navigator.clipboard?.writeText) {
          const copy = button("复制编号", "wt-copy");
          copy.dataset.focusId = "copy-" + point.event;
          copy.setAttribute("aria-label", "复制 " + point.camera + " 号机位 " + time(point.at) + " 的证据编号");
          copy.addEventListener("click", () => navigator.clipboard.writeText(point.event)
            .then(() => say("证据编号已复制，可在仓库本机核查。")).catch(() => say("未能复制，请检查浏览器权限。", true)));
          line.append(copy);
        }
        return line;
      }

      function detail(item) {
        const box = el("details", "wt-row");
        const line = el("summary", "wt-summary");
        line.dataset.focusId = "row-" + item.id;
        const last = item.path.find(point => item.location_event && point.event === item.location_event) ||
          item.path[item.path.length - 1];
        const heading = el("span", "wt-code");
        heading.append(el("b", "", item.code), el("span", "pe-muted", "目的网点 · " + (item.destinations.join(" / ") || "待核")));
        const state = el("span", "wt-state");
        for (const reason of item.alerts) state.append(el("span", "wt-alert", reason));
        state.append(el("span", "wt-label", states[item.state] || "待核"));
        const place = el("span", "wt-place");
        let location = item.zones.join(" / ");
        if (item.zones.length > 1) location += "交界";
        if (["unknown", "split", "loaded", "moving", "last_seen"].includes(item.state)) {
          location = location ? "最后可见 · " + location : "落区待核";
        }
        place.append(el("b", "", location || "落区待核"));
        place.append(el("span", "pe-muted", last ? short(last.at) + " · " + last.camera + " 号机位" : "暂无关联画面"));
        const reveal = el("span", "wt-reveal");
        reveal.append(el("span", "wt-open", "查看依据"), el("span", "wt-close", "收起依据"));
        line.append(heading, state, place, reveal);
        box.append(line);
        const body = el("div", "wt-evidence");
        body.append(el("p", "wt-reason", item.note));
        if (item.scanned_at?.length) body.append(el("p", "pe-muted", "扫码记录 · " + item.scanned_at.join("、")));
        const list = el("ol", "wt-events");
        for (const point of item.path) list.append(evidence(point, item.code));
        for (const other of item.mixed_evidence || []) {
          list.append(evidence(other.point, other.code, "同托 " + other.code + " · " + other.expected + " · "));
        }
        if (list.children.length) body.append(list);
        if (item.omitted) body.append(el("p", "pe-muted", "中间另有 " + item.omitted + " 条记录，请按单或在仓库本机核查。"));
        box.append(body);
        box.open = expanded.has(item.id) || (changed && code && report.total === 1);
        if (box.open) expanded.add(item.id);
        box.addEventListener("toggle", () => {
          if (!box.isConnected) return;
          if (box.open) expanded.add(item.id); else expanded.delete(item.id);
        });
        return box;
      }

      function draw() {
        for (const b of filters.children) b.setAttribute("aria-pressed", String(b.dataset.filter === filter));
        const matching = report.items.filter(item => filter === "all" ||
          (filter === "alerts" ? item.alerts.length : pendingStates.includes(item.state)));
        const fragment = document.createDocumentFragment();
        if (!matching.length) {
          const empty = el("div", "wt-empty");
          const initial = !report.total && filter === "all";
          empty.append(el("b", "", initial ? "暂无可核实的货物轨迹" : "当前筛选没有记录"));
          empty.append(el("p", "pe-muted", initial ? "扫码时间仅供查找。需有条码或同托证据，才能确认货物去向。" :
            "新画面到达后会继续更新。"));
          fragment.append(empty);
        } else {
          for (const item of matching) fragment.append(detail(item));
        }
        rows.replaceChildren(fragment);
      }
      draw();
      const stack = document.createDocumentFragment();
      stack.append(heading, notice, rows);
      if (report.omitted) stack.append(el("p", "pe-muted", "本页另有 " + report.omitted + " 件未展开，请按单核查。"));
      function extra(group, title, points) {
        const node = el("details", "wt-extra");
        const toggle = el("summary", "", title);
        toggle.dataset.focusId = group;
        node.append(toggle);
        const list = el("ol", "wt-events");
        for (const point of points) list.append(evidence(point, ""));
        node.append(list);
        node.open = expanded.has(group);
        node.addEventListener("toggle", () => {
          if (!node.isConnected) return;
          if (node.open) expanded.add(group); else expanded.delete(group);
        });
        stack.append(node);
      }
      if (report.candidates.length) extra("candidates", "未关联单号的画面 " + report.unlinked +
        " 条" + (report.unlinked > report.candidates.length ? " · 最近 12 条" : ""), report.candidates);
      if (report.gaps.length) extra("gaps", "采样中断 · " + report.gaps.length + " 个机位有缺口", report.gaps);
      container.replaceChildren(stack);
      if (focusId) Array.from(container.querySelectorAll("[data-focus-id]"))
        .find(node => node.dataset.focusId === focusId)?.focus({ preventScroll: true });
    }
    return { inputs, render, connection };
  }

  window.BoyiWarehouseTracking = { create };
})();
