// Shared behaviour for every Console date-range picker: the quick presets
// (今天 / 昨天 / 过去7天 / 过去30天 / 这个月 / 上个月, user 2026-12-02) and mouse-wheel
// month paging. Each page keeps its own markup and selection state; only these rules
// live here so they stay identical. 这个月 runs from the 1st to today.
(function () {
  "use strict";

  function dayOnly(date) {
    return new Date(date.getFullYear(), date.getMonth(), date.getDate());
  }

  // Returns [start, end] as local Date objects, or null for an unknown preset.
  function quickRange(kind, now) {
    const today = dayOnly(now instanceof Date ? now : new Date());
    if (kind === "today") return [today, today];
    if (kind === "yesterday") {
      const yesterday = new Date(today.getFullYear(), today.getMonth(), today.getDate() - 1);
      return [yesterday, yesterday];
    }
    if (kind === "last7" || kind === "last30") {
      const span = kind === "last7" ? 7 : 30;
      return [new Date(today.getFullYear(), today.getMonth(), today.getDate() - span + 1), today];
    }
    if (kind === "month") return [new Date(today.getFullYear(), today.getMonth(), 1), today];
    if (kind === "last-month") {
      return [
        new Date(today.getFullYear(), today.getMonth() - 1, 1),
        new Date(today.getFullYear(), today.getMonth(), 0),
      ];
    }
    return null;
  }

  // Wheel down = next month, wheel up = previous month, while the pointer is over
  // `element`. Small trackpad deltas accumulate and a short cooldown keeps one
  // notch from skipping several months.
  function bindMonthWheel(element, onStep) {
    if (!(element instanceof Element) || typeof onStep !== "function") return () => {};
    const threshold = 40;
    const cooldownMs = 140;
    let accumulated = 0;
    let lastStepAt = 0;
    const handler = (event) => {
      if (event.ctrlKey) return; // keep pinch/ctrl+wheel zoom
      const delta = event.deltaMode === 1 ? event.deltaY * 16 : event.deltaY;
      if (!delta) return;
      event.preventDefault();
      accumulated += delta;
      const now = Date.now();
      if (Math.abs(accumulated) < threshold || now - lastStepAt < cooldownMs) return;
      const step = accumulated > 0 ? 1 : -1;
      accumulated = 0;
      lastStepAt = now;
      onStep(step);
    };
    element.addEventListener("wheel", handler, { passive: false });
    return () => element.removeEventListener("wheel", handler);
  }

  // The preset buttons every picker shows, in this order.
  const PRESETS = [
    ["today", "今天"], ["yesterday", "昨天"], ["last7", "过去7天"],
    ["last30", "过去30天"], ["month", "这个月"], ["last-month", "上个月"],
  ];

  window.BoyiDateRange = { quickRange, bindMonthWheel, PRESETS };
})();
