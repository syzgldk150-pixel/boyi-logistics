(() => {
  "use strict";
  const fetch = window.ConsoleUI.pageRequest();
  const form = document.querySelector(".main-content:not([hidden]) [data-default-plugin-settings]");
  if (!form || form.dataset.initialized) return;
  form.dataset.initialized = "true";
  const fields = form.querySelector("[data-account-fields]");
  const configFields = form.querySelector("[data-config-fields]");
  const feedback = form.querySelector("[data-settings-feedback]");
  const submit = form.querySelector("button[type=submit]");
  let snapshot;
  async function request(operation, payload) {
    const response = await fetch(form.dataset.endpoint, {
      method: "POST", credentials: "same-origin",
      headers: {"Content-Type": "application/json", "X-Requested-With": "XMLHttpRequest"},
      body: JSON.stringify({bridge_session: form.dataset.session, operation, payload}),
    });
    const result = await response.json();
    if (!response.ok || result.ok !== true) {
      throw new Error(result.message || result.error?.message || "设置暂时不可用，请重试。");
    }
    return result.data;
  }
  async function load() {
    const data = await request("context", {});
    snapshot = data.settings;
    if (snapshot.account_roles.length && data.account_catalog_available !== true) throw new Error("账号目录暂时不可用，请稍后重试。");
    fields.replaceChildren();
    if (!snapshot.account_roles.length && !snapshot.default_config_fields?.length) fields.textContent = "无需填写额外参数，保存后即可使用。";
    for (const role of snapshot.account_roles) {
      const multiple = role.binding_cardinality === "many" || role.collection === true;
      const bound = snapshot.account_bindings[role.role];
      const selected = Array.isArray(bound) ? bound : bound ? [bound] : [];
      const systems = role.allowed_systems || role.systems || (role.system ? [role.system] : []);
      const accounts = data.accounts.filter(account => !systems.length || systems.includes(account.system));
      const missing = selected.filter(reference => !accounts.some(account => account.account_ref === reference));
      const title = role.label || role.title || "业务账号";
      if (multiple) {
        // 多账号用勾选列表：原生多选框要按住 Ctrl 才能多选，也看不出选了哪些（2026-12-03 用户截图）。
        const group = document.createElement("fieldset");
        group.className = "form-group plugin-account-choices";
        group.dataset.accountRole = role.role;
        group.dataset.required = role.required === true ? "true" : "false";
        const legend = document.createElement("legend");
        legend.textContent = title;
        const hint = document.createElement("p");
        hint.className = "plugin-account-choices__hint";
        hint.textContent = "可选多个账号，每个勾选的账号都会处理。";
        group.append(legend, hint);
        const list = document.createElement("div");
        list.className = "plugin-account-choices__list";
        if (!accounts.length && !missing.length) {
          const empty = document.createElement("p");
          empty.className = "plugin-account-choices__empty";
          empty.textContent = "还没有可用的账号，请先在账号管理中添加。";
          list.append(empty);
        }
        const addChoice = (value, name, status, checked, unavailable) => {
          const item = document.createElement("label");
          item.className = "plugin-account-choice";
          const box = document.createElement("input");
          box.type = "checkbox";
          box.value = value;
          box.checked = checked;
          const text = document.createElement("span");
          text.className = "plugin-account-choice__name";
          text.textContent = name;
          const state = document.createElement("span");
          state.className = "plugin-account-choice__status" + (unavailable ? " is-warning" : "");
          state.textContent = status;
          item.append(box, text, state);
          list.append(item);
        };
        for (const account of accounts) addChoice(account.account_ref, account.name, account.status_label, selected.includes(account.account_ref), false);
        for (const reference of missing) addChoice(reference, "原账号当前不可用", "取消勾选即可移除", true, true);
        group.append(list);
        fields.append(group);
        continue;
      }
      const group = document.createElement("div");
      group.className = "form-group";
      const label = document.createElement("label");
      const select = document.createElement("select");
      select.className = "review-input";
      select.id = `plugin-account-${role.role}`;
      select.name = role.role;
      select.required = role.required === true;
      label.htmlFor = select.id;
      label.textContent = title;
      select.add(new Option("请选择账号", ""));
      for (const account of accounts) {
        const option = new Option(`${account.name} · ${account.status_label}`, account.account_ref);
        option.selected = selected.includes(account.account_ref);
        select.add(option);
      }
      for (const reference of missing) {
        const unavailable = new Option("原账号当前不可用，请明确更换或清除", reference, true, true);
        unavailable.disabled = true;
        select.add(unavailable);
      }
      group.append(label, select);
      fields.append(group);
    }
    configFields.replaceChildren();
    for (const field of snapshot.default_config_fields || []) {
      const group = document.createElement("div");
      group.className = "form-group";
      const label = document.createElement("label");
      const choices = field.enum.length ? field.enum : field.kind === "checkbox" ? [true, false] : null;
      const control = document.createElement(choices ? "select" : "input");
      control.className = "review-input";
      control.id = `plugin-config-${field.path}`;
      control.dataset.configKey = field.path;
      control.required = field.required;
      label.htmlFor = control.id;
      label.textContent = field.label;
      if (choices) {
        control.add(new Option("请选择", ""));
        choices.forEach((value, index) => {
          const directionLabels = {received: "收到的问题件", published: "发出的问题件", both: "收到和发出的全部问题件"};
          const text = field.path === "direction" ? directionLabels[value] || String(value) : typeof value === "boolean" ? value ? "启用" : "关闭" : String(value);
          const option = new Option(text, String(index));
          option.selected = field.present && field.value === value;
          control.add(option);
        });
        control._configChoices = choices;
      } else {
        control.type = field.kind === "number" ? "number" : "text";
        control.value = field.present ? String(field.value) : "";
        if (field.kind === "number") control.step = field.step;
        for (const [attribute, value] of Object.entries({min: field.minimum, max: field.maximum, minlength: field.min_length, maxlength: field.max_length})) {
          if (value !== null) control.setAttribute(attribute, String(value));
        }
      }
      group.append(label, control);
      if (field.hint) { const hint = document.createElement("p"); hint.textContent = field.hint; group.append(hint); }
      configFields.append(group);
    }
    fields.setAttribute("aria-busy", "false");
    submit.disabled = false;
  }
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (!snapshot || !form.reportValidity()) return;
    for (const group of fields.querySelectorAll("[data-account-role]")) {
      if (group.dataset.required === "true" && !group.querySelector("input:checked")) {
        feedback.textContent = `请至少勾选一个“${group.querySelector("legend").textContent}”。`;
        group.querySelector("input")?.focus();
        return;
      }
    }
    submit.disabled = true;
    feedback.textContent = "正在保存设置…";
    const bindings = {};
    const config = {...snapshot.config};
    fields.querySelectorAll("select").forEach(select => {
      if (select.value) bindings[select.name] = select.value;
    });
    fields.querySelectorAll("[data-account-role]").forEach(group => {
      const selected = Array.from(group.querySelectorAll("input:checked"), box => box.value);
      if (selected.length) bindings[group.dataset.accountRole] = selected;
    });
    configFields.querySelectorAll("[data-config-key]").forEach(control => {
      const key = control.dataset.configKey;
      if (control.value === "") delete config[key];
      else config[key] = control._configChoices ? control._configChoices[Number(control.value)] : control.type === "number" ? Number(control.value) : control.value;
    });
    try {
      await request("save", {
        config, account_bindings: bindings,
        resource_bindings: snapshot.resource_bindings,
        request_id: crypto.randomUUID(),
        expected_project_configuration_version: snapshot.project_configuration_version,
      });
      window.ConsoleUI.markTabStale?.(form.closest("[data-module-owner-url]")?.dataset.moduleOwnerUrl || "/automations");
      await load();
      feedback.textContent = "设置已保存，新运行会使用当前配置。";
    } catch (error) {
      feedback.textContent = error.message;
    } finally {
      submit.disabled = false;
    }
  });
  load().catch(error => {
    fields.setAttribute("aria-busy", "false");
    fields.textContent = "账号设置未能加载。";
    feedback.textContent = error.message;
  });
})();
