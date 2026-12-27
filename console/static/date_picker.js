// 全站统一的日期组件（用户 2026-12-03：“页面中所有的日期组件都保持一致”，以寄件运单查询的开单日期为准）。
// 页面照旧写 <input type="date"> / <input type="month">，这里把它换成同款日历：
//   - 单个日期：点日期即选中并关闭，底部“清空”（必填时不显示）与“今天”。
//   - 起止日期：在开始框写 data-date-range-end="结束框的选择器"，两格合成一个“A 至 B”，
//     日历里先点起点再点终点，快捷项 今天/昨天/过去7天/过去30天/这个月/上个月，底部“清空日期”“完成”；
//     data-date-max-span="31" 时终点只能选到起点后第 31 天以内。
//   - 月份：12 个月的格子，左右翻年。
// 原输入框留在原处（看不见、不可聚焦），所以页面脚本读写 .value、监听 input/change、表单必填与
// min/max 校验都不变；脚本改 .value、disabled、min/max 时显示同步更新。写 data-native-date 的不替换。
(function () {
  "use strict";

  const valueDescriptor = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value");
  const WEEKDAYS = ["一", "二", "三", "四", "五", "六", "日"];
  const pickers = new Set();
  let openPicker = null;

  const pad = (n) => String(n).padStart(2, "0");
  const isoDay = (d) => (d ? `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}` : "");
  const isoMonth = (d) => (d ? `${d.getFullYear()}-${pad(d.getMonth() + 1)}` : "");
  const showDay = (d) => (d ? `${d.getFullYear()}/${pad(d.getMonth() + 1)}/${pad(d.getDate())}` : "");
  const showMonth = (d) => (d ? `${d.getFullYear()}年${d.getMonth() + 1}月` : "");

  function parseDay(text) {
    const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(text || "").trim());
    if (!m) return null;
    const d = new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]));
    return d.getMonth() === Number(m[2]) - 1 ? d : null;
  }

  function parseMonth(text) {
    const m = /^(\d{4})-(\d{2})$/.exec(String(text || "").trim());
    return m ? new Date(Number(m[1]), Number(m[2]) - 1, 1) : null;
  }

  const sameDay = (a, b) => Boolean(a && b) && isoDay(a) === isoDay(b);
  const addDays = (d, n) => new Date(d.getFullYear(), d.getMonth(), d.getDate() + n);
  const monthStart = (d) => new Date(d.getFullYear(), d.getMonth(), 1);

  function rawValue(input) {
    return valueDescriptor.get.call(input);
  }

  function writeValue(input, value) {
    if (rawValue(input) === value) return false;
    valueDescriptor.set.call(input, value);
    return true;
  }

  function fire(input) {
    input.dispatchEvent(new Event("input", { bubbles: true }));
    input.dispatchEvent(new Event("change", { bubbles: true }));
  }

  function icon(name) {
    const holder = document.createElement("i");
    holder.dataset.feather = name;
    holder.setAttribute("aria-hidden", "true");
    return holder;
  }

  function button(className, text, attrs = {}) {
    const el = document.createElement("button");
    el.type = "button";
    el.className = className;
    if (text) el.textContent = text;
    Object.entries(attrs).forEach(([key, value]) => el.setAttribute(key, value));
    return el;
  }

  function fieldName(input) {
    const own = input.getAttribute("aria-label") || input.title;
    if (own) return own;
    const label = input.closest("label") || (input.id && document.querySelector(`label[for="${CSS.escape(input.id)}"]`));
    const text = label ? Array.from(label.childNodes).filter((n) => n.nodeType === Node.TEXT_NODE || n.tagName === "SPAN")
      .map((n) => n.textContent).join(" ").replace(/\s+/g, " ").trim() : "";
    return text || "日期";
  }

  class Picker {
    constructor(input, mode, endInput) {
      this.input = input;
      this.end = endInput || null;
      this.mode = mode; // "day" | "range" | "month"
      // 页面最多可查天数：输入框自带 data-date-max-span，或沿用页面根节点的 data-max-span。
      this.maxSpan = mode === "range" ? Number(input.dataset.dateMaxSpan || input.closest("[data-max-span]")?.dataset.maxSpan || 0) || 0 : 0;
      this.build();
      this.hook(input);
      if (this.end) this.hook(this.end);
      this.sync();
      pickers.add(this);
    }

    build() {
      const input = this.input;
      const height = input.getBoundingClientRect().height;
      this.root = document.createElement("span");
      this.root.className = `bdp bdp--${this.mode}`;
      input.parentNode.insertBefore(this.root, input);
      this.root.appendChild(input);
      if (this.end) {
        // 结束框原来所在的文字（如“结束”“至”）随它一起收起。
        const endLabel = this.end.closest("label");
        if (endLabel && !endLabel.contains(input)) endLabel.hidden = true;
        this.root.appendChild(this.end);
      }
      [input, this.end].filter(Boolean).forEach((el) => {
        el.classList.add("bdp-native");
        el.tabIndex = -1;
      });
      this.trigger = button("bdp-trigger", "", { "aria-haspopup": "dialog", "aria-expanded": "false" });
      if (height > 0) this.trigger.style.setProperty("--bdp-h", `${Math.round(height)}px`);
      // 读屏名称＝“字段名 + 看得见的日期”，可见文字包含在名称里（axe label-content-name-mismatch）。
      const name = document.createElement("span");
      name.className = "bdp-sr";
      name.textContent = `${fieldName(input)} `;
      this.label = document.createElement("span");
      this.label.className = "bdp-value";
      this.trigger.append(name, this.label, icon("calendar"));
      this.root.appendChild(this.trigger);

      this.popover = document.createElement("div");
      this.popover.className = "bdp-popover";
      this.popover.hidden = true;
      this.popover.setAttribute("role", "dialog");
      this.popover.setAttribute("aria-label", `选择${fieldName(input)}`);
      const head = document.createElement("div");
      head.className = "bdp-head";
      this.prev = button("bdp-nav", "", { "aria-label": this.mode === "month" ? "上一年" : "上个月" });
      this.prev.appendChild(icon("chevron-left"));
      this.next = button("bdp-nav", "", { "aria-label": this.mode === "month" ? "下一年" : "下个月" });
      this.next.appendChild(icon("chevron-right"));
      this.title = document.createElement("div");
      this.title.className = "bdp-title";
      head.append(this.prev, this.title, this.next);
      this.popover.appendChild(head);
      if (this.mode !== "month") {
        const week = document.createElement("div");
        week.className = "bdp-weekdays";
        week.setAttribute("aria-hidden", "true");
        WEEKDAYS.forEach((w) => { const s = document.createElement("span"); s.textContent = w; week.appendChild(s); });
        this.popover.appendChild(week);
      }
      this.grid = document.createElement("div");
      this.grid.className = this.mode === "month" ? "bdp-grid bdp-grid--months" : "bdp-grid";
      this.popover.appendChild(this.grid);
      if (this.mode === "range") {
        const presets = document.createElement("div");
        presets.className = "bdp-presets";
        presets.setAttribute("aria-label", "快捷日期范围");
        const list = window.BoyiDateRange?.PRESETS || [];
        list.forEach(([kind, text]) => presets.appendChild(button("bdp-preset", text, { "data-bdp-preset": kind })));
        this.popover.appendChild(presets);
      }
      const foot = document.createElement("div");
      foot.className = "bdp-foot";
      this.clearBtn = button("ghost-btn bdp-clear", this.mode === "range" ? "清空日期" : "清空");
      foot.appendChild(this.clearBtn);
      if (this.mode === "range") {
        this.doneBtn = button("primary-btn bdp-done", "完成");
        foot.appendChild(this.doneBtn);
      } else {
        this.todayBtn = button("ghost-btn bdp-today", this.mode === "month" ? "本月" : "今天");
        foot.appendChild(this.todayBtn);
      }
      this.popover.appendChild(foot);
      this.root.appendChild(this.popover);
      window.feather?.replace?.();

      this.trigger.addEventListener("click", () => (this.isOpen() ? this.close() : this.open()));
      this.prev.addEventListener("click", () => this.step(-1));
      this.next.addEventListener("click", () => this.step(1));
      window.BoyiDateRange?.bindMonthWheel?.(this.popover, (step) => this.step(step));
      this.grid.addEventListener("click", (event) => {
        const cell = event.target instanceof Element ? event.target.closest("[data-bdp-value]") : null;
        if (cell && !cell.disabled) this.pick(cell.dataset.bdpValue);
      });
      this.clearBtn.addEventListener("click", () => this.clear());
      this.todayBtn?.addEventListener("click", () => {
        const now = new Date();
        this.commit(this.mode === "month" ? isoMonth(now) : isoDay(now));
      });
      this.doneBtn?.addEventListener("click", () => {
        if (this.draftStart && !this.draftEnd) return;
        this.commitRange(this.draftStart, this.draftEnd);
      });
      this.popover.addEventListener("click", (event) => {
        // 日历常放在 <label> 里：点弹层空白处不能让 label 把点击转给原输入框。
        if (!(event.target instanceof Element && event.target.closest("button"))) event.preventDefault();
        const preset = event.target instanceof Element ? event.target.closest("[data-bdp-preset]") : null;
        if (!preset) return;
        const range = window.BoyiDateRange?.quickRange(preset.dataset.bdpPreset);
        if (range) this.commitRange(this.clamp(range[0]), this.clamp(range[1]));
      });
      this.root.addEventListener("keydown", (event) => {
        if (event.key === "Escape" && this.isOpen()) {
          event.stopPropagation();
          event.preventDefault();
          this.close();
          this.trigger.focus();
        }
      });
    }

    hook(input) {
      const picker = this;
      Object.defineProperty(input, "value", {
        configurable: true,
        get() { return valueDescriptor.get.call(this); },
        set(next) { valueDescriptor.set.call(this, next); picker.sync(); },
      });
      // 原框被点（如点外层 label 文字）或被校验聚焦时，改为打开日历。
      input.addEventListener("click", (event) => { event.preventDefault(); if (!this.isOpen()) this.open(); });
      new MutationObserver(() => this.sync()).observe(input, {
        attributes: true, attributeFilter: ["disabled", "readonly", "min", "max", "required", "value"],
      });
      input.form?.addEventListener("reset", () => setTimeout(() => this.sync()));
    }

    isOpen() { return !this.popover.hidden; }

    disabled() {
      return [this.input, this.end].some((el) => el && (el.disabled || el.readOnly));
    }

    bounds() {
      const parse = this.mode === "month" ? parseMonth : parseDay;
      const min = [this.input.min, this.end?.min].map(parse).filter(Boolean);
      const max = [this.input.max, this.end?.max].map(parse).filter(Boolean);
      return {
        min: min.length ? new Date(Math.max(...min.map(Number))) : null,
        max: max.length ? new Date(Math.min(...max.map(Number))) : null,
      };
    }

    clamp(day) {
      const { min, max } = this.bounds();
      if (min && day < min) return min;
      if (max && day > max) return max;
      return day;
    }

    sync() {
      const parse = this.mode === "month" ? parseMonth : parseDay;
      const show = this.mode === "month" ? showMonth : showDay;
      this.start = parse(rawValue(this.input));
      this.finish = this.end ? parseDay(rawValue(this.end)) : null;
      let text = "";
      if (this.mode === "range") {
        if (this.start && this.finish) text = `${show(this.start)} 至 ${show(this.finish)}`;
        else if (this.start) text = `${show(this.start)} 至 结束日期`;
        else if (this.finish) text = `开始日期 至 ${show(this.finish)}`;
      } else {
        text = show(this.start);
      }
      const placeholder = this.mode === "range" ? "选择起止日期" : this.mode === "month" ? "选择月份" : "选择日期";
      this.label.textContent = text || placeholder;
      this.label.classList.toggle("is-placeholder", !text);
      const off = this.disabled();
      this.trigger.disabled = off;
      if (off && this.isOpen()) this.close();
      this.clearBtn.hidden = this.mode !== "range" && this.input.required;
      if (this.isOpen()) this.render();
    }

    open() {
      if (this.disabled()) return;
      if (openPicker && openPicker !== this) openPicker.close();
      openPicker = this;
      this.draftStart = this.start;
      this.draftEnd = this.mode === "range" ? this.finish : null;
      this.view = this.mode === "month"
        ? new Date((this.start || new Date()).getFullYear(), 0, 1)
        : monthStart(this.draftStart || this.draftEnd || this.clamp(new Date()));
      this.popover.hidden = false;
      this.popover.scrollTop = 0;
      this.trigger.classList.add("is-open");
      this.trigger.setAttribute("aria-expanded", "true");
      this.render();
      this.place();
      const focusTarget = this.grid.querySelector(".is-start, .is-selected") || this.grid.querySelector(".is-today") || this.next;
      focusTarget?.focus({ preventScroll: true });
      if (this.popover.scrollHeight > this.popover.clientHeight) {
        focusTarget?.scrollIntoView({ block: "nearest", inline: "nearest", behavior: "instant" });
      }
    }

    close() {
      if (!this.isOpen()) return;
      this.popover.hidden = true;
      this.trigger.classList.remove("is-open");
      this.trigger.setAttribute("aria-expanded", "false");
      if (openPicker === this) openPicker = null;
    }

    // 弹层用 fixed 定位，避免被表格、卡片、对话框的滚动区裁掉；放不下时向上、向左让。
    place() {
      const rect = this.trigger.getBoundingClientRect();
      const pop = this.popover;
      pop.style.left = "0px";
      pop.style.top = "0px";
      const width = pop.offsetWidth;
      const height = pop.offsetHeight;
      const gap = 6;
      let left = Math.min(rect.left, window.innerWidth - width - 8);
      left = Math.max(8, left);
      let top = rect.bottom + gap;
      // 横屏和放大时，上下两侧都可能放不下。保留视口边距，长内容在日历内部滚动。
      const bottomLimit = window.innerHeight - height - 8;
      if (top > bottomLimit) {
        const above = rect.top - gap - height;
        top = above >= 8 ? above : Math.max(8, bottomLimit);
      }
      // fixed 相对的是最近的“包含块”（如带 transform 的对话框）：放在 0,0 时量到的位置就是它的偏移。
      const origin = pop.getBoundingClientRect();
      pop.style.left = `${left - origin.left}px`;
      pop.style.top = `${top - origin.top}px`;
    }

    step(delta) {
      this.view = this.mode === "month"
        ? new Date(this.view.getFullYear() + delta, 0, 1)
        : new Date(this.view.getFullYear(), this.view.getMonth() + delta, 1);
      this.render();
    }

    spanLimit() {
      if (this.mode !== "range" || !this.maxSpan || !this.draftStart || this.draftEnd) return null;
      return addDays(this.draftStart, this.maxSpan - 1);
    }

    render() {
      const { min, max } = this.bounds();
      this.grid.replaceChildren();
      if (this.mode === "month") {
        const year = this.view.getFullYear();
        this.title.textContent = `${year}年`;
        const now = new Date();
        for (let m = 0; m < 12; m += 1) {
          const d = new Date(year, m, 1);
          const cell = button("bdp-cell bdp-month", `${m + 1}月`, { "data-bdp-value": isoMonth(d) });
          if (year === now.getFullYear() && m === now.getMonth()) cell.classList.add("is-today");
          const selected = this.start && isoMonth(this.start) === isoMonth(d);
          cell.classList.toggle("is-selected", Boolean(selected));
          cell.setAttribute("aria-pressed", String(Boolean(selected)));
          if ((min && d < monthStart(min)) || (max && d > monthStart(max))) cell.disabled = true;
          this.grid.appendChild(cell);
        }
        return;
      }
      const year = this.view.getFullYear();
      const month = this.view.getMonth();
      this.title.textContent = `${year}年${month + 1}月`;
      const first = new Date(year, month, 1);
      const cursor = addDays(first, -((first.getDay() + 6) % 7));
      const today = new Date();
      const limit = this.spanLimit();
      const lo = this.draftStart && this.draftEnd ? this.draftStart : null;
      const hi = this.draftStart && this.draftEnd ? this.draftEnd : null;
      for (let i = 0; i < 42; i += 1) {
        const d = addDays(cursor, i);
        const cell = button("bdp-cell bdp-day", String(d.getDate()), { "data-bdp-value": isoDay(d) });
        if (d.getMonth() !== month) cell.classList.add("is-outside");
        if (sameDay(d, today)) cell.classList.add("is-today");
        if (this.mode === "range") {
          if (lo && hi && d > lo && d < hi) cell.classList.add("is-in-range");
          const isStart = sameDay(d, this.draftStart);
          const isEnd = sameDay(d, this.draftEnd);
          cell.classList.toggle("is-start", isStart);
          cell.classList.toggle("is-end", isEnd);
          cell.setAttribute("aria-pressed", String(isStart || isEnd));
        } else {
          const selected = sameDay(d, this.start);
          cell.classList.toggle("is-selected", selected);
          cell.setAttribute("aria-pressed", String(selected));
        }
        if ((min && d < min) || (max && d > max) || (limit && d > limit)) cell.disabled = true;
        cell.setAttribute("aria-label", `${d.getFullYear()}年${d.getMonth() + 1}月${d.getDate()}日`);
        this.grid.appendChild(cell);
      }
      if (this.doneBtn) this.doneBtn.disabled = Boolean(this.draftStart && !this.draftEnd);
    }

    pick(value) {
      if (this.mode !== "range") {
        this.commit(value);
        return;
      }
      const day = parseDay(value);
      if (!this.draftStart || this.draftEnd || day < this.draftStart) {
        this.draftStart = day;
        this.draftEnd = null;
      } else {
        this.draftEnd = day;
      }
      this.view = monthStart(day);
      this.render();
      this.grid.querySelector(`[data-bdp-value="${value}"]`)?.focus({ preventScroll: true });
    }

    commit(value) {
      const changed = writeValue(this.input, value);
      this.sync();
      this.close();
      this.trigger.focus();
      if (changed) fire(this.input);
    }

    commitRange(start, finish) {
      const startChanged = writeValue(this.input, isoDay(start));
      const endChanged = this.end ? writeValue(this.end, isoDay(finish)) : false;
      this.sync();
      this.close();
      this.trigger.focus();
      if (startChanged) fire(this.input);
      if (endChanged) fire(this.end);
    }

    clear() {
      if (this.mode === "range") {
        this.draftStart = null;
        this.draftEnd = null;
        this.render();
        return;
      }
      this.commit("");
    }
  }

  function enhance(input) {
    if (!(input instanceof HTMLInputElement) || input.dataset.bdpBound || input.hasAttribute("data-native-date")) return;
    if (input.closest(".bdp")) return;
    const type = input.getAttribute("type");
    if (type !== "date" && type !== "month") return;
    if (input.dataset.bdpRangeEndOf) return;
    input.dataset.bdpBound = "1";
    let end = null;
    const endSelector = input.dataset.dateRangeEnd;
    if (type === "date" && endSelector) {
      // 切换后台页签时，旧页面仍在 DOM 中，同名的结束框只能在本页内配对。
      const scope = input.closest("form, dialog, [data-date-range-scope], [data-console-main]") || document;
      const candidate = scope.querySelector(endSelector);
      if (candidate instanceof HTMLInputElement && candidate.type === "date" && !candidate.dataset.bdpBound) {
        end = candidate;
        end.dataset.bdpBound = "1";
        end.dataset.bdpRangeEndOf = "1";
      }
    }
    new Picker(input, type === "month" ? "month" : end ? "range" : "day", end);
  }

  function scan(root) {
    if (!(root instanceof Element || root instanceof Document)) return;
    // 先处理起止对中的开始框，再处理其余，保证结束框不会被当成单个日期。
    root.querySelectorAll("input[data-date-range-end]").forEach(enhance);
    root.querySelectorAll('input[type="date"], input[type="month"]').forEach(enhance);
    if (root instanceof HTMLInputElement) enhance(root);
  }

  document.addEventListener("click", (event) => {
    if (!openPicker) return;
    const target = event.target instanceof Node ? event.target : null;
    if (target && openPicker.root.contains(target)) return;
    openPicker.close();
  }, true);
  window.addEventListener("resize", () => openPicker?.place());
  document.addEventListener("scroll", (event) => {
    if (!openPicker) return;
    if (event.target instanceof Node && openPicker.popover.contains(event.target)) return;
    openPicker.place();
  }, true);

  function start() {
    scan(document);
    new MutationObserver((records) => {
      records.forEach((record) => record.addedNodes.forEach((node) => {
        if (node instanceof Element) scan(node);
      }));
    }).observe(document.documentElement, { childList: true, subtree: true });
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();

  window.BoyiDatePicker = { scan, enhance };
})();
