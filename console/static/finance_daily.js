(() => {
  "use strict";
  const root = (document.querySelector(".main-content:not([hidden])") || document).querySelector("[data-finance-ledger]");
  if (!root?.financeApi || root.dataset.dailyReady) return;
  root.dataset.dailyReady = "true";
  const {$, get, send, loaders, say, empty, cell} = root.financeApi;
  const day = $("[data-daily-date]");
  const runs = $("[data-daily-run]");
  const rows = $("[data-daily-rows]");
  const info = $("[data-daily-status]");
  const notes = $("[data-daily-notes]");
  const alert = $("[data-daily-alert]");
  const previous = new Date(Date.now() + 8 * 3600000 - 86400000);
  day.value = previous.toISOString().slice(0, 10);
  const recheck = $("[data-daily-check]");
  const add = $("[data-daily-add]");
  const note = $("[data-daily-note]");
  let history, version = 0, saving = false, currentDay = day.value;
  const hasNote = () => Boolean(note?.value.trim());
  root.financeApi.trackEdits(() => saving || hasNote());
  async function discardNote() {
    if (!hasNote()) return true;
    if (!await window.boyiAsk("这条说明尚未保存，确定放弃并继续？")) return false;
    note.value = "";
    return true;
  }
  function controls() {
    const ready = history && history.day === day.value;
    day.disabled = saving;
    $("[data-daily-refresh]").disabled = saving;
    runs.disabled = !ready || !runs.value || saving;
    if (recheck) recheck.disabled = !ready || !history.start_month || day.value.slice(0, 7) < history.start_month || saving;
    if (note) note.disabled = runs.disabled;
    if (add) add.disabled = runs.disabled;
    if (alert) alert.disabled = !ready || saving;
  }
  function render() {
    const current = history?.runs.find(r => String(r.id) === runs.value);
    if (note && note.dataset.run !== runs.value) {
      note.value = "";
      note.dataset.run = runs.value;
    }
    notes.replaceChildren();
    controls();
    info.textContent = history?.start_month ? "每天 09:00 核对前一自然日。处理后请重新核对。" : "总账尚未启用。";
    if (!current) { empty(rows, 3, "该日暂无核对记录。"); return; }
    info.textContent += "　" + current.actor + " · " + ({sent: "已发送异常提醒", failed: "提醒发送失败", queued: "发送状态待核实", none: "未发送提醒"}[current.delivery] || "");
    rows.replaceChildren(...current.items.map(item => {
      const row = document.createElement("tr");
      cell(row, item.label); cell(row, item.state); cell(row, item.detail);
      return row;
    }));
    for (const note of history.notes.filter(n => n.check_id === current.id)) {
      const line = document.createElement("p");
      line.textContent = note.actor + " · " + note.body;
      notes.append(line);
    }
  }
  loaders.daily = async () => {
    if (hasNote() && !await discardNote()) return;
    currentDay = day.value;
    const request = ++version;
    history = null;
    runs.replaceChildren();
    controls();
    notes.replaceChildren();
    if (alert) alert.hidden = true;
    info.textContent = "";
    empty(rows, 3, "正在查询…");
    try {
      const result = await get("/finance/daily-checks?date=" + encodeURIComponent(day.value));
      if (request !== version) return;
      history = result;
      runs.replaceChildren(...result.runs.map(r => new Option(r.created + " · " + r.actor, r.id)));
      if (alert && root.financeApi.superAdmin) {
        alert.hidden = false;
        alert.textContent = result.notify ? "关闭飞书提醒" : "开启飞书提醒";
      }
      render();
    } catch (error) {
      if (request !== version) return;
      history = null;
      runs.replaceChildren();
      if (alert) alert.hidden = true;
      controls();
      empty(rows, 3, error.message);
    }
  };
  day.addEventListener("change", async () => {
    const next = day.value;
    if (hasNote()) {
      day.value = currentDay;
      day.dispatchEvent(new Event("boyi:sync"));
      if (!await discardNote()) return;
      day.value = next;
      day.dispatchEvent(new Event("boyi:sync"));
    }
    loaders.daily();
  });
  runs.addEventListener("change", async () => {
    const next = runs.value;
    if (hasNote()) {
      runs.value = note.dataset.run;
      if (!await discardNote()) return;
      runs.value = next;
    }
    render();
  });
  $("[data-daily-refresh]").addEventListener("click", loaders.daily);
  async function write(payload) {
    if (saving || !history || history.day !== day.value) return;
    if (!("note" in payload) && hasNote() && !await discardNote()) return;
    const submitted = history.day;
    saving = true;
    controls();
    try {
      await send("/finance/daily-checks", {date: day.value, ...payload});
      if (submitted !== day.value) return;
      if (note) note.value = "";
      await loaders.daily();
    } catch (error) { say(error.message); } finally { saving = false; controls(); }
  }
  recheck?.addEventListener("click", () => write({}));
  add?.addEventListener("click", () => write({id: Number(runs.value), note: note.value.trim()}));
  alert?.addEventListener("click", async () => {
    const current = history;
    if (current && await window.boyiAsk("更改每日核对异常的飞书提醒设置？") && current === history) {
      await write({notify: !current.notify});
    }
  });
})();
