"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

function dataProperty(name) {
  return name
    .slice(5)
    .split("-")
    .map((part, index) => (index ? `${part[0].toUpperCase()}${part.slice(1)}` : part))
    .join("");
}

class FakeElement {
  constructor(tagName) {
    this.tagName = String(tagName).toUpperCase();
    this.attributes = new Map();
    this.dataset = {};
    this.listeners = new Map();
    this.queries = new Map();
    this.parentElement = null;
    this.hidden = false;
    this.disabled = false;
    this.checked = false;
    this.value = "";
    this.innerHTML = "";
    this.textContent = "";
  }

  setAttribute(name, value) {
    const normalized = String(name);
    const text = String(value);
    this.attributes.set(normalized, text);
    if (normalized.startsWith("data-")) this.dataset[dataProperty(normalized)] = text;
  }

  getAttribute(name) {
    return this.attributes.has(name) ? this.attributes.get(name) : null;
  }

  removeAttribute(name) {
    this.attributes.delete(name);
    if (String(name).startsWith("data-")) delete this.dataset[dataProperty(String(name))];
  }

  addEventListener(type, listener) {
    const listeners = this.listeners.get(type) || [];
    listeners.push(listener);
    this.listeners.set(type, listeners);
  }

  removeEventListener(type, listener) {
    const listeners = this.listeners.get(type) || [];
    this.listeners.set(type, listeners.filter((candidate) => candidate !== listener));
  }

  dispatchEvent(event) {
    if (!event.target) event.target = this;
    (this.listeners.get(event.type) || []).forEach((listener) => listener.call(this, event));
    return true;
  }

  appendChild(child) {
    child.parentElement = this;
    return child;
  }

  setQuery(selector, values) {
    this.queries.set(selector, Array.isArray(values) ? values : [values]);
  }

  querySelectorAll(selector) {
    return this.queries.get(selector) || [];
  }

  querySelector(selector) {
    return this.querySelectorAll(selector)[0] || null;
  }

  matches(selector) {
    return String(selector).split(",").some((part) => {
      let candidate = part.trim();
      const checked = candidate.endsWith(":checked");
      if (checked) candidate = candidate.slice(0, -8);
      if (candidate === "form") return this.tagName === "FORM" && (!checked || this.checked);
      const match = candidate.match(/^\[([^=\]]+)(?:=['\"]?([^'\"\]]+)['\"]?)?\]$/);
      if (!match || !this.attributes.has(match[1])) return false;
      if (match[2] !== undefined && this.getAttribute(match[1]) !== match[2]) return false;
      return !checked || this.checked;
    });
  }

  closest(selector) {
    let current = this;
    while (current) {
      if (current.matches(selector)) return current;
      current = current.parentElement;
    }
    return null;
  }

  checkValidity() { return true; }
  reportValidity() { return true; }
  focus() { this.focused = true; }
}

class FakeDocument extends FakeElement {
  constructor() {
    super("document");
    this.readyState = "complete";
    this.documentElement = new FakeElement("html");
  }
}

class FakeCustomEvent {
  constructor(type, options = {}) {
    this.type = type;
    this.detail = options.detail;
    this.bubbles = Boolean(options.bubbles);
    this.target = null;
  }
}

const document = new FakeDocument();
let currentList = new FakeElement("main");
document.setQuery(".main-content:not([hidden]) .auto-page", currentList);
let reloadCalls = 0;
let uuidCounter = 0;
let pageRuntime = {closed: false};
const window = {
  crypto: { randomUUID: () => `12345678-1234-4234-8234-${String(++uuidCounter).padStart(12, "0")}` },
  location: { reload: () => { reloadCalls += 1; } },
  setTimeout,
  clearTimeout,
  confirm: () => false,
  ConsoleUI: {pageRequest: () => {
    const runtime = pageRuntime;
    return (...args) => {
      if (runtime.closed) throw new DOMException("Page closed", "AbortError");
      return global.fetch(...args);
    };
  }},
};

global.window = window;
global.document = document;
global.Element = FakeElement;
global.HTMLElement = FakeElement;
global.HTMLButtonElement = FakeElement;
global.HTMLDialogElement = FakeElement;
global.HTMLFormElement = FakeElement;
global.HTMLInputElement = FakeElement;
global.HTMLSelectElement = FakeElement;
global.HTMLTextAreaElement = FakeElement;
global.CustomEvent = FakeCustomEvent;

const scriptPath = process.argv[2];
if (!scriptPath) throw new Error("automation_plugin_schedule.js path is required");
vm.runInThisContext(fs.readFileSync(scriptPath, "utf8"), { filename: scriptPath });

function response(status, payload) {
  return {
    ok: status >= 200 && status < 300,
    status,
    async json() { return payload; },
  };
}

function buildProject(automationId) {
  const form = new FakeElement("form");
  const instance = form.appendChild(new FakeElement("section"));
  instance.setAttribute("data-plugin-instance", "");
  instance.setAttribute("data-automation-id", automationId);
  instance.setAttribute("data-project-configuration-version", "1");

  const summary = instance.appendChild(new FakeElement("p"));
  summary.setAttribute("data-plugin-instance-feedback", "");
  summary.hidden = true;
  const button = form.appendChild(new FakeElement("button"));
  button.setAttribute("data-plugin-configuration-save", "");
  button.innerHTML = "<span>保存项目设置</span>";
  const local = form.appendChild(new FakeElement("p"));
  local.setAttribute("data-plugin-settings-feedback", "");
  local.hidden = true;
  const scheduleKind = form.appendChild(new FakeElement("select"));
  scheduleKind.setAttribute("data-plugin-schedule-kind", "");
  scheduleKind.value = "none";
  const consoleEntrypoint = form.appendChild(new FakeElement("input"));
  consoleEntrypoint.setAttribute("data-plugin-entrypoint", "");
  consoleEntrypoint.value = "console";
  consoleEntrypoint.checked = true;
  const runButton = form.appendChild(new FakeElement("button"));
  runButton.setAttribute("data-run-now", "");

  form.setQuery("[data-plugin-instance]", instance);
  form.setQuery("[data-plugin-settings-feedback]", local);
  form.setQuery("[data-plugin-config-path]", []);
  form.setQuery("[data-plugin-account-role]", []);
  form.setQuery("[data-plugin-resource-role]", []);
  form.setQuery("[data-plugin-entrypoint]:checked", consoleEntrypoint);
  form.setQuery("[data-plugin-schedule-kind]", scheduleKind);
  form.setQuery("[data-plugin-configuration-save]", button);
  const toggle = form.appendChild(new FakeElement("input"));
  toggle.setAttribute("data-automation-toggle", "");
  form.setQuery("[data-automation-toggle]", toggle);
  form.setQuery("[data-run-now]", runButton);
  instance.setQuery("[data-plugin-instance-feedback]", summary);
  instance.setQuery("[data-plugin-worker-select]", []);

  let savedEvents = 0;
  const savedDetails = [];
  form.addEventListener("automation:plugin-configuration-saved", (event) => {
    savedEvents += 1;
    savedDetails.push(event.detail);
  });
  let reverted = 0;
  toggle.addEventListener("automation:schedule-toggle-reverted", () => { reverted += 1; });
  return {
    button, form, instance, local, summary, scheduleKind, runButton, toggle, savedDetails,
    savedEvents: () => savedEvents, reverted: () => reverted,
  };
}

async function settle() {
  await new Promise((resolve) => setImmediate(resolve));
}

(async () => {
  let fetchCalls = 0;
  const outcomes = [
    response(200, {
      ok: true,
      data: {
        project_configuration_version: 2,
        schedule_sha256: "b".repeat(64),
        schedule_runtime_state: "ACTIVE",
        scheduler_refresh_completed: true,
      },
      message: "项目设置已保存，运行中定时已按新配置刷新。",
    }),
    response(200, {
      ok: true,
      data: {
        project_configuration_version: 2,
        schedule_runtime_state: "REFRESH_FAILED",
        scheduler_refresh_completed: false,
      },
      message: "项目设置已保存，但运行中调度器刷新失败；请使用同一请求重试。",
    }),
    response(403, { ok: false, message: "只有超级管理员可以保存自动化项目设置。" }),
  ];
  const bodies = [];
  global.fetch = async (_url, options) => {
    fetchCalls += 1;
    bodies.push(JSON.parse(options.body));
    return outcomes.shift();
  };

  const saved = buildProject("daily-sign");
  saved.instance.setAttribute(
    "data-project-schedule-sha256",
    "a".repeat(64),
  );
  currentList.dispatchEvent({ type: "change", target: saved.scheduleKind });
  assert.equal(saved.runButton.disabled, true, "unsaved schedule edits block manual runs");
  currentList.dispatchEvent({ type: "click", target: saved.button });
  currentList.dispatchEvent({ type: "click", target: saved.button });
  await settle();
  assert.equal(fetchCalls, 1, "busy save button must not submit twice");
  assert.equal(saved.savedEvents(), 1);
  assert.equal(saved.instance.dataset.projectConfigurationVersion, "2");
  assert.equal(bodies[0].expected_schedule_sha256, "a".repeat(64));
  assert.equal(saved.instance.dataset.projectScheduleSha256, "b".repeat(64),
    "the server digest becomes the next compare-and-swap base");
  assert.equal(saved.summary.hidden, false);
  assert.equal(saved.summary.dataset.kind, "success");
  assert.equal(saved.local.hidden, true);
  assert.equal(saved.runButton.disabled, false, "a confirmed save re-enables manual runs");
  assert.equal(saved.runButton.dataset.disabledForPluginConfig, undefined);

  // Closing a Console tab closes its request runtime. A newly imported page
  // gets a new list with its own handlers, including after a skeleton reload.
  pageRuntime.closed = true;
  pageRuntime = {closed: false};
  const previousList = currentList;
  currentList = new FakeElement("main");
  document.setQuery(".main-content:not([hidden]) .auto-page", currentList);
  vm.runInThisContext(fs.readFileSync(scriptPath, "utf8"), {filename: scriptPath});
  assert.equal(document.listeners.has("click"), false, "a tab must not own document-wide save handlers");
  for (const list of [previousList, currentList]) {
    assert.equal(list.listeners.get("click").length, 1, "each imported list must handle each click exactly once");
  }
  const refreshFailed = buildProject("refresh-failed");
  currentList.dispatchEvent({ type: "change", target: refreshFailed.scheduleKind });
  currentList.dispatchEvent({ type: "click", target: refreshFailed.button });
  await settle();
  assert.equal(fetchCalls, 2, "new page save must use its live request runtime after the old tab closes");
  assert.equal("expected_schedule_sha256" in bodies[1], false, "a card without a saved schedule sends no CAS base");
  assert.equal(refreshFailed.savedEvents(), 0);
  assert.equal(refreshFailed.local.hidden, false);
  assert.equal(refreshFailed.local.dataset.kind, "warning");
  assert.ok(refreshFailed.button.dataset.requestId, "partial success must retain request identity");
  assert.equal(refreshFailed.runButton.disabled, true, "an unconfirmed schedule keeps manual runs blocked");

  const rejected = buildProject("rejected");
  currentList.dispatchEvent({ type: "click", target: rejected.button });
  await settle();
  assert.equal(fetchCalls, 3);
  assert.equal(rejected.savedEvents(), 0);
  assert.equal(rejected.local.hidden, false);
  assert.equal(rejected.local.dataset.kind, "error");
  assert.equal(rejected.local.getAttribute("role"), "alert");
  assert.equal(rejected.button.dataset.requestId, undefined);
  assert.equal(reloadCalls, 0, "successful save must not hide its result behind a reload");

  // The card switch saves on its own: on means on, off means off.
  const switchOutcomes = [
    response(200, {
      ok: true,
      data: {
        project_configuration_version: 2,
        schedule_sha256: "c".repeat(64),
        schedule_runtime_state: "ACTIVE",
        scheduler_refresh_completed: true,
      },
      message: "定时计划已保存并生效。",
    }),
    response(403, { ok: false, message: "只有超级管理员可以保存自动化项目设置。" }),
  ];
  const switchBodies = [];
  global.fetch = async (_url, options) => {
    switchBodies.push(JSON.parse(options.body));
    return switchOutcomes.shift();
  };

  const switchedOn = buildProject("switch-on");
  switchedOn.scheduleKind.value = "startup";
  switchedOn.toggle.checked = true;
  currentList.dispatchEvent({ type: "change", target: switchedOn.toggle });
  assert.equal(switchedOn.toggle.disabled, true, "the switch is locked while its save runs");
  await settle();
  assert.equal(switchBodies.length, 1, "turning the switch on saves without the save button");
  assert.deepEqual(switchBodies[0].schedule, { kind: "startup", times: [], enabled: true });
  assert.equal(switchedOn.toggle.checked, true);
  assert.equal(switchedOn.toggle.disabled, false);
  assert.equal(switchedOn.runButton.disabled, false, "a switch save never blocks manual runs");
  assert.equal(switchedOn.summary.dataset.kind, "success");
  assert.equal(switchedOn.summary.hidden, false, "the result is visible without expanding settings");
  assert.equal(switchedOn.savedDetails[0].fromToggle, true);

  // 2026-12-03：每隔 N 分钟可限定每天的运行时段（整点，两端都运行）。
  const windowed = buildProject("switch-window");
  windowed.scheduleKind.value = "interval";
  const field = (name, value) => {
    const element = new FakeElement("select");
    element.setAttribute(name, "");
    element.value = value;
    windowed.form.setQuery(`[${name}]`, element);
    return element;
  };
  field("data-plugin-schedule-interval", "5");
  const windowMode = field("data-plugin-schedule-window", "range");
  field("data-plugin-schedule-window-start", "08:00");
  const windowEnd = field("data-plugin-schedule-window-end", "20:00");
  windowed.toggle.checked = true;
  currentList.dispatchEvent({ type: "change", target: windowed.toggle });
  await settle();
  assert.equal(switchBodies.length, 2, "the window save is the next request");
  assert.deepEqual(switchBodies[1].schedule, { kind: "interval", times: ["5", "08:00", "20:00"], enabled: true });
  switchOutcomes.unshift(response(200, { ok: true, data: { project_configuration_version: 3 }, message: "ok" }));
  windowEnd.value = "08:00";
  windowed.toggle.checked = true;
  currentList.dispatchEvent({ type: "change", target: windowed.toggle });
  await settle();
  assert.equal(switchBodies.length, 2, "an end time not after the start is not submitted");
  assert.equal(windowed.summary.dataset.kind, "error");
  windowMode.value = "all";
  windowed.toggle.checked = true;
  currentList.dispatchEvent({ type: "change", target: windowed.toggle });
  await settle();
  assert.deepEqual(switchBodies[2].schedule, { kind: "interval", times: ["5"], enabled: true });
  switchOutcomes.shift();
  switchOutcomes.unshift(response(403, { ok: false, message: "只有超级管理员可以保存自动化项目设置。" }));

  const refused = buildProject("switch-refused");
  refused.scheduleKind.value = "startup";
  refused.toggle.checked = true;
  currentList.dispatchEvent({ type: "change", target: refused.toggle });
  await settle();
  assert.equal(switchBodies.length, 4);
  assert.equal(refused.toggle.checked, false, "a refused save puts the switch back");
  assert.equal(refused.reverted(), 1);
  assert.equal(refused.summary.dataset.kind, "error");
  assert.equal(refused.summary.hidden, false);

  const noTimes = buildProject("switch-without-schedule");
  noTimes.toggle.checked = true;
  currentList.dispatchEvent({ type: "change", target: noTimes.toggle });
  await settle();
  assert.equal(switchBodies.length, 4, "a switch without a schedule is not submitted");
  assert.equal(noTimes.toggle.checked, false);
  assert.equal(noTimes.summary.dataset.kind, "error");

  const locked = buildProject("switch-locked");
  locked.scheduleKind.value = "startup";
  locked.button.disabled = true;
  locked.toggle.checked = true;
  currentList.dispatchEvent({ type: "change", target: locked.toggle });
  await settle();
  assert.equal(switchBodies.length, 4, "a locked card does not save from the switch");
  assert.equal(locked.toggle.checked, false);
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
